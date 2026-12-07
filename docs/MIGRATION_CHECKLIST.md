# NIRA SPACE — Checklist de Migración al Servidor 2× NVIDIA H200

Checklist operativo actualizado para la rama **`migration/pre-h200`** (pre-migración completada en laptop → servidor Linux H200 → Día 1 smoke tests → rollback).

---

## Fase 1 — En la laptop antes de migrar (Completado / Pre-envío)

- [x] **Bloqueadores P0 resueltos:**
  - [x] [models.production.h200.yaml](file:///c:/Users/JoshuaO/Desktop/NIRA%20SPACE/backend/config/models.production.h200.yaml) actualizado (`prod-h200-dual` en FP8 + `prod-h200-bf16-sequential`) y validado por `model_profiles.py`.
  - [x] [docker-compose.production.yml](file:///c:/Users/JoshuaO/Desktop/NIRA%20SPACE/infra/docker-compose.production.yml) y [.env.production.example](file:///c:/Users/JoshuaO/Desktop/NIRA%20SPACE/.env.production.example) creados y validados (`config --quiet` exit `0`).
  - [x] [settings.py](file:///c:/Users/JoshuaO/Desktop/NIRA%20SPACE/backend/app/config/settings.py) carga `.env.production` y bloquea secretos inseguros/placeholders en `production`.
  - [x] [backend/Dockerfile](file:///c:/Users/JoshuaO/Desktop/NIRA%20SPACE/backend/Dockerfile) instala `--extra decision` (Laya + PyTorch CPU), define `HEALTHCHECK` y no auto-migra desde FastAPI.
  - [x] [telemetry.py](file:///c:/Users/JoshuaO/Desktop/NIRA%20SPACE/backend/app/observability/telemetry.py) evalúa `vLLM` como proveedor requerido en producción sin penalizar por ausencia de Ollama.
- [x] **Críticos P1 de seguridad, vLLM y streaming resueltos:**
  - [x] Bootstrap controlado de administrador (`POST /api/v1/auth/bootstrap-admin` + `python -m app.cli.bootstrap_admin`), `/register` bloqueado por defecto en prod y siempre `"user"`, rate limit en rutas auth, scopes en API keys, `/system/live` vs `/system/{health,queues}` solo admin, `/docs` desactivado en prod, errores SSE sanitizados.
  - [x] `AdapterManager` pasa `VLLM_API_KEY` a `VLLMAdapter`; `ModelRegistryService` sincroniza endpoints y `max_model_len`; creado `tests/integration/test_vllm_live.py`.
  - [x] `CoreInferenceService.chat_stream()` persiste `Message` (solo en completitud) y `AuditLog` (`success`/`cancelled`/`error`) vía `session_factory`.
- [x] **Línea base en Git y pruebas verificadas en laptop:**
  - [x] `.gitignore` endurecido + commit base (`9f737b9`) + rama `migration/pre-h200` + commit de remediación.
  - [ ] *(Opcional en laptop si se enciende Docker Desktop)*: correr `RUN_INFRA_TESTS=1 uv run pytest tests/integration/test_phase1_infrastructure.py -v`.

---

## Fase 2 — En el servidor Linux H200: preparación de hardware y sistema

- [ ] Verificar espacio libre NVMe (`>= 1 TB` recomendado para caché HuggingFace FP8/BF16, imágenes Docker, PostgreSQL y MinIO) y RAM del host (`>= 64 GB`).
- [ ] Validar drivers NVIDIA, 2× H200 y NVLink:
  - `nvidia-smi` → confirmar **2× NVIDIA H200 (141 GB HBM3e)** con el mismo driver.
  - `nvidia-smi topo -m` → confirmar enlace **NVLink (`NV#`)** entre GPU 0 y GPU 1.
  - `systemctl status nvidia-fabricmanager` → confirmar servicio activo si aplica en el nodo.
- [ ] Validar Docker Engine + Compose v2 (`docker compose version`) + NVIDIA Container Toolkit:
  - `docker run --rm --gpus all nvidia/cuda:12.4.1-base-ubuntu22.04 nvidia-smi`
- [ ] Configurar firewall/Security Group: exponer **únicamente** reverse proxy TLS (`80`/`443`) y SSH. Mantener `EDGE_BIND_IP=127.0.0.1` en `.env.production` para que ni FastAPI (`8000`) ni Next.js (`3000`) ni DB/vLLM queden expuestos directamente sin TLS.

---

## Fase 3 — Configuración, Migración Explícita de Alembic y Despliegue Progresivo

1. **Preparar código y secretos:**
   ```bash
   git clone <repo-url> /opt/nira-space
   cd /opt/nira-space
   git checkout migration/pre-h200   # o rama/tag mergeado a main
   cp .env.production.example .env.production
   chmod 600 .env.production
   ```
   Rellenar **todos** los secretos reales en `.env.production`:
   - `JWT_SECRET_KEY` (≥ 64 chars aleatorios)
   - `ADMIN_BOOTSTRAP_TOKEN` (≥ 32 chars aleatorios; vaciar/rotar después del bootstrap inicial si no se vuelve a usar)
   - `POSTGRES_PASSWORD` + `DATABASE_URL` coherente
   - `REDIS_PASSWORD` + `REDIS_URL` coherente
   - `MINIO_ROOT_USER`, `MINIO_ROOT_PASSWORD`, `MINIO_SECURE` (según proxy interno/TLS)
   - `VLLM_API_KEY` (≥ 32 chars aleatorios) y `HF_TOKEN` (si aplica a repos gated)
   - `ALLOWED_ORIGINS` y `NEXT_PUBLIC_API_BASE_URL` con dominio HTTPS real.

2. **Construir imagen backend/frontend y levantar PostgreSQL, Redis y MinIO:**
   ```bash
   docker compose -f infra/docker-compose.production.yml --env-file .env.production build db-migrate backend frontend
   docker compose -f infra/docker-compose.production.yml --env-file .env.production up -d --wait postgres redis minio
   ```

3. **Ejecutar migraciones Alembic de forma explícita y controlada (NUNCA desde réplicas FastAPI):**
   ```bash
   docker compose -f infra/docker-compose.production.yml --env-file .env.production --profile migrate run --rm db-migrate
   ```
   Verificar que la base quedó en `0004_decision_engine_trace (head)`:
   ```bash
   docker compose -f infra/docker-compose.production.yml --env-file .env.production exec postgres \
     psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "\dt" -c "SELECT * FROM alembic_version;"
   ```

4. **Levantar workers vLLM de forma escalonada (Perfil FP8 simultáneo por defecto):**
   - **Paso A (1 GPU smoke — GPU 0):**
     ```bash
     docker compose -f infra/docker-compose.production.yml --env-file .env.production up -d --wait vllm-code
     nvidia-smi
     ```
   - **Paso B (`TP=2` NVLink flagship — GPUs 0 y 1):**
     ```bash
     docker compose -f infra/docker-compose.production.yml --env-file .env.production up -d --wait vllm-prime
     docker logs --tail 100 nira-vllm-prime
     nvidia-smi
     ```
   - **Paso C (Especialista visión — GPU 1):**
     ```bash
     docker compose -f infra/docker-compose.production.yml --env-file .env.production up -d --wait vllm-vision
     nvidia-smi
     ```
   *(Nota: Si se desea evaluar `prod-h200-bf16-sequential`, ajustar `PROD_MODEL_PROFILE=prod-h200-bf16-sequential` y las variables `VLLM_*_QUANTIZATION=bfloat16` / `VLLM_*_GPU_UTIL`, levantando `vllm-prime` BF16 en solitario ó `vllm-code` + `vllm-vision` BF16 sin `vllm-prime`).*

5. **Levantar `backend` y `frontend`:**
   ```bash
   docker compose -f infra/docker-compose.production.yml --env-file .env.production up -d --wait backend frontend
   ```

6. **Bootstrap controlado del primer administrador:**
   Opción recomendada vía CLI dentro de red interna (sin exponer token por red pública):
   ```bash
   docker compose -f infra/docker-compose.production.yml --env-file .env.production exec backend \
     python -m app.cli.bootstrap_admin --email admin@tudominio.com --password '<PASSWORD_12+_CHARS>'
   ```
   *(Alternativa API: `POST /api/v1/auth/bootstrap-admin` enviando header `X-Bootstrap-Token`.)*

---

## Fase 4 — Verificación Día 1 en vivo sobre el servidor H200

- [ ] `curl -fsS http://127.0.0.1:8000/api/v1/system/live` → `200 {"status":"ok","environment":"production"}`.
- [ ] `curl -s -o /dev/null -w "%{http_code}" http://127.0.0.1:8000/api/v1/system/health` → `401`; con token `user` → `403`; con token `admin` → `200` mostrando `health_scope: "healthy"`, `active_model_profile: "prod-h200-dual"`, 2× NVIDIA H200 medidas, y `vllm_prime`/`vllm_code`/`vllm_vision` `healthy` (con `ollama` marcado `required: false`).
- [ ] Verificar `/docs` y `/api/v1/openapi.json` → `404` cuando `ENABLE_API_DOCS` no está forzado a `true`, y `POST /api/v1/auth/register` → `403` con `ALLOW_PUBLIC_REGISTRATION=false`.
- [ ] Correr prueba real vLLM dentro de la red interna:
  ```bash
  docker compose -f infra/docker-compose.production.yml --env-file .env.production exec \
    -e RUN_VLLM_TESTS=1 -e VLLM_TEST_ENDPOINT=http://vllm-prime:8000/v1 \
    backend pytest tests/integration/test_vllm_live.py -v
  ```
- [ ] Probar `POST /api/v1/chat/completions` (`model: "nira-auto"`, `stream: true` y `stream: false`) y confirmar en PostgreSQL filas en `routing_logs`, `messages` y `audit_logs`.

---

## Fase 5 — Plan de Rollback

1. **OOM o error NCCL en co-residencia:** detener `vllm-code` y `vllm-vision` (`docker compose ... stop vllm-code vllm-vision`) dejando solo `vllm-prime`.
2. **Fallo tras actualización de imagen:** `git checkout <commit/tag-previo>` y `docker compose ... up -d --build backend frontend` preservando volúmenes `nira_prod_pg_data`, `nira_prod_redis_data`, `nira_prod_minio_data`, `nira_prod_hf_cache`.
3. **Rollback de esquema DB:** antes de cualquier futura migración tomar backup `pg_dump`, y en caso necesario revertir con `docker compose ... --profile migrate run --rm db-migrate alembic downgrade -1`.
