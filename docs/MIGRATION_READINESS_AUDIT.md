# NIRA SPACE — Auditoría Técnica Pre-Migración a Producción (2× NVIDIA H200)

- **Fecha inicial de auditoría:** 2026-12-06
- **Actualización post-remediación:** 2026-12-06 / 2026-12-07 UTC (rama `migration/pre-h200`, tras ejecutar Fases A–F descritas en [PRE_MIGRATION_REMEDIATION_REPORT.md](PRE_MIGRATION_REMEDIATION_REPORT.md))
- **Veredicto ejecutivo actual:** **GO CONDICIONADO A VALIDACIÓN LIVE EN H200 (Pre-Migration P0/P1 Remediated)** — Los **5 bloqueadores P0**, los **P1 críticos de seguridad**, el reenvío de credenciales + manejo de errores/cancelación en `VLLMAdapter`, la sincronización en `ModelRegistryService` y la persistencia/auditoría en `chat_stream()` quedaron **resueltos y verificados** en código, configs y suites unitarias/locales (`57 passed` backend, `4 passed` consola, `lint`/`tsc`/`build` frontend, `config --quiet` en ambos compose). Quedan únicamente validaciones que requieren hardware/daemons no disponibles en la laptop (Docker Desktop apagado durante la sesión, servidor Linux H200 con NVLink y proceso real `vllm serve`).

---

## 1. Auditoría del Estado Actual (Post-Remediación)

| Directorio / Archivo | Propósito real y estado actual | Estado |
|---|---|---|
| `backend/app/main.py` | Factoría FastAPI, CORS, `AdapterManager(vllm_api_key=..., vllm_timeout_seconds=...)`, `CoreInferenceService(..., session_factory=...)`, `/docs` y `/openapi.json` desactivados por defecto en `production` | **Remediado y verificado** |
| `backend/app/config/` | `settings.py` (cargas `.env.production` / `.env.development` / `.env` y validador estricto en producción) + `model_profiles.py` (validación aritmética por GPU, pesos + overhead + suma `always_resident <= 0.90`) + `models.production.h200.yaml` (`prod-h200-dual` FP8 y `prod-h200-bf16-sequential`) | **Remediado y verificado** |
| `backend/app/gateway/` | `bootstrap-admin` controlado (`X-Bootstrap-Token` + CLI `app/cli/bootstrap_admin.py`), registro público bloqueable sin auto-admin, `enforce_auth_rate_limit` en `/register`/`/login`/`/refresh`/`/bootstrap-admin`, validación real de `ApiKey.scopes`, `/api/v1/system/live` público vs `/system/{health,queues}` solo admin, errores SSE sanitizados | **Remediado y verificado** |
| `backend/app/core/router/` & `decision/` | Hybrid Router + Laya Decision Engine CPU (`convaiinnovations/laya-multilingual`, `0 MiB` VRAM); benchmark español mantenido con `laya_experimental_mode=True` (ADR 006) | **Implementado y verificado** |
| `backend/app/core/registry/service.py` | `_resolve_endpoint_placeholders` soporta `Settings` + `VLLM_*`; `seed_from_active_profile` sincroniza endpoints/configs en filas existentes; `check_health` sincroniza `max_model_len` de vLLM | **Remediado y verificado** |
| `backend/app/core/inference_service.py` | `chat_completion()` y `chat_stream()` persisten `Message` (solo cuando completa) y `AuditLog` (`success` / `cancelled` / `error`) usando sesión dedicada de `session_factory` | **Remediado y verificado** |
| `backend/app/inference/` | `OllamaAdapter` verificado en vivo; `VLLMAdapter` con `api_key` desde `AdapterManager`, errores 401/403, JSON malformado en SSE, cancelación limpia; prueba `tests/integration/test_vllm_live.py` lista para H200 | **Ollama live; vLLM listo para probar en vivo** |
| `backend/app/storage/` & `alembic/` | 13 tablas ORM + `pgvector`, migraciones `0001`–`0004`, `LocalFilesystemObjectStore.delete()` protegido contra path traversal | **Remediado y verificado** |
| `backend/app/observability/` | `telemetry.py` evalúa salud condicional (`vLLM` vs `Ollama`), reporta `active_model_profile` real y expone `health_scope` (`healthy`, `provider_degraded`, `infra_degraded`, `system_unavailable`) | **Remediado y verificado** |
| `frontend/` | Next.js 15.2.4 standalone (`/` maneja `/system/live` vs admin `/system/health`, `/auth` persiste `sessionStorage` para admin); UI de Chat sigue pendiente (`Phase 9`) | **Shell adaptado (Phase 9 pendiente)** |
| `tools/testing_console/` | Consola Streamlit adaptada a `/api/v1/system/health` con auth y fallback a `/api/v1/system/live` | **Verificado (`4 passed`)** |
| `infra/` | `docker-compose.yml` (dev intacto) + nuevo `docker-compose.production.yml` (`postgres`, `redis`, `minio`, `vllm-prime`, `vllm-code`, `vllm-vision`, `db-migrate`, `backend`, `frontend`) | **Compose válido (`config --quiet` exit 0)** |
| `legacy/` | Prototipo monolítico congelado (`git diff -- legacy/` vacío) | **Intacto** |

