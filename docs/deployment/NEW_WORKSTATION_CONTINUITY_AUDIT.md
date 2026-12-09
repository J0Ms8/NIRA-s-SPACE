# NIRA SPACE — New Workstation Continuity Audit

- **Fecha:** 2026-12-09
- **Entorno auditado:** Nueva estación de trabajo local Windows + NVIDIA GeForce RTX 5080 Laptop GPU (16,303 MiB VRAM) + Ollama nativo + Docker Desktop
- **Alcance:** Auditoría de continuidad y preparación (sin modificaciones de código, sin cambios en la base `nira_space`, sin descarga de modelos ni conexión al servidor H200)

---

## 1. Rama y HEAD

- **Rama actual:** `main` (con seguimiento `origin/main`)
- **Commit HEAD:** `62c355976b845cb76bf7c5e45fed0c271f348220`
- **Últimos 5 commits observados:**
  - `62c3559` — `feat(intelligence): request analysis, routing feedback, model discovery UI, rtx5080 profile & shadow eval`
  - `2dc41be` — `chore(v1): defer video modality & align resident H200 Launch v1 profile`
  - `69ca0d5` — `feat(wave1): production readiness, multimodal runtime foundation & H200 architecture`
  - `325c765` — `feat(frontend): relocate model selector to composer and apply NIRA SPACE brand identity`
  - `98be54c` — `test(e2e): add post-B1 E2E integration suite, fixes, and audit`

---

## 2. Estado Git

- **Working tree de archivos trackeados:** Limpio (`git diff --stat` y `git diff --cached --stat` vacíos).
- **Archivos sin trackear (`??`):**
  - `prueba.py` (34,336 bytes): script runner local de desarrollo e integración (`NIRA SPACE — Local Development & Integration Test Runner`). Debe conservarse intacto.
- **Archivos ignorados relevantes (`!!`):**
  - `.env.development` (2,078 bytes): configuración local activa consumida por `infra/docker-compose.yml` y `backend/app/config/settings.py`.
  - `tmp/` (incluye `tmp/prueba_runner_state.json`).
- **Verificación de `legacy/main.py`:** Intacto en commit `9f737b9` (`chore: initial baseline snapshot before pre-H200 remediation`), 30,324 bytes.
- **Cambios locales en riesgo de pérdida:** Ninguno en archivos trackeados; `prueba.py` y `.env.development` deben preservarse sin ejecutar `git clean` ni `git reset`.

---

## 3. Diferencias respecto a la documentación disponible

### 3.1 Existencia de documentos referenciados

| Documento consultado | Estado en el repositorio | Observaciones |
|---|---|---|
| `V1_MULTIMODAL_SCOPE.md` | **Existe** (`docs/remediation/V1_MULTIMODAL_SCOPE.md`) | Vigente: texto, visión (Qwen), generación de imagen (async), audio (ASR/TTS); vídeo aplazado. |
| `V1_RESIDENT_GPU_CAPACITY.md` | **Existe** (`docs/remediation/V1_RESIDENT_GPU_CAPACITY.md`) | Vigente: dos H200 independientes de 141 GB, sin asumir NVLink. |
| `V1_RUNTIME_DEPLOYMENT_PLAN.md` | **Existe** (`docs/remediation/V1_RUNTIME_DEPLOYMENT_PLAN.md`) | Vigente: despliegue híbrido y separación de runtimes. |
| `V1_ACCEPTANCE_TEST_MATRIX.md` | **Existe** (`docs/remediation/V1_ACCEPTANCE_TEST_MATRIX.md`) | Vigente. |
| `V1_REMAINING_BLOCKERS.md` | **Existe** (`docs/remediation/V1_REMAINING_BLOCKERS.md`) | Vigente. |
| `PRE_H200_MASTER_READINESS_REPORT.md` | **No existe** | No figura en `docs/` ni en la raíz. |
| `MVP_CLOSURE_AUDIT.md` | **No existe con ese nombre** | Equivalentes históricos más cercanos: `docs/FINAL_GATE_REMEDIATION_REPORT.md` y `docs/deployment/FINAL_MVP_HANDOFF.md`. |
| `H200_MVP_HANDOFF.md` | **No existe con ese nombre** | Existe `docs/deployment/FINAL_MVP_HANDOFF.md` y `docs/H200_MODEL_DEPLOYMENT_PLAN.md`. |
| `MANUAL_MODEL_CAPABILITY_GOVERNANCE.md` | **Faltaba** (creado en esta auditoría) | Antes solo existía `docs/CAPABILITY_MATCHING_DESIGN.md` con una propuesta anterior de 17 categorías. |
| `CAPABILITY_MATCHING_RULES.md` | **Faltaba** (creado en esta auditoría) | Idem. |
| `ROUTING_CLASSIFICATION_TESTS.md` | **Faltaba** (creado en esta auditoría) | Idem. |

