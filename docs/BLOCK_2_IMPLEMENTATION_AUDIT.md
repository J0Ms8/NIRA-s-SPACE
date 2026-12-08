# NIRA SPACE — Block 2 Implementation Audit (`B2`: Identity Hardening, Operation Metering & External Platform Outbox)

- **Branch:** `feature/post-b1-platform-integration` (base commit `c86f5bb`)
- **Scope:** Backend (`backend/`) + this audit document (`docs/BLOCK_2_IMPLEMENTATION_AUDIT.md`). No modifications to `frontend/`, `legacy/`, `backend/config/models.production.h200.yaml`, or `infra/docker-compose.production.yml`.

---

## 1. Summary of Files Created and Modified

### Created (8 files)
- [`backend/alembic/versions/0006_block2_identity_metering.py`](../backend/alembic/versions/0006_block2_identity_metering.py) — Reversible Alembic migration (`down_revision = "0005_model_catalog_governance"`).
- [`backend/app/core/metering/__init__.py`](../backend/app/core/metering/__init__.py)
- [`backend/app/core/metering/schemas.py`](../backend/app/core/metering/schemas.py) — `CorrelationContext`, `TokenUsageDetail`, `MediaAndToolUsage`, `OperationMeteringEvent`.
- [`backend/app/core/metering/service.py`](../backend/app/core/metering/service.py) — `OperationMeteringService`, `resolve_engine_id`, `resolve_operation_type`.
- [`backend/app/integrations/__init__.py`](../backend/app/integrations/__init__.py)
- [`backend/app/integrations/external_platform/__init__.py`](../backend/app/integrations/external_platform/__init__.py)
- [`backend/app/integrations/external_platform/gateway.py`](../backend/app/integrations/external_platform/gateway.py) — `ExternalReportResult`, `ExternalPlatformGateway` Protocol, `SandboxExternalPlatformAdapter`.
- [`backend/app/integrations/external_platform/outbox.py`](../backend/app/integrations/external_platform/outbox.py) — `OutboxDispatcher` with exponential backoff and dead-letter handling.
- [`backend/app/gateway/routes/admin_users.py`](../backend/app/gateway/routes/admin_users.py) — `GET /api/v1/admin/users`, `PATCH /api/v1/admin/users/{user_id}`.
- [`backend/app/gateway/routes/usage.py`](../backend/app/gateway/routes/usage.py) — `GET /api/v1/usage/summary`, `GET /api/v1/usage/operations`, `GET /api/v1/admin/operations`, `POST /api/v1/admin/operations/outbox/flush`.
- [`backend/tests/unit/test_b2_identity_metering.py`](../backend/tests/unit/test_b2_identity_metering.py) — Comprehensive B2 unit test suite (7 tests).
- [`docs/BLOCK_2_IMPLEMENTATION_AUDIT.md`](BLOCK_2_IMPLEMENTATION_AUDIT.md) — This audit report.

