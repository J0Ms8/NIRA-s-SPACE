# NIRA SPACE — Pre-Migration Remediation Report (P0 & Critical P1)

- **Rama de trabajo:** `migration/pre-h200` (sobre commit base `9f737b9` en `main`)
- **Alcance ejecutado:** Fases A–G (protección Git, los 5 bloqueadores P0, los críticos P1 de seguridad, integración `VLLMAdapter` + `ModelRegistryService`, persistencia/auditoría de `chat_stream()`, suite de pruebas y actualización documental).
- **Restricciones respetadas:** No se implementó NIRA Scheduler (Fase 4), no se iniciaron Fases 5–9, no se descargaron modelos grandes y no se modificó `legacy/main.py` (`git diff -- legacy/` vacío).

---

## 1. Resumen por Problema Original, Archivos y Solución Implementada

### Fase A — Protección del estado actual
- **Problema original:** Repositorio sin commits iniciales y `.gitignore` sin reglas explícitas para pesos de modelos ni variantes `.env.*` / `*.db*` manteniendo las plantillas `.env*.example`.
- **Archivos:** [.gitignore](file:///c:/Users/JoshuaO/Desktop/NIRA%20SPACE/.gitignore)
- **Solución:** Se agregaron exclusiones explícitas para `.env.*` (con negaciones `!.env.example`, `!.env.development.example`, `!.env.production.example`), claves (`*.pem`, `*.key`, `*.crt`, `*.p12`, `secrets/`), DBs locales (`*.db`, `*.sqlite*`, `*.db-shm`, `*.db-wal`) y pesos/cachés (`*.gguf`, `*.safetensors`, `*.pt`, `*.pth`, `*.bin`, `*.ckpt`, `*.onnx`, `hf_cache/`, `.cache/`, `models_cache/`). Se validó con `git add -n -A` que no se incluyeran secretos ni artefactos locales, se creó el commit inicial `9f737b9` y se abrió la rama `migration/pre-h200`.

### P0-1 (Fase B1) — Configuración de memoria GPU (2× NVIDIA H200 141 GB c/u)
- **Problema original:** `models.production.h200.yaml` asignaba 3 modelos en BF16 simultáneos (`nira-prime` 72B BF16 TP=2 con `0.65` + `nira-code` 32B BF16 65 GB con `0.30` = 42.3 GB + `nira-vision` 32B BF16 66 GB con `0.30` = 42.3 GB), causando fallo seguro porque los pesos de los modelos 32B BF16 superaban la cuota `0.30` (42.3 GB) y las sumas totales excedían los 141 GB por GPU. Tampoco validaba sobreasignación acumulada ni buffers/KV cache.
- **Archivos:** [models.production.h200.yaml](file:///c:/Users/JoshuaO/Desktop/NIRA%20SPACE/backend/config/models.production.h200.yaml), [model_profiles.py](file:///c:/Users/JoshuaO/Desktop/NIRA%20SPACE/backend/app/config/model_profiles.py)
- **Solución:**
  1. Se redefinió `prod-h200-dual` en **FP8 nativo de Hopper** para co-residencia estable de los 3 procesos vLLM dejando ~19.7 GB libres por GPU para contexto CUDA, PyTorch allocator, NCCL y fragmentación.
  2. Se añadió el perfil alternativo `prod-h200-bf16-sequential` para evaluaciones sin cuantizar donde `nira-prime` BF16 (`TP=2`, `0.85`) corre en exclusividad (`always_resident`), o bien `nira-code` (`0.70` en GPU 0) + `nira-vision` (`0.70` en GPU 1) como `resident_on_demand` cuando `nira-prime` BF16 está detenido.
  3. `ModelProfilesFile.validate_environment_constraints()` valida ahora `weights/GPU + overhead_floor <= gpu_memory_utilization * 141 GB` y que la suma por GPU de `always_resident` no exceda `max_combined_gpu_utilization` (`0.90`).

#### Tabla de presupuesto de memoria por GPU (`2× NVIDIA H200 = 141.0 GB HBM3e c/u`)

| Perfil | Modelo | Formato | GPUs / TP | Pesos/GPU | Overhead + CUDA graphs + KV estimado/GPU | `gpu_memory_utilization` | Reserva vLLM/GPU | Margen libre fuera de vLLM |
|---|---|---|---|---|---|---|---|---|
| `prod-h200-dual` | `nira-prime` (72B) | FP8 | `[0, 1]` TP=2 | ~36.75 GB | ~30.9 GB (KV 16 seqs + NCCL + graphs) | `0.48` | `67.68 GB` | — |
| `prod-h200-dual` | `nira-code` (32B) | FP8 | `[0]` TP=1 | ~33.50 GB | ~20.1 GB (KV 12 seqs + graphs + buffers) | `0.38` | `53.58 GB` | — |
| `prod-h200-dual` | `nira-vision` (32B) | FP8 | `[1]` TP=1 | ~35.00 GB | ~18.6 GB (ViT encoder + KV 8 seqs + graphs) | `0.38` | `53.58 GB` | — |
| **Resumen `prod-h200-dual`** | **GPU 0 (`prime` + `code`)** | FP8 | GPU 0 | **70.25 GB** | **~51.0 GB** | **0.86 (`<=0.90`)** | **121.26 GB** | **19.74 GB** |
| **Resumen `prod-h200-dual`** | **GPU 1 (`prime` + `vision`)** | FP8 | GPU 1 | **71.75 GB** | **~49.5 GB** | **0.86 (`<=0.90`)** | **121.26 GB** | **19.74 GB** |
| `prod-h200-bf16-sequential` | `nira-prime` (72B) | BF16 | `[0, 1]` TP=2 | ~72.50 GB | ~47.3 GB (64k ctx, KV + NCCL + graphs) | `0.85` | `119.85 GB` | `21.15 GB/GPU` (solo con `prime`) |
| `prod-h200-bf16-sequential` | `nira-code` / `nira-vision` (32B) | BF16 | `[0]` / `[1]` TP=1 | ~65–66 GB | ~32.7–33.7 GB | `0.70` c/u | `98.70 GB/GPU` | `42.30 GB/GPU` (`prime` detenido) |

### P0-2 (Fase B2) — Docker Compose de producción
- **Problema original:** Solo existía `infra/docker-compose.yml` acoplado a `.env.development`, puertos loopback y `host.docker.internal:11434`.
- **Archivos:** [docker-compose.production.yml](file:///c:/Users/JoshuaO/Desktop/NIRA%20SPACE/infra/docker-compose.production.yml), [.env.production.example](file:///c:/Users/JoshuaO/Desktop/NIRA%20SPACE/.env.production.example) *(sin tocar `infra/docker-compose.yml`)*.
- **Solución:** Creado compose productivo completo con redes `nira-internal` (aislada) + `nira-edge`, volúmenes persistentes (`postgres`, `redis`, `minio`, `hf_cache`, `laya_cache`), servicios GPU vLLM (`vllm-prime`, `vllm-code`, `vllm-vision`) con NVIDIA Container Toolkit, `--ipc=host`, `ulimits` memlock/stack, servicio explícito `db-migrate` (`profile: migrate`), `backend` y `frontend`, todos con `healthcheck`.

### P0-3 (Fase B3) — Settings y secretos de producción
- **Problema original:** `settings.py` solo cargaba `.env.development`/`.env` y permitía arrancar en `production` con credenciales dev por defecto.
- **Archivos:** [settings.py](file:///c:/Users/JoshuaO/Desktop/NIRA%20SPACE/backend/app/config/settings.py)
- **Solución:** `_resolve_env_files()` selecciona `.env.production` para `ENVIRONMENT=production`, `.env.development` para `development` y ninguno para `test` (o `NIRA_ENV_FILE` explícito). Se añadió `validate_production_security()` que falla al iniciar en `production` si `JWT_SECRET_KEY`, `DATABASE_URL`, `REDIS_URL`, `MINIO_*`, `ALLOWED_ORIGINS`, `VLLM_API_KEY`, `VLLM_*_ENDPOINT` o `ADMIN_BOOTSTRAP_TOKEN` faltan o contienen marcadores inseguros.

### P0-4 (Fase B4) — Dockerfiles y migraciones explícitas
- **Problema original:** `backend/Dockerfile` omitía el extra `[decision]` (`laya`), no tenía `HEALTHCHECK`, y `frontend/Dockerfile` tampoco definía `HEALTHCHECK`.
- **Archivos:** [backend/Dockerfile](file:///c:/Users/JoshuaO/Desktop/NIRA%20SPACE/backend/Dockerfile), [frontend/Dockerfile](file:///c:/Users/JoshuaO/Desktop/NIRA%20SPACE/frontend/Dockerfile)
- **Solución:** `backend/Dockerfile` instala `--extra decision` con índice PyTorch CPU (`INSTALL_DECISION_EXTRA=true` por defecto; `false` para el contenedor liviano `db-migrate`), configura `HF_HOME` con permisos para el usuario no-root `nira`, y define `HEALTHCHECK` contra `/api/v1/system/live`. Las migraciones Alembic se ejecutan explícitamente vía el servicio `db-migrate` (`alembic upgrade head`), nunca automáticamente al escalar réplicas FastAPI.

### P0-5 (Fase B5) — Telemetría consciente del perfil activo
- **Problema original:** `telemetry.py` reportaba `overall = "degraded"` si Ollama no respondía y mostraba siempre `dev_model_profile`.
- **Archivos:** [telemetry.py](file:///c:/Users/JoshuaO/Desktop/NIRA%20SPACE/backend/app/observability/telemetry.py), [observability/schemas.py](file:///c:/Users/JoshuaO/Desktop/NIRA%20SPACE/backend/app/observability/schemas.py), [frontend/src/types/api.ts](file:///c:/Users/JoshuaO/Desktop/NIRA%20SPACE/frontend/src/types/api.ts)
- **Solución:** `probe_vllm_endpoint()` sondea `/health` y `/v1/models` con `VLLM_API_KEY` distinguiendo fallo de auth vs caída; `ollama` pasa a `required=False` cuando `vllm_enabled=True`; `SystemHealthResponse` reporta `active_model_profile`, `required_services`, `optional_services` y `health_scope` (`healthy`, `provider_degraded`, `infra_degraded`, `system_unavailable`).

### Fase C — Seguridad Crítica P1
- **Archivos:** [auth.py](file:///c:/Users/JoshuaO/Desktop/NIRA%20SPACE/backend/app/gateway/routes/auth.py), [bootstrap_admin.py](file:///c:/Users/JoshuaO/Desktop/NIRA%20SPACE/backend/app/cli/bootstrap_admin.py), [dependencies.py](file:///c:/Users/JoshuaO/Desktop/NIRA%20SPACE/backend/app/gateway/auth/dependencies.py), [rate_limit.py](file:///c:/Users/JoshuaO/Desktop/NIRA%20SPACE/backend/app/gateway/middleware/rate_limit.py), [request_context.py](file:///c:/Users/JoshuaO/Desktop/NIRA%20SPACE/backend/app/gateway/middleware/request_context.py), [system.py](file:///c:/Users/JoshuaO/Desktop/NIRA%20SPACE/backend/app/gateway/routes/system.py), [models.py](file:///c:/Users/JoshuaO/Desktop/NIRA%20SPACE/backend/app/gateway/routes/models.py), [router.py](file:///c:/Users/JoshuaO/Desktop/NIRA%20SPACE/backend/app/gateway/routes/router.py), [chat.py](file:///c:/Users/JoshuaO/Desktop/NIRA%20SPACE/backend/app/gateway/routes/chat.py), [main.py](file:///c:/Users/JoshuaO/Desktop/NIRA%20SPACE/backend/app/main.py), [object_store.py](file:///c:/Users/JoshuaO/Desktop/NIRA%20SPACE/backend/app/storage/object_store.py), y clientes [frontend](file:///c:/Users/JoshuaO/Desktop/NIRA%20SPACE/frontend/src/app/page.tsx) / [console](file:///c:/Users/JoshuaO/Desktop/NIRA%20SPACE/tools/testing_console/client.py).
- **Soluciones:**
  1. `/api/v1/auth/register` nunca asigna rol `admin` y se desactiva automáticamente en `production` (`ALLOW_PUBLIC_REGISTRATION=false`). Primer admin creado vía CLI `python -m app.cli.bootstrap_admin` o `POST /api/v1/auth/bootstrap-admin` protegido con `X-Bootstrap-Token` (`hmac.compare_digest`).
  2. `enforce_auth_rate_limit` aplicado en `/register`, `/login`, `/refresh` y `/bootstrap-admin`; `RequestContextMiddleware` preserva encabezados `X-RateLimit-*` incluso en respuestas `401`/`403`.
  3. `/api/v1/system/live` mínimo sin detalles internos; `/api/v1/system/health` y `/api/v1/system/queues` protegidos con `require_admin`, `require_scopes("system:read")` y rate limit.
  4. `/docs`, `/redoc` y `/api/v1/openapi.json` desactivados en `production` salvo `ENABLE_API_DOCS=true`.
  5. `require_scopes(...)` aplicado en todas las rutas + bloqueo de escalada de scopes en `POST /api/v1/auth/api-keys`.
  6. `_sanitize_sse_error()` evita exponer excepciones crudas o URLs internas en eventos SSE `error`. Adicionalmente se añadió validación anti path-traversal en `LocalFilesystemObjectStore.delete()`.

### Fase D — Adaptador vLLM, Factory y Registro
- **Archivos:** [factory.py](file:///c:/Users/JoshuaO/Desktop/NIRA%20SPACE/backend/app/inference/factory.py), [vllm_adapter.py](file:///c:/Users/JoshuaO/Desktop/NIRA%20SPACE/backend/app/inference/vllm_adapter.py), [registry/service.py](file:///c:/Users/JoshuaO/Desktop/NIRA%20SPACE/backend/app/core/registry/service.py), [test_vllm_live.py](file:///c:/Users/JoshuaO/Desktop/NIRA%20SPACE/backend/tests/integration/test_vllm_live.py)
- **Solución:** `AdapterManager` propaga `vllm_api_key` y `vllm_timeout_seconds`; `VLLMAdapter` detecta HTTP `401`/`403` en `/health` y `/v1/*`, maneja JSON malformado en SSE, cierra streams cancelados (`CancelledError`/`aclose()`) y emite `done=True` si el stream cierra tras `finish_reason`; `ModelRegistryService` resuelve placeholders desde `Settings`, actualiza endpoints/configs al re-sembrar y sincroniza `max_model_len` desde vLLM `/v1/models`.

### Fase E — Persistencia de Streaming (`chat_stream`)
- **Archivos:** [inference_service.py](file:///c:/Users/JoshuaO/Desktop/NIRA%20SPACE/backend/app/core/inference_service.py), [chat.py](file:///c:/Users/JoshuaO/Desktop/NIRA%20SPACE/backend/app/gateway/routes/chat.py), [main.py](file:///c:/Users/JoshuaO/Desktop/NIRA%20SPACE/backend/app/main.py)
- **Solución:** `CoreInferenceService` recibe `session_factory` desde `main.py` para persistir al finalizar `_observed_stream()` (cuando la sesión HTTP `get_db` ya cerró):
  - **Completitud (`done=True`):** guarda ambos mensajes (`user` + `assistant` con métricas, uso de tokens, `model_used_id` y `routing_decision`) y `AuditLog(action="inference.stream", status="success")`.
  - **Error durante generación o stream sin centinela `done`:** NO guarda el texto incompleto en `messages`; guarda `AuditLog(status="error")` con `completed=False`, `chars_generated` y `error`.
  - **Cancelación / desconexión del cliente (`aclose()` -> `GeneratorExit` / `CancelledError`):** NO guarda mensajes parciales; guarda `AuditLog(status="cancelled")`.

---

## 2. Pruebas Ejecutadas y Clasificación Honesta de Cobertura

| Categoría real | Comando / Suite | Resultado exacto observado | Qué demuestra / alcance |
|---|---|---|---|
| **Estática (Python Lint)** | `backend/`: `uv run ruff check .` y `tools/testing_console/`: `uv run ruff check .` | **`All checks passed!` (`exit 0`)** en ambos | Reglas E/F/I/UP/B/SIM limpias |
| **Estática & Build (Frontend)** | `frontend/`: `npm run lint`, `npx tsc --noEmit`, `npm run build` | **`FE_LINT=0`, `FE_TSC=0`, `FE_BUILD=0`** | Next.js 15.2.4 compila sin errores TS ni ESLint |
| **Validación Compose YAML** | `docker compose -f infra/docker-compose.yml ... config --quiet` y `...production.yml ... config --quiet` | **`DEV_COMPOSE=0`, `PROD_COMPOSE=0`** | Sintaxis, variables requeridas y redes/volúmenes válidos en ambos archivos |
| **Unitarios + Mocks HTTP / DB** | `backend/`: `uv run pytest -v` | **`57 passed, 6 skipped` (28.11 s)** | Cubre perfiles H200/OOM, settings prod, telemetría vLLM mock, todos los P1 de seguridad, `VLLMAdapter` HTTP/SSE/auth/cancelación/`Registry` sync con `MockTransport`, persistencia/error/cancelación de streaming en SQLite y router unitario |
| **Unitarios Consola** | `tools/testing_console/`: `uv run pytest -v` | **`4 passed` (0.58 s)** | Cliente HTTP de consola con `MockTransport` |
| **Integración Real Local (CPU)** | `$env:RUN_LAYA_TESTS="1"; uv run pytest tests/integration/test_phase3_laya_live.py -v` | **`1 passed` (32.42 s)** | Inferencia real de `convaiinnovations/laya-multilingual` en CPU |
| **Integración Real Local (Ollama)** | `$env:RUN_OLLAMA_TESTS="1"; uv run pytest tests/integration/test_phase2_ollama_live.py -k test_ollama_adapter_live_tiny_model -v` | **`1 passed, 1 deselected` (6.62 s)** | Inferencia real contra host Ollama (`qwen2.5:0.5b`) |
| **Migraciones Alembic (SQL offline)** | `uv run alembic heads` & `uv run alembic upgrade head --sql` | **`0004_decision_engine_trace (head)`, exit `0`** | Cadena `0001 -> 0004` válida; ejecución live contra Postgres requiere Docker levantado |
| **Integración Real Docker (PG/Redis/MinIO)** | `test_phase1_infrastructure.py`, `test_phase2_api_live...`, `test_phase3_live_router...` | **Skipped (Docker Desktop apagado en laptop: `docker ps` exit `1`)** | **Pendiente de re-ejecutar en Docker local o en servidor H200** |
| **Integración Real GPU / vLLM Live** | `tests/integration/test_vllm_live.py` (`RUN_VLLM_TESTS=1`) | **Skipped (sin servidor `vllm serve` ni H200 en laptop)** | **Pendiente de ejecutar en servidor H200 Día 1** |

---

## 3. Problemas Restantes, Riesgos Residuales y Procedimiento de Despliegue

- **Permanece pendiente fuera de código (requiere servidor H200 / infraestructura):**
  1. Validación live de `VLLMAdapter` contra `vllm serve` real (`test_vllm_live.py`) y prueba real de NVIDIA Container Toolkit + NVLink `TP=2`.
  2. Verificación del build real de `backend/Dockerfile` (`INSTALL_DECISION_EXTRA=true` descargando `torch` CPU + `laya`) y `frontend/Dockerfile` en el host Linux.
  3. Re-ejecución live de `test_phase1_infrastructure.py` contra PostgreSQL+pgvector, Redis y MinIO reales.
  4. **Mitigados / Post-migración:** NIRA Scheduler (Fase 4 — mitigado por `--max-num-seqs`), calibración de Laya (`laya_experimental_mode=True`), reverse proxy TLS en borde y UI de Chat Next.js (Fase 9).

- **Procedimiento resumido de despliegue y migración DB en H200:**
  Ver pasos completos en [MIGRATION_CHECKLIST.md](MIGRATION_CHECKLIST.md):
  1. Verificar `nvidia-smi`, `nvidia-smi topo -m` (NVLink), `nvidia-fabricmanager` y `docker run --rm --gpus all ...`.
  2. Configurar `.env.production` desde `.env.production.example` (secretos fuertes y `EDGE_BIND_IP=127.0.0.1` detrás de proxy TLS).
  3. Levantar `postgres redis minio` → correr migraciones explícitas con `docker compose -f infra/docker-compose.production.yml --env-file .env.production --profile migrate run --rm db-migrate`.
  4. Levantar progresivamente `vllm-code` → `vllm-prime` (`TP=2`) → `vllm-vision` validando VRAM en `nvidia-smi`.
  5. Levantar `backend` y `frontend` → ejecutar `python -m app.cli.bootstrap_admin --email ... --password ...` → ejecutar `test_vllm_live.py` y smoke tests Día 1.