### 3.2 Desalineaciones detectadas frente a la documentación

1. **Rama en cabeceras documentales:** `docs/deployment/LOCAL_ENVIRONMENT_DEPENDENCIES.md`, `docs/deployment/LOCAL_GPU_SETUP.md`, `docs/intelligence/REQUEST_ANALYSIS_AND_ROUTING_EXPLAINABILITY.md`, `docs/intelligence/ROUTING_FEEDBACK_GOVERNANCE.md` y `docs/intelligence/RUNTIME_MODEL_DISCOVERY.md` declaran `Rama: feature/local-intelligence-governance-upgrade`, pero ese trabajo ya fue integrado a `main` en el commit `62c3559`.
2. **Perfil local en `.env.development` vs hardware RTX 5080:** Aunque `backend/config/models.rtx5080.yaml` (perfil `dev-rtx5080`) y `Settings.dev_model_profile` ya soportan `dev-rtx5080`, el archivo `.env.development` activo sigue configurado con `DEV_MODEL_PROFILE=dev-minimal` y `LOCAL_GPU_MAX_VRAM_GB=8.0` (heredado de laptop RTX 5050). Asimismo, el comentario en la línea 8 de `infra/docker-compose.yml` aún menciona RTX 5050.
3. **Modelos del perfil `dev-rtx5080` vs Ollama instalado:** `backend/config/models.rtx5080.yaml` define `qwen3:14b`, `qwen2.5:0.5b`, `llava:7b` y `mxbai-embed-large:latest`, ninguno de los cuales está instalado actualmente en el Ollama local (que tiene `llama3.1:8b`, `gemma3:1b`, `embeddinggemma:latest` y `gpt-oss:20b`).
4. **Brecha entre `docs/CAPABILITY_MATCHING_DESIGN.md` y el código real:** Dicho diseño proponía 17 categorías de capacidad, una tabla `model_capability_assessments` y un módulo `backend/app/core/router/matcher.py`; en el código actual no existe ninguno de los dos, y la lista `ModelRecordORM.capabilities` sigue siendo un arreglo JSON/JSONB plano de strings sin procedencia ni estado tri-estado.

---

## 4. Arquitectura realmente presente

La plataforma está implementada y ejecutándose localmente mediante Docker Compose (`infra/docker-compose.yml`, proyecto `nira-space-dev`):