### Modified (9 files)
- [`backend/app/gateway/auth/dependencies.py`](../backend/app/gateway/auth/dependencies.py) — Added `default_scopes_for_role(role)`, replaced hardcoded JWT `scopes=["*"]` with role-bounded scopes (and intersected any JWT `scopes` claim with role-allowed scopes), added `external_user_id: str | None = None` to `AuthActor` for both JWT and API key paths.
- [`backend/app/storage/models.py`](../backend/app/storage/models.py) — Added `User.external_user_id`, `OperationUsageRecord` (`operation_usage_records`), and `ExecutionMeteringOutbox` (`execution_metering_outbox`).
- [`backend/app/gateway/auth/schemas.py`](../backend/app/gateway/auth/schemas.py) — Extended `UserMeResponse` (`external_user_id`, `scopes`, `is_active`, `created_at`) and added `SessionSummaryResponse` (omitting `refresh_token_hash`).
- [`backend/app/gateway/routes/auth.py`](../backend/app/gateway/routes/auth.py) — Added `GET /api/v1/auth/sessions`, `DELETE /api/v1/auth/sessions/{session_id}` (with 404 anti-enumeration), refresh-token reuse detection revoking all active sessions for the user with `AuditLog(action="auth.refresh.reuse_detected", status="denied")`, and `account:read`/`account:write` scope alignment on `/api-keys` routes.
- [`backend/app/inference/schemas.py`](../backend/app/inference/schemas.py) — Added `cached_tokens`, `reasoning_tokens` to `TokenUsage` and `InferenceMetrics`, added `measurement_quality` to `InferenceMetrics` and `GenerationResponse`, and added correlation fields (`execution_id`, `request_id`, `message_id`, `external_operation_id`, `measurement_quality`) to `GenerationResponse` and `StreamChunk`.
- [`backend/app/inference/vllm_adapter.py`](../backend/app/inference/vllm_adapter.py) — Parsed `usage.prompt_tokens_details.cached_tokens` and `usage.completion_tokens_details.reasoning_tokens` in `_parse_usage`, propagating `measurement_quality="measured"` when runtime usage is present and `"unavailable"` when absent.
- [`backend/app/core/inference_service.py`](../backend/app/core/inference_service.py) — Fixed sync `chat_completion()` error persistence using an isolated `session_factory()` guarded by `anyio.CancelScope(shield=True)` so `AuditLog(status="error")` and `OperationUsageRecord(status="failed")` survive FastAPI rollbacks; wired per-execution `execution_id`, `CorrelationContext`, `OperationMeteringService` recording, and stream correlation metadata.
- [`backend/app/gateway/routes/chat.py`](../backend/app/gateway/routes/chat.py) — Added `Idempotency-Key` header handling with duplicate-metering prevention and replay, `artifact_ids` and `use_server_context` on `ChatCompletionRequest`, and correlation fields on `NiraCompletionMetadata` and SSE `start`/`done` chunks.
- [`backend/app/main.py`](../backend/app/main.py) — Wired `SandboxExternalPlatformAdapter`, `OutboxDispatcher`, `OperationMeteringService`, `admin_users_router`, and `usage_router`.

---

## 2. Security & Identity Hardening

1. **Eliminated Wildcard JWT Scope Elevation:**
   - Regular `"user"` JWTs no longer receive `scopes=["*"]`. They receive `default_scopes_for_role("user")`:
     `["chat:invoke", "models:read", "conversations:read", "conversations:write", "files:read", "files:write", "usage:read", "account:read", "account:write"]`.
   - `"admin"` receives `["*"]`; unknown roles fall back to `["chat:invoke", "models:read", "account:read"]`.
   - Any `"scopes"` claim present in a JWT is intersected against role-allowed scopes for non-admin roles, preventing privilege escalation via forged/excessive claims.
2. **Session Management & Refresh Reuse Detection:**
   - `GET /api/v1/auth/sessions` returns `SessionSummaryResponse` without `refresh_token_hash`.
   - `DELETE /api/v1/auth/sessions/{session_id}` and `DELETE /api/v1/auth/api-keys/{key_id}` enforce `user_id == actor.user_id` and return `404` on missing or cross-user targets (anti-enumeration).
   - `POST /api/v1/auth/refresh` revokes the rotated session atomically and, if a previously revoked refresh token is presented again, revokes all active sessions for that user in an isolated transaction, writes `AuditLog(action="auth.refresh.reuse_detected", status="denied")`, and returns `401`.
3. **Admin User Governance (`/api/v1/admin/users`):**
   - Protected by `require_admin` and `enforce_rate_limit`.
   - Supports listing users and updating `is_active`, `role`, and `external_user_id` (clean `409 Conflict` on duplicate `external_user_id`, full `AuditLog` trail).
4. **Sync Error Audit Durability:**
   - `CoreInferenceService.chat_completion()` now persists `AuditLog(status="error")` and `OperationUsageRecord(status="failed")` in an isolated `session_factory()` transaction inside `anyio.CancelScope(shield=True)` before re-raising, ensuring failures are never lost to FastAPI request session rollbacks.

