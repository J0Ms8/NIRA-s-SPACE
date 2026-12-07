# NIRA SPACE — Auditoría Técnica Pre-Migración a Producción (2× NVIDIA H200)

- **Fecha de auditoría:** 2026-12-06 (evidencia verificada contra el árbol actual del repositorio y ejecuciones reales del entorno)
- **Alcance:** Solo lectura y verificación. No se modificó código de aplicación, Dockerfiles, YAML, `.env*` ni `legacy/main.py`.
- **Veredicto ejecutivo:** **CONDITIONAL GO / PARCIALMENTE LISTO** — No es seguro desplegar tal como está hoy sin resolver primero **5 bloqueadores P0** (aprox. 4–6 h) y atender **6 brechas P1** (~6–8 h adicionales, total ~10–14 h dentro de las 48 h previas al traslado). La arquitectura base del core (Gateway -> Auth -> Hybrid Router + Laya CPU -> Model Registry -> `CoreInferenceService` -> Adaptadores) sí está modularizada y lista para migrar, pero la configuración productiva actual para H200 provocaría **OOM al arranque**, el entorno Docker de producción **no existe**, y existen brechas de seguridad y persistencia en streaming que deben cerrarse antes de exponer el servidor.

---

## 1. Auditoría del Estado Actual

### 1.1 Arquitectura general y estructura de directorios

El repositorio separa de forma limpia el legado (`legacy/`) de la plataforma modular reconstruida en Fases 0–3:

| Directorio / Archivo | Propósito real observado | Estado |
|---|---|---|
| `backend/app/main.py` | Factoría FastAPI (`create_app`), CORS, ciclo de vida (`lifespan`), `/docs` y routers `/api/v1/*` | **Implementado** |
| `backend/app/config/` | `settings.py` (Pydantic Settings) y `model_profiles.py` + YAMLs `models.development.yaml` / `models.production.h200.yaml` | **Implementado con fallas P0** |
| `backend/app/gateway/` | `auth/` (JWT, Argon2, API keys), `middleware/` (`request_context`, `rate_limit`), `routes/` (`auth`, `chat`, `models`, `router`, `system`) | **Implementado con brechas P1** |
| `backend/app/core/router/` | `classifier.py`, `context.py`, `selector.py`, `service.py`, `schemas.py` | **Implementado y verificado** |
| `backend/app/core/decision/` | Laya Decision Engine de 5 capas (`base`, `taxonomy`, `laya_adapter`, `policy_engine`, `fallback`, `service`, `benchmark`, `schemas`) | **Implementado y verificado** |
| `backend/app/core/registry/` | `service.py`, `schemas.py` (catálogo dinámico en PostgreSQL, salud de endpoints, validación de capacidades) | **Implementado con brechas P1** |
| `backend/app/core/inference_service.py` | Orquestador de `chat_completion` y `chat_stream` (`nira-auto` o selección manual) | **Implementado con brecha en streaming** |
| `backend/app/inference/` | `base.py` (`InferenceAdapter`), `ollama_adapter.py`, `vllm_adapter.py`, `factory.py` (`AdapterManager`), `errors.py`, `schemas.py` | **Ollama verificado; vLLM solo mocked** |
| `backend/app/storage/` | `db.py` (SQLAlchemy Async), `models.py` (13 ORM), `redis_client.py`, `object_store.py` (MinIO / LocalFS) | **Implementado** |
| `backend/alembic/versions/` | 4 migraciones reales (`0001_initial_schema` a `0004_decision_engine_trace_fields`) | **Implementado** |
| `backend/app/observability/` | `telemetry.py`, `audit.py`, `logging.py`, `schemas.py` | **Implementado con bug P0 en prod** |
| `frontend/` | Next.js 15.2.4 (App Router, standalone build), páginas `/` y `/auth`, `lib/api.ts` | **Shell mínimo (Fase 9 pendiente)** |
| `tools/testing_console/` | Consola Streamlit (`pruebas.py`, `client.py`) para testing HTTP, chat y Decision Monitor | **Implementado (solo dev)** |
| `infra/` | Solo `docker-compose.yml` de desarrollo (`postgres`, `redis`, `minio`, `backend`, `frontend`) | **Falta compose de producción** |
| `legacy/` | Prototipo monolítico anterior (`legacy/main.py`), intacto (`git diff -- legacy/` vacío) | **Referencia congelada** |

---

