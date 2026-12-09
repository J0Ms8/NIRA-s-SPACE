# NIRA SPACE — Shared API & Schema Contracts (Wave 1 Frozen)

- **Branch:** `feature/remediation-wave-1-h200-foundation`
- **Status:** Frozen before Stage B/C parallel execution

---

## 1. Canonical Identifiers & Core Rules

| Identifier | Semantics & Ownership |
|---|---|
| `user_id` | Authenticated user UUID (`users.id`). Every query/download/task/RAG retrieval enforces `owner == actor.user_id` (404 anti-enumeration). |
| `conversation_id` | Canonical conversation UUID (`conversations.id`) owned by Context Manager. Never reused as `execution_id`. |
| `message_id` | Persisted message UUID (`messages.id`) in `ContextManagerService` / `MessageService`. |
| `request_id` | Logical HTTP client request correlation ID (`X-Request-ID` / `request_id_ctx`). |
| `execution_id` | Unique execution UUID per concrete runtime/engine invocation or retry attempt (`OperationUsageRecord.execution_id`). |
| `task_id` | Async job UUID (`tasks.id`) for image, video, audio or document batch jobs. |
| `artifact_id` | Canonical stored artifact UUID (`files.id`) owned by `ArtifactManager`. |
| `engine_id` | Stable logical runtime/engine identifier (e.g. `llm_vllm`, `ollama_dev`, `vlm_vllm`, `rag_embedding_tei`, `rag_reranker`, `media_diffusers`, `media_wan22`, `audio_qwen_asr`, `audio_qwen_tts`). |
| `model_id` | Registry primary key (`models.id`). |

Invariants:
1. Context Manager (`backend/app/core/context/`) is the single canonical history store; engines are stateless with respect to conversation history.
2. Artifacts preserve `user_id`, `source_execution_id`, `source_model_id`, `artifact_type`.
3. Every metered operation emits idempotent `OperationUsageRecord` + `ExecutionMeteringOutbox` scoped by `(user_id, idempotency_key)` / `execution_id`.
4. Models must satisfy `is_model_governance_routable()` (`enabled`, `downloaded`, `validated`, `available`, `runtime_available`, `healthy`) before routing or selection.
5. GPU residency in production H200 is strictly **RESIDENT** per GPU (`141 GB` GPU 0 / `141 GB` GPU 1 — no dynamic loading/unloading, no 282 GB unified VRAM assumption).

---

## 2. Database Schema Extensions (`0008_wave1_async_tasks_and_rag`)

Extends existing tables **without creating duplicate systems**:
- **`tasks`** (`Task` ORM):
  - `execution_id: UUID | None` (indexed)
  - `request_id: String(128) | None`
  - `engine_id: String(64) | None`
  - `idempotency_key: String(128) | None` (`UniqueConstraint("user_id", "idempotency_key", name="uq_tasks_user_idempotency")`)
  - `progress_pct: Float` (`server_default="0.0"`, `nullable=False`)
  - `attempt_count: Integer` (`server_default="0"`, `nullable=False`)
  - `max_retries: Integer` (`server_default="1"`, `nullable=False`)
  - `timeout_seconds: Float` (`server_default="300.0"`, `nullable=False`)
  - `output_artifact_ids: JSONB` (`server_default='[]'::jsonb`, `nullable=False`)
  - `cancel_requested_at: DateTime(timezone=True) | None`
  - `updated_at: DateTime(timezone=True)`
- **`files`** (`FileRecord.size_bytes`): altered from `Integer` to `BigInteger` for >2 GiB video artifacts.
- **`document_chunks`**: HNSW index (`ix_document_chunks_embedding_hnsw` using `vector_cosine_ops` on Postgres).

---

## 3. Frozen HTTP Endpoints & Envelopes

### A. Error Envelope (`error_handlers.py`)
All unhandled exceptions & infrastructure unavailability (DB, MinIO) return structured JSON with `X-Request-ID`:
```json
{
  "detail": "Sanitized human-readable message",
  "error_type": "service_unavailable | internal_error | http_error",
  "request_id": "<request_id>"
}
```
HTTP `503` for PostgreSQL/ObjectStore/Runtime unavailability; `413` for streaming upload overflow; never expose stack traces or raw internal URLs.

### B. Model Discovery (`Agent 1`)
- `POST /api/v1/models/discover` (admin, scope `models:write`):
  - Queries reachable runtime (`ollama`, optional `vllm`) without inventing endpoints.
  - Registers uncatalogued discovered models as `enabled=False`, `download_status="downloaded"`, `validation_status="unvalidated"`, `availability_status="catalogued"`, `routable=False`.
  - Never auto-promotes unvalidated models in `production`.

### C. Embeddings & RAG (`Agent 4`)
- `POST /api/v1/embeddings` (scope `chat:invoke` or `rag:write`): `{ "model": str | "nira-embed", "input": str | list[str], "dimensions": int = 1024, "idempotency_key": str | None }` → returns vectors + `execution_id`, `model_id`, `runtime`, `measurement_quality`, `usage`.
- `POST /api/v1/rag/ingest` (scope `files:write`): `{ "file_id": UUID, "model_id": str | None = None, "chunk_size": int = 800, "chunk_overlap": int = 120 }` → chunks owned file, embeds (`1024-d`), stores in `document_chunks` with `user_id`.
- `POST /api/v1/rag/retrieve` (scope `files:read`): `{ "query": str, "file_ids": list[UUID] | None = None, "top_k": int = 5, "rerank": bool = False, "rerank_model_id": str | None = None }` → user-isolated cosine similarity + optional reranker.

