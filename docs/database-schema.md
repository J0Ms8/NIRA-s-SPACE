# NIRA SPACE — Database & Redis Keyspace Schema

## 1. PostgreSQL 16 + `pgvector` Relational Schema

All user-owned entities enforce `user_id` scoping to guarantee tenant/user isolation.

| Table | Key Columns | Purpose |
|---|---|---|
| `users` | `id (UUID PK)`, `email (UNIQUE)`, `password_hash (Argon2)`, `role (admin\|user)`, `is_active`, `created_at`, `updated_at` | User accounts & RBAC |
| `api_keys` | `id (UUID PK)`, `user_id (FK)`, `name`, `key_prefix`, `key_hash (SHA-256)`, `scopes (JSONB)`, `rate_limit_rpm`, `expires_at`, `revoked_at`, `last_used_at`, `created_at` | External API integrations (plaintext key shown once at creation) |
| `sessions` | `id (UUID PK)`, `user_id (FK)`, `refresh_token_hash`, `ip_address`, `user_agent`, `expires_at`, `revoked_at`, `created_at` | Revocable refresh sessions |
| `models` | `id (TEXT PK)`, `name`, `description`, `provider`, `runtime`, `runtime_model_id`, `endpoint`, `modalities (JSONB)`, `capabilities (JSONB)`, `estimated_size_gb`, `estimated_vram_gb`, `quantization`, `gpu_assignment (JSONB)`, `residency_policy`, `status`, `priority`, `context_window`, `max_concurrency`, `experimental_local`, `inference_config (JSONB)`, `last_health_check_at`, `created_at`, `updated_at` | Dynamic NIRA Model Registry |
| `conversations` | `id (UUID PK)`, `user_id (FK)`, `title`, `default_mode`, `default_model_id (FK NULL)`, `created_at`, `updated_at` | Persistent chat threads |
| `messages` | `id (UUID PK)`, `conversation_id (FK)`, `role`, `content`, `attachments (JSONB)`, `model_used_id`, `routing_decision (JSONB)`, `token_usage (JSONB)`, `latency_ms`, `created_at` | Messages with model & routing provenance |
| `files` | `id (UUID PK)`, `user_id (FK)`, `conversation_id (FK NULL)`, `original_filename`, `mime_type`, `size_bytes`, `sha256`, `storage_backend`, `storage_key`, `kind (upload\|generated\|artifact)`, `metadata (JSONB)`, `created_at` | Uploaded & generated files in MinIO |
| `document_chunks` | `id (UUID PK)`, `file_id (FK)`, `user_id (FK)`, `chunk_index`, `content`, `metadata (JSONB)`, `embedding (VECTOR(1024))`, `created_at` | Indexed document chunks + `pgvector` embeddings |
| `tasks` | `id (UUID PK)`, `user_id (FK)`, `conversation_id (FK NULL)`, `task_type`, `queue_lane`, `status (queued\|running\|completed\|failed\|cancelled)`, `priority`, `assigned_model_id`, `input_payload (JSONB)`, `result_payload (JSONB)`, `error_message`, `started_at`, `completed_at`, `created_at` | Async long-running jobs (`prime`, `media`, `documents`) |
| `agent_runs` | `id (UUID PK)`, `task_id (FK)`, `user_id (FK)`, `conversation_id (FK NULL)`, `status`, `experimental_local`, `plan (JSONB)`, `iterations_used`, `tool_calls_used`, `final_summary`, `created_at`, `completed_at` | NIRA Prime execution records |
| `agent_steps` | `id (UUID PK)`, `agent_run_id (FK)`, `iteration`, `step_type`, `tool_name`, `delegated_model_id`, `input_payload (JSONB)`, `output_payload (JSONB)`, `status`, `duration_ms`, `created_at` | Step-by-step tool & delegation audit |
| `routing_logs` | `id (UUID PK)`, `request_id`, `user_id (FK NULL)`, `mode`, `intent`, `modality`, `complexity`, `selected_model_id`, `fallback_model_id`, `used_fallback`, `latency_ms`, `created_at` | Router telemetry & decision logs |
| `audit_logs` | `id (UUID PK)`, `user_id (FK NULL)`, `api_key_id (FK NULL)`, `action`, `resource_type`, `resource_id`, `status`, `ip_address`, `details (JSONB)`, `created_at` | Security & governance audit trail |

---

## 2. Redis Keyspace Design

Strictly separates rate-limiting, interactive inference queues, async long-running task lanes, GPU reservations, and health caching:

| Key Pattern | Type | Purpose |
|---|---|---|
| `nira:rl:{actor}:{minute_bucket}` | Counter + TTL (65s) | Sliding/fixed-window rate limiting per user or API key |
| `nira:queue:inference:{model_id}` | Sorted Set / List | Interactive LLM/VLM inference dispatch queue |
| `nira:queue:tasks:prime` | Sorted Set / List | Long-running NIRA Prime agent runs |
| `nira:queue:tasks:media` | Sorted Set / List | Video FFmpeg + Whisper audio + image batch jobs |
| `nira:queue:tasks:documents` | Sorted Set / List | Docling parsing + Document Factory generation jobs |
| `nira:sched:active:{model_id}` | Counter | Active concurrent inference slots per model |
| `nira:gpu:{device_id}:budget` | Hash | Logical VRAM + KV-cache reservation per GPU device |
| `nira:health:model:{model_id}` | String (JSON, TTL 30s) | Cached health check status |
| `nira:task:events:{task_id}` | Pub/Sub Channel | Real-time progress streaming for async tasks |