### 1.2 Revisión módulo por módulo (código real vs estado)

- **API Gateway (`backend/app/gateway/` y `app/main.py`):**
  - Endpoints activos: `/api/v1/auth/*`, `/api/v1/models*`, `/api/v1/router/*`, `/api/v1/chat/*`, `/api/v1/system/{health,queues}` y `/`.
  - Middleware de trazabilidad (`RequestContextMiddleware`) y rate limiting en Redis (`rate_limit.py`) funcionales.
  - **Gap:** `/api/v1/docs` y `/api/v1/openapi.json` están siempre habilitados en `main.py:82-83`, sin desactivarse en producción.

- **Core, Orchestrator y `NIRA Prime`:**
  - `CoreInferenceService` (`backend/app/core/inference_service.py`) conecta Gateway -> Router -> Registry -> Adaptador -> Telemetría.
  - **NIRA Prime:** No existe un motor agéntico de planificación/herramientas ni sandbox de ejecución todavía (Fase 5 en `docs/phase-tracker.md`). En `models.production.h200.yaml` y `models.development.yaml`, `nira-prime` existe únicamente como **alias de perfil de modelo** (`Qwen/Qwen2.5-72B-Instruct` en H200), no como agente autónomo.

- **Model Registry (`backend/app/core/registry/service.py`):**
  - Respaldado por PostgreSQL (`ModelRecordORM`) con 5 estados operativos (`enabled`, `runtime_available`, `is_active`, `health_status`, `availability_reason`).
  - **Brechas observadas:**
    1. `_resolve_endpoint_placeholders` (`lines 32-38`) solo sustituye `${OLLAMA_BASE_URL}`, `${VLLM_PRIME_ENDPOINT}`, `${VLLM_CODE_ENDPOINT}` y `${VLLM_VISION_ENDPOINT}`; ignora `${VLLM_PRIMARY_ENDPOINT}` (presente en `.env.example`) u otros endpoints dinámicos.
    2. `seed_from_active_profile` (`lines 121-124`) omite filas ya existentes en DB; si cambian los endpoints o el perfil entre dev y prod sobre una misma base, el registro conserva los endpoints antiguos.
    3. `check_health` (`lines 351-364`) consulta `/api/show` para sincronizar `context_window` y parámetros **solo si `row.runtime == "ollama"`**; para `vllm` no sincroniza `max_model_len`.

- **Model Router & Laya Decision Engine (`backend/app/core/router/` y `backend/app/core/decision/`):**
  - Implementación real de arquitectura híbrida en 5 capas: extracción determinista de contexto/señales -> `LayaDecisionAdapter` (`convaiinnovations/laya-multilingual`, `laya==0.5.12`, rev `e4e9ddf21a7b1903b7acffd8814ad4307bf63a67`, ejecutado en CPU con `0 MiB` VRAM) -> `DecisionPolicyEngine` -> `DecisionFallbackEngine` -> `ModelSelector`.
  - Persiste trazas detalladas en `routing_logs` (Alembic `0003` + `0004`).
  - **Benchmark real (`backend/tests/benchmarks/router/results_latest.json`, 210 ejemplos held-out en español):**
    - Modo A (Determinista): `87.62%` precisión de ruta (`p50 0.080 ms`).
    - Modo B (Laya CPU zero-shot puro): `43.81%` ruta, `33.33%` intent, `ECE 0.3614`, `p50 1,039.4 ms`.
    - Modo C (`qwen2.5:0.5b` Ollama): `6.19%` ruta.
    - Modo D (Full Hybrid): `87.14%` ruta, `78.10%` intent, `ECE 0.1395`, `p50 0.100 ms`, `p95 831.36 ms`.
  - Por ello `laya_experimental_mode=True` sigue activo por seguridad (ADR 006): las reglas deterministas cubren la mayoría de casos y Laya no toma control absoluto hasta calibrarse/fine-tunearse.

- **Scheduler, Context Manager y Task Manager:**
  - **Scheduler:** **NO implementado** (`PENDING Phase 4`). `CoreInferenceService` invoca directamente al adaptador sin colas por prioridad ni control de concurrencia/VRAM en Redis (`max_concurrency` en YAML es solo informativo).
  - **Context Manager:** Existe únicamente `backend/app/core/router/context.py` (análisis de señales del historial inmediato de mensajes). No hay gestión avanzada de presupuesto de tokens/resumen multi-turno.
  - **Task Manager:** Inexistente como gestor de trabajos asíncronos (background jobs / Celery / ARQ / workers de documentos/video).