- **FastAPI Backend (`backend/app/`):**
  - Entrada principal en `backend/app/main.py` y configuración en `backend/app/config/settings.py` y `backend/app/config/model_profiles.py`.
  - **Gateway REST/SSE (`backend/app/gateway/routes/`):** `auth.py`, `admin_users.py`, `chat.py`, `conversations.py`, `embeddings.py`, `feedback.py`, `files.py`, `models.py`, `router.py`, `shadow.py`, `system.py`, `tasks.py`, `usage.py`.
  - **Model Registry y Gobernanza (`backend/app/core/registry/`):** `service.py`, `schemas.py`, `discovery.py`, `onboarding.py`.
  - **Router y Decision Engine (`backend/app/core/router/` y `backend/app/core/decision/`):** `NiraRouterService` (`router/service.py`), `ModelSelector` (`router/selector.py`), `DeterministicClassifier` / `HybridClassifier` (`router/classifier.py`), `ConversationContextAnalyzer` (`router/context.py`), `feedback.py`, `shadow.py`, `DecisionService` (`decision/service.py`), `LayaDecisionAdapter` (`decision/laya_adapter.py`), `DecisionPolicyEngine` (`decision/policy_engine.py`), `DecisionFallbackEngine` (`decision/fallback.py`), `taxonomy.py`.
  - **Adaptadores de Inferencia (`backend/app/inference/`):** `OllamaAdapter` (`ollama_adapter.py`), `VLLMAdapter` (`vllm_adapter.py`), `TEIAdapter` (`tei_adapter.py`), `RerankAdapter` (`rerank_adapter.py`), `AdapterManager` (`factory.py`) y adaptadores multimedia en `backend/app/inference/media/` (`diffusers_adapter.py`, `audio_adapter.py`, `wan_adapter.py`).
  - **Context Manager, RAG, Tasks y Metering:** `backend/app/core/context/` (`manager.py`, `conversations.py`, `artifacts.py`), `backend/app/core/rag/service.py`, `backend/app/core/tasks/` (`service.py`, `worker.py`), `backend/app/core/metering/service.py`.
- **Next.js Frontend (`frontend/src/`):**
  - Next.js `15.2.4`, React `19.0.0`, Tailwind CSS v4.
  - Chat y explicabilidad: `frontend/src/components/chat/ChatWorkspace.tsx`, `ComposerModelSelector.tsx`, `RoutingDecisionPanel.tsx`.
  - Administración y Gobernanza: `frontend/src/app/admin/models/page.tsx`, `admin/operations/page.tsx`, `admin/system/page.tsx`, `admin/users/page.tsx`.
- **Persistencia y Servicios Locales:**
  - PostgreSQL (`pgvector/pgvector:pg16`, contenedor `nira-postgres`, puerto `127.0.0.1:5433->5432`) en revisión Alembic `0009_routing_feedback` (HEAD de `backend/alembic/versions/`).
  - Redis (`redis:7-alpine`, contenedor `nira-redis`, puerto `127.0.0.1:6379`).
  - MinIO (`cgr.dev/chainguard/minio:latest`, contenedor `nira-minio`, puertos `127.0.0.1:9000-9001`).
  - Consola de pruebas adicional en `tools/testing_console/` (Streamlit).

---

## 5. Funcionalidades implementadas

- **Ciclo de vida y gobernanza base de modelos:** `ModelRecordORM` (`backend/app/storage/models.py`) y `is_model_governance_routable` (`backend/app/core/registry/service.py`) exigen `enabled=True`, `download_status="downloaded"`, `validation_status="validated"`, `availability_status="available"`, `runtime_available=True`, `health_status="healthy"`, `endpoint` no vacío, `runtime_model_id` no vacío y `max_concurrency >= 1`.
- **Descubrimiento en runtime (Ollama / vLLM):** `RuntimeModelDiscoveryProvider` (`backend/app/core/registry/discovery.py`) consulta `list_models()` (`/api/tags` en Ollama, `/v1/models` en vLLM) y enriquece Ollama con `/api/show`. Endpoints `POST /api/v1/models/discover` y `POST /api/v1/models/discover/onboard` (`backend/app/gateway/routes/models.py`) y UI en `frontend/src/app/admin/models/page.tsx` permiten incorporar modelos sin habilitarlos ni hacerlos routables automáticamente.
- **Decision Engine Laya System 1:** `laya` está instalado en el contenedor `nira-backend` (`laya: True`). `DecisionService` ejecuta evaluación Stage 1/Stage 2 con fallback determinista (`DecisionFallbackEngine`).
- **Request Analysis & Selection Rationale ("Why this model"):** `RoutingDecision` incluye `request_analysis` (`RequestAnalysisDetail`) y `selection_rationale` (`SelectionRationale`). `RoutingDecisionPanel.tsx` renderiza secciones `A1 · Request Analysis` y `A2 · Selection Rationale`.
- **Routing Feedback:** Tabla `routing_feedback` (migración `0009_routing_feedback`), servicio `backend/app/core/router/feedback.py`, rutas en `backend/app/gateway/routes/feedback.py` y formulario en `RoutingDecisionPanel.tsx`. Persiste reportes en estado `pending` con las 6 categorías solicitadas sin modificar pesos ni reglas automáticamente.
- **Shadow Evaluation y Async Tasks:** `backend/app/core/router/shadow.py`, `backend/app/gateway/routes/shadow.py`, `backend/app/core/tasks/service.py` y `worker.py` (separando generación de imagen/media asíncrona y colas).