---

## 3. Alembic Migration `0006_block2_identity_metering`

- **Revision:** `0006_block2_identity_metering` (`down_revision = "0005_model_catalog_governance"`).
- **Upgrade:**
  - Adds nullable unique indexed `users.external_user_id` (`VARCHAR(128)`).
  - Creates `operation_usage_records` with `JSONB` columns (`token_usage`, `media_usage`, `artifact_ids`), unique `execution_id`, composite `uq_operation_usage_user_idempotency (user_id, idempotency_key)`, FKs to `users(id)` (`ON DELETE CASCADE`) and `conversations(id)` (`ON DELETE SET NULL`), and correlation indexes.
  - Creates `execution_metering_outbox` with `JSONB` `payload`, unique `execution_id`, and `status`/`created_at` indexes.
- **Downgrade:** Drops `execution_metering_outbox`, `operation_usage_records`, and `users.external_user_id` cleanly.
- **Static SQL verified:** `uv run alembic upgrade 0005_model_catalog_governance:0006_block2_identity_metering --sql` and `downgrade` both exited `0`.

---

## 4. Endpoints Added / Updated

| Method & Path | Auth / Scopes | Behavior |
|---|---|---|
| `GET /api/v1/auth/me` | Authenticated + RL | Includes `external_user_id`, `scopes`, `is_active`, `auth_type`, `created_at`. |
| `GET /api/v1/auth/sessions` | Authenticated + `account:read` + RL | Lists caller's sessions without `refresh_token_hash`. |
| `DELETE /api/v1/auth/sessions/{session_id}` | Authenticated + `account:write` + RL | Revokes own session; `404` for missing or other user's session. |
| `GET /api/v1/admin/users` | `require_admin` + RL | Lists all users with `external_user_id` and lifecycle flags. |
| `PATCH /api/v1/admin/users/{user_id}` | `require_admin` + RL | Updates `is_active`, `role`, `external_user_id` (`409` on duplicate) + audit log. |
| `GET /api/v1/usage/summary` | Authenticated + `usage:read` + RL | Caller-isolated technical usage totals (no pricing/balances/rates). |
| `GET /api/v1/usage/operations` | Authenticated + `usage:read` + RL | Paginated caller `OperationUsageRecord` rows with all 10 correlation IDs. |
| `GET /api/v1/admin/operations` | `require_admin` + RL | Recent operations, outbox items, status counts, and `gateway.health()`. |
| `POST /api/v1/admin/operations/outbox/flush` | `require_admin` + RL | Runs `OutboxDispatcher.flush_pending` and records audit log. |
| `POST /api/v1/chat/completions` & `/stream` | Authenticated + `chat:invoke` + RL | Supports `Idempotency-Key`, `artifact_ids`, and returns full correlation metadata. |

---

## 5. Verification Evidence

Executed from `backend/` after the final edit:

| Check | Command | Outcome |
|---|---|---|
| **Ruff Lint** | `uv run ruff check .` | `All checks passed!` (exit `0`) |
| **Pytest Suite** | `uv run pytest -v` | **`71 passed, 9 skipped, 1 warning in 27.08s`** (exit `0`; 9 skipped require `RUN_INFRA_TESTS=1`/live runtimes) |
| **B2 Unit Tests** | `tests/unit/test_b2_identity_metering.py` (within suite) | **7/7 passed** (scopes/RBAC, sessions/reuse detection, admin users, vLLM cached/reasoning tokens, metering idempotency & outbox retry, sync error audit/metering durability, usage APIs & SSE correlation) |
| **Alembic Graph & SQL** | `uv run alembic heads`, `upgrade ... --sql`, `downgrade ... --sql` | `0006_block2_identity_metering (head)`, clean upgrade/downgrade DDL (exit `0`) |