- **Adaptadores de inferencia (`OllamaAdapter`, `VLLMAdapter`, `AdapterManager`):**
  - `OllamaAdapter` (`ollama_adapter.py`): Probado en vivo contra Ollama (`qwen2.5:0.5b`).
  - `VLLMAdapter` (`vllm_adapter.py`): Cliente HTTPX para OpenAI-compatible `/v1/models`, `/v1/chat/completions` (REST + SSE streaming) y `/metrics`. **Solo validado mediante `MockTransport` en tests unitarios**; nunca contra un proceso `vllm serve` real.
  - Además, `vllm_adapter.py:76,79` declara `supports_embeddings=True` y `supports_kv_cache_metrics=True`, pero `InferenceAdapter` (`base.py:14-42`) carece de método `embed()` o scraping tipado de métricas, `list_models()` fija `tool_calling=False, vision=False` (`lines 185-186`), y `AdapterManager` (`factory.py:17`) instancia `VLLMAdapter(endpoint=endpoint)` **sin propagar `api_key`**.

- **Motores multimodales, RAG y Vector Store:**
  - Aunque `models.*.yaml` declara capacidades como `vision`, `embedding`, `audio_transcription` o `document_analysis`, y `pgvector` (`Vector(1024)` en `storage/models.py`) está instalado en PostgreSQL, **no existen** módulos ni endpoints implementados para visión multimodal activa (solo metadata en catálogo), STT/TTS de audio, FFmpeg video pipeline, parsing de documentos (Docling/PyMuPDF), ingesta/chunking RAG, búsqueda híbrida ni Web Engine (`Phases 5–8 = PENDING`).

- **Almacenamiento (PostgreSQL + pgvector, Redis, MinIO):**
  - 13 tablas ORM + extensión `vector` definidas en `storage/models.py` y migradas vía Alembic `0001`–`0004`.
  - Redis (`redis_client.py`): namespaces de colas definidos (`QueueNamespaces`), usado activamente para `rate_limit` y conteos de estado.
  - MinIO / LocalFS (`object_store.py`): `put_bytes`, `get_bytes`, `delete` implementados con fallback local opcional.

- **Autenticación, Sesiones, API Keys, Streaming y Observabilidad:**
  - Argon2 (`pwdlib`), JWT access/refresh con rotación en Redis/DB, API keys con prefijo `nira_sk_` y `AuditLog`.
  - Streaming SSE real (`/api/v1/chat/completions` con `stream=true`) con eventos tipados (`route`, `delta`, `done`, `error`).
  - Observabilidad real (`telemetry.py`) con sonda `nvidia-smi`, PostgreSQL, Redis, MinIO, Ollama y `ffmpeg`.

- **Frontend (`frontend/`) y Testing Console (`tools/testing_console/`):**
  - `frontend/` es un cascarón Next.js 15.2.4 en modo oscuro enfocado en System Health (`/`), Login y gestión básica de API keys (`/auth`). **No tiene interfaz de chat ni selector de modelos** todavía (`Phase 9`).
  - `tools/testing_console/pruebas.py` (Streamlit) es hoy la única UI funcional para chatear con `nira-auto` e inspeccionar decisiones de Laya/Router, pero depende de acceso HTTP directo al backend dev.

---

## 2. Auditoría de Integración (Flujo End-to-End Real)

Trazado exacto del recorrido de una solicitud real en el código actual:

