# NIRA SPACE — Checklist de Migración al Servidor 2× NVIDIA H200

Checklist operativo desde **T-48h (laptop Windows)** hasta **T+4h (servidor Linux H200 validado)** y plan de rollback.

---

## Fase 1 — En la laptop antes de migrar (T-48h a T-12h)

- [ ] **Resolver bloqueadores P0 (tras aprobar cambios):**
  - [ ] Corregir `backend/config/models.production.h200.yaml` (pasar de esquema OOM BF16 a **FP8** coherente en 2× 141 GB o perfiles dedicados; verificar suma de `gpu_memory_utilization <= 0.90` por GPU).
  - [ ] Crear `infra/docker-compose.production.yml` (`postgres`, `redis`, `minio`, `vllm-prime`, `vllm-code`/`vision` según perfil, `backend`, `frontend`, reverse proxy TLS, redes internas aisladas, volumen `/var/lib/nira/hf_cache` y `--ipc=host` para `TP=2`).
  - [ ] Actualizar `backend/app/config/settings.py` para cargar `.env.production` y bloquear arranque en `production` con secretos por defecto (`jwt_secret_key`, DB, Redis, MinIO, `VLLM_API_KEY`).
  - [ ] Actualizar `backend/Dockerfile` para instalar `.[decision]` (`laya` + `torch` CPU), ejecutar `alembic upgrade head` en el arranque/release y definir `HEALTHCHECK`.
  - [ ] Corregir `backend/app/observability/telemetry.py` para reportar perfil productivo y evaluar salud real de vLLM sin marcar `degraded` por ausencia de Ollama.
- [ ] **Resolver P1 de seguridad y streaming (recomendado antes de exponer servidor):**
  - [ ] Inyectar `api_key` desde `AdapterManager` hacia `VLLMAdapter` y sincronizar `seed_from_active_profile` / `max_model_len` de vLLM.
  - [ ] Proteger `/register` (bootstrap admin o deshabilitar registro abierto), añadir `enforce_rate_limit` a `/login`/`/register`/`/refresh`, restringir `/api/v1/system/{health,queues}` a admin (dejando `/healthz` mínimo) y desactivar `/docs` en `production`.
  - [ ] Persistir `Message` y `AuditLog` en `CoreInferenceService.chat_stream()`.
- [ ] **Congelar línea base en Git (en laptop):**
  - [ ] Levantar Docker Desktop y correr la suite completa: `RUN_INFRA_TESTS=1 RUN_OLLAMA_TESTS=1 RUN_LAYA_TESTS=1 uv run pytest -v` (`48 passed` mínimo + nuevos tests P0/P1).
  - [ ] Validar `frontend/`: `npm run lint`, `npx tsc --noEmit`, `npm run build`.
  - [ ] Confirmar que `.env.development` y `.env.production` están excluidos en `.gitignore`.
  - [ ] Crear commit inicial limpio en `main` y tag `v0.3.0-pre-h200` (`git diff -- legacy/` vacío).

---

## Fase 2 — En el servidor Linux H200: preparación de hardware y sistema (T-12h a T-2h)

- [ ] **Validar sistema operativo y recursos base:**
  - [ ] Verificar RAM del sistema, espacio en NVMe para pesos (`>= 1 TB` libre recomendado para caché HuggingFace + Docker + MinIO + PostgreSQL) y `nproc`.
- [ ] **Validar drivers NVIDIA, 2× H200 y NVLink:**
  - [ ] `nvidia-smi` -> confirmar **2 GPUs NVIDIA H200 141 GB**, estado saludable y misma versión de driver.
  - [ ] `nvidia-smi topo -m` -> confirmar enlace **NVLink (`NV#`)** activo entre GPU 0 y GPU 1 (no `SYS`/`NODE` solamente).
  - [ ] `systemctl status nvidia-fabricmanager` -> confirmar servicio activo si el servidor usa NVSwitch/NVLink multi-GPU.
- [ ] **Validar Docker y GPU passthrough:**
  - [ ] Confirmar Docker Engine + Compose v2 (`docker compose version`).
  - [ ] Confirmar `nvidia-container-toolkit` con prueba real:
        `docker run --rm --gpus all nvidia/cuda:12.4.1-base-ubuntu22.04 nvidia-smi`
- [ ] **Preparar directorios persistentes y red:**
  - [ ] Crear rutas dedicadas en NVMe: `/opt/nira-space`, `/var/lib/nira/postgres`, `/var/lib/nira/minio`, `/var/lib/nira/hf_cache`.
  - [ ] Configurar firewall (`ufw`/`iptables`/Security Group): exponer únicamente puertos `80`/`443` (reverse proxy) y SSH; **NUNCA** exponer PostgreSQL (`5432`), Redis (`6379`), MinIO (`9000/9001`) ni puertos vLLM (`8001+`) a Internet.

---

## Fase 3 — Configuración de producción y despliegue inicial (T-2h a T0)