---

## 2. Flujo End-to-End (Estado Actual)

| Paso | Flujo | Estado actual |
|---|---|---|
| 1 | API Gateway + `RequestContextMiddleware` (`X-Request-ID`, propagación `X-RateLimit-*`) | **Verificado** |
| 2 | Identificación (`JWT` / `nira_sk_` API Key), `require_scopes(...)`, rate limiting en Redis/memoria | **Verificado** |
| 3–4 | Router Híbrido + Laya CPU Decision Engine + Policy/Fallback | **Verificado** |
| 5 | Model Registry (resolución de endpoints prod/dev, re-seed, sync `max_model_len`) | **Verificado** |
| 6 | NIRA Scheduler (Fase 4) | **Pendiente (fuera de alcance pre-migración; mitigado con `--max-num-seqs` en vLLM)** |
| 7 | `OllamaAdapter` (live `qwen2.5:0.5b`) / `VLLMAdapter` (`api_key` + HTTP/SSE contract) | **Ollama live; vLLM mock verificado + test live listo para H200** |
| 8 | Streaming SSE + persistencia (`Message` + `AuditLog` en completitud, sin guardar parciales en error/cancelación) | **Verificado con adaptadores mock/controllables** |
| 9 | Telemetría `/api/v1/system/{live,health,queues}` y `health_scope` por perfil activo | **Verificado** |

---

## 3. Topología y Presupuesto GPU para 2× NVIDIA H200 (141 GB HBM3e c/u)