| Paso | Flujo | Estado real observado | Evidencia / Brecha |
|---|---|---|---|
| 1 | Entrada por API Gateway (`/api/v1/chat/completions`) | **Real y conectado** | `routes/chat.py` + `RequestContextMiddleware` (`X-Request-ID`) |
| 2 | Identificación de usuario, rate limit y contexto | **Real con excepciones** | `dependencies.py` valida Bearer JWT o `X-API-Key` (`nira_sk_`); `rate_limit.py` aplica en Redis. Brecha: `ApiKey.scopes` no se verifica y `/auth/{register,login,refresh}` no tienen rate limit. |
| 3 | Router identifica intención, modalidad y señales | **Real y conectado** | `NiraRouterService` -> `context.py` + `classifier.py` |
| 4 | Decision Engine (Laya) determina ruta/política | **Real y conectado** | `DecisionEngineService` -> `LayaDecisionAdapter` (CPU) + `PolicyEngine` + `FallbackEngine`. En español opera bajo `laya_experimental_mode=True`. |
| 5 | Model Registry entrega modelos elegibles | **Real con fragilidad** | `ModelSelector` consulta modelos `enabled & runtime_available` en PG. Fragilidad: `seed_from_active_profile` no actualiza endpoints modificados en filas preexistentes. |
| 6 | Scheduler selecciona ejecución y controla VRAM/colas | **Ausente / Saltado** | `CoreInferenceService` llama directo al adaptador sin scheduler, cola ni semáforo de concurrencia (`Phase 4 PENDING`). |
| 7 | Inference Adapter ejecuta la inferencia | **Parcial (Ollama sí / vLLM mock)** | `OllamaAdapter` verificado en vivo; `VLLMAdapter` solo probado contra `MockTransport`. |
| 8 | Respuesta streaming SSE y persistencia | **Incompleto en streaming** | **Bug crítico:** `chat_completion` (`inference_service.py:243-277`) guarda `Message` (user + assistant) en PostgreSQL y llama `_record_execution_audit`, mientras que `chat_stream` (`lines 279-358`) **no guarda mensajes ni registra `AuditLog`**. |
| 9 | Métricas, logs y auditoría | **Parcial** | `RoutingLog` sí persiste tanto en REST como en streaming; `telemetry.py` siempre reporta `degraded` si Ollama no responde (`lines 331-342`), aunque `vLLM` esté activo en producción. |

---

## 3. Auditoría Específica para el Servidor 2× NVIDIA H200 (141 GB c/u)

### 3.1 Topología y cálculo real de memoria en `backend/config/models.production.h200.yaml`

El archivo `backend/config/models.production.h200.yaml` (perfil `prod-h200-dual`) declara 2× H200 de `141.0 GB` cada una (`282 GB` totales, `nvlink_interconnect: true`, `unified_memory_assumed: false`), pero **su aritmética de memoria es inválida y causará OOM inmediato o fallo al iniciar vLLM**:

| Worker / Modelo | Model ID | Cuantización | GPUs | VRAM declarada | `gpu_memory_utilization` | Problema exacto |
|---|---|---|---|---|---|---|
| `nira-prime` | `Qwen/Qwen2.5-72B-Instruct` | `BF16` | `[0, 1]` (`TP=2`) | `size: 145 GB` / `est: 180 GB` (~90 GB/GPU) | `0.65` (~91.65 GB/GPU) | Ocupa ~64% de **ambas** GPUs por sí solo. |
| `nira-code` | `Qwen/Qwen2.5-Coder-32B-Instruct` | `BF16` | `[0]` (`TP=1`) | `size: 65 GB` / `est: 78 GB` | `0.30` (~42.30 GB en GPU 0) | **Fallo seguro:** pesos BF16 (65 GB) > presupuesto `0.30` (42.3 GB). Además `90 + 78 = 168 GB > 141 GB` en GPU 0 (y `0.65 + 0.30 = 0.95`, dejando apenas ~7 GB libres en GPU 0). |
| `nira-vision` | `Qwen/Qwen2.5-VL-32B-Instruct` | `BF16` | `[1]` (`TP=1`) | `size: 66 GB` / `est: 80 GB` | `0.30` (~42.30 GB en GPU 1) | **Fallo seguro:** pesos BF16 (66 GB) > presupuesto `0.30` (42.3 GB). Además `90 + 80 = 170 GB > 141 GB` en GPU 1. |

**Corrección matemática obligatoria antes de arrancar en H200:**
- En H200 (arquitectura Hopper con soporte nativo **FP8**), `Qwen2.5-72B-Instruct` en **FP8** ocupa ~`73 GB` de pesos (~`36.5 GB/GPU` en TP=2), dejando margen real de ~`50–60 GB/GPU` para KV cache + `Qwen2.5-Coder-32B-Instruct` (FP8 ~`33 GB` en GPU 0) + `Qwen2.5-VL-32B-Instruct` (FP8 ~`34 GB` en GPU 1) dentro de `gpu_memory_utilization` coherentes (ej. `0.50` para `nira-prime` + `0.38` para `code`/`vision`, suma `0.88 <= 0.90`).
- Alternativamente, si se mantienen los 3 modelos en **BF16** puro para máxima fidelidad, **no caben los 3 simultáneamente en 282 GB** con KV cache holgado: habría que asignar 1 modelo 72B BF16 TP=2 dedicado (~145 GB pesos + KV) o reducir los secundarios / alternar perfiles.