- [ ] **Clonar código y generar `.env.production`:**
  - [ ] Clonar repo en `/opt/nira-space` y verificar tag `v0.3.0-pre-h200`.
  - [ ] Crear `.env.production` desde `.env.production.example` con secretos aleatorios fuertes (>= 64 bytes para `JWT_SECRET_KEY`, contraseñas únicas para PostgreSQL, Redis, MinIO y `VLLM_API_KEY`, y `HF_TOKEN`).
  - [ ] Ajustar `CORS_ORIGINS` al dominio/IP real del frontend y `VLLM_*_ENDPOINT` a nombres internos de Docker (`http://vllm-prime:8000`, etc.).
- [ ] **Levantar capa de datos y ejecutar migraciones:**
  - [ ] `docker compose -f infra/docker-compose.production.yml --env-file .env.production up -d --wait postgres redis minio`
  - [ ] Ejecutar migraciones: `docker compose ... run --rm backend alembic upgrade head`
  - [ ] Verificar en PostgreSQL las 13 tablas (`models`, `users`, `sessions`, `api_keys`, `routing_logs`, `audit_logs`, etc.) + extensión `vector` + revisión `0004_decision_engine_trace_fields`.
- [ ] **Pre-descarga y arranque progresivo de vLLM (no levantar todos a la vez al principio):**
  1. **Paso A (1 GPU smoke):** Levantar primero un único worker en GPU 0 (ej. `Qwen2.5-Coder-32B` o un modelo ligero en vLLM) y comprobar `/v1/models` y `nvidia-smi`.
  2. **Paso B (`TP=2` NVLink):** Levantar `nira-prime` (`Qwen2.5-72B-Instruct` FP8 `TP=2`, `--ipc=host`) y verificar en logs de vLLM que NCCL inicializa P2P/NVLink sin errores y se estabiliza la VRAM en GPU 0 y GPU 1.
  3. **Paso C (Co-residencia final):** Levantar el resto de workers del perfil (`nira-code`, `nira-vision`) vigilando `nvidia-smi` (reservas totales < ~90% por GPU para evitar OOM bajo ráfagas de KV cache).
- [ ] **Levantar `backend`, `frontend` y proxy TLS:**
  - [ ] `docker compose -f infra/docker-compose.production.yml --env-file .env.production up -d --build backend frontend proxy`

---

## Fase 4 — Verificación Día 1 en vivo sobre el servidor H200 (T0 a T+4h)

- [ ] **Salud del sistema y contenedores:**
  - [ ] `docker compose -f infra/docker-compose.production.yml ps` -> todos `Up (healthy)`.
  - [ ] Consultar `/api/v1/system/health` (autenticado como admin) y verificar: 2× H200 medidas reales, `postgres: healthy` (`pgvector` presente), `redis: healthy`, `minio: healthy`, `laya` cargado en CPU (`0 MiB` VRAM delta).
- [ ] **Validación de Auth y aislamiento:**
  - [ ] Crear/verificar cuenta bootstrap `admin` y cuenta estándar `user`.
  - [ ] Verificar `401`/`403` sin credenciales en rutas protegidas y `429` al superar límite en endpoints protegidos por `rate_limit`.
- [ ] **Validación de Model Registry + `VLLMAdapter` en vivo:**
  - [ ] `GET /api/v1/models` -> los modelos de `prod-h200-dual` aparecen con `runtime: "vllm"`, `runtime_available: true`, `health_status: "healthy"`.
- [ ] **Validación end-to-end del Router (`nira-auto`) + Streaming SSE + Persistencia:**
  - [ ] Enviar petición `POST /api/v1/chat/completions` (`model: "nira-auto"`, `stream: false`) -> verificar respuesta real de `nira-prime` / `nira-code`, `routing_logs` y `messages` guardados en PG.
  - [ ] Enviar petición `POST /api/v1/chat/completions` (`model: "nira-auto"`, `stream: true`) -> verificar eventos SSE (`route`, `delta`, `done`) con TTFT medido y persistencia completa en DB (tras aplicar P1-3).
- [ ] **Estabilidad bajo concurrencia inicial:**
  - [ ] Lanzar 10–20 peticiones simultáneas (mixtas cortas/largas) observando `nvidia-smi dmon` y métricas `/metrics` de vLLM para confirmar cero OOM y cero errores `5xx`.

---

## Fase 5 — Plan de Rollback rápido

Si el despliegue en H200 falla en Fase 3 o 4:

1. **Fallo de VRAM / NCCL en co-residencia multi-modelo:**
   - Detener workers secundarios (`vllm-code`, `vllm-vision`) y dejar exclusivamente `nira-prime` (`TP=2` o `TP=1`) en `.env.production` / perfil de contingencia mientras se recalibra `--gpu-memory-utilization`.
2. **Fallo en imagen nueva de `backend` o `frontend`:**
   - Hacer `git checkout <tag-anterior>` o revertir al tag de imagen Docker previo (`docker compose ... up -d --no-build`), conservando intactos los volúmenes `postgres`, `redis`, `minio` y `hf_cache`.
3. **Fallo de migración Alembic en actualización posterior:**
   - Ejecutar `alembic downgrade -1` (o restaurar snapshot `pg_dump` previo al despliegue) antes de reiniciar la versión anterior del backend.
4. **Contingencia inmediata para pruebas funcionales:**
   - Mantener acceso de desarrollo por túnel SSH seguro (`ssh -L 8000:127.0.0.1:8000`) hacia `tools/testing_console/pruebas.py` si se requiere depuración interactiva mientras madura el frontend Next.js.