Corregido en [models.production.h200.yaml](file:///c:/Users/JoshuaO/Desktop/NIRA%20SPACE/backend/config/models.production.h200.yaml) y validado por [model_profiles.py](file:///c:/Users/JoshuaO/Desktop/NIRA%20SPACE/backend/app/config/model_profiles.py):

| Perfil | Modelo | Formato | GPUs / TP | Pesos/GPU | `--gpu-memory-utilization` | Reserva vLLM/GPU | Estado VRAM |
|---|---|---|---|---|---|---|---|
| `prod-h200-dual` | `nira-prime` (72B) | **FP8** | `[0, 1]` TP=2 | `36.75 GB` | `0.48` | `67.68 GB` | Cabe holgado + ~31 GB KV/buffers/GPU |
| `prod-h200-dual` | `nira-code` (32B) | **FP8** | `[0]` TP=1 | `33.50 GB` | `0.38` | `53.58 GB` | Co-reside en GPU 0 (`0.48 + 0.38 = 0.86`) |
| `prod-h200-dual` | `nira-vision` (32B) | **FP8** | `[1]` TP=1 | `35.00 GB` | `0.38` | `53.58 GB` | Co-reside en GPU 1 (`0.48 + 0.38 = 0.86`) |
| **Total GPU 0 / GPU 1** | **Simultáneo** | **FP8** | `2× H200` | — | **`0.86 <= 0.90`** | **`121.26 / 141.0 GB`** | **~19.7 GB libres/GPU** (driver/NCCL/frag.) |
| `prod-h200-bf16-sequential` | `nira-prime` (72B) | **BF16** | `[0, 1]` TP=2 | `72.50 GB` | `0.85` | `119.85 GB` | Residencia exclusiva (`always_resident`) |
| `prod-h200-bf16-sequential` | `nira-code` / `vision` | **BF16** | `[0]` / `[1]` | `65–66 GB` | `0.70` | `98.70 GB` | `resident_on_demand` (solo cuando `nira-prime` BF16 está detenido) |

---

## 4. Pruebas de Verificación Real (Última Corrida Verificada)

| Suite / Verificación | Comando ejecutado | Resultado exacto | Naturaleza de la prueba |
|---|---|---|---|
| Backend Lint | `backend/`: `uv run ruff check .` | **`All checks passed!` (exit `0`)** | Estática |
| Backend Default Pytest | `backend/`: `uv run pytest -v` | **`57 passed, 6 skipped` (exit `0`)** | Unit + Mocks HTTP (`MockTransport` / SQLite in-file / memoria); 6 tests live saltados por defecto |
| Laya CPU Live | `$env:RUN_LAYA_TESTS="1"; uv run pytest tests/integration/test_phase3_laya_live.py -v` | **`1 passed` (exit `0`, 32.42 s)** | Integración real en CPU (`laya-multilingual`) |
| Ollama Live | `$env:RUN_OLLAMA_TESTS="1"; uv run pytest tests/integration/test_phase2_ollama_live.py -k test_ollama_adapter_live_tiny_model -v` | **`1 passed, 1 deselected` (exit `0`, 6.62 s)** | Integración real local (`qwen2.5:0.5b`) |
| Alembic Migraciones | `uv run alembic heads` & `uv run alembic upgrade head --sql` | **`0004_decision_engine_trace (head)`, SQL exit `0`** | Validación offline de cadena `0001 -> 0004` (Docker Postgres apagado en laptop) |
| Testing Console | `tools/testing_console/`: `uv run ruff check .` y `uv run pytest -v` | **Ruff `0`; `4 passed` (exit `0`, 0.58 s)** | Estática + Mocks HTTP |
| Frontend | `frontend/`: `npm run lint`, `npx tsc --noEmit`, `npm run build` | **Todos exit `0`** (Next.js 15.2.4 standalone) | Estática + Typecheck + Build |
| Docker Compose Dev/Prod | `docker compose -f infra/docker-compose.yml --env-file .env.development config --quiet` & `...production.yml --env-file .env.production.example config --quiet` | **`DEV_COMPOSE=0`, `PROD_COMPOSE=0`** | Validación de esquema YAML |
| Integridad `legacy/` | `git diff -- legacy/` | **Vacío (exit `0`)** | Control de integridad |
| Docker Live PG/Redis/MinIO & vLLM H200 Live | `test_phase1_infrastructure.py`, `test_phase2_api_live...`, `test_phase3_router_live.py`, `test_vllm_live.py` | **Skipped en laptop** (Docker Desktop apagado; sin servidor H200 / `vllm serve` disponible aquí) | **Pendiente de ejecutar en servidor H200** |

---

## 5. Alcance Restante Post-Migración (Sin Cambios Respecto al Plan)

- Validación en vivo sobre el servidor H200 (`nvidia-smi topo -m`, `db-migrate`, `bootstrap-admin`, `RUN_VLLM_TESTS=1`, co-residencia FP8).
- **Fases 4–9** (NIRA Scheduler, NIRA Prime agéntico + Sandbox, Web Engine, motores multimodales/RAG, Document Factory, UI Chat Next.js) y calibración de Laya (`POST_MIGRATION_ROADMAP.md`).