### 3.2 Preparación real para vLLM + `NVLink` + `NIRA Prime`

- **Tensor Parallel & NVLink:** El servidor necesita NVIDIA Driver compatible con CUDA 12.x, **NVIDIA Fabric Manager** activo (obligatorio para NVLink/NVSwitch o comunicación P2P estable multi-GPU), `nvidia-container-toolkit` y contenedores vLLM con `--ipc=host` (o `--shm-size=16g+`) para NCCL `TP=2`. Ninguno de estos manifests existe aún en `infra/`.
- **Seguridad y resolución de endpoints vLLM:**
  - `VLLMAdapter` tiene soporte opcional de `api_key`, pero `AdapterManager` (`backend/app/inference/factory.py:17`) nunca la pasa (`"vllm": lambda endpoint: VLLMAdapter(endpoint=endpoint)`).
  - `registry/service.py` no resuelve `VLLM_PRIMARY_ENDPOINT` (solo `PRIME`, `CODE`, `VISION`) y no sincroniza `max_model_len` desde vLLM al hacer `check_health`.
- **Pesos y almacenamiento:** Sin volumen persistente `/root/.cache/huggingface` (o ruta dedicada NVMe), cada recreación del contenedor vLLM descargará cientos de GB nuevamente. Falta definir token `HF_TOKEN` / política de pre-descarga.
- **Laya en servidor H200:** Dado que Laya corre en CPU (`0 MiB` VRAM, `+1.57 GB` RAM en laptop), en el servidor H200 conviene **mantener Laya en CPU** (sin disputar VRAM a vLLM), pero debe incluirse el extra `[decision]` en el `Dockerfile` del backend (`RUN uv pip install ...`), porque **actualmente el `Dockerfile` no instala `laya`**.

---

## 4. Auditoría de Configuración y Portabilidad