---

## 6. Funcionalidades incompletas o pendientes

1. **Capacidades manuales en Model Governance (tri-estado + procedencia):** No existe esquema para almacenar `supported` / `unsupported` / `unknown` por capacidad en el vocabulario canónico de 18 capacidades ni metadatos de procedencia (`manual`, `declared`, `inferred`, `benchmark_verified`, `source`, `confidence`, `updated_by`, `updated_at`, `notes`). La UI `/admin/models` no tiene sección `Capability Configuration`.
2. **Capability Matcher dedicado:** No existe `CapabilityMatcher` ni separación entre capacidades confirmadas manualmente (`manual`), declaradas/inferidas y verificadas por benchmark. `ModelSelector` sigue filtrando por coincidencia simple de strings en `ModelRecordORM.capabilities` y ordenando por `(pref_matches, agent_bonus, -estimated_vram_gb, priority)`.
3. **Clasificación de solicitudes matemáticas en español / inglés:** Reproducido directamente en `nira-backend` que `"Necesito resolver estas ecuaciones diferenciales"` se clasifica como `general_chat` con `capabilities={'language': 0.7}`.
4. **Enriquecimiento de `Why this model` (A2):** Aunque existe A1 y A2, A2 aún no expone la procedencia individual de cada capacidad del modelo seleccionado (`manual` vs `declared` vs `inferred` vs `benchmark_verified`) ni separa explícitamente capacidades soportadas vs desconocidas.
5. **Validación completa de tools / engines separados en Request Analysis:** `_build_request_analysis` usa `code_or_tools` y `function_calling` genéricos, sin mapear aún al conjunto explícito de engines (`language`, `vision`, `image_generation`, `asr`, `tts`, `embeddings`, `reranking`, `code_execution`) y tools (`python`, `web_search`, etc.).
6. **Portabilidad y entorno de tests en host Windows:** El host Windows no tiene `uv`, `node` ni `npm` en PATH ni `backend/.venv`, y el contenedor `nira-backend` se construye con `--no-dev` (sin `pytest`), impidiendo ejecutar la suite `pytest` directamente hasta configurar el entorno local.

---

## 7. Modelos realmente descubiertos

Consultados en vivo contra Ollama (`http://localhost:11434/api/tags` y `POST /api/show`) y contrastados con la tabla `models` de PostgreSQL (`nira_space`, consulta de solo lectura):