### D. Async Media & Audio Tasks (`Agent 5`)
All return `202 Accepted` with `TaskResponse`:
- `task_id`, `execution_id`, `request_id`, `conversation_id`, `model_id`, `engine_id`, `task_type`, `queue_lane` (`media`), `status` (`queued | running | succeeded | failed | cancelled`), `progress_pct` (`0..100`), `attempt_count`, `output_artifact_ids`, `artifacts`, `result_payload`, `error_message`, timestamps.
Endpoints:
- `POST /api/v1/tasks/media/image` (`prompt`, `negative_prompt?`, `model_id?`, `width?`, `height?`, `steps?`, `seed?`, `conversation_id?`, `idempotency_key?`)
- `POST /api/v1/tasks/media/video` (`prompt`, `source_file_id?`, `model_id?`, `duration_sec?`, `fps?`, `resolution?`, `conversation_id?`, `idempotency_key?`)
- `POST /api/v1/tasks/audio/transcribe` (`file_id`, `model_id?`, `language?`, `timestamps?`, `conversation_id?`, `idempotency_key?`)
- `POST /api/v1/tasks/audio/speech` (`text`, `model_id?`, `voice?`, `language?`, `format?`, `conversation_id?`, `idempotency_key?`)
- `GET /api/v1/tasks` (`limit`, `offset`, `status?`, `task_type?`)
- `GET /api/v1/tasks/{task_id}`
- `POST /api/v1/tasks/{task_id}/cancel`

### E. Frontend Runtime Config (`Agent 3`)
- Server-rendered `layout.tsx` injects non-secret `window.__NIRA_CONFIG__ = { apiBaseUrl: process.env.NIRA_PUBLIC_API_URL || process.env.NEXT_PUBLIC_API_BASE_URL || "" }`.
- Client `getApiBaseUrl()` resolves `window.__NIRA_CONFIG__?.apiBaseUrl` → relative same-origin fallback (`""` if empty in browser when proxy is configured, or dev fallback only in `NODE_ENV === "development"`).

---

## 4. Exclusive File Ownership Matrix

| Agent | Exclusive Files |
|---|---|
| **Coordinator (Stage A/D/E)** | `docs/remediation/SHARED_API_CONTRACTS.md`, `backend/app/config/settings.py`, `backend/app/storage/models.py`, `backend/alembic/versions/0008_wave1_async_tasks_and_rag.py`, `backend/app/inference/factory.py`, `backend/app/main.py`, `docs/remediation/{REMEDIATION_MASTER_MATRIX,INTEGRATION_AUDIT,REMAINING_BLOCKERS,AGENT_6_H200_CAPACITY_AUDIT}.md` |
| **Agent 1 (Registry & Routing)** | `backend/app/core/registry/{service,schemas,discovery}.py`, `backend/app/gateway/routes/models.py`, `backend/app/core/router/selector.py`, `backend/tests/unit/test_wave1_registry_discovery.py`, `docs/remediation/AGENT_1_REGISTRY_AUDIT.md` |
| **Agent 2 (Security & API Reliability)** | `backend/app/gateway/middleware/{rate_limit,error_handlers}.py`, `backend/app/gateway/auth/{security,dependencies}.py`, `backend/app/gateway/routes/{auth,admin_users,files}.py`, `backend/tests/unit/test_wave1_security.py`, `docs/remediation/AGENT_2_SECURITY_AUDIT.md` |
| **Agent 3 (Infra & Frontend)** | `frontend/src/lib/api.ts`, `frontend/src/types/api.ts`, `frontend/src/context/AuthContext.tsx`, `frontend/src/app/{layout.tsx,globals.css,error.tsx,not-found.tsx}`, `frontend/src/assets/fonts/*`, `frontend/Dockerfile`, `backend/Dockerfile`, `backend/alembic/env.py`, `infra/docker-compose.production.yml`, `.env.production.example`, `docs/remediation/AGENT_3_INFRA_FRONTEND_AUDIT.md` |
| **Agent 4 (RAG, Embeddings & Qwen Vision)** | `backend/app/inference/{base,schemas,ollama_adapter,vllm_adapter,tei_adapter,rerank_adapter}.py`, `backend/app/core/rag/{__init__,service}.py`, `backend/app/gateway/routes/embeddings.py`, `backend/app/core/context/manager.py`, `backend/app/core/inference_service.py`, `backend/tests/unit/test_wave1_rag_vision.py`, `docs/remediation/AGENT_4_RAG_VISION_AUDIT.md` |
| **Agent 5 (Async Media Tasks & Engines)** | `backend/app/core/tasks/{__init__,schemas,service,worker}.py`, `backend/app/inference/media/{__init__,diffusers_adapter,wan_adapter,audio_adapter}.py`, `backend/app/gateway/routes/tasks.py`, `backend/tests/unit/test_wave1_media_tasks.py`, `docs/remediation/AGENT_5_MEDIA_ENGINES_AUDIT.md` |
| **Agent 6 (`research`)** | Read-only H200 VRAM, capacity, residency & operational runbook analysis delivered to Coordinator for `AGENT_6_H200_CAPACITY_AUDIT.md`. |