| Aspecto | Estado actual | Impacto en migración a Linux + H200 |
|---|---|---|
| `backend/app/config/settings.py` | `env_file` (líneas 14–18) lee `.env.development` y `.env`, **no `.env.production`**. Sin validadores que impidan iniciar en `environment="production"` con secretos por defecto. | Si el contenedor carga un entorno sin sobreescribir todas las variables manualmente, puede arrancar con secretos inseguros o perfil dev. |
| `infra/docker-compose.yml` | Hardcodea `env_file: ../.env.development`, red `nira-dev-loopback`, puertos en `127.0.0.1` y `OLLAMA_BASE_URL=http://host.docker.internal:11434`. No define servicios vLLM ni reservas `deploy.resources.reservations.devices` GPU. | **Inservible directamente en H200**; se requiere `infra/docker-compose.production.yml` dedicado. |
| `backend/Dockerfile` | Usa `python:3.12-slim`, instala `uv`, ejecuta `uv pip install --no-cache -r pyproject.toml` (omite `[decision]`/`laya`), no corre `alembic upgrade head` antes de `uvicorn`, y no define `HEALTHCHECK`. | **P0:** Sin `[decision]`, el backend en contenedor falla al habilitar Laya; sin `alembic upgrade head`, un despliegue limpio arranca contra una base vacía. |
| `frontend/Dockerfile` | Multi-stage Node 22 Alpine standalone (`server.js`), sin `HEALTHCHECK`. Requiere `NEXT_PUBLIC_API_BASE_URL` coherente en build-time/runtime según proxy inverso. | Funcional como shell tras añadir `HEALTHCHECK` y reverse proxy (Nginx/Traefik/Caddy). |
| Rutas Linux vs Windows | Búsqueda de código confirmó **cero rutas `C:\` o `Users\` hardcodeadas** en `backend/app/` o `frontend/src/`. `telemetry.py` usa `which("nvidia-smi")` y `which("ffmpeg")`. | Buena portabilidad de código Python/TS. |
| Repositorio Git | `git status --short` muestra que todo el repositorio está **untracked (0 commits en `main`)**. | **Riesgo operativo:** No hay tag, rama ni historial para hacer rollback limpio en el servidor. |

---

## 5. Auditoría de Seguridad Previa al Servidor

| Severidad | Hallazgo exacto (archivo y líneas) | Riesgo en servidor expuesto |
|---|---|---|
| **P1-Alto** | **`backend/app/gateway/routes/auth.py:88-89`:** `/api/v1/auth/register` abierto asigna automáticamente `role = "admin"` al primer usuario registrado (`user_count == 0`). | Quien llegue primero tras iniciar DB vacía obtiene privilegios de administrador. En producción debe existir bootstrap admin explícito o deshabilitar registro público sin invitación. |
| **P1-Alto** | **`backend/app/gateway/routes/auth.py:74-195`:** `/register`, `/login` y `/refresh` **no llaman a `enforce_rate_limit`** (solo `/logout`, `/me` y `/api-keys` lo usan). | Exposición a brute-force de contraseñas y credential stuffing en IP/dominio público. |
| **P1-Alto** | **`backend/app/gateway/routes/system.py:9-21`:** `/api/v1/system/health` y `/api/v1/system/queues` carecen de autenticación (`Depends(...)`) y devuelven inventario GPU, dialecto/pgvector, endpoint/bucket MinIO, binarios locales y profundidades de colas Redis. | Fuga de reconocimiento de infraestructura interna a cualquier usuario anónimo (debe separarse un `/healthz` mínimo de un `/system/health` autenticado para admin). |
| **P0-Crítico** | **`backend/app/config/settings.py:34,43,47,52`:** Valores por defecto inseguros (`dev-only-insecure-secret-...`, credenciales dev PG/MinIO) sin `model_validator` que aborte arranque cuando `environment == "production"`. | Despliegue accidental con JWT secret predecible o credenciales débiles. |
| **P1-Medio** | **`backend/app/gateway/auth/dependencies.py:93,128`:** `ApiKey.scopes` se copia a `AuthActor`, pero ninguna ruta verifica los scopes. | Una API key con scope limitado conserva acceso completo de usuario. |
| **P1-Medio** | **`backend/app/gateway/routes/chat.py:156-158`:** Captura excepciones genéricas y expone `str(exc)` crudo en el evento SSE `InternalStreamError`. | Posible fuga de stack strings/URLs internas en fallos de red o backend hacia clientes. |
| **P1-Medio** | **`backend/app/main.py:82-83`:** `/api/v1/docs` y `/api/v1/openapi.json` siempre activos sin filtrar por `environment`. | Exposición pública de todo el esquema API en producción. |
| **P2-Medio** | **`backend/app/storage/object_store.py:131-134`:** `LocalFilesystemObjectStore.delete()` carece de la validación de path traversal (`self.base_dir.resolve() not in target.parents`) que sí tienen `put_bytes` y `get_bytes`. | Riesgo si `object_store_backend=local` recibiera keys no sanitizadas. |
| **P1-Medio** | **`backend/app/inference/factory.py:17`:** `AdapterManager` no inyecta `VLLM_API_KEY` al instanciar `VLLMAdapter`. | Los endpoints vLLM tendrían que correr sin token o fallarían con `401` si se protegen con `--api-key`. |
| **P1-Red** | **`infra/docker-compose.yml` + falta de TLS/Reverse Proxy:** Sin Nginx/Caddy/Traefik delante de backend/frontend ni red aislada para puertos vLLM. | Exposición en claro HTTP/8000 y/o puertos vLLM accesibles desde LAN/Internet si no se enlazan a red interna Docker. |

---

## 6. Auditoría de Capacidades Multimodales y Agentes

Clasificación estricta basada en evidencia real del repositorio (sin inferir módulos por nombres en YAML):

| Capacidad / Componente | Clasificación exacta | Evidencia verificada |
|---|---|---|
| API Gateway, Auth JWT/Argon2, API Keys (`nira_sk_`), Audit Logs | **Implementado y verificado** | Tests unitarios + PG/Redis/MinIO live verificados; brechas P1 de seguridad documentadas en §5. |
| PostgreSQL 16 + `pgvector` + Alembic (`0001`–`0004`) + Redis + MinIO | **Implementado y verificado** | 13 tablas ORM + migraciones reales; verificado en vivo en Phase 1–3 (`2026-12-04`; Docker apagado en la auditoría actual). |
| Observabilidad (`/api/v1/system/health`, `nvidia-smi` parser) | **Implementado y verificado** *(con bug en modo vLLM)* | Sonda GPU RTX 5050 y probes locales verificados; falla en producción al exigir Ollama sano (`telemetry.py:331-342`). |
| Chat Completions REST + Streaming SSE + `OllamaAdapter` | **Implementado y verificado** | Probado en vivo con Ollama `qwen2.5:0.5b` (`1 passed in 4.13s`); streaming carece de persistencia `Message`/`AuditLog`. |
| NIRA Router Híbrido + Laya Decision Engine (`laya-multilingual` CPU) | **Implementado y verificado** | Test real CPU (`1 passed`) + benchmark español de 210 ejemplos (`87.14%` ruta en híbrido; `laya_experimental_mode=True`). |
| Testing Console Streamlit (`tools/testing_console/pruebas.py`) | **Implementado y verificado** | `4 passed` en pytest + Chrome E2E previo; herramienta solo dev. |
| `VLLMAdapter` (HTTP REST + SSE + `/metrics`) | **Implementado pero sin validar en vivo** | Solo probado con `MockTransport`; faltan pruebas reales contra `vllm serve` en H200 + falta `api_key` en `AdapterManager`. |
| Perfiles productivos `models.production.h200.yaml` | **Parcial o placeholder** *(con error P0 de VRAM)* | Archivo existe, pero su asignación BF16/`gpu_memory_utilization` falla aritméticamente en 2× H200. |
| Frontend Next.js (`frontend/`) | **Parcial o placeholder** | Solo `/` (System Console) y `/auth` compilan y corren (`lint`/`tsc`/`build` exit `0`); falta interfaz Chat, modelos, upload multimodal y Admin (`Phase 9`). |
| `Context Manager` | **Parcial o placeholder** | Solo heurística de señales en `core/router/context.py`; sin compresión/gestión de ventana de contexto ni memoria larga. |
| `NIRA Scheduler` (residency VRAM/KV, colas prioritarias) | **Pendiente** | Fase 4 (`PENDING`); `CoreInferenceService` no encola ni limita concurrencia. |
| `NIRA Prime` (planificador local + Docker Code Sandbox) | **Pendiente** | Fase 5 (`PENDING`); solo existe alias de modelo `nira-prime`. |
| `NIRA Web Engine` (búsqueda / navegación / extracción SSRF-safe) | **Pendiente** | Fase 6 (`PENDING`); cero módulos creados. |
| Motores de Visión, Audio (STT/TTS), Video (FFmpeg pipeline) | **Pendiente** | Fase 7 (`PENDING`); solo `ffmpeg` verificado en sistema/Dockerfile y tags en YAML. |
| Motores de Documentos, RAG, Embeddings runtime y Document Factory | **Pendiente** | Fases 7–8 (`PENDING`); existe tabla/extensión `pgvector` en DB, sin pipelines de chunking/embed/generación PDF-DOCX-XLSX. |
| Infraestructura Docker Producción H200 (`docker-compose.production.yml` + reverse proxy) | **Pendiente** | Fase 10 (`PENDING`); bloqueador P0 para el despliegue. |
| Descarga de pesos pesados (>8 GB) o entrenamiento de modelos en laptop | **Fuera de alcance para migración inicial** | Prohibido/inviable en RTX 5050 8 GB; debe ejecutarse directamente en el servidor H200. |

---

## 7. Pruebas de Verificación Real Ejecutadas en Esta Auditoría

### 7.1 Ejecuciones actuales sobre el estado real del entorno (`2026-12-06`/`2026-12-07`)

| Componente / Suite | Comando ejecutado | Resultado exacto observado | Tipo de cobertura |
|---|---|---|---|
| Docker Daemon | `docker ps` | **Falló** (`open //./pipe/dockerDesktopLinuxEngine`: Docker Desktop apagado en laptop durante la auditoría) | Real / Infra offline |
| Ollama Host | `GET http://127.0.0.1:11434/api/tags` | **Online (`22` modelos locales)** | Real |
| Docker Compose YAML | `docker compose -f infra/docker-compose.yml --env-file .env.development config --quiet` | **Exit `0`** | Validación estática |
| Backend Lint | `backend/`: `uv run ruff check .` | **`All checks passed!` (`exit 0`)** | Estática |
| Backend Default Suite | `backend/`: `uv run pytest -v` | **`43 passed, 5 skipped`** (unit + `MockTransport` + mocks de Laya/DB; los 5 tests live se saltaron por falta de flags / Docker apagado) | Unit + Mocked |
| Backend Laya Live (CPU) | `$env:RUN_LAYA_TESTS="1"; uv run pytest tests/integration/test_phase3_laya_live.py -v` | **`1 passed`** (inferencia CPU real sobre `convaiinnovations/laya-multilingual`; sub-tests DB/Ollama omitidos por env vars) | Real (CPU local) |
| Backend Ollama Live | `$env:RUN_OLLAMA_TESTS="1"; uv run pytest tests/integration/test_phase2_ollama_live.py -k test_ollama_adapter_live_tiny_model -v` | **`1 passed in 4.13s`** (inferencia real `qwen2.5:0.5b` en Ollama local; 1 test deseleccionado `-k`) | Real (Ollama local) |
| Console Lint & Tests | `tools/testing_console/`: `uv run ruff check .` y `uv run pytest -v` | **Ruff `All checks passed!`; `4 passed in 0.34s`** | Estática + Unit HTTP mocks |
| Frontend Checks & Build | `frontend/`: `npm run lint`, `npx tsc --noEmit`, `npm run build` | **Todos `exit 0`** (Next.js 15.2.4 standalone; rutas `/`, `/_not-found`, `/auth`) | Estática + Build |
| Integridad Legacy & Rutas | `git diff -- legacy/` + scan `Select-String` | **`git diff` vacío**; cero rutas Windows hardcodeadas en código app | Verificación estática |