| Runtime Model ID | Familia | Parámetros | Tamaño disco | Cuantización | Contexto | Embedding dim | Capabilities Ollama (`/api/show`) | Estado en NIRA BD (`models`) |
|---|---|---|---|---|---|---|---|---|
| `llama3.1:8b` | `llama` | `8.0B` (`8,030,261,312`) | `4.92 GB` (`4,920,753,328 B`) | `Q4_K_M` | `131,072` | `4096` | `completion`, `tools` | Registrado (`llama3-1-8b`): `enabled=t`, `downloaded`, `validated`, `available`, `runtime_available=t`, `healthy`, caps `["chat","streaming","text","tool_calling"]` |
| `gemma3:1b` | `gemma3` | `999.89M` (`999,885,952`) | `0.82 GB` (`815,319,791 B`) | `Q4_K_M` | `32,768` | `1152` | `completion` | Registrado (`gemma3-1b`): `enabled=t`, `downloaded`, `validated`, `available`, `runtime_available=t`, `healthy`, caps `["chat","streaming","text"]` |
| `embeddinggemma:latest` (parent `embeddinggemma:300m-bf16`) | `gemma3` | `307.58M` (`307,581,696`) | `0.62 GB` (`621,875,917 B`) | `BF16` | `2,048` | `768` | `embedding` | **No registrado** en `models` |
| `gpt-oss:20b` | `gptoss` | `20.9B` (`20,914,757,184`) | `13.79 GB` (`13,793,441,244 B`) | `MXFP4` | `131,072` | `2880` | `completion`, `tools`, `thinking` | Registrado (`gpt-oss-20b`): `enabled=f`, `downloaded`, `unvalidated`, `catalogued`, `runtime_available=t`, `healthy`, caps `["chat","reasoning","streaming","text","tool_calling"]` |

**Registros adicionales existentes en PostgreSQL (`models`) sin modelo instalado en el Ollama local actual:**
- `nira-embed` (`mxbai-embed-large:latest`): `enabled=f`, `runtime_available=f`, `unavailable`
- `nira-general` (`qwen2.5:0.5b`): `enabled=f`, `runtime_available=f`, `unavailable`
- `nira-prime` (`granite4:350m`): `enabled=f`, `runtime_available=f`, `unavailable`

*(Nota de observación: ni `llama3-1-8b` ni `gemma3-1b` tienen configurada aún la capacidad `mathematics` ni procedencia administrativa; solo cuentan con tags básicos `chat`, `streaming`, `text`, `tool_calling`.)*

---

## 8. Estado de Ollama y vLLM

- **Ollama:** Instalado nativamente en Windows (`ollama version is 0.40.12`), respondiendo en `http://localhost:11434`. `ollama ps` muestra 0 modelos activos residentes en VRAM al momento de la auditoría. Desde Docker (`nira-backend`), la variable `OLLAMA_BASE_URL` apunta correctamente a `http://host.docker.internal:11434` con `extra_hosts: ["host.docker.internal:host-gateway"]`.
- **GPU Host:** `NVIDIA GeForce RTX 5080 Laptop GPU`, `16,303 MiB` totales, `14,443 MiB` libres, driver `617.42`.
- **vLLM:** Deshabilitado en entorno local (`VLLM_ENABLED=false`). No hay endpoints configurados para `VLLM_PRIME_ENDPOINT`, `VLLM_CODE_ENDPOINT` ni `VLLM_VISION_ENDPOINT`. No se ha intentado conexión alguna al servidor de producción H200.

---

## 9. Estado de Model Governance

- **Backend:** `ModelRegistryService` (`backend/app/core/registry/service.py`) gestiona registro, actualización, health checks, discovery e incorporación.
- **Frontend:** `frontend/src/app/admin/models/page.tsx` permite:
  - Disparar `Discover installed models` (con toggle `Include vLLM`).
  - Incorporar modelos no registrados (`onboardDiscoveredModel`) en estado no routable (`unvalidated` / `catalogued` / `enabled=false`).
  - Editar estados de ciclo de vida (`download_status`, `validation_status`, `availability_status`), `usage_mode` (`both`, `auto`, `manual`) y alternar `enabled`.
- **Riesgo de sobreescritura en el código actual:**
  1. `seed_from_active_profile()` (líneas 203–222 de `backend/app/core/registry/service.py`) sobrescribe `capabilities` e `inference_config` de modelos existentes cada vez que coincide el `id` del perfil activo.
  2. `check_health()` / `_merge_measured_capabilities()` (líneas 800–847) reemplaza/muta `row.capabilities` cuando `info.capabilities_source == "measured"`.
  Ambos comportamientos deberán proteger explícitamente las capacidades marcadas manualmente antes de activar capacidades manuales.

---

## 10. Estado de capacidades manuales

