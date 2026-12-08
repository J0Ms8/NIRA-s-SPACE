# NIRA SPACE — Block 3 Implementation Audit (`B3`: Context Manager, Conversations, Artifacts & Retention)

- **Branch:** `feature/post-b1-platform-integration` (HEAD base `d7c22ec`)
- **Scope:** Backend (`backend/`) + this audit document (`docs/BLOCK_3_IMPLEMENTATION_AUDIT.md`). Zero edits to `frontend/`, `legacy/`, `backend/config/models.production.h200.yaml`, `infra/docker-compose.production.yml`, or migrations `0001`–`0006`.

---

## 1. Summary of Files Created and Modified

### Created (9 files)
- [`backend/alembic/versions/0007_block3_context_artifacts.py`](../backend/alembic/versions/0007_block3_context_artifacts.py) — Reversible Alembic migration (`revision = "0007_block3_context_artifacts"`, `down_revision = "0006_block2_identity_metering"`).
- [`backend/app/core/context/__init__.py`](../backend/app/core/context/__init__.py)
- [`backend/app/core/context/schemas.py`](../backend/app/core/context/schemas.py) — `ContextPackage`, `ConversationSummary`, `StructuredMemory`, `ArtifactReference`, `RetentionResolution`, `RetentionPolicySpec`.
- [`backend/app/core/context/conversations.py`](../backend/app/core/context/conversations.py) — `ConversationService` (owner-isolated CRUD, archive/unarchive, message listing, artifact badges) and `MessageService` (`persist_turn`, `MessageArtifact` linking, deterministic `refresh_summary_and_memory`).
- [`backend/app/core/context/artifacts.py`](../backend/app/core/context/artifacts.py) — `ArtifactManager` (MinIO/local `ObjectStore` integration, SHA-256 verification, configurable retention precedence resolver, soft-delete, grace-period-enforced restore, admin retention policy upsert).
- [`backend/app/core/context/manager.py`](../backend/app/core/context/manager.py) — `ContextManagerService` (`build_context_package` with token budget enforcement, history deduplication, ownership enforcement, and cross-engine multimodal artifact continuity).
- [`backend/app/gateway/routes/conversations.py`](../backend/app/gateway/routes/conversations.py) — `/api/v1/conversations/*` REST routes.
- [`backend/app/gateway/routes/files.py`](../backend/app/gateway/routes/files.py) — `/api/v1/files/*` and `/api/v1/admin/retention-policies` REST routes.
- [`backend/tests/unit/test_b3_context_artifacts.py`](../backend/tests/unit/test_b3_context_artifacts.py) — Block 3 unit & API test suite (6 tests).
- [`docs/BLOCK_3_IMPLEMENTATION_AUDIT.md`](BLOCK_3_IMPLEMENTATION_AUDIT.md) — This audit report.

### Modified (6 files)
- [`backend/app/storage/models.py`](../backend/app/storage/models.py) — Extended `Conversation`, `Message`, `FileRecord` (preserving `kind` and `file_metadata`); added `MessageArtifact` (`message_artifacts`) and `RetentionPolicy` (`retention_policies`).
- [`backend/app/inference/schemas.py`](../backend/app/inference/schemas.py) — Added `context_meta: dict[str, Any] | None = None` to `GenerationResponse` and `StreamChunk`.
- [`backend/app/core/inference_service.py`](../backend/app/core/inference_service.py) — Wired `ContextManagerService`, `MessageService`, and `ArtifactManager` (optional constructor arguments preserving direct instantiation compatibility), enforced `artifact_ids` and `conversation_id` ownership, injected `ContextPackage.assembled_messages` while persisting clean turns, linked `MessageArtifact` rows, set `OperationUsageRecord.message_id`, and kept inherited prior-turn artifacts excluded from turn metering.
- [`backend/app/gateway/routes/chat.py`](../backend/app/gateway/routes/chat.py) — Forwarded `use_server_context`, exposed `context_meta` on `NiraCompletionMetadata`, idempotent replay, and SSE `done` payload.
- [`backend/app/main.py`](../backend/app/main.py) — Initialized `ArtifactManager`, `ConversationService`, `MessageService`, `ContextManagerService`, wired into `CoreInferenceService`, and registered `conversations.router` and `files.router`.
- [`backend/tests/unit/test_b2_identity_metering.py`](../backend/tests/unit/test_b2_identity_metering.py) — Seeded an owned `FileRecord` for `art1` in `test_usage_endpoints_chat_idempotency_and_sse_correlation` so Block 3's real `artifact_ids` ownership check passes cleanly.

