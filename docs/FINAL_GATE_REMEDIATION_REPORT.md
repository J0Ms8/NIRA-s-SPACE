# NIRA SPACE — Final Gate Remediation Report (#1, #2, #3, #4)

- **Rama:** `migration/pre-h200` (`d16253f`, integrada en `main` mediante commit de merge `20a48d5`)
- **Alcance autorizado:** Exclusivamente Hallazgos #1, #2, #3 y #4 de [FINAL_LOCAL_INTEGRATION_REPORT.md](FINAL_LOCAL_INTEGRATION_REPORT.md).
- **Alcance excluido respetado:** `backend/app/core/registry/service.py` (Hallazgo #5) y `legacy/main.py` no fueron modificados (`git diff` vacío). No se inició Fase 4 (NIRA Scheduler) ni fases posteriores.

---

## 1. Evidencia Antes vs. Después por Hallazgo

### Hallazgo #1 — Contenedor `nira-frontend` marcado como `unhealthy`
- **Archivo modificado:** [frontend/Dockerfile](file:///c:/Users/JoshuaO/Desktop/NIRA%20SPACE/frontend/Dockerfile#L12-L20)
- **Antes:** `nira-frontend` escuchaba solo en la IP interna del `HOSTNAME` del contenedor (`http://79e8060b4f6f:3000`), por lo que el `HEALTHCHECK` (`wget -qO- http://127.0.0.1:3000/`) fallaba con `Connection refused` y `docker compose up --wait` salía con código `1` (`container nira-frontend is unhealthy`).
- **Solución:** Se añadió `HOSTNAME=0.0.0.0` y `PORT=3000` al `ENV` del stage `runner` en `frontend/Dockerfile` (compartido por ambos Compose: desarrollo y producción).
- **Después (verificado en vivo):** Rebuild + `docker compose -f infra/docker-compose.yml --env-file .env.development up -d --build --wait backend frontend` terminó con `DOCKER_BUILD_UP=0`, `docker inspect nira-frontend --format '{{.State.Health.Status}}'` = **`healthy`**, `FE_HOST_HTTP=200`, y `docker compose -f infra/docker-compose.production.yml --env-file .env.production.example config --quiet` salió con `0`.

### Hallazgo #2 — Atomicidad de Auth y Persistencia de `AuditLog` Denegados
- **Archivos modificados:** [db.py](file:///c:/Users/JoshuaO/Desktop/NIRA%20SPACE/backend/app/storage/db.py#L24-L35), [auth.py](file:///c:/Users/JoshuaO/Desktop/NIRA%20SPACE/backend/app/gateway/routes/auth.py#L51-L465), [test_security_p1.py](file:///c:/Users/JoshuaO/Desktop/NIRA%20SPACE/backend/tests/unit/test_security_p1.py#L118-L143)
- **Antes:** `register`, `bootstrap_admin`, `login`, `refresh_session` y `create_api_key` ejecutaban solo `await db.flush()` y devolvían el JWT/API key al cliente antes de que `get_db_session()` hiciera `commit()` tras salir de `BaseHTTPMiddleware` (ventana observada de ~`150–350 ms` con `401 Unauthorized` en llamadas inmediatas). Además, al lanzar `HTTPException` tras `write_audit_log` en `register`/`bootstrap_admin`/`login`, `get_db_session()` hacía `rollback()` perdiendo los intentos denegados.
- **Solución:**
  1. `get_db_session()` ahora verifica `if session.in_transaction():` antes de `commit()`/`rollback()`, evitando commits duplicados cuando una ruta confirma explícitamente y preservando rollback en errores.
  2. `_issue_session_tokens(..., commit=True)` confirma `await db.commit()` antes de retornar `TokenResponse` (cubriendo `register`, `bootstrap_admin`, `login` y rotación atómica revocación+emisión en `refresh_session`).
  3. `create_api_key`, `logout` y `revoke_api_key` hacen `await db.commit()` antes de responder.
  4. `_record_denied_audit()` persiste los intentos denegados (`status="denied"`) en una sesión dedicada de `session_factory` con su propio `commit()` antes de lanzar `HTTPException(401/403)`.
- **Después (verificado en PostgreSQL real):**
  - `test_live_postgres_auth_commit_atomicity_and_denied_audit`: **5/5** `GET /auth/me` inmediatos tras `POST /auth/register` (`0 ms` espera) devolvieron `200`; **3/3** `GET /models` inmediatos tras `POST /auth/api-keys` (`0 ms` espera) devolvieron `200`; rotación de refresh inmediata `200` + reuso `401`; filas `audit_logs` `status='denied'` para `auth.login` y `auth.bootstrap_admin` confirmadas en `nira-postgres`.

### Hallazgo #3 — Persistencia de `AuditLog` `cancelled` en Desconexión TCP SSE
- **Archivo modificado:** [inference_service.py](file:///c:/Users/JoshuaO/Desktop/NIRA%20SPACE/backend/app/core/inference_service.py#L305-L465)
- **Antes:** Bajo desconexión TCP real de un cliente en `POST /api/v1/chat/stream`, Starlette/AnyIO cancelaba el `CancelScope` de la petición; `messages` quedaba vacío (correcto) y `stdout` imprimía `status="cancelled"`, pero `await persist_db.commit()` en `finally:` era cancelado por AnyIO antes de escribir la fila en `audit_logs`. Adicionalmente, en pruebas con SQLite, si `prepare_execution` dejaba abierto un write lock (`RoutingLog`) en `db` mientras `persist_db` abría otra conexión en `finally:`, se bloqueaba por 5 s.
- **Solución:**
  1. En `chat_stream()`, tras `prepare_execution(...)` se ejecuta `if db.in_transaction(): await db.commit()` para confirmar `RoutingLog` y liberar la transacción HTTP antes de iniciar el stream SSE.
  2. En `_observed_stream()` `finally:` y `_finalize_stream_persistence()`, la limpieza del stream (`aclose` con timeout `3.0 s`) y la escritura DB (`_write_records` con timeout `5.0 s`) se ejecutan bajo `anyio.CancelScope(shield=True)` con `rollback()` explícito en caso de error y cierre garantizado del `async with self.session_factory()`.
- **Después (verificado en vivo sobre Uvicorn/Docker + Ollama + PostgreSQL):**
  - `test_live_tcp_sse_cancellation_persists_audit_without_partial_message` **PASSED**: desconexión TCP al primer delta resultó simultáneamente en `messages = 0` filas, `audit_logs` con `action='inference.stream'`, `status='cancelled'` y `details.completed = false`, y `pg_stat_activity` `idle in transaction = 0`.

### Hallazgo #4 — Conflicto de Event Loop `asyncpg` en `test_phase1_infrastructure.py`
- **Archivo modificado:** [test_phase1_infrastructure.py](file:///c:/Users/JoshuaO/Desktop/NIRA%20SPACE/backend/tests/integration/test_phase1_infrastructure.py#L1-L105)
- **Antes:** `asyncio.run(bootstrap_admin_user(app.state.session_factory, ...))` dentro de `with TestClient(app):` compartía el pool `asyncpg` creado en el loop del portal AnyIO de `TestClient`, fallando con `Future attached to a different loop`.
- **Solución:** Se creó `_bootstrap_admin_isolated()` con su propio `create_engine_and_sessionmaker(database_url)` y `await engine.dispose()` fuera de `TestClient`, además de ejecutar `_minio_roundtrip()` con `MinIOObjectStore` dedicado.
- **Después (verificado contra contenedores reales):** `test_phase1_infrastructure.py::test_live_docker_postgres_redis_minio_and_alembic` **PASSED**.

### Hallazgo adicional de empaquetado Git (`.gitignore`)
- **Archivos afectados:** [.gitignore](file:///c:/Users/JoshuaO/Desktop/NIRA%20SPACE/.gitignore#L59-L64) y el paquete completo [backend/app/storage/](file:///c:/Users/JoshuaO/Desktop/NIRA%20SPACE/backend/app/storage/__init__.py) (`__init__.py`, [db.py](file:///c:/Users/JoshuaO/Desktop/NIRA%20SPACE/backend/app/storage/db.py), `models.py`, `object_store.py`, `redis_client.py`).
- **Antes:** La regla sin anclar `storage/` en `.gitignore` excluía silenciosamente de Git todo el directorio `backend/app/storage/` (incluida la corrección de `db.py` del Hallazgo #2), lo que habría provocado `ModuleNotFoundError: No module named 'app.storage'` al clonar la rama en el servidor H200.
- **Solución:** Se anclaron al root del repositorio las carpetas locales de runtime (`/data/`, `/storage/`, `/tmp/`, `/logs/`), manteniendo ignorados los artefactos locales y permitiendo versionar los 5 archivos fuente de `backend/app/storage/` en `migration/pre-h200`.

---

## 2. Nuevo Archivo de Pruebas de Gate Live

- [test_gate_live_postgres_and_sse.py](file:///c:/Users/JoshuaO/Desktop/NIRA%20SPACE/backend/tests/integration/test_gate_live_postgres_and_sse.py): prueba de integración live contra `nira-backend` (`127.0.0.1:8000`) y `nira-postgres` (`127.0.0.1:5433`) sin mocks (requiere `RUN_INFRA_TESTS=1` y, para cancelación SSE, `RUN_OLLAMA_TESTS=1`).

---

## 3. Comandos y Resultados Exactos Después del Último Cambio

| Verificación | Comando | Resultado exacto observado | Tipo |
|---|---|---|---|
| Ruff Backend | `backend/`: `uv run ruff check .` | `All checks passed!` (`RUFF=0`) | Estática |
| Pytest Backend Default | `backend/`: `uv run pytest -v` | **`57 passed, 8 skipped`** (`UNIT_PYTEST=0`, `16.21 s`) | Unit + Mocks HTTP/SQLite (8 live integration tests saltados sin env flags) |
| Build + Health Docker Stack | `docker compose -f infra/docker-compose.yml --env-file .env.development up -d --build --wait backend frontend` | **`DOCKER_BUILD_UP=0`**; `nira-backend`, `nira-frontend`, `nira-postgres`, `nira-redis`, `nira-minio` todos **`healthy`**; `FE_HOST_HTTP=200` | Real Docker |
| Pytest Live Fases 1–3 | `RUN_INFRA_TESTS=1 RUN_OLLAMA_TESTS=1 RUN_LAYA_TESTS=1 uv run pytest tests/integration/test_phase1_infrastructure.py tests/integration/test_phase2_ollama_live.py tests/integration/test_phase3_router_live.py tests/integration/test_phase3_laya_live.py -v` | **`5 passed in 24.25s`** (`HOST_LIVE_EXIT=0`) | Real PG/Redis/MinIO/Ollama/Laya CPU |
| Pytest Live Gate Auth + TCP SSE | *(tras `docker compose restart backend` por Hallazgo #5)* `RUN_INFRA_TESTS=1 RUN_OLLAMA_TESTS=1 uv run pytest tests/integration/test_gate_live_postgres_and_sse.py -v` | **`2 passed in 2.14s`** (`GATE_TEST_EXIT=0`) | Real Docker Uvicorn + PG + Ollama |
| E2E Docker + Reinicio (`0 ms` espera) | `backend\.venv\Scripts\python.exe scratch\run_local_gate.py` | **`STEP3_ALL_OK=True`** (`messages=4`, `cancel_msgs=0`, `audit_rows` con `chat/success`, `stream/success`, `stream/cancelled`, y persistencia tras `docker compose restart backend`) | Real Docker |
| Consola (`NiraConsoleClient`) | `tools/testing_console/`: `uv run ruff check .`, `uv run pytest -v`, `scratch\verify_console_live.py` | Ruff `0`; unit **`4 passed in 0.15s`**; **`CONSOLE_LIVE_EXIT=0`** | Estática + Mock + Live Docker |
| Frontend Build & Lint | `frontend/`: `npm run lint`, `npx tsc --noEmit`, `npm run build` | `FE_LINT=0`, `FE_TSC=0`, `FE_BUILD=0` | Estática + Build |
| Compose Dev & Prod | `docker compose -f infra/docker-compose.yml ... config --quiet` y `...production.yml ... config --quiet` | `DEV_COMPOSE=0`, `PROD_COMPOSE=0` | Validación YAML |
| Integridad `legacy/` y Hallazgo #5 | `git diff -- legacy/ backend/app/core/registry/service.py` | Vacío (`UNTOUCHED_EXIT=0`) | Control de alcance |

---

## 4. Riesgos Residuales y Conclusión

1. **Hallazgo #5 (no modificado por diseño):** compartir la instancia local `nira-postgres` entre pruebas ejecutadas en Windows host y el contenedor `nira-backend` sobrescribe temporalmente `models.endpoint` (`127.0.0.1` vs `host.docker.internal`), requiriendo `docker compose restart backend` en laptop tras correr suites live desde host. No afecta despliegues productivos aislados.
2. **Chrome DevTools MCP:** no se ejecutó recorrido visual interactivo en Chrome porque `DevToolsActivePort` no estaba activo localmente; la compilación Next.js y el servicio HTTP `200` / contenedor `healthy` quedaron verificados.
3. **Servidor 2× H200:** `tests/integration/test_vllm_live.py` (`RUN_VLLM_TESTS=1`), NCCL `TP=2 NVLink` y consumo real FP8/BF16 solo pueden validarse al desplegar en el servidor con las 2× H200.

**Veredicto final:** **GATE LOCAL APROBADO Y MERGED EN `main` (`20a48d5`) — LISTO PARA DESPLIEGUE CONTROLADO EN SERVIDOR H200.**

---

## 5. Resultado del Merge a `main`

- **Commit de merge (`--no-ff`, historial íntegro preservado):** `20a48d5` (`merge: integrate migration/pre-h200 pre-H200 remediation and gate fixes`)
- **Rama origen integrada:** `migration/pre-h200` (`d16253f`, incluyendo `dcbc3e0` y `d16253f` sin reescribir ni eliminar commits).
- **Verificaciones post-merge sobre `main`:**
  - **Backend (`backend/`):** `uv run ruff check .` → `All checks passed!` (`BE_RUFF=0`); `uv run pytest -v` → **`57 passed, 8 skipped`** en `17.00 s` (`BE_PYTEST=0`, pruebas unitarias y con mocks HTTP/SQLite; los 8 tests live de integración se saltaron al requerir flags de entorno).
  - **Frontend (`frontend/`):** `npm run lint` (`FE_LINT=0`), `npx tsc --noEmit` (`FE_TSC=0`), `npm run build` (`FE_BUILD=0`, Next.js 15.2.4 standalone).
  - **Docker Compose Config:** `docker compose -f infra/docker-compose.yml --env-file .env.development config --quiet` (`DEV_COMPOSE=0`) y `docker compose -f infra/docker-compose.production.yml --env-file .env.production.example config --quiet` (`PROD_COMPOSE=0`).
  - **Estado de contenedores locales (`docker compose -f infra/docker-compose.yml --env-file .env.development ps`):** los 5 servicios (`nira-backend`, `nira-frontend`, `nira-postgres`, `nira-redis`, `nira-minio`) siguen **`Up (healthy)`**.
  - **Alcance excluido verificado:** `legacy/` y `backend/app/core/registry/service.py` (Hallazgo #5) permanecen intactos tras el merge; no se desplegó en el servidor H200 ni se inició la Fase 4.
- **Pendientes exclusivos del servidor 2× NVIDIA H200 (y notas operativas):**
  1. Validación live de vLLM (`RUN_VLLM_TESTS=1 VLLM_TEST_ENDPOINT=http://vllm-prime:8000/v1 pytest tests/integration/test_vllm_live.py -v` para `vllm-prime`, `vllm-code` y `vllm-vision`).
  2. Verificación de hardware y NVLink en Linux (`nvidia-smi topo -m`, `nvidia-fabricmanager`, Docker `--gpus all`).
  3. Medición real de VRAM y arranque productivo con `infra/docker-compose.production.yml` (`prod-h200-dual` FP8 y `prod-h200-bf16-sequential`).
  4. Validación del proxy inverso TLS delante de `127.0.0.1:8000` y `127.0.0.1:3000` con secretos productivos reales.
  5. *(Operativo local / fuera de alcance)* Hallazgo #5 (`seed_from_active_profile`) se mantuvo sin cambios; en laptop requiere `docker compose restart backend` si se ejecutan tests live desde host contra la misma BD. Adicionalmente, en laptop quedó pendiente un recorrido visual interactivo con Chrome DevTools MCP (no bloqueante; build y HTTP `200` `healthy` verificados).