- **Estado actual:** **No implementado.**
- **Brechas específicas:**
  - `ModelRecordORM.capabilities` almacena únicamente una lista plana de strings (`list[str]`).
  - `ModelRegisterRequest` y `ModelUpdateRequest` (`backend/app/core/registry/schemas.py`) solo aceptan `capabilities: list[str]`.
  - No existe estructura tri-estado (`supported` / `unsupported` / `unknown`) ni vocabulario estandarizado de 18 capacidades (`general_language` .. `reranking`) ni metadatos de procedencia (`manual`, `declared`, `inferred`, `benchmark_verified`, `source`, `confidence`, `updated_by`, `updated_at`, `notes`).
  - En `/admin/models`, el modal/editor de gobernanza no permite editar capacidades individuales ni crear modelos con `Capability Configuration`.

---

## 11. Estado del Capability Matcher

- **Estado actual:** **Parcial / Solo `ModelSelector` básico.**
- `ModelSelector.select()` (`backend/app/core/router/selector.py`) valida `required_capabilities` e `input_modalities` vía `ModelRegistryService.evaluate_eligibility()` / `validate_capabilities()` contra `ModelCapabilities.from_list(row.capabilities)`.
- **Limitaciones frente a los requisitos:**
  - Trata cualquier capacidad ausente de forma uniforme (no distingue `unknown` de `unsupported`).
  - No pondera ni compara el perfil de capacidades ponderadas de la solicitud (`RequestAnalysisDetail.capabilities`) contra las capacidades del modelo ni su procedencia (`manual` vs `inferred` vs `benchmark_verified`).
  - No existe penalización/bloqueo explícito cuando una capacidad está marcada como `unsupported`.

---

## 12. Estado de Request Analysis

- **Estado actual:** **Implementado parcialmente; fallo confirmado en español para ecuaciones diferenciales.**
- **Verificación ejecutada en `nira-backend` (`DeterministicClassifier` + `_extract_laya_capability_scores`):**
  - `"Necesito resolver estas ecuaciones diferenciales"` -> `intent=general_chat`, `required_capabilities=['chat']`, `preferred_capabilities=[]`, `scores={'language': 0.7}`.
  - `"Resuelve esta ecuacion diferencial ordinaria"` -> `intent=math_reasoning`, `required_capabilities=['chat']`, `preferred_capabilities=['reasoning']`, `scores={'language': 0.7, 'mathematics': 0.9, 'reasoning': 0.85}`.
  - `"Calcula la integral de x^2"` -> `math_reasoning`, `scores={'language': 0.7, 'mathematics': 0.9, 'reasoning': 0.85}`.
  - `"Necesito ayuda con algebra lineal y matrices"` -> `math_reasoning`, `scores={'language': 0.7, 'mathematics': 0.9, 'reasoning': 0.85}`.
- **Causa raíz:** En `backend/app/core/router/classifier.py` (líneas 113–117), `_MATH_RE` exige palabras exactas en singular (`resuelve`, `ecuaci[oó]n`, `algebra` sin tilde) y no contempla formas infinitivas o plurales comunes como `resolver`, `ecuaciones`, `diferenciales`, `cálculo`, `álgebra`, `derivadas`, `integrales`, `ecuación diferencial`. Además, `DeterministicClassifier.classify()` no agrega `"mathematics"` a `preferred_capabilities` ni separa aún las 4 dimensiones objetivo (Modalidades, Capacidades del vocabulario canónico de 18, Engines y Tools).

---

## 13. Estado de Why this model

- **Estado actual:** **Implementado en versión base (A1 + A2)** en `RoutingDecisionPanel.tsx` y `selector.py`.
- **Qué ya muestra:**
  - **A1 · Request Analysis:** barras de intensidad por capacidad estimada, modalidades In → Out, engines requeridos, tools necesarios, versión del motor de decisión y latencia de decisión.
  - **A2 · Selection Rationale:** resumen textual, estado del runtime, fallback ocurrido (modelo original → fallback y motivo), chips de `Matched Verified Capabilities`, restricciones de hardware aplicadas y lista de `Rejected Candidates` con razón.