> **Nota de referencia histórica:** Según `docs/phase-tracker.md`, el `2026-12-04` (con Docker Desktop encendido) la suite completa `RUN_INFRA_TESTS=1 RUN_OLLAMA_TESTS=1 RUN_LAYA_TESTS=1 uv run pytest -v` alcanzó **48 passed, 0 failed, 0 skipped** contra PostgreSQL, Redis y MinIO en contenedores. Ese estado live no pudo re-ejecutarse en esta auditoría por estar Docker Desktop apagado en el equipo local.

---

## 8. Diagnóstico Final Priorizado

### Qué SÍ está listo para migrar ya (tras ajustes mínimos)
- Esqueleto FastAPI modular (`/api/v1/*`), autenticación Argon2/JWT/API keys, Alembic `0001`–`0004` + `pgvector`, Redis client, MinIO object store, NIRA Router + Laya CPU (`0 MiB` VRAM), Model Registry (lógica principal), Testing Console Streamlit y arquitectura de contratos.

### Qué NO está listo y bloquea o arriesga la migración (`P0` y `P1`)
- **P0-1:** `models.production.h200.yaml` tiene asignación VRAM/BF16 incompatible con 2× H200 (provoca OOM / rechazo de `gpu_memory_utilization`).
- **P0-2:** Falta `infra/docker-compose.production.yml` (y servicios `vllm` GPU con NVLink/`--ipc=host`/caché HF + reverse proxy).
- **P0-3:** `settings.py` no carga `.env.production` y permite arrancar en producción con secretos dev por defecto.
- **P0-4:** `backend/Dockerfile` no instala el extra `[decision]` (`laya`), no corre `alembic upgrade head` al arrancar y carece de `HEALTHCHECK`.
- **P0-5:** `telemetry.py` marca `overall = "degraded"` si Ollama no responde (aunque producción use exclusivamente vLLM) y muestra `dev_model_profile` en `/system/health`.
- **P1-1 a P1-6:** Ver detalle en [MIGRATION_BLOCKERS.md](MIGRATION_BLOCKERS.md) (`VLLMAdapter` sin token/test vivo, brechas de seguridad en `/register`/`/system/health`/rate limit/SSE, `chat_stream` sin persistir `Message`/`AuditLog`, falta de Scheduler/límites de concurrencia, frontend sin UI de Chat, repo Git con 0 commits).

### Qué conviene dejar conscientemente para después de migrar al H200 (`P2` y `P3`)
- **P2 (Semanas 1–2 en servidor H200):** Validar en vivo modelos grandes FP8/BF16 en vLLM, implementar **Fase 4 (NIRA Scheduler + Redis queues)**, calibrar/fine-tunear Laya con trazas reales en español para bajar `ECE` de `0.1395` a `< 0.05`, y completar UI de Chat y modelos en Next.js (**Fase 9**).
- **P3 (Post-estabilización en H200):** **Fase 5** (NIRA Prime agéntico + Docker Code Sandbox), **Fase 6** (Web Engine SSRF-safe), **Fase 7** (Motores Vision/Audio/Video/Docling+RAG) y **Fase 8** (Document Factory).
