# NIRA SPACE — Bloqueadores de Migración al Servidor 2× H200 (P0 / P1)

> **Ventana estimada antes del despliegue (T-48h):**
> - **Bloqueadores P0 (obligatorios antes de levantar en H200):** ~4–6 horas
> - **Críticos P1 (necesarios antes de exponer o usar de forma continua):** ~6–8 horas
> - **Total recomendado previo al corte:** ~10–14 horas

---

## Bloqueadores P0 — Impiden el arranque o provocan fallo inmediato en producción

### P0-1 · Presupuesto VRAM inválido (OOM seguro) en `backend/config/models.production.h200.yaml`
- **Dónde:** `backend/config/models.production.h200.yaml:22-107`
- **Evidencia:**
  - `nira-prime` (`Qwen/Qwen2.5-72B-Instruct`, `BF16`, `TP=2`, GPU `[0,1]`) usa `gpu_memory_utilization: 0.65` (~91.65 GB/GPU).
  - `nira-code` (`Qwen/Qwen2.5-Coder-32B-Instruct`, `BF16`, `TP=1`, GPU `[0]`) declara `estimated_size_gb: 65.0`, pero `gpu_memory_utilization: 0.30` (~42.3 GB). Los pesos BF16 no caben en 42.3 GB y la suma `90 + 78 = 168 GB` supera los `141 GB` de la GPU 0.
  - `nira-vision` (`Qwen/Qwen2.5-VL-32B-Instruct`, `BF16`, `TP=1`, GPU `[1]`) declara `estimated_size_gb: 66.0` con `0.30` (~42.3 GB) y suma `90 + 80 = 170 GB > 141 GB` en GPU 1.
- **Acción requerida:** Cambiar el perfil a **FP8** en H200 (Hopper nativo) con `gpu_memory_utilization` coherente (p. ej. `0.50` para 72B FP8 TP=2 + `0.38` para Coder 32B FP8 GPU 0 + `0.38` para VL 32B FP8 GPU 1) o separar perfiles dedicados si se exige BF16 puro.

### P0-2 · Inexistencia de `infra/docker-compose.production.yml` y servicios vLLM GPU
- **Dónde:** `infra/docker-compose.yml` (solo desarrollo)
- **Evidencia:** El único compose actual hardcodea `env_file: ../.env.development`, red `nira-dev-loopback`, puertos en `127.0.0.1`, `OLLAMA_BASE_URL: http://host.docker.internal:11434`, y no contiene definición de contenedores `vllm-prime` / `vllm-code` / `vllm-vision` con GPUs NVIDIA, `--ipc=host` ni volumen de caché HuggingFace.
- **Acción requerida:** Crear `infra/docker-compose.production.yml` (y reverse proxy TLS Nginx/Caddy) apuntando a `.env.production`, servicios vLLM por GPU/TP con `NVIDIA_VISIBLE_DEVICES`, `--ipc=host` y volumen persistente para `/root/.cache/huggingface`.

### P0-3 · `settings.py` ignora `.env.production` y permite secretos dev en producción
- **Dónde:** `backend/app/config/settings.py:14-18,34,43,47,52`
- **Evidencia:** `model_config.env_file` solo lista `.env.development` y `.env`. Las claves `jwt_secret_key` (`dev-only-insecure-secret-...`), `database_url`, `redis_url` y `minio_root_password` tienen defaults inseguros sin validación de arranque cuando `environment == "production"`.
- **Acción requerida:** Añadir soporte explícito para `.env.production` (o `NIRA_ENV_FILE`) y agregar un `model_validator` que falle al arrancar en `production` si permanecen los valores dev/example o falta `VLLM_API_KEY`.

### P0-4 · `backend/Dockerfile` omite Laya (`[decision]`), migraciones y `HEALTHCHECK`
- **Dónde:** `backend/Dockerfile:17,27`
- **Evidencia:** `RUN uv pip install --no-cache -r pyproject.toml` instala únicamente dependencias base, dejando fuera `laya>=0.5.12` (`[project.optional-dependencies].decision`). Tampoco ejecuta `alembic upgrade head` ni define `HEALTHCHECK`.
- **Acción requerida:** Instalar `.[decision]` (fijando `uv.lock` o PyTorch CPU para no inflar con wheels CUDA redundantes en el contenedor API), añadir script entrypoint/release con `alembic upgrade head`, y agregar `HEALTHCHECK` HTTP en `/api/v1/system/health` (o `/healthz`).