- **Qué falta:**
  - Mostrar en A2 la **procedencia exacta** de cada capacidad coincidente (`manual`, `declared`, `inferred`, `benchmark_verified`), distinguir capacidades confirmadas vs `unknown`, y asegurar que no se confunda una capacidad estimada de la solicitud con una capacidad verificada del modelo.

---

## 14. Estado del feedback

- **Estado actual:** **Implementado end-to-end (0 registros actuales en BD).**
- `RoutingFeedback` ORM (`0009_routing_feedback`), `backend/app/core/router/feedback.py`, `backend/app/gateway/routes/feedback.py` y el formulario inline en `RoutingDecisionPanel.tsx` soportan las 6 categorías requeridas (`incorrect_task_classification`, `incorrect_capability_requirements`, `wrong_engine`, `wrong_model`, `missing_tool`, `other`), idempotencia, persistencia en estado `pending` y revisión administrativa sin modificar automáticamente Laya ni el matcher.
- **Brecha menor:** El formulario de `RoutingDecisionPanel.tsx` permite sugerir `suggested_category` y `suggested_engine` (no expone input de `suggested_model_id` aunque el backend sí lo soporta), y falta verificar/completar vista de revisión admin en el frontend si se requiere gestionar la cola desde `/admin/operations`.

---

## 15. Dependencias y portabilidad

- **Backend (`backend/`):**
  - Fuente principal: `backend/pyproject.toml` (Python `>=3.12`, `hatchling`, extras `dev` y `decision` con `laya>=0.5.12`).
  - Lockfile: `backend/uv.lock` versionado.
  - Exports reproducibles: `backend/requirements.txt` (`uv export --frozen --no-dev --no-hashes --no-emit-project`) y `backend/requirements-dev.txt` (`uv export --frozen --extra dev --no-hashes --no-emit-project`). Sin versiones contradictorias detectadas.
  - `backend/Dockerfile`: instala desde `uv.lock` con `uv` usando wheel CPU-only de PyTorch (`https://download.pytorch.org/whl/cpu`) para Laya, sin asumir CUDA dentro del contenedor Docker.
- **Estado del host Windows actual:**
  - `python --version` -> `Python 3.12.10` (con `pytest 9.1.1` global, pero sin las dependencias del proyecto instaladas: la recolección de tests en host falla con `ModuleNotFoundError: No module named 'sqlalchemy'`).
  - `uv`, `node`, `npm`, `pnpm` -> **No encontrados en PATH** del host.
  - `backend/.venv` -> **No existe**.
  - Docker Desktop `29.10.1` / Compose `v5.8.1` -> **Operativo**, con los 5 servicios levantados y `nira-backend` / `nira-frontend` saludables (`/api/v1/system/live` responde `{"status":"ok","environment":"development"}`).

---

## 16. Riesgos y bloqueos

1. **Bloqueo de ejecución de pruebas locales (`pytest`):** Sin `uv` instalado en Windows ni `.venv` sincronizado (y sin `pytest` dentro de `nira-backend`), no es posible ejecutar actualmente la suite unitaria ni de router en esta estación.
2. **Riesgo de sobreescritura de gobernanza manual:** `seed_from_active_profile()` y `check_health()` mutan `ModelRecordORM.capabilities`; si no se protege la precedencia de `manual` antes de lanzar cambios, cualquier reinicio del backend borraría las configuraciones hechas por el admin.
3. **Presión de VRAM en `gpt-oss:20b`:** `gpt-oss:20b` ocupa `13.79 GB` en disco (`MXFP4`) frente a `14,443 MiB` (~`14.1 GB`) de VRAM libre reportados por `nvidia-smi` bajo Windows WDDM; cargarlo junto con cualquier otro modelo o con contexto largo provocará offload a RAM del host o error de memoria. Debe permanecer deshabilitado/no routable hasta validación controlada.
4. **Desalineación de perfil `.env.development`:** El archivo local mantiene `DEV_MODEL_PROFILE=dev-minimal` y `LOCAL_GPU_MAX_VRAM_GB=8.0`, bloqueando modelos >8 GB en `_validate_dev_constraints` hasta actualizar el `.env.development` local al perfil `dev-rtx5080` (`16.0 GB` max / `14.5 GB` usable).
5. **Ausencia de modelos de visión/audio locales instalados:** El Ollama actual solo tiene modelos de texto (`llama3.1:8b`, `gemma3:1b`, `gpt-oss:20b`) y embeddings (`embeddinggemma:latest`). No hay modelo local de visión ni ASR/TTS instalado aún.

