# NIRA SPACE — Estado de Bloqueadores Pre-Migración (P0 / P1)

> **Estado actual (rama `migration/pre-h200`, 2026-12-06/07):** Los **5 bloqueadores P0** y los **críticos P1 de seguridad, adaptador vLLM y streaming** quedaron **RESUELTOS en código y configuración** y verificados por suite automatizada (`57 passed` en backend). Permanecen únicamente validaciones operativas que requieren hardware NVIDIA H200 o el daemon Docker en el servidor destino.

---

## Bloqueadores P0 — Estado de Remediación

| ID | Bloqueador | Estado | Resolución aplicada |
|---|---|---|---|
| **P0-1** | Presupuesto VRAM OOM en `models.production.h200.yaml` | **RESUELTO** | `prod-h200-dual` redefinido en **FP8** (`0.48 + 0.38 = 0.86 <= 0.90` por GPU) + perfil alternativo `prod-h200-bf16-sequential`; `model_profiles.py` ahora rechaza `gpu_memory_utilization < weights + overhead` o sobreasignación por GPU (`test_production_readiness.py`). |
| **P0-2** | Faltaba `infra/docker-compose.production.yml` | **RESUELTO** | Creado `infra/docker-compose.production.yml` (`postgres`, `redis`, `minio`, `vllm-prime`, `vllm-code`, `vllm-vision`, `db-migrate`, `backend`, `frontend`) con redes separadas, `--ipc=host`, caché HF y `.env.production.example` completo. Validado con `docker compose config --quiet` (exit `0`). |
| **P0-3** | `settings.py` no cargaba `.env.production` y permitía secretos dev | **RESUELTO** | `_resolve_env_files()` carga `.env.production` cuando `ENVIRONMENT=production`; `validate_production_security()` aborta el arranque si hay marcadores dev/placeholder, JWT corto, Redis sin password, `*` en CORS o falta `VLLM_API_KEY`. |
| **P0-4** | `backend/Dockerfile` omitía `[decision]` (`laya`) y `HEALTHCHECK` | **RESUELTO** | `backend/Dockerfile` instala `--extra decision` con PyTorch CPU (`--index-strategy unsafe-best-match`), configura `HF_HOME`, añade `HEALTHCHECK` sobre `/api/v1/system/live` y delega Alembic al servicio explícito `db-migrate` (sin auto-migrar desde réplicas FastAPI). `frontend/Dockerfile` también incorpora `HEALTHCHECK`. |
| **P0-5** | `telemetry.py` marcaba `degraded` sin Ollama y mostraba perfil dev | **RESUELTO** | `telemetry.py` sondea `vllm_*` cuando `VLLM_ENABLED=true`, trata `ollama` como opcional (`required=False`), reporta `active_model_profile` real y expone `health_scope` (`healthy` / `provider_degraded` / `infra_degraded` / `system_unavailable`). |

---

## Críticos P1 — Estado de Remediación

| ID | Problema crítico | Estado | Resolución aplicada |
|---|---|---|---|
| **P1-1** | `VLLMAdapter` sin `api_key` en `AdapterManager` + `ModelRegistryService` desincronizado | **RESUELTO (live pendiente en H200)** | `AdapterManager` reenvía `vllm_api_key` y timeout; `VLLMAdapter` maneja `401/403`, SSE JSON malformado y cancelación limpia; `ModelRegistryService` re-sincroniza endpoints y `max_model_len` de vLLM. Se añadió `tests/integration/test_vllm_live.py` (`RUN_VLLM_TESTS=1`). |
| **P1-2** | Brechas de seguridad (`/register` auto-admin, auth sin rate limit, `/system/health` abierto, `/docs` en prod, `ApiKey.scopes` sin validar, errores SSE crudos, `delete` traversal) | **RESUELTO** | Registro público nunca asigna `admin` y se deshabilita por defecto en `production`; creado bootstrap controlado (`/api/v1/auth/bootstrap-admin` + `app/cli/bootstrap_admin.py`); `enforce_auth_rate_limit` aplicado y headers preservados vía `RequestContextMiddleware`; `/system/live` público vs `/system/{health,queues}` solo admin; `/docs`/`openapi.json` desactivados en prod; `require_scopes(...)` en todas las rutas + guard en creación de API keys; SSE sanitizado; `LocalFilesystemObjectStore.delete` protegido contra traversal. |
| **P1-3** | `chat_stream()` no guardaba `Message` ni `AuditLog` | **RESUELTO** | `_observed_stream` persiste `user` + `assistant` y `AuditLog` vía sesión dedicada de `session_factory` solo al completar (`done=True`); en cancelación (`cancelled`) o error (`error`) registra auditoría sin guardar mensajes parciales (`test_stream_persistence.py`). |
| **P1-4** | Falta NIRA Scheduler (Fase 4) | **MITIGADO / POST-MIGRACIÓN** | Excluido del alcance actual (no implementar Fase 4 antes del traslado). Mitigado configurando `--max-num-seqs` conservadores (`16`/`12`/`8`) y límites VRAM holgados en `docker-compose.production.yml`. |
| **P1-5** | Frontend Next.js sin interfaz de Chat (`Phase 9`) | **ASUMIDO / POST-MIGRACIÓN** | `/` y `/auth` actualizados para convivir con `/system/live` + `/system/health` autenticado (`lint`/`tsc`/`build` exit `0`). Pruebas interactivas iniciales vía API o Streamlit Console por túnel SSH. |
| **P1-6** | Git sin commits ni rama de trabajo | **RESUELTO** | `.gitignore` endurecido, commit inicial creado (`9f737b9`) y rama de remediación activa `migration/pre-h200`. |

---

## Verificaciones Pendientes Exclusivamente en el Servidor H200

1. **Docker Build real en Linux del `backend/Dockerfile` (`INSTALL_DECISION_EXTRA=true`):** validar resolución de wheels en red del servidor.
2. **Alembic + PostgreSQL + Redis + MinIO live (`RUN_INFRA_TESTS=1`):** ejecutar tras levantar `postgres`/`redis`/`minio` en servidor (en laptop Docker Desktop estuvo apagado).
3. **vLLM en vivo sobre 2× H200 + NVLink (`RUN_VLLM_TESTS=1`):** confirmar memoria real en `nvidia-smi`, inicialización NCCL `TP=2` y latencia/streaming real.
4. **Reverse Proxy TLS (Nginx / Caddy / Traefik):** delante de puertos loopback `${EDGE_BIND_IP:-127.0.0.1}:8000` y `:3000`.
