# NIRA SPACE — Auditoría de Integración Wave 1

- **Fecha:** 2026-12-09
- **Rama:** `feature/remediation-wave-1-h200-foundation`
- **Responsable:** Coordinador Principal (`Agente 0`, Stage D y Stage E)

---

## 1. Cableado Integrado en Stage D

1. **`backend/app/inference/factory.py` (`AdapterManager`):**
   - Ampliado `__init__` con `media_timeout_seconds: float = 300.0`.
   - Registrados los 6 nuevos runtimes sobre el patrón uniforme `AdapterManager` (conservando `ollama` y `vllm`):
     - `"tei"` -> `TEIAdapter(endpoint=endpoint, expected_dimensions=1024)`
     - `"sentence-transformers"` -> `RerankAdapter(endpoint=endpoint)`
     - `"diffusers"` -> `DiffusersAdapter(endpoint=endpoint, default_timeout=self._media_timeout_seconds)`
     - `"wan2.2-pytorch"` -> `WanVideoAdapter(endpoint=endpoint, default_timeout=self._media_timeout_seconds)`
     - `"qwen-asr"` -> `QwenASRAdapter(endpoint=endpoint, api_key=self._vllm_api_key, default_timeout=self._media_timeout_seconds)`
     - `"qwen-tts"` -> `QwenTTSAdapter(endpoint=endpoint, default_timeout=self._media_timeout_seconds)`

2. **`backend/app/main.py` (`create_app`):**
   - Instanciado `RagService` (`app.state.rag_service`) y `AsyncTaskService` (`app.state.async_task_service`).
   - Registrado `register_exception_handlers(app)` antes de middlewares/rutas para homogeneizar sobres JSON + `X-Request-ID`.
   - Añadido aviso explícito en `lifespan` (`WARNING`) si existen `0` modelos enrutables tras `seed_from_active_profile(db)`.
   - Montados `embeddings_router` (`/api/v1/embeddings`, `/api/v1/rag/ingest`, `/api/v1/rag/retrieve`) y `tasks_router` (`/api/v1/tasks/*`).

3. **Ajustes de compatibilidad detectados por regresión al integrar (Stage E):**
   - `backend/tests/unit/test_auth_and_ratelimit.py` (`SE-05`): tras detectar reuso de refresh token (`auth.refresh.reuse_detected`), todas las sesiones del usuario se revocan, por lo que reutilizar `refresh_res.json()['access_token']` ahora devuelve correctamente `401` antes del re-login necesario para probar el `404` anti-enumeración.
   - `backend/tests/unit/test_b1_governance_routing.py`: la prueba de runtime no soportado usaba `runtime="diffusers"`; dado que `"diffusers"` pasó a ser un runtime soportado en `AdapterManager`, el fixture se actualizó a `runtime="future"` (literal reservado del esquema) para aislar esa aserción sin debilitarla.
   - `backend/tests/unit/test_b2_identity_metering.py`: la prueba de correlación de `artifact_ids` sembraba un `FileRecord` dummy `.png` sin bytes en objeto; al activarse la validación real de Visión en `ContextManagerService`, devolvió `404`. Se ajustó ese fixture de correlación textual a `art1.txt` (`text/plain`) mientras las pruebas reales de Visión (`test_wave1_rag_vision.py` y `llava:7b` vivo) cubren PNG/JPEG con bytes reales.

---

## 2. Verificaciones Exactas Ejecutadas Post-Integración (Última Edición)

| Suite / Entorno | Comando / Alcance | Resultado Observado | Clasificación |
|---|---|---|---|
| **Backend Ruff** | `backend\.venv\Scripts\ruff.exe check .` | `All checks passed!` (`RC=0`) | Estático |
| **Backend Pytest Full** | `backend\.venv\Scripts\pytest.exe -q` | **`113 passed, 9 skipped, 4 warnings`** en `63.89s` (`RC=0`). Los 9 skipped corresponden a `RUN_INFRA_TESTS=1`. | `Probado con mocks` |
| **Testing Console** | `tools\testing_console\.venv\Scripts\ruff.exe check .` y `pytest.exe -q` | Ruff `RC=0`; **`4 passed`** en `0.37s` (`RC=0`). | `Probado con mocks` |
| **Frontend Lint / TSC / Build** | `npm run lint`, `npx tsc --noEmit`, `npm run build` (`tsconfig.tsbuildinfo` restaurado) | `FE_LINT=0`, `FE_TSC=0`, `FE_BUILD=0` (Next.js `15.2.4`, 11 rutas dinámicas). | `Probado en integración local` |
| **Docker Compose Config** | `infra/docker-compose.yml` y `infra/docker-compose.production.yml` (`--env-file .env.production.example`) | `COMPOSE_DEV=0`, `COMPOSE_PROD=0` (+ comprobación previa con todos los perfiles prod). | `Probado en integración local` |
| **PostgreSQL 16 + Alembic `0008`** | Base temporal `nira_wave1_tmp` en `nira-postgres` (`0001 -> 0008 -> 0007 -> 0008`) | `ALEMBIC_UP1=0`, `DOWN=0`, `UP2=0`; verificadas columnas de `tasks`, `files.size_bytes` (`bigint`) e índice `ix_document_chunks_embedding_hnsw` (`hnsw vector_cosine_ops`). | `Probado en integración local` |
| **PG16 Integration Suite** | `RUN_INFRA_TESTS=1 pytest tests/integration/test_b1_postgres_governance.py -v` (sobre `nira_wave1_tmp`) | **`1 passed in 2.64s`** (`RC=0`). | `Probado en integración local` |
| **Servidor Vivo `:8015` + Ollama Real** | `uvicorn app.main:app` contra `nira_wave1_tmp`, almacenamiento local temporal y Ollama host (`http://127.0.0.1:11434`) | **`LIVE_SMOKE_RC=0`**: `dev-minimal` (`3` modelos), `/models/discover` (`22` detectados, `19` nuevos `routable=False`), `/embeddings` real con `mxbai-embed-large` (`1024-d`), `/rag/ingest` + `/rag/retrieve` con `pgvector` y aislamiento `u2=0`, Chat Auto (`nira-general`), **Visión real** (`llava:7b` con PNG en `/api/v1/files`), API key escalation `403`, `/logout` revocación JWT `401`, error JSON + `X-Request-ID`, y ciclo `/tasks/media/image` (`202` -> idempotencia -> `404` cruzado -> `cancel`). | `Probado en integración local` + `Probado con runtime real` |
| **Limpieza de BD Temporal** | `DROP DATABASE IF EXISTS nira_wave1_tmp;` + `\l` en `nira-postgres` | Base temporal eliminada; `nira_space` intacta y sin modificaciones. | Verificado |

---

## 3. Verificación de Fronteras Guardrail

- `legacy/main.py`: sin cambios.
- Rama `main`: intacta en su commit original (`566966a`).
- Los 10 documentos pre-H200 (`docs/*_AUDIT.md`, `docs/PRE_H200_*.md`), `prueba.py` y `docs/PRUEBA_RUNNER_AUDIT.md`: sin modificar.
- Sin `git push`, sin merge a `main`, sin descargas de pesos ni conexiones SSH/deploy a H200.