---

## 2. Schema & Migration `0007_block3_context_artifacts`

1. **`conversations`**: Added `summary_text` (`Text`), `summary_updated_at` (`DateTime(timezone=True)`), `structured_memory` (`JSONB` / `PortableJSON`, `default=dict`, `server_default='{}'::jsonb`), `archived_at` (`DateTime(timezone=True)`), `last_message_at` (`DateTime(timezone=True)`).
2. **`messages`**: Added `execution_id` (`Uuid`, indexed), `artifact_ids` (`JSONB` / `PortableJSON`, `default=list`, `server_default='[]'::jsonb`), `context_meta` (`JSONB` / `PortableJSON`, nullable).
3. **`files`**: Preserved `kind` and `metadata` (`file_metadata`); added `artifact_type` (`String(32)`, default `"upload"`), `retention_policy` (`String(64)`, default `"default"`), `retention_source` (`String(32)`, default `"system_default"`), `expires_at` (`DateTime(timezone=True)`, indexed), `deleted_at` (`DateTime(timezone=True)`, indexed), `source_execution_id` (`Uuid`), `source_model_id` (`String(128)`).
4. **`message_artifacts`**: Created M:N join table linking `messages.id` (`ON DELETE CASCADE`) and `files.id` (`ON DELETE CASCADE`) with `role` (`"input" | "output"`) and `UniqueConstraint("message_id", "file_id", "role")`.
5. **`retention_policies`**: Created policy configuration table with `scope_type`, `scope_value`, `policy_name`, `ttl_days` (`nullable=True` for persistent), `soft_delete_grace_days` (default `30`), `auto_purge`, `is_active`, `description`, and `UniqueConstraint("scope_type", "scope_value")`.

---

## 3. Architecture & Security Controls

### 3.1 Strict Multi-User Isolation (Anti-Enumeration `404`)
- `ConversationService.get_conversation` and `ArtifactManager.get_owned_file` enforce `row.user_id == actor.user_id` (and `deleted_at is None` unless `allow_deleted=True`).
- Missing or cross-user targets across `/api/v1/conversations/*`, `/api/v1/files/*`, `/api/v1/files` (`conversation_id` upload target), and `/api/v1/chat/completions` (`conversation_id` and `artifact_ids`) consistently return `404 Not Found`.

### 3.2 Retention Resolution Precedence
Resolved at upload/artifact-creation time by `ArtifactManager.resolve_retention(...)`:
$$\text{user} > \text{plan} > \text{artifact\_type} > \text{file\_type} > \text{global} > \text{system\_default}$$
- `file_type` classification covers `image`, `video`, `audio`, `document`, `archive`, `other`.
- System fallback uses `policy_name="default"`, `retention_source="system_default"`, `ttl_days=30`, `soft_delete_grace_days=30`, `auto_purge=False`.
- Policies with `ttl_days=None` yield `expires_at=None` (persistent).
- Soft-deleted files are hidden from default listings and downloads (`404`), restorable within `soft_delete_grace_days` via `POST /api/v1/files/{file_id}/restore`, and rejected with `410 Gone` once the grace window expires.