---

## 17. Plan mínimo de implementación

### P0 — Prioridad Crítica
1. **Recuperación y estabilidad del entorno local RTX 5080:** Instalar/habilitar `uv` en Windows, sincronizar `backend/.venv` desde `uv.lock` (`--extra dev --extra decision`), verificar ejecución limpia de `pytest` existente y actualizar `.env.development` (sin tocar `models.production.h200.yaml` ni perfiles H200) para soportar `dev-rtx5080` (`LOCAL_GPU_MAX_VRAM_GB=16.0`) y alinear documentación de dependencias.
2. **Capacidades manuales en Model Governance:**
   - Migración Alembic `0010` para persistir mapa estructurado de capacidades (vocabulario canónico de 18 capacidades, estados `supported`/`unsupported`/`unknown`, procedencia `manual`/`declared`/`inferred`/`benchmark_verified`, `source`, `confidence`, `updated_by`, `updated_at`, `notes`).
   - Schemas Pydantic + endpoints `POST/PATCH /api/v1/models` (y protección ante `seed_from_active_profile` y `check_health`).
   - Sección `Capability Configuration` en creación/edición de modelos en `/admin/models`.
3. **Integración del Capability Matcher:**
   - Nuevo `backend/app/core/router/matcher.py` integrado con `ModelSelector` respetando gobernanza (`is_model_governance_routable`), VRAM, `unsupported` (rechazo duro), `unknown` (nunca asumido como `supported`), prioridad a evidencia declarada/verificada, sin selección solo por parámetros y con fallback determinista.
4. **Corrección de clasificación matemática y Request Analysis multidimensional:**
   - Corregir regex/reglas en `DeterministicClassifier` y `taxonomy.py` (ej. `"Necesito resolver estas ecuaciones diferenciales"`) y separar explícitamente Modalidades, Capacidades (vocabulario de 18), Engines y Tools en `RequestAnalysisDetail`.

### P1 — Prioridad Alta
5. **Descubrimiento Ollama/vLLM alineado al vocabulario tri-estado:** Al descubrir o incorporar modelos desde Ollama/vLLM, registrar capacidades detectadas con procedencia `declared` o `inferred`, dejando las no verificadas en `unknown` y manteniendo los modelos no habilitados ni routables hasta aprobación explícita.
6. **Explicabilidad `Why this model` (A1/A2):** Mostrar en `SelectionRationale` y `RoutingDecisionPanel.tsx` las capacidades coincidentes con su procedencia (`manual`, `declared`, `inferred`, `benchmark_verified`), capacidades faltantes/`unknown` y descartes detallados.
7. **Feedback de usuarios:** Completar campo opcional `suggested_model_id` y vista/filtros de revisión admin para los reportes en estado `pending`.
8. **Portabilidad reproducible:** Actualizar cabeceras de docs de rama anterior, documentar verificación con `host.docker.internal` y asegurar consistencia `pyproject.toml` / `uv.lock` / `requirements*.txt`.

### P2 — Prioridad Media
9. **Benchmark comparativo avanzado:** Suite reproducible de evaluación comparativa en RTX 5080 para promover capacidades verificadas a `benchmark_verified` con métricas reales de latencia, tokens/s y calidad sin alterar reglas manualmente.
