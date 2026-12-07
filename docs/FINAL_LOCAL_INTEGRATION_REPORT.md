# NIRA SPACE — Final Local Integration Gate Report (Docker Desktop)

- **Rama evaluada:** `migration/pre-h200` (`d16253f`, integrada en `main` mediante commit de merge `20a48d5`)
- **Fecha de última validación:** 2026-12-06 / 2026-12-07 UTC
- **Entorno ejecutado:** Windows 11 + Docker Desktop v28.3.0 (`nira-space-dev`) + Ollama nativo en host (`22` modelos locales)
- **Integridad:** `legacy/main.py` y `backend/app/core/registry/service.py` (Hallazgo #5) permanecen intactos (`git diff` vacío).

---

## Veredicto del Gate

> **MERGED EN `main` (`20a48d5`) — LISTO PARA DESPLIEGUE CONTROLADO EN SERVIDOR H200 (CON VALIDACIONES SERVER-SIDE PENDIENTES)**

Los **4 hallazgos bloqueantes (#1–#4)** identificados en la primera pasada del Gate quedaron **corregidos y verificados en vivo** sobre contenedores Docker reales, PostgreSQL real (`pgvector`), Redis real, MinIO real, Uvicorn/Starlette real, Next.js standalone y Ollama host. Detalle completo de los fixes antes/después en [FINAL_GATE_REMEDIATION_REPORT.md](FINAL_GATE_REMEDIATION_REPORT.md).

---

## 1. Servicios Iniciados en Docker Desktop

| Contenedor | Imagen / Build | Puerto Host | Estado Docker final | Notas verificadas |
|---|---|---|---|---|
| `nira-postgres` | `pgvector/pgvector:pg16` | `127.0.0.1:5433->5432` | **`Up (healthy)`** | 14 relaciones (13 tablas app + `alembic_version`), extensión `vector` (`pgvector`) activa en `0004_decision_engine_trace (head)`. |
| `nira-redis` | `redis:7-alpine` | `127.0.0.1:6379->6379` | **`Up (healthy)`** | Autenticado; rate limiting real `429` verificado. |
| `nira-minio` | `cgr.dev/chainguard/minio:latest` | `127.0.0.1:9000-9001` | **`Up (healthy)`** | Sonda `mc ready local` ok; roundtrip put/get/delete verificado. |
| `nira-backend` | Build local `backend/Dockerfile` | `127.0.0.1:8000->8000` | **`Up (healthy)`** | PyTorch `2.15.0+cpu` + `laya==0.5.12` dentro del contenedor; sobrevive `docker compose restart backend`. |
| `nira-frontend` | Build local `frontend/Dockerfile` | `127.0.0.1:3000->3000` | **`Up (healthy)`** *(Hallazgo #1 resuelto)* | `ENV HOSTNAME=0.0.0.0 PORT=3000`; HTTP `200` en host + healthcheck interno exitoso (`healthy`). |

---

## 2. Resumen de Validaciones Ejecutadas Post-Fix

### A. Estática, Unitarios & Builds
- `backend/`: `uv run ruff check .` → **`All checks passed!` (`exit 0`)**.
- `backend/`: `uv run pytest -v` → **`57 passed, 8 skipped`** (los 8 live integration tests se saltan en la corrida sin env flags).
- `tools/testing_console/`: `uv run ruff check .` (`exit 0`) y `uv run pytest -v` (**`4 passed in 0.15s`**).
- `frontend/`: `npm run lint` (`exit 0`), `npx tsc --noEmit` (`exit 0`), `npm run build` (`exit 0`, Next.js 15.2.4 standalone).
- `infra/`: `docker compose -f infra/docker-compose.yml --env-file .env.development config --quiet` (`DEV_COMPOSE=0`) y `docker compose -f infra/docker-compose.production.yml --env-file .env.production.example config --quiet` (`PROD_COMPOSE=0`).
- `vLLM`: `uv run pytest tests/unit/test_vllm_adapter.py tests/integration/test_vllm_live.py -v` → **`4 passed` (MockTransport unit) + `1 skipped` (`test_vllm_adapter_live_server`)**. Ninguna instancia vLLM real probada en laptop.

### B. Integración Real contra Docker + PostgreSQL + Redis + MinIO + Ollama + Laya CPU
1. **Suites `tests/integration/test_phase*.py` (`RUN_INFRA_TESTS=1 RUN_OLLAMA_TESTS=1 RUN_LAYA_TESTS=1`):**
   - `test_phase1_infrastructure.py` → **`PASSED`** *(Hallazgo #4 resuelto)*.
   - `test_phase2_ollama_live.py` (2 tests) → **`PASSED`**.
   - `test_phase3_router_live.py` → **`PASSED`**.
   - `test_phase3_laya_live.py` → **`PASSED`**.
   - Total: **`5 passed in 24.25s`** (`exit 0`).
2. **Suite Gate en vivo sobre `nira-backend` Docker + PostgreSQL real (`test_gate_live_postgres_and_sse.py`, `RUN_INFRA_TESTS=1 RUN_OLLAMA_TESTS=1`):**
   - `test_live_postgres_auth_commit_atomicity_and_denied_audit` → **`PASSED`** *(5× registro + `/auth/me` inmediato con 0 ms espera, 3× API key + `/models` inmediato con 0 ms espera, refresh rotation, y `AuditLog` `status='denied'` persistido en Postgres tras `HTTPException` 401/403)*.
   - `test_live_tcp_sse_cancellation_persists_audit_without_partial_message` → **`PASSED`** *(desconexión TCP real tras primer delta SSE → `0` filas en `messages`, `AuditLog(action='inference.stream', status='cancelled', completed=false)` guardado en PostgreSQL, y `0` sesiones `idle in transaction`)* — total **`2 passed in 2.14s`**.
3. **E2E completo + reinicio (`scratch/run_local_gate.py`, 0 ms espera artificial):** **`STEP3_ALL_OK=True`** (`exit 0`), confirmando `/system/live`, `/system/{health,queues}` RBAC, CLI `bootstrap_admin`, API key scopes, rate limit Redis (`429`), Laya CPU + Ollama en contenedor, chat REST + stream, cancelación SSE y persistencia de `4` mensajes + `2` `routing_logs` + JWT tras `docker compose restart backend`.
4. **Consola live (`NiraConsoleClient` vs `http://127.0.0.1:8000`):** **`CONSOLE_LIVE_EXIT=0`**.
5. **Navegador (`Chrome DevTools MCP`):** No ejecutable en esta sesión por ausencia de `DevToolsActivePort` en Chrome local; el contenedor `nira-frontend` está `healthy` y responde `HTTP 200` en `http://127.0.0.1:3000/`.

---

## 3. Riesgo Operativo Conocido (Hallazgo #5 — Sin Modificar por Alcance)

- **Comportamiento:** Al ejecutar `test_phase2_ollama_live.py` o `test_phase3_router_live.py` desde el host Windows compartiendo la base `nira-postgres` (`127.0.0.1:5433`), `seed_from_active_profile()` ([service.py](file:///c:/Users/JoshuaO/Desktop/NIRA%20SPACE/backend/app/core/registry/service.py)) actualiza `models.endpoint` a `http://127.0.0.1:11434`. Si `nira-backend` ya estaba corriendo en Docker, no ve Ollama hasta reiniciar el contenedor (`docker compose restart backend`).
- **Impacto en producción H200:** Nulo si en el servidor solo corre el stack productivo contra su propia DB (y cada perfil usa sus endpoints internos Docker), pero en desarrollo local se debe reiniciar `backend` tras correr las pruebas live desde host si se quiere seguir usando el contenedor Docker.

---

## 4. Pruebas que Requieren Obligatoriamente el Servidor 2× NVIDIA H200

1. `RUN_VLLM_TESTS=1 VLLM_TEST_ENDPOINT=http://vllm-prime:8000/v1 pytest tests/integration/test_vllm_live.py -v` (y `vllm-code`, `vllm-vision`).
2. `nvidia-smi topo -m` (NVLink), `nvidia-fabricmanager` y Docker `--gpus all` en Linux.
3. Arranque y consumo real VRAM en `infra/docker-compose.production.yml` (`prod-h200-dual` FP8 y alternativa `prod-h200-bf16-sequential`).
4. Validación del proxy inverso TLS delante de `127.0.0.1:8000` y `127.0.0.1:3000`.
