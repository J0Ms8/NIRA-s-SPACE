# NIRA SPACE — Auditoría de Integración Post-Implementación, Seguridad y Calidad E2E

- **Rama auditada:** `feature/post-b1-platform-integration` (base `218333c`, `main` verificado en `566966a`)
- **Rol:** Agent E — Auditoría Transversal de Integración, Seguridad y Calidad E2E
- **Alcance:** Verificación cruzada entre **Bloque 1** (Gobernanza de catálogo y modo `manual`/`auto`), **Bloque 2** (Identidad, scopes JWT, metering por operación, outbox e idempotencia), **Bloque 3** (ContextManager, continuidad multimodal cross-engine, artefactos y políticas de retención), **Bloque 5** (Frontend MVP en Next.js 15), **Plan de Onboarding** (`docs/MODEL_ONBOARDING_IMPLEMENTATION_PLAN.md`), cadena real de migraciones **PostgreSQL 16 + Alembic (`0001 -> 0007 -> 0005 -> 0007`)** y suite automatizada E2E (`backend/tests/integration/test_post_b1_e2e_flows.py`).

---

## 1. Alineación Contractual entre Bloques (B1, B2, B3, B5 y Plan de Onboarding)

### 1.1 Hallazgos y Correcciones Aplicadas Durante la Auditoría
1. **Reenvío incompleto de `use_server_context` en rutas de chat (`backend/app/gateway/routes/chat.py`):**
   - **Defecto detectado:** `ChatCompletionRequest` declara `use_server_context: bool = True`. Sin embargo, mientras la rama streaming de `POST /api/v1/chat/completions` (`stream=True`) sí reenviaba `use_server_context=payload.use_server_context` a `core.chat_stream(...)`, tanto la rama síncrona de `POST /api/v1/chat/completions` (`stream=False`) como `POST /api/v1/chat/stream` omitían pasar `use_server_context=payload.use_server_context`, forzando el valor por defecto `True` e impidiendo desactivar el contexto de servidor en llamadas síncronas o por `/stream`.
   - **Corrección aplicada:** Se añadió `use_server_context=payload.use_server_context` en ambas llamadas (`chat.py`) y se validó el comportamiento en el Flujo 5 de la suite E2E (`use_server_context=False` ya no inyecta artefactos heredados ni contexto previo en el prompt síncrono).
2. **Aserción de revisión Alembic rígida en `backend/tests/integration/test_b1_postgres_governance.py`:**
   - **Defecto detectado:** El test de integración de Bloque 1 comprobaba `assert rev == "0005_model_catalog_governance"`. Tras incorporarse las migraciones `0006_block2_identity_metering` (B2) y `0007_block3_context_artifacts` (B3), ejecutar `RUN_INFRA_TESTS=1` contra `alembic upgrade head` fallaba por igualdad exacta contra `0005`.
   - **Corrección aplicada:** Se actualizó la comprobación a `assert int(rev.split("_", 1)[0]) >= 5`, manteniendo la validación de que la gobernanza de `0005` esté aplicada y permitiendo que el test pase tanto en `0005` como en `head` (`0007`).

### 1.2 Matriz de Alineación Contractual Inter-Bloques
- **Bloque 1 ↔ Bloque 5 (`models`, `usage_mode`, `routable`):**
  - `ModelRegistryService` (`backend/app/core/registry/service.py`) aplica `is_model_governance_routable(row)` y `get_model_usage_mode(row)` de forma consistente en `list_models(routable_only=True)`, `resolve_model()` (`usage_mode="manual"`), `ModelSelector.select()` (`usage_mode="auto"`) y `assert_execution_eligible()` (revalidación fresca justo antes de ejecutar).
  - `frontend/src/lib/model-utils.ts` (`isManualSelectableModel`, `getResolvedUsageMode`, `getNonRoutableReasons`) replica fielmente la semántica backend de `routable` y `usage_mode`/`allow_auto`/`allow_manual`, impidiendo exponer modelos no enrutables o `auto`-only en el selector Manual.