### P0-5 · `telemetry.py` reporta producción como `degraded` sin Ollama y muestra perfil dev
- **Dónde:** `backend/app/observability/telemetry.py:331-342`
- **Evidencia:** `overall = "healthy" if ollama_res.status == "healthy" else "degraded"` siempre exige Ollama activo, y reporta `active_model_profile=settings.dev_model_profile`.
- **Acción requerida:** Hacer condicional el chequeo de salud de runtimes según `environment` / `ollama_enabled` / `vllm_enabled` (sondeando los endpoints vLLM activos) y resolver `active_model_profile` según el perfil activo en producción.

---

## Críticos P1 — No bloquean levantar contenedores, pero comprometen operación real o seguridad

### P1-1 · `VLLMAdapter` sin probar en vivo, sin `api_key` desde `AdapterManager` y desincronizado en `Registry`
- **Dónde:** `backend/app/inference/factory.py:17`, `backend/app/inference/vllm_adapter.py:185-186`, `backend/app/core/registry/service.py:32-38,121-124,351-364`
- **Acción requerida:**
  1. Pasar `vllm_api_key` desde `Settings` / `AdapterManager` a `VLLMAdapter`.
  2. Hacer que `seed_from_active_profile` sincronice cambios de endpoint/runtime/capacidades si cambia el perfil activo sobre una DB existente.
  3. Añadir resolución de placeholders genéricos en `_resolve_endpoint_placeholders` y lectura de `max_model_len` desde `/v1/models` de vLLM en `check_health`.
  4. Ejecutar smoke tests reales contra `vllm serve` el Día 1 en el H200.

### P1-2 · Brechas de seguridad críticas antes de exponer IP o dominio del servidor
- **Dónde:** `routes/auth.py:74-195` (`lines 88-89`), `routes/system.py:9-21`, `main.py:82-83`, `routes/chat.py:156-158`, `auth/dependencies.py:93,128`
- **Acción requerida:**
  1. Cerrar/proteger la auto-promoción a `admin` en `/register` (bootstrap admin por env o token de invitación en `production`).
  2. Aplicar `enforce_rate_limit` en `/login`, `/register` y `/refresh`.
  3. Proteger `/api/v1/system/health` y `/api/v1/system/queues` con rol `admin` (dejando un `/healthz` mínimo sin detalles internos para Docker/LB).
  4. Desactivar `/api/v1/docs` y `/api/v1/openapi.json` cuando `environment == "production"`.
  5. Sanitizar mensajes de `InternalStreamError` en SSE y validar `ApiKey.scopes`.

### P1-3 · El modo streaming (`chat_stream`) no guarda mensajes en PostgreSQL ni registra `AuditLog`
- **Dónde:** `backend/app/core/inference_service.py:243-277` vs `lines 279-358`
- **Evidencia:** `chat_completion` persiste mensajes `user` y `assistant` y escribe en `AuditLog`; `chat_stream` omite ambos.
- **Acción requerida:** Persistir el mensaje `user` antes del stream, acumular el texto/tokens al finalizar (`done`) para persistir el mensaje `assistant` y escribir el registro de auditoría en `_observed_stream`.

### P1-4 · Ausencia de Scheduler y límites de concurrencia en `CoreInferenceService`
- **Dónde:** `backend/app/core/inference_service.py:120-191` (`Phase 4 PENDING`)
- **Acción requerida:** Mientras se construye la Fase 4 completa, configurar explícitamente `--max-num-seqs` y `--max-model-len` conservadores en los contenedores vLLM y añadir un semáforo/límite básico de peticiones concurrentes por modelo en backend para evitar saturación de KV cache en pruebas multiusuario.

### P1-5 · Frontend Next.js sin interfaz de Chat ni selector de modelos
- **Dónde:** `frontend/src/app/` (solo `/` y `/auth`)
- **Acción requerida:** Confirmar operativamente si las pruebas del Día 1–2 en H200 se harán vía Swagger/curl + `tools/testing_console/pruebas.py` (túnel SSH al puerto 8501) mientras avanza Fase 9, o priorizar una vista mínima de chat en Next.js.

### P1-6 · Repositorio Git sin commits (`0 commits` en `main`)
- **Dónde:** Raíz del repositorio (`git status --short` muestra todo untracked)
- **Acción requerida:** Verificar `.gitignore` (no subir `.env.development` ni `.env.production` reales), crear el commit inicial y etiquetar una versión base (`v0.3.0-pre-h200`) antes de transferir/clonar al servidor Linux.