### 3.3 Cross-Engine Multimodal Continuity Without Re-Billing
- `ContextManagerService.build_context_package(...)` loads conversation summary, deterministic structured memory (`active_topic`, `key_entities`, `preferred_language`, `turn_count`, `recent_artifacts`), budget-bounded history (deduplicated against client-echoed turns), and active artifacts (distinguishing `explicit_artifact_ids` from `inherited_artifact_ids`).
- When Turn 1 attaches or generates a multimodal artifact (e.g., a logo image) and Turn 2 targets a different text model/engine with `use_server_context=True`, `ContextManagerService` projects the artifact's `artifact_id`, `filename`, `artifact_type`, `mime_type`, `source_model_id`, and `summary` into a `[NIRA Server Context]` system block.
- `CoreInferenceService` forwards `context_package.assembled_messages` to the runtime while persisting only the clean incoming user turn + assistant response via `MessageService.persist_turn(...)`, linking `OperationUsageRecord.message_id = assistant_msg.id`, and passing ONLY current-turn explicit/produced `artifact_ids` to metering (`OperationUsageRecord.artifact_ids == []` and `images_processed_count == 0` on follow-up text turns).

---

## 4. Endpoints Added / Updated

| Method & Path | Auth / Scopes | Behavior |
|---|---|---|
| `POST /api/v1/conversations` | `conversations:write` + RL | Creates user-owned conversation (`201`). |
| `GET /api/v1/conversations` | `conversations:read` + RL | Lists user conversations (`include_archived` filter) with `message_count`. |
| `GET /api/v1/conversations/{id}` | `conversations:read` + RL | Returns `ConversationDetail` (`summary_text`, `structured_memory`, `message_count`); `404` if not owned. |
| `PATCH /api/v1/conversations/{id}` | `conversations:write` + RL | Updates `title`, `default_mode`, `default_model_id`, `archived`/`status`; `404` if not owned. |
| `DELETE /api/v1/conversations/{id}` | `conversations:write` + RL | Deletes owned conversation (`204`); `404` if not owned. |
| `GET /api/v1/conversations/{id}/messages` | `conversations:read` + RL | Ordered messages with `execution_id`, `artifact_ids`, `artifacts` badges, `routing_decision`, `token_usage`, `context_meta`. |
| `POST /api/v1/files` | `files:write` + RL | Multipart upload to `ObjectStore`, SHA-256, retention resolution, optional `conversation_id` ownership check (`201`). |
| `GET /api/v1/files` | `files:read` + RL | Lists user files (`include_deleted`, `conversation_id`, `artifact_type` filters). |
| `GET /api/v1/files/{id}` | `files:read` + RL | Returns non-deleted owned file metadata (`404` if missing/deleted/other user). |
| `GET /api/v1/files/{id}/download` | `files:read` + RL | Streams/returns file bytes with `Content-Type` and `Content-Disposition`. |
| `DELETE /api/v1/files/{id}` | `files:write` + RL | Soft-deletes owned file (`deleted_at = utcnow()`, `204`) + `AuditLog`. |
| `POST /api/v1/files/{id}/restore` | `files:write` + RL | Restores soft-deleted file within grace period (`410` if expired) + `AuditLog`. |
| `GET /api/v1/admin/retention-policies` | `require_admin` + `admin` + RL | Lists all retention policy rules (`403` for non-admin). |
| `PUT /api/v1/admin/retention-policies` | `require_admin` + `admin` + RL | Upserts policy list or single policy (supports scoped and `artifact_type`/`retention_days` formats). |

---

## 5. Verification Evidence

Executed from `backend/` after the final code edit:

| Check | Command | Outcome |
|---|---|---|
| **Ruff Lint** | `uv run ruff check .` | `All checks passed!` (exit `0`) |
| **Pytest Suite** | `uv run pytest -v` | **`77 passed, 9 skipped, 1 warning in 32.08s`** (exit `0`; 9 skipped require `RUN_INFRA_TESTS=1`/live runtimes) |
| **B3 Unit Tests** | `uv run pytest tests/unit/test_b3_context_artifacts.py -v` | **6/6 passed** (conversation CRUD/memory/execution link, file upload/download/soft-delete/restore/expired grace, retention precedence, admin retention endpoints, multi-user 404 isolation, cross-engine logo→slogan continuity with zero re-billing) |
| **Alembic Graph & SQL** | `uv run alembic heads`, `upgrade ... --sql`, `downgrade ... --sql` | `0007_block3_context_artifacts (head)`, clean upgrade/downgrade DDL (exit `0`) |