- **Bloque 2 ↔ Bloque 5 (`auth`, `usage`, `admin`):**
  - `OperationUsageRecord` y `ExecutionMeteringOutbox` alinean 1:1 sus campos (`execution_id`, `idempotency_key`, `external_user_id`, `message_id`, `engine_id`, `operation_type`, `status`, `measurement_quality`, `token_usage`, `media_usage`, `artifact_ids`, `external_operation_id`) con `UsageSummaryResponse`, `OperationUsageListResponse`, `AdminOperationsResponse` y `OutboxFlushResponse` en `frontend/src/types/api.ts` y `frontend/src/lib/api.ts`.
- **Bloque 3 ↔ Bloque 5 (`conversations`, `files`, `context`, SSE):**
  - `ConversationResponse`, `ConversationDetailResponse`, `ConversationMessageResponse` (incluyendo `artifacts`, `artifact_ids`, `execution_id`, `context_meta`), `FileRecordResponse` y `RetentionPolicyResponse`/`RetentionPolicyUpsertItem` mantienen paridad exacta con `frontend/src/types/api.ts`.
  - El parser SSE en `frontend/src/lib/api.ts` (`streamChatCompletion`) consume `event: "start"`, chunks con `nira.metrics`/`message_id`/`execution_id`/`external_operation_id`, `event: "error"` sanitizado y `[DONE]`.
- **Plan de Onboarding (`docs/MODEL_ONBOARDING_IMPLEMENTATION_PLAN.md`):**
  - Los contratos base (`backend/app/core/registry/onboarding.py`, `SupportedRuntime`, `DownloadStatus`, `ValidationStatus`, `AvailabilityStatus`, `UsageMode`) siguen intactos y compatibles.
  - **Nota de secuencia:** En `MODEL_ONBOARDING_IMPLEMENTATION_PLAN.md` (redactado antes de B2/B3) se mencionaba la futura migración como `0006_model_onboarding_jobs.py`; dado que B2 y B3 ocuparon `0006` y `0007`, la futura migración de Onboarding deberá partir de `0007_block3_context_artifacts` como `0008`.

---

## 2. Revisión de Seguridad y Aislamiento

- **Scopes JWT de mínimo privilegio (`backend/app/gateway/auth/dependencies.py`):**
  - `default_scopes_for_role("user")` otorga explícitamente `["chat:invoke", "models:read", "conversations:read", "conversations:write", "files:read", "files:write", "usage:read", "account:read", "account:write"]` y **nunca** incluye `"*"`.
  - Al decodificar JWT con claim `scopes`, los usuarios estándar quedan restringidos a la intersección con `role_scopes`, bloqueando escalamiento por claims manipulados.
- **Rotación y detección de reuso de `refresh_token` (`backend/app/gateway/routes/auth.py`):**
  - `POST /api/v1/auth/refresh` revoca la sesión usada y emite un nuevo par de tokens atómicamente.
  - Si se reintenta usar un `refresh_token` ya revocado, el backend revoca **todas** las sesiones activas del usuario, persiste `AuditLog(action="auth.refresh.reuse_detected", status="denied")` en una sesión aislada y responde `401`.
  - `POST /api/v1/auth/logout` revoca la sesión correspondiente e impide su reutilización posterior.
- **RBAC administrativo estricto (`require_admin` + `require_scopes`):**
  - Endpoints `/api/v1/system/health`, `/api/v1/admin/users`, `/api/v1/admin/operations`, `/api/v1/admin/operations/outbox/flush` y `/api/v1/admin/retention-policies` rechazan con `403 Forbidden` a usuarios estándar y permiten `200 OK` a administradores.
