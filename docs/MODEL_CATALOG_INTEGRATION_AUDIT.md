# NIRA SPACE — Auditoría Final de Integración del Catálogo Multimodal H200

- **Rama auditada:** `feature/model-catalog-h200` (`48de109`, creada sobre `main` `52ed2f0`)
- **Fecha de auditoría:** 2026-12-06 (UTC 2026-12-07)
- **Alcance auditado:** [h200_catalog.yaml](../config/models/h200_catalog.yaml), [test_model_catalog_h200.py](../backend/tests/unit/test_model_catalog_h200.py), [MODEL_CATALOG.md](MODEL_CATALOG.md), [MODEL_LICENSES.md](MODEL_LICENSES.md), [MULTIMODAL_ENGINE_ARCHITECTURE.md](MULTIMODAL_ENGINE_ARCHITECTURE.md), [H200_MODEL_DEPLOYMENT_PLAN.md](H200_MODEL_DEPLOYMENT_PLAN.md), [MODEL_BENCHMARK_PLAN.md](MODEL_BENCHMARK_PLAN.md) y su impacto respecto a `main` (`52ed2f0`).
- **Veredicto Final:** **`GO` PARA MERGE A `main`** *(0 hallazgos P0 bloqueantes; 2 hallazgos P1 obligatorios **antes** de ingerir el catálogo en PostgreSQL / Fase 4; 3 mejoras P2 no bloqueantes).*

---

## 1. Matriz de Verificación de los 10 Criterios