- **Aislamiento multiusuario y anti-enumeración (`404`):**
  - Conversaciones (`GET/PATCH/DELETE` y `GET .../messages`), archivos (`GET`, `/download`, `DELETE`, `/restore`), referencias `artifact_ids` y `conversation_id` en `/api/v1/chat/completions`, sesiones (`DELETE /api/v1/auth/sessions/{id}`) y API keys (`DELETE /api/v1/auth/api-keys/{id}`) devuelven `404 Not Found` cuando pertenecen a otro usuario.
  - `/api/v1/usage/summary` y `/api/v1/usage/operations` filtran estrictamente por `user_id == actor.user_id`.
- **Auditoría protegida en errores síncronos (`CoreInferenceService._persist_sync_error`):**
  - Envuelta en `anyio.CancelScope(shield=True)` con sesión dedicada (`session_factory`), garantizando que tanto `AuditLog(status="error")` como `OperationUsageRecord(status="failed")` sobrevivan al error HTTP `502`/`503`.
- **Gobernanza Manual vs. Auto (`ModelRegistryService` + `ModelSelector`):**
  - Selección manual bloquea modelos `usage_mode="auto"`, modelos deshabilitados (`403`) y modelos catalogados/no validados (`503`).
  - `nira-auto` nunca selecciona modelos `usage_mode="manual"` ni modelos no enrutables, y `RoutingDecision` no expone URLs internas (`endpoint`) de runtimes.
- **Política anti-billing comercial en `frontend/src/`:**
  - Escaneo de `frontend/src/**/*.ts` y `frontend/src/**/*.tsx` con `Select-String` para términos comerciales en inglés y español (`price`, `pricing`, `billing`, `balance`, `credit`, `credits`, `invoice`, `wallet`, `usd`, `$`, `precio`, `tarifa`, `saldo`, `crédito`, `factura`, `cobro`, `moneda`, `costo`): **cero UI comercial o inventada** (la única coincidencia fue el comentario técnico `// Technical Usage Contracts (No prices / balances / credits)` en `frontend/src/types/api.ts:510`).

---

## 3. Verificación Real en PostgreSQL 16 + Cadena Alembic (`0001 -> 0007 -> 0005 -> 0007`)

Se creó una base aislada `nira_post_b1_e2e_test` dentro del contenedor `nira-postgres` (puerto loopback `127.0.0.1:5433`, usuario `nira`, sin tocar `nira_space`):

1. **`uv run alembic upgrade head` (`0001 -> 0007`):**
   - Ejecución limpia de las 7 revisiones:
     - `0001_initial_schema` -> `0002_model_registry_states` -> `0003_routing_logs_trace_fields` -> `0004_decision_engine_trace` -> `0005_model_catalog_governance` -> `0006_block2_identity_metering` -> `0007_block3_context_artifacts`.
2. **Inspección real de esquema (`psql \dt` y `\d`):**
   - 18 tablas creadas en `public`, incluyendo `operation_usage_records`, `execution_metering_outbox`, `message_artifacts` y `retention_policies`.
   - Verificadas columnas e índices clave: `users.external_user_id` (`ix_users_external_user_id` único), `operation_usage_records` (restricción única `(user_id, idempotency_key)` y `execution_id` único), `execution_metering_outbox` (`execution_id` único, `payload` `jsonb`), `conversations` (`summary_text`, `summary_updated_at`, `structured_memory`, `archived_at`, `last_message_at`), `messages` (`execution_id` indexado, `artifact_ids`, `context_meta`), `files` (`artifact_type`, `retention_policy`, `retention_source`, `expires_at`, `deleted_at`, `source_execution_id`, `source_model_id`), `message_artifacts` (`uq_message_artifacts_msg_file_role`) y `retention_policies` (`uq_retention_policies_scope`).
3. **Ciclo downgrade/upgrade y test de gobernanza PostgreSQL:**
   - `uv run alembic downgrade 0005_model_catalog_governance`: revirtió limpiamente `0007 -> 0006 -> 0005`.
   - `RUN_INFRA_TESTS=1 uv run pytest tests/integration/test_b1_postgres_governance.py -v` sobre `0005`: **1 passed in 0.66s**.
   - `uv run alembic upgrade head`: re-aplicó limpiamente `0005 -> 0006 -> 0007`.
   - `RUN_INFRA_TESTS=1 uv run pytest tests/integration/test_b1_postgres_governance.py -v` sobre `head` (`0007`) tras actualizar la aserción de revisión (`>= 5`): **1 passed in 0.60s**.
4. **Limpieza:** Base `nira_post_b1_e2e_test` eliminada (`DROP DATABASE IF EXISTS nira_post_b1_e2e_test;`), confirmado mediante `\l` que solo permanecen `nira_space`, `postgres`, `template0` y `template1`.

---

## 4. Resultados Exactos Observados de Verificación E2E, Calidad e Infraestructura

### 4.1 Suite E2E Determinista (`backend/tests/integration/test_post_b1_e2e_flows.py`)
Ejecutada con `httpx.ASGITransport` + SQLite temporal (`aiosqlite`) + `LocalFilesystemObjectStore` + `rate_limit_backend="memory"` + adaptadores deterministas mock (`OllamaAdapter` y `VLLMAdapter`), **sin dependencias externas y con 0 skips**:

| Flujo | Prueba | Resultado observado |
|---|---|---|
| **Flow 1** | `test_flow1_auth_jwt_role_scopes_refresh_reuse_logout_and_admin_rbacs` | **PASSED** (`scopes` sin `"*"`, RBAC `403`/`200`, rotación + revocación por reuso + `AuditLog`, logout) |
| **Flow 2** | `test_flow2_conversation_sse_streaming_and_message_metering_persistence` | **PASSED** (`event: "start"`, deltas, chunk final con `metrics`, `[DONE]`, `messages` + `OperationUsageRecord.message_id`) |
| **Flow 3** | `test_flow3_manual_mode_governance_and_usage_mode_enforcement` | **PASSED** (`manual`/`both` OK, `auto`-only rechazado, `disabled-unvalidated` `403`, `catalogued` `503`) |
| **Flow 4** | `test_flow4_auto_mode_routing_decision_respects_usage_mode_and_governance` | **PASSED** (`nira-auto` excluye `manual`-only y no enrutables; `RoutingDecision` válido y sin `endpoint`) |
| **Flow 5** | `test_flow5_cross_engine_multimodal_continuity_logo_to_slogan_no_rebilling` | **PASSED** (Turno 1 `vlm_vllm` con `logo.png` `generated_image` -> Turno 2 `ollama_dev` recibe continuidad en prompt, `artifact_ids == []`, sin re-billing; y `use_server_context=False` verificado) |
| **Flow 6** | `test_flow6_metering_idempotency_sandbox_outbox_and_shielded_sync_error` | **PASSED** (replay idempotente 1 registro + 1 outbox `delivered` `sandbox_<execution_id>`; fallo síncrono HTTP `503` persiste `AuditLog(status="error")` y `OperationUsageRecord(status="failed")`) |
| **Flow 7** | `test_flow7_multi_user_isolation_anti_enumeration_404_and_usage_isolation` | **PASSED** (`404` cruzado en conversaciones, mensajes, archivos, descarga, delete/restore, `artifact_ids`/`conversation_id` en chat, sesiones, API keys; uso aislado a 0) |

### 4.2 Verificación Completa de Backend, Frontend, Docker Compose y Protecciones
- **Backend Ruff (`backend/`):** `uv run ruff check .` -> `All checks passed!` (código `0`).
- **Backend Pytest completo (`backend/`):** `uv run pytest -v` (ejecutado tras la última edición) -> **`84 passed, 9 skipped, 1 warning in 55.34s`** (código `0`; los 9 skipped corresponden exclusivamente a pruebas live gated por `RUN_INFRA_TESTS`, `RUN_OLLAMA_TESTS`, `RUN_VLLM_TESTS` y `RUN_LAYA_TESTS`).
- **Frontend (`frontend/`):**
  - `npm run lint` (`eslint .`) -> código `0`.
  - `npx tsc --noEmit` -> código `0`.
  - `npm run build` (`next build`, 13 rutas estáticas compiladas) -> código `0`.
  - Se restauró `frontend/tsconfig.tsbuildinfo` con `git checkout -- frontend/tsconfig.tsbuildinfo` tras el build para no ensuciar el árbol git.