| # | Criterio Auditado | Resultado | Evidencia Verificada en la Rama |
|---|---|---|---|
| **1** | Correspondencia entre [h200_catalog.yaml](../config/models/h200_catalog.yaml), esquema Pydantic y [`ModelRecordORM`](../backend/app/storage/models.py#L89-L125) | **PASS** *(capa declarativa)* / **P1-2** *(pre-ingesta BD)* | El manifiesto contiene los 26 campos obligatorios validados por [`H200CatalogManifest`](../backend/tests/unit/test_model_catalog_h200.py) y mapeados en [MODEL_CATALOG.md §3](MODEL_CATALOG.md#L64-L98) sobre las 27 columnas existentes de `ModelRecordORM`. Antes de ingerir en BD se requieren migración Alembic + relajación `nullable` de `context_window` + ampliación del literal `runtime` (**P1-2**). |
| **2** | Coherencia de identificadores, revisiones, modalidades y motores (10 modelos) | **PASS** | `10/10` entradas tienen IDs oficiales HF verificados (`c653bba46dfa`, `345d467b117d`, `25468b98e327`, `921dbaf3f167`, `c8c270b13ee0`, `206a9ee1b7bf`, `7278e1e70fe2`, `0c0e3051f131`, `97b0c614be4d`, `77d193c791ed`), modalidades exactas (`Qwen-Image-2512` acotado a `["text"] -> ["image"]`, `Qwen3.6` sin sufijo `-BF16`) y motores consistentes (`vllm`, `diffusers`, `wan2.2-pytorch`, `qwen-asr`, `qwen-tts`, `tei`, `sentence-transformers`). |
| **3** | Protección contra enrutado accidental de modelos `catalogued` / `downloaded` / `unvalidated` | **PASS** *(hoy)* / **P1-1** *(pre-ingesta BD)* | Hoy `h200_catalog.yaml` no se carga en PostgreSQL y `test_model_catalog_h200.py` verifica que los 10 modelos tienen `download_status="not_downloaded"`, `validation_status="unvalidated"`, `availability_status="catalogued"` y `routable=False`. Sin embargo, en el código actual `orm_to_public`, `list_models(routable_only=True)` y `ModelSelector` solo verifican `enabled and runtime_available and health_status == "healthy"` (**P1-1** obligatorio antes de ingesta en BD). |
| **4** | Separación estricta entre tamaños reales, VRAM mínima oficial y estimaciones VRAM | **PASS** | Los 10 modelos declaran `artifact_size_source="published_hf_api"` con cifras exactas en `GiB` y `GB dec`; `vram_minimum_source="documented"` solo en los 3 Wan 2.2 (`24.0`, `80.0`, `80.0`) y `"pending"` (`minimum_vram: null`) en los 7 restantes; todas las recomendaciones en H200 están etiquetadas explícitamente como `ESTIMADO` (`vram_recommendation_source="estimated"` / `"documented_no_offload"`). |
| **5** | Sin dependencias pesadas ni modificaciones en el backend principal | **PASS** | `git diff main -- backend/pyproject.toml backend/uv.lock backend/app/` está completamente vacío. Ninguna librería pesada (`diffusers`, `wan2.2`, `qwen-asr`, `qwen-tts`, `sentence-transformers`, `vllm`) fue añadida al backend. |
| **6** | Sin duplicación del Model Registry, colas Redis o responsabilidades de NIRA Core | **PASS** | No existe un segundo registro ni nuevas colas paralelas: se reutilizan `ModelRecordORM`, `QueueNamespaces` (`nira:queue:inference:*` / `tasks:media`) en [redis_client.py](../backend/app/storage/redis_client.py), `Task` en [models.py](../backend/app/storage/models.py#L206-L229), `MinIOObjectStore` e `InferenceAdapter` en [base.py](../backend/app/inference/base.py). |
| **7** | Consistencia cruzada entre los 5 documentos y el YAML | **PASS** | Verificación programática `10/10` positiva entre `h200_catalog.yaml` y los 5 documentos: coinciden IDs HF, revisiones SHA, tamaños exactos (`34.92` a `117.54 GiB`), `apache-2.0` + cláusulas Wan 2.2 / faltante `LICENSE` en raíz de `QwenLM/Qwen3-Embedding`, `Vector(1024)` con `Qwen3-Embedding-0.6B`, restricción TEI de `Qwen3-Reranker-8B`, T2I-only de `Qwen-Image-2512` y voces no nativas ES-MX de `Qwen3-TTS`. |
| **8** | Aislamiento entre generación multimedia e inferencia interactiva existente | **PASS** | El perfil activo de producción no cambia. La arquitectura propuesta aísla GPU 0 para inferencia interactiva (`Qwen3.6-35B-A3B-FP8`) y confina multimedia a GPU 1 bajo colas `nira:queue:tasks:media` con **lease exclusivo** para `Wan2.2-A14B` (nunca coexistiendo con `Qwen-Image-2512`). |
| **9** | Integridad de `legacy/`, perfiles H200 y Hallazgo #5 (`seed_from_active_profile`) | **PASS** | `git diff main -- legacy/ backend/config/models.production.h200.yaml infra/docker-compose.production.yml backend/app/core/registry/service.py` está vacío (`BOUNDARY_EXIT=0`). `prod-h200-dual` y `prod-h200-bf16-sequential` siguen intactos y validados. |
| **10** | Ejecución de pruebas existentes y estado Git | **PASS** | Backend: `uv run ruff check .` → `All checks passed!` (`0`); `uv run pytest -v` → **`59 passed, 8 skipped`** (`15.69 s`). Consola (`tools/testing_console`): Ruff `0`, `uv run pytest -v` → **`4 passed`** (`0.56 s`). Docker Compose dev & prod `config --quiet` → `0`. Contenedores activos: `5/5 healthy`. Cero pesos descargados en el repositorio. |

---

## 2. Hallazgos Clasificados (P0 / P1 / P2)

### Bloqueadores P0 (Impiden merge a `main`)
- **Ninguno (`0` hallazgos P0).** Al tratarse de una capa declarativa, documental y de validación estática aislada, no introduce regresiones de runtime, seguridad, dependencias ni cambios sobre producción o `legacy/`.

### Hallazgos P1 (Obligatorios ANTES de ingerir el catálogo en PostgreSQL / iniciar Fase 4)

- **`P1-1` — Endurecer el predicado `routable` contra modelos `catalogued` / `downloaded` / `unvalidated`**
  - **Observado en código actual:** [`orm_to_public`](../backend/app/core/registry/service.py#L60), [`list_models(routable_only=True)`](../backend/app/core/registry/service.py#L203-L207) y [`ModelSelector`](../backend/app/core/router/selector.py#L128-L132) calculan `routable` únicamente como `enabled and runtime_available and health_status == "healthy"`. Además, [`seed_from_active_profile`](../backend/app/core/registry/service.py#L176) inserta filas con `enabled=True`.
  - **Riesgo futuro:** Si en Fase 4 un loader ingiere `h200_catalog.yaml` con `enabled=True` y un worker comparte endpoint o reporta `health_status="healthy"`, un modelo con `download_status != "downloaded"` o `validation_status != "validated"` podría pasar a `routable=True`.
  - **Por qué no bloquea este merge:** Hoy `h200_catalog.yaml` **no** es ingerido por `seed_from_active_profile` ni por la API, y `routable` permanece en `False` en todo el catálogo.
  - **Acción requerida pre-ingesta:** Al añadir columnas de gobernanza en BD, exigir explícitamente `availability_status == "available" and download_status == "downloaded" and validation_status == "validated" and enabled and runtime_available and health_status == "healthy"`, e ingestar cualquier entrada `catalogued` con `enabled=False`.

- **`P1-2` — Contrato ORM y Pydantic incompleto para ingesta multimodal multi-motor**
  - **Observado en código actual:**
    1. En [`ModelRecordORM`](../backend/app/storage/models.py#L96-L114), faltan 14 columnas declarativas del catálogo (`model_family`, `revision`, `source_url`, `license`, `parameter_count`, `precision`, `engine_version`, `minimum_vram_gb`, `supported_profiles`, `maximum_resolution`, `maximum_video_duration_sec`, `download_status`, `validation_status`, `availability_status`).
    2. [`ModelRecordORM.context_window`](../backend/app/storage/models.py#L112) es `NOT NULL` (`gt=0` en [`ModelRegisterRequest`](../backend/app/core/registry/schemas.py#L29)), mientras que modelos de imagen/video/audio (`Qwen-Image-2512`, `Wan2.2-*`, `Qwen3-ASR`, `Qwen3-TTS`) declaran `maximum_context: null`.
    3. `runtime` está restringido a `Literal["ollama", "vllm", "future"]` en [`ModelProfileEntry`](../backend/app/config/model_profiles.py#L33) y [`ModelRegisterRequest`](../backend/app/core/registry/schemas.py#L16), mientras `h200_catalog.yaml` usa motores específicos (`diffusers`, `wan2.2-pytorch`, `qwen-asr`, `qwen-tts`, `tei`, `sentence-transformers`), y aún no incluye campos operativos como `endpoint` o `capabilities` canónicas.
  - **Por qué no bloquea este merge:** Se diseñó intencionalmente como capa declarativa previa sin migración Alembic ni nuevo runtime todavía.
  - **Acción requerida pre-ingesta:** Crear la migración Alembic sobre `models`, hacer `context_window` nullable para no-LLMs, ampliar el enum `runtime` (o mapear `runtime="future"` + `inference_engine`), y añadir tabla de mapeo `capabilities` para `NIRA Router`.

### Mejoras P2 (Recomendadas, No Bloqueantes)

- **`P2-1` — Promover `H200CatalogManifest` de test a módulo de configuración:** Actualmente los modelos Pydantic `H200CatalogManifest` / `CatalogModelEntry` viven solo dentro de [test_model_catalog_h200.py](../backend/tests/unit/test_model_catalog_h200.py). Al implementar la ingesta del catálogo en Fase 4, moverlos a `backend/app/config/model_catalog.py` para reutilizar el mismo contrato en runtime y pruebas.
- **`P2-2` — Explicitar unidades binarias vs. decimales en campos de memoria:** `h200_catalog.yaml` usa `artifact_size` en `GiB` (complementado con `artifact_size_decimal_gb`) y `minimum_vram` / `recommended_vram` en `GB` (~7.4 % de diferencia respecto a `GiB`). Al mover el esquema a producción, incluir sufijos explícitos (`artifact_size_gib`, `vram_unit`) o normalizar una sola unidad.
- **`P2-3` — Portabilidad de enlaces en Markdown:** Los 5 documentos previos en `docs/` contienen enlaces `file:///c:/Users/JoshuaO/...` en algunas referencias a archivos del repositorio; en una limpieza documental posterior conviene convertirlos a rutas relativas al repo (`../backend/...`, `../config/...`) para visualización directa en Linux/H200 o Git web.

---

## 3. Veredicto y Recomendación de Merge

- **Veredicto:** **`GO` para integrar `feature/model-catalog-h200` en `main`.**
- **Justificación:** La rama agrega exclusivamente documentación auditada contra fuentes oficiales, el manifiesto declarativo `config/models/h200_catalog.yaml` y su suite de validación de esquema (`59 passed, 8 skipped`, `ruff=0`), sin tocar `legacy/`, `models.production.h200.yaml`, `docker-compose.production.yml`, `service.py` ni dependencias del backend.
- **Condición posterior al merge:** Mantener este catálogo como **solo lectura / planificación** hasta ejecutar en la siguiente fase correspondiente los puntos **P1-1** y **P1-2** (migración Alembic + validación de ciclo de vida en `ModelRegistryService` / `ModelSelector`) y las pruebas reales en el servidor 2× H200 descritas en [MODEL_BENCHMARK_PLAN.md](MODEL_BENCHMARK_PLAN.md).