- **Docker Compose:**
  - `docker compose -f infra/docker-compose.yml config --quiet` -> código `0`.
  - `docker compose -f infra/docker-compose.production.yml config --quiet` sin variables de entorno falla intencionalmente por guardas obligatorias (`required variable VLLM_API_KEY is missing a value: VLLM_API_KEY must be set`, código `1`).
  - `docker compose -f infra/docker-compose.production.yml --env-file .env.production.example config --quiet` -> código `0`.
- **Protecciones de rama y archivos inmutables:**
  - `git rev-parse main` = `566966ac9924efbfb50eb3f5bb381bf35fe856f2` (`566966a`).
  - `git diff main -- legacy/ backend/config/models.production.h200.yaml infra/docker-compose.production.yml` = vacío (sin cambios).

---

## 5. Riesgos Técnicos Remanentes y Limitaciones Conocidas

1. **Adaptadores de inferencia activos (`ollama` y `vllm`):** En `AdapterManager` (`backend/app/inference/factory.py`) actualmente solo están implementados los adaptadores `ollama` y `vllm`. Los runtimes multimodales del catálogo H200 (`diffusers`, `wan2.2-pytorch`, `qwen-asr`, `qwen-tts`, `tei`, `sentence-transformers`) permanecen bloqueados para enrutamiento hasta implementar sus adaptadores/workers en el bloque de Onboarding y despliegue H200.
2. **Gateway externo en modo Sandbox (`SandboxExternalPlatformAdapter`):** En ausencia de un endpoint externo real configurado, el despacho de outbox marca los eventos como `delivered` con `external_operation_id = "sandbox_<execution_id>"`. Al integrar el servicio externo real en producción deberá sustituirse por el cliente HTTP firmado y validar reintentos/`dead_letter` bajo red real.
3. **Replay idempotente sin `conversation_id`:** Como se observó durante las pruebas del Flujo 6, `_build_idempotent_replay()` reconstruye `choices[0].message.content` leyendo la tabla `messages` vía `existing.message_id`. En llamadas con `conversation_id`, el contenido completo se reproduce fielmente; en llamadas stateless (`conversation_id=None`, donde no se persiste fila en `messages`), el replay conserva `execution_id`, `external_operation_id` y `metrics`/`usage`, pero devuelve `content=""`.
4. **Tipo auxiliar `GPUAssignment` en `frontend/src/types/api.ts`:** La interfaz TS `GPUAssignment` declara `preferred_gpu: number | null` en lugar de `device_ids: number[]` y `nvlink_required: boolean` del esquema backend. No afecta a la ejecución actual porque la UI no consume `preferred_gpu`, pero conviene alinearlo cuando se añada visualización detallada de asignación GPU H200 en `/admin/models`.
5. **Validación live de SSE/Postgres/Ollama/vLLM en este paso:** La suite `test_post_b1_e2e_flows.py` valida de forma determinista con `ASGITransport` + SQLite y mocks; las pruebas live contra el contenedor `nira-backend` / Ollama / vLLM (`RUN_INFRA_TESTS=1` en `test_gate_live_postgres_and_sse.py`, etc.) no se re-ejecutaron contra `nira-backend` en esta auditoría (solo se ejecutó `test_b1_postgres_governance.py` con `RUN_INFRA_TESTS=1` contra PostgreSQL 16 real y las migraciones `0001 -> 0007 -> 0005 -> 0007`).
