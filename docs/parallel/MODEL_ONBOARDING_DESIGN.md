# NIRA SPACE — Diseño de Onboarding Automatizado y Gobernanza Multimodal de Modelos

> **Convención de estado en este documento:**
> - `[IMPLEMENTED]` — Existe y está verificado en la rama actual (`feature/prelaunch-block-1-governance`, basada en `main` `566966a`).
> - `[PROPOSED]` — Diseño arquitectónico detallado listo para implementación en bloques posteriores a B1.
> - `[PENDING]` — Implementación o validación operativa pendiente (p. ej. ejecución en servidor `2× NVIDIA H200` o workers multimodales aislados).

---

## 1. Resumen Ejecutivo y Principios Rectores

NIRA SPACE opera sobre un único **Model Registry** respaldado por PostgreSQL ([`ModelRecordORM`](../../backend/app/storage/models.py)) y gobernado por el Bloque 1 (`B1`) mediante la migración [`0005_model_catalog_governance.py`](../../backend/alembic/versions/0005_model_catalog_governance.py) y los contratos base en [`onboarding.py`](../../backend/app/core/registry/onboarding.py).

El sistema de **Model Onboarding** tiene como propósito descubrir modelos instalados localmente o descargados en caché, validar su manifiesto versionado, compatibilidad de arquitectura, cuantización, modalidades, dependencias aisladas de worker y capacidad de GPU/VRAM, ejecutar pruebas reproducibles de carga y *smoke tests*, registrar resultados inmutables y exigir **aprobación administrativa explícita** antes de permitir cualquier enrutamiento o ejecución.

### Reglas Inviolables

1. **Sin registro paralelo `[IMPLEMENTED]`:** Todo modelo vive en la tabla `models` (`ModelRecordORM`). No se crean catálogos paralelos en runtime.
2. **Gobernanza estricta no enrutable por defecto `[IMPLEMENTED]`:** Un modelo recién detectado o catalogado nace con `enabled=False`, `download_status="not_downloaded"` (o `"downloaded"` si ya existe en disco tras verificación), `validation_status="unvalidated"` y `availability_status="catalogued"`. Ningún adaptador ni el router (`ModelSelector`) puede seleccionarlo hasta que `is_model_governance_routable(row)` devuelva `True`.
3. **Nunca asumir `vLLM` para todo `[IMPLEMENTED]` / `[PROPOSED]`:** `SupportedRuntime` ya distingue `ollama`, `vllm`, `diffusers`, `wan2.2-pytorch`, `qwen-asr`, `qwen-tts`, `tei`, `sentence-transformers` y `future`. El onboarding mapea cada arquitectura/modalidad a su motor nativo sin forzar modelos de difusión, audio o cross-encoders dentro de `vLLM`.
4. **Cero fugas de dependencias pesadas hacia FastAPI `[IMPLEMENTED]`:** `backend/pyproject.toml` permanece liviano. Las dependencias de GPU (`torch`, `vllm`, `diffusers`, `flash-attn`, `wan2.2`, `qwen-asr`, `qwen-tts`, `sentence-transformers`) residen exclusivamente en contenedores/workers GPU aislados.
5. **Reproducibilidad y separación de mediciones `[IMPLEMENTED]` / `[PROPOSED]`:** Ningún modelo pasa a `validated` sin un `ModelValidationReport` reproducible ligado a `revision` (commit SHA), `engine_version`, cuantización y hardware medido (`NVML`/`nvidia-smi`).

---

## 2. Auditoría del Estado Actual del Repositorio (`B1`)

### 2.1 Model Registry, Esquema ORM y Contratos de Gobernanza

| Componente | Estado | Hallazgos Verificados en Código | Fuente |
|---|---|---|---|
| **Tabla `models` (`ModelRecordORM`)** | `[IMPLEMENTED]` | Incorpora las 14 columnas de gobernanza (`model_family`, `revision`, `source_url`, `license`, `parameter_count`, `precision`, `engine_version`, `minimum_vram_gb`, `supported_profiles`, `maximum_resolution`, `maximum_video_duration_sec`, `download_status`, `validation_status`, `availability_status`), `context_window` nullable, `enabled=False` por defecto e índice `ix_models_governance_routable`. | [`models.py`](../../backend/app/storage/models.py) |
| **Migración Alembic `0005`** | `[IMPLEMENTED]` | Reversible (`upgrade`/`downgrade` probado en PostgreSQL 16 real), sin auto-ingesta de `h200_catalog.yaml`. | [`0005_model_catalog_governance.py`](../../backend/alembic/versions/0005_model_catalog_governance.py) |
| **Esquemas Pydantic Registry** | `[IMPLEMENTED]` | Define `SupportedRuntime` (9 valores), `DownloadStatus` (4 estados), `ValidationStatus` (4 estados), `AvailabilityStatus` (7 estados), `UsageMode` (`both`, `auto`, `manual`), `ModelRegisterRequest`, `ModelUpdateRequest` y `ModelPublicResponse`. | [`schemas.py`](../../backend/app/core/registry/schemas.py) |
| **Servicio y Guarda `routable`** | `[IMPLEMENTED]` | `is_model_governance_routable`, `evaluate_eligibility` y `assert_execution_eligible` (re-consulta fresca con `populate_existing=True` antes de ejecutar). `check_health` **nunca** auto-promueve `download_status`, `validation_status` ni `availability_status`. | [`service.py`](../../backend/app/core/registry/service.py) |
| **Contratos y ABCs de Onboarding** | `[IMPLEMENTED]` (contratos) / `[PENDING]` (impl.) | Define los 7 DTOs (`DetectedModelArtifact`, `ModelManifestSpec`, `RuntimeCompatibilityResult`, `DependencyCheckResult`, `ResourceCheckResult`, `ModelValidationReport`, `AdminApprovalRequest`) y 4 ABCs (`ModelDiscoveryProvider`, `ModelCompatibilityChecker`, `ModelValidationRunner`, `ModelOnboardingCoordinator`). | [`onboarding.py`](../../backend/app/core/registry/onboarding.py) |
| **Integración Router e Inferencia** | `[IMPLEMENTED]` | `ModelSelector` delega compatibilidad a `evaluate_eligibility`; `CoreInferenceService._reverify_pre_execution` protege contra condiciones de carrera post-selección. | [`selector.py`](../../backend/app/core/router/selector.py), [`inference_service.py`](../../backend/app/core/inference_service.py) |
| **Rutas API `/api/v1/models`** | `[IMPLEMENTED]` (CRUD básico) / `[PENDING]` (onboarding/aprobación) | Expone `GET`, `GET /health`, `POST`, `PATCH`, `DELETE`. No existen aún endpoints de descubrimiento, validación reproducible ni flujo explícito de aprobación administrativa (`POST /api/v1/models/{id}/validate`, `/approve`). | [`models.py`](../../backend/app/gateway/routes/models.py) |
| **Tabla `document_chunks`** | `[IMPLEMENTED]` | Columna `embedding` definida como `Vector(1024)` en PostgreSQL (`pgvector`), compatible 1:1 con `Qwen3-Embedding-0.6B`. | [`models.py`](../../backend/app/storage/models.py) |

### 2.2 Catálogo H200, Perfiles de Entorno y Desalineaciones Detectadas

| Artefacto | Estado | Hallazgos y Brechas Detectadas | Fuente |
|---|---|---|---|
| **Catálogo declarativo H200** | `[IMPLEMENTED]` | 10 candidatos verificados vía HF API (`2026-12-06`) con `revision` SHA fija, tamaños reales en `GiB` y `GB dec`, licencias (`apache-2.0` + notas de uso responsable Wan 2.2 / faltante `LICENSE` raíz en `Qwen3-Embedding`/`Reranker`), y estado inicial estricto `not_downloaded` / `unvalidated` / `catalogued` / `routable: false`. | [`h200_catalog.yaml`](../../config/models/h200_catalog.yaml), [`MODEL_CATALOG.md`](../../docs/MODEL_CATALOG.md), [`MODEL_LICENSES.md`](../../docs/MODEL_LICENSES.md) |
| **Validación Pydantic del catálogo** | `[IMPLEMENTED]` (en test) / `[PENDING]` (en `app/config/`) | `H200CatalogManifest` y `CatalogModelEntry` viven solo dentro del archivo de prueba unitaria y no son reutilizables aún en runtime. | [`test_model_catalog_h200.py`](../../backend/tests/unit/test_model_catalog_h200.py) |
| **Perfiles YAML (`dev` y `prod`)** | `[IMPLEMENTED]` | `models.development.yaml` define `dev-minimal` y `dev-standard` (RTX 5050 `8.0 GB`, excluyendo `gemma4:12b`). `models.production.h200.yaml` define `prod-h200-dual` (`Qwen2.5-72B` FP8 TP=2 + `Coder-32B` + `VL-32B`) y `prod-h200-bf16-sequential`. | [`models.development.yaml`](../../backend/config/models.development.yaml), [`models.production.h200.yaml`](../../backend/config/models.production.h200.yaml) |
| **Cargador de perfiles (`model_profiles.py`)** | `[IMPLEMENTED]` con brecha `[PENDING]` | `ModelProfileEntry.runtime` sigue restringido a `Literal["ollama", "vllm", "future"]` (no incluye los 6 runtimes multimodales de `SupportedRuntime`), `context_window` es obligatorio `gt=0` (no nullable) y `status` solo acepta `available \| unavailable \| degraded`. | [`model_profiles.py`](../../backend/app/config/model_profiles.py) |
| **Configuración global (`settings.py`)** | `[IMPLEMENTED]` con brecha `[PENDING]` | Solo configura `ollama_base_url` y 3 endpoints `vllm_*`. No declara aún endpoints internos para workers multimodales (`diffusers`, `wan2.2-pytorch`, `qwen-asr`, `qwen-tts`, `tei`, `sentence-transformers`), rutas de escaneo de artefactos ni directorio de reportes de validación. | [`settings.py`](../../backend/app/config/settings.py) |
| **Desalineación menor de nombres B1** | `[IMPLEMENTED]` (observación) | 1) En `onboarding.py`, `RuntimeCompatibilityResult` usa el campo `supported_by_active_adapter: bool` (sin valor por defecto), mientras `test_b1_governance_routing.py` instancia `supported_by_adapter=False`. 2) `h200_catalog.yaml` usa `inference_engine`, `artifact_size`, `recommended_vram`, `recommended_gpu`, `concurrency_limit` y `rerank_score`, mientras `ModelManifestSpec`/`ModelRecordORM` usan `runtime`, `recommended_vram_gb`, `gpu_assignment`, `max_concurrency` y `ranking`/`rerank_score`. El adaptador de lectura de manifiestos deberá normalizar ambos vocabularios en `v1.0`/`v1.1`. | [`onboarding.py`](../../backend/app/core/registry/onboarding.py), [`test_b1_governance_routing.py`](../../backend/tests/unit/test_b1_governance_routing.py) |

### 2.3 Adaptadores, Dependencias y Runtimes Multimodales

| Capa | Estado | Detalle en Código Real | Fuente |
|---|---|---|---|
| **Contrato base `InferenceAdapter`** | `[IMPLEMENTED]` | Solo define `get_capabilities`, `health_check`, `list_models`, `get_model_info`, `generate`, `generate_stream`, `chat`, `chat_stream`, `close`. Carece de contratos para embeddings, reranking, ASR, TTS, generación de imagen/video o análisis temporal de video. | [`base.py`](../../backend/app/inference/base.py), [`schemas.py`](../../backend/app/inference/schemas.py) |
| **Factoría `AdapterManager`** | `[IMPLEMENTED]` | Solo registra fábricas para `"ollama"` (`OllamaAdapter`) y `"vllm"` (`VLLMAdapter`). `supports_runtime(rt)` devuelve `False` para `diffusers`, `wan2.2-pytorch`, `qwen-asr`, `qwen-tts`, `tei`, `sentence-transformers` y `future`, bloqueando correctamente su ejecución prematura en `evaluate_eligibility`. | [`factory.py`](../../backend/app/inference/factory.py), [`ollama_adapter.py`](../../backend/app/inference/ollama_adapter.py), [`vllm_adapter.py`](../../backend/app/inference/vllm_adapter.py) |
| **Dependencias del Backend FastAPI** | `[IMPLEMENTED]` | `fastapi`, `httpx`, `pydantic`, `sqlalchemy[asyncio]`, `asyncpg`, `pgvector`, `redis`, `minio`, `psutil`, `PyYAML`, `uvicorn`, más extra opcional `decision = ["laya>=0.5.12"]`. **Cero** dependencias pesadas de PyTorch/CUDA/Diffusers/vLLM. | [`pyproject.toml`](../../backend/pyproject.toml) |
| **Topología Docker H200** | `[IMPLEMENTED]` (vLLM) / `[PENDING]` (Multimodal) | Define `vllm-prime`, `vllm-code`, `vllm-vision` sobre `nira-internal` con `nira_prod_hf_cache`. No existen aún servicios/workers contenedores para `diffusers`, `wan2.2-pytorch`, `qwen-asr`, `qwen-tts`, `tei` ni `sentence-transformers`, ni gestor de leases GPU 1 sobre `QueueNamespaces` (`nira:queue:tasks:media`). | [`docker-compose.production.yml`](../../infra/docker-compose.production.yml), [`redis_client.py`](../../backend/app/storage/redis_client.py), [`MULTIMODAL_ENGINE_ARCHITECTURE.md`](../../docs/MULTIMODAL_ENGINE_ARCHITECTURE.md), [`H200_MODEL_DEPLOYMENT_PLAN.md`](../../docs/H200_MODEL_DEPLOYMENT_PLAN.md) |

---

## 3. Ciclo de Vida y Máquina de Estados (Gobernanza B1 + Onboarding)

Block 1 (`schemas.py` y `models.py`) separa la gobernanza en tres ejes ortogonales persistidos en PostgreSQL más la bandera administrativa `enabled` y las sondas operativas (`runtime_available`, `health_status`):

- **`download_status` `[IMPLEMENTED]`:** `not_downloaded` | `downloading` | `downloaded` | `failed`
- **`validation_status` `[IMPLEMENTED]`:** `unvalidated` | `validating` | `validated` | `failed`
- **`availability_status` `[IMPLEMENTED]`:** `catalogued` | `downloaded` | `validated` | `available` | `unavailable` | `failed` | `disabled`

La regla compuesta en [`is_model_governance_routable`](../../backend/app/core/registry/service.py) exige simultáneamente:
`usage_cfg_ok and enabled and not execution_restricted and download_status == "downloaded" and validation_status == "validated" and availability_status == "available" and runtime_available and health_status == "healthy" and status != "disabled" and bool(endpoint) and bool(runtime_model_id) and max_concurrency >= 1`.

```mermaid
stateDiagram-v2
    [*] --> Catalogued : "Seed o Registro Catalogo (enabled=false)"
    Catalogued --> Downloading : "Inicio descarga verificada por SHA"
    Catalogued --> Downloaded : "Paso 1-2 Detectado en disco con SHA OK"
    Downloading --> Downloaded : "Artefacto completo y SHA-256 OK"
    Downloading --> Failed : "Error red / checksum / licencia gated"

    Downloaded --> Validating : "Paso 6-9 Runtime/Deps/Recursos OK"
    Validating --> Validated : "Paso 10-11 Load + Smoke Test + VRAM OK"
    Validating --> Failed : "OOM / Runtime incompatible / Smoke fail"

    Validated --> Available : "Paso 12-13 AdminApprovalRequest(approved=true) + enabled=true"
    Validated --> Disabled : "Admin rechaza o suspende"

    Available --> Unavailable : "Worker /health falla o lease GPU ocupado"
    Unavailable --> Available : "Worker /health healthy y governance intacta"
    Available --> Disabled : "Admin deshabilita o execution_restricted=true"
    Unavailable --> Disabled : "Admin deshabilita"
    Failed --> Catalogued : "Reintento tras corregir artifact/deps"
    Failed --> Disabled : "Admin deshabilita definitivamente"
    Disabled --> Validated : "Rehabilitacion pendiente de /health"
```

### Matriz de Invariantes por Estado (`[IMPLEMENTED]` en B1 + `[PROPOSED]` en transiciones de Onboarding)

| Estado (`availability_status`) | `download_status` | `validation_status` | `enabled` | `runtime_available` / `health_status` | `routable` | Permitido en `nira-auto` / `manual` |
|---|---|---|---|---|---|---|
| `catalogued` | `not_downloaded` | `unvalidated` | `false` | `false` / `unknown` | **`false`** | **No** |
| `catalogued` *(en descarga)* | `downloading` | `unvalidated` | `false` | `false` / `unknown` | **`false`** | **No** |
| `downloaded` | `downloaded` | `unvalidated` | `false` | `false\|true` / `unknown\|healthy` | **`false`** | **No** |
| `downloaded` *(validando)* | `downloaded` | `validating` | `false` | `false\|true` / `unknown` | **`false`** | **No** |
| `validated` | `downloaded` | `validated` | `false` | `true\|false` / `healthy\|unknown` | **`false`** | **No** *(espera Admin)* |
| `available` | `downloaded` | `validated` | `true` | `true` / `healthy` | **`true`** | **Sí** *(según `usage_mode`)* |
| `unavailable` | `downloaded` | `validated` | `true` | `false` / `unavailable` | **`false`** | **No** |
| `failed` | `failed\|downloaded` | `failed\|unvalidated` | `false` | `false` / `unavailable` | **`false`** | **No** |
| `disabled` | *(cualquiera)* | *(cualquiera)* | `false` | *(cualquiera)* | **`false`** | **No** |

---

## 4. Flujo Completo de Onboarding Automatizado en 13 Pasos `[PROPOSED]`

El flujo se orquesta mediante las interfaces definidas en [`onboarding.py`](../../backend/app/core/registry/onboarding.py) sin bloquear el hilo principal de FastAPI ni importar librerías GPU en el proceso web.

```mermaid
flowchart TD
    S1["1. Detectar modelo instalado (DiscoveryProvider)"] --> S2["2. Leer manifiesto versionado (schema_version)"]
    S2 --> S3["3. Identificar arquitectura y parametros"]
    S3 --> S4["4. Identificar cuantizacion y precision"]
    S4 --> S5["5. Identificar modalidades (in/out) y capacidades"]
    S5 --> S6["6. Identificar runtime compatible (sin asumir vLLM)"]
    S6 --> S7["7. Verificar dependencias aisladas en worker"]
    S7 --> S8["8. Verificar recursos GPU/VRAM y topology fit"]
    S8 --> S9["9. Ejecutar validaciones de integridad y carga"]
    S9 --> S10["10. Ejecutar smoke tests reproducibles por familia"]
    S10 --> S11["11. Registrar resultados y ModelValidationReport"]
    S11 --> S12["12. Enviar a aprobacion administrativa (AdminApprovalRequest)"]
    S12 --> GATE{"Todos los criterios pasan + Admin approved=true?"}
    GATE -->|No| HOLD["Permanece non-routable (validated / failed / disabled)"]
    GATE -->|Si| S13["13. Activar modelo (available + enabled=true + AuditLog)"]
```

### Especificación Detallada de los 13 Pasos

1. **Paso 1 — Detectar modelo instalado (`ModelDiscoveryProvider.detect_installed_models` -> `DetectedModelArtifact`):** `[PROPOSED]` sobre DTO `[IMPLEMENTED]`
   - Escanea orígenes configurados de solo lectura: caché Hugging Face (`HF_HUB_CACHE` / volumen compartido `nira_prod_hf_cache`), directorios locales (`/models/*`), manifiestos de runtime Ollama (`/api/tags` + `/api/show` en dev) y endpoints internos ya declarados.
   - Produce `DetectedModelArtifact` con `source_kind` (`local_dir`, `huggingface_cache`, `ollama_manifest`, `custom`), `source_path`, `artifact_size_gb` medido en disco, `checksum_sha256` (o raíz Merkle de blobs) y `manifest_present`.
2. **Paso 2 — Leer manifiesto versionado (`ModelDiscoveryProvider.read_manifest` -> `ModelManifestSpec`):** `[PROPOSED]` sobre DTO `[IMPLEMENTED]`
   - Busca `nira.manifest.yaml` / `nira.manifest.json` dentro del directorio del artefacto o entrada coincidente en el catálogo maestro (`config/models/h200_catalog.yaml` / manifiesto de perfil).
   - Valida `schema_version` y todos los campos con `ModelManifestSpec`. Si `manifest_present=False`, se permite construir un **borrador no promovible** (`metadata_source="inferred_unverified"`) marcado para revisión humana obligatoria antes del Paso 12.
3. **Paso 3 — Identificar arquitectura y parámetros:** `[PROPOSED]`
   - Inspecciona archivos ligeros de cabecera sin cargar tensores a GPU: `config.json` (`architectures`, `model_type`, `num_hidden_layers`, `num_experts`, `max_position_embeddings`), `model_index.json` (`_class_name` en Diffusers), `1_LogitScore/` o `modules.json` (Sentence Transformers), encabezados `.safetensors` (conteo exacto de parámetros por dtype) o `Ollama /api/show`.
   - Enriquece `DetectedModelArtifact.architecture` y `parameter_count` (ej. `Qwen3_5MoeForConditionalGeneration` / `35.95B (~3B activos)`, `QwenImagePipeline` / `20.43B`, `Wan2.2 MoE` / `27B (14B activos)`).
4. **Paso 4 — Identificar cuantización y precisión:** `[PROPOSED]`
   - Analiza `quantization_config` en `config.json` (ej. `quant_method: "fp8"`, `weight_block_size: [128, 128]`, `modules_to_not_convert: ["model.visual.*", "mtp.*"]`), dtypes en índices `.safetensors.index.json` (`F8_E4M3`, `BF16`, `F16`), presencia de pesos nativos `.pth` (como `models_t5_umt5-xxl-enc-bf16.pth` y `Wan2.2_VAE.pth` en Wan 2.2) o cuantización GGUF (`Q4_K_M`, `Q4_0`) en Ollama.
   - Rechaza suposiciones erróneas de intercambiabilidad (ej. prohíbe tratar `.pth` nativos de `Wan-AI/Wan2.2-*` como `diffusers`, o checkpoints comunitarios GGUF como equivalentes al checkpoint oficial `BF16`).
5. **Paso 5 — Identificar modalidades (entrada/salida) y capacidades:** `[PROPOSED]`
   - Determina `ModelModalities(input=..., output=...)` y límites físicos:
     - Verifica `pipeline_tag` / `config.json` para evitar atribuir capacidades inexistentes (ej. `Qwen-Image-2512` es estrictamente `["text"] -> ["image"]`, sin edición condicionada por imagen).
     - Fija `context_window=None` en modelos no basados en ventana de tokens (imagen, video, ASR, TTS) aprovechando `context_window` nullable de B1.
     - Registra `maximum_resolution`, `maximum_video_duration_sec`, dimensionalidad vectorial (`1024-d` MRL para RAG) y presencia o ausencia de alineador temporal (`ForcedAligner-0.6B` en ASR).
6. **Paso 6 — Identificar runtime compatible (`ModelCompatibilityChecker.determine_runtime` -> `RuntimeCompatibilityResult`):** `[PROPOSED]` sobre ABC `[IMPLEMENTED]`
   - Aplica reglas deterministas de compatibilidad (Sección 5) para mapear `(architecture, modalities, format, environment)` hacia uno de los valores de `SupportedRuntime`: `ollama`, `vllm`, `diffusers`, `wan2.2-pytorch`, `qwen-asr`, `qwen-tts`, `tei`, `sentence-transformers`.
   - Consulta `AdapterManager.supports_runtime(runtime)` para rellenar `supported_by_active_adapter`. Si el adaptador de inferencia aún no está implementado en FastAPI (`[PENDING]`), el onboarding **detiene la promoción a `available`** manteniendo el modelo en `catalogued` o `validated` (si se validó en worker aislado) sin exponerlo al router.
7. **Paso 7 — Verificar dependencias aisladas (`ModelCompatibilityChecker.check_dependencies` -> `DependencyCheckResult`):** `[PROPOSED]` sobre ABC `[IMPLEMENTED]`
   - **Aislamiento estricto:** FastAPI jamás importa librerías de inferencia ni consulta `importlib` local para paquetes GPU. La verificación consulta el endpoint interno del worker objetivo (`GET /internal/capabilities` o descriptor de imagen/entorno del contenedor worker) para confirmar:
     - Binarios/paquetes y versiones mínimas en el worker (`vllm>=0.19.0`, `diffusers>=0.36.0.dev0`, `Wan2.2 + FlashAttention3`, `qwen-asr`, `qwen-tts + FlashAttention2`, `tei>=1.7.2`, `sentence-transformers>=2.7.0`, `transformers>=4.51.0`, `ffmpeg` para video understanding).
     - Capacidad CUDA/Compute Capability del host (ej. `SM90` Hopper para FP8 bloque-128 en H200).
   - Si falta una dependencia o versión en el worker, `DependencyCheckResult.passed = False` y el flujo aborta transición a `validating`.
8. **Paso 8 — Verificar recursos GPU/VRAM (`ModelCompatibilityChecker.check_resources` -> `ResourceCheckResult`):** `[PROPOSED]` sobre ABC `[IMPLEMENTED]`
   - Evalúa las restricciones reales de hardware según `Settings.environment`:
     - **Desarrollo (`development` / `test`):** `estimated_vram_gb <= local_gpu_max_vram_gb` (`8.0 GB`, `~7.5 GB` WDDM), `tensor_parallel_size == 1`, rechazo explícito de `gemma4:12b`.
     - **Producción (`2× NVIDIA H200`):** memoria **no unificada** (`141.0 GB` HBM3e por GPU), tope seguro `90%` (`126.9 GB` utilizables/GPU), margen de seguridad `~14.0 GB` por GPU, `TP > 1` exige `nvlink_required=True` y `NCCL` verificado.
     - **Presupuesto por GPU y conflictos de co-residencia:** verifica suma de `always_resident` en GPU 0 (ej. `Qwen3.6-35B-A3B-FP8` `TP=1`) vs piscina por leases en GPU 1 (detectando incompatibilidad estricta entre `Wan2.2-A14B` y `Qwen-Image-2512`, y exigiendo RAM host `>= 256 GB` cuando se requiera `--offload_model True`).
9. **Paso 9 — Ejecutar validaciones técnicas y de integridad:** `[PROPOSED]`
   - Transiciona en BD a `download_status="downloaded"` (si pasó verificación de SHA-256 de blobs contra `revision` y validación de licencia no restringida) y `validation_status="validating"`.
   - Ordena al worker aislado cargar el modelo con su perfil exacto (`device_ids`, `quantization`, `max_model_len` o flags de offload) y muestrea memoria GPU vía `NVML` (`baseline_vram_gb`, `loaded_vram_gb`, `load_time_s`). Si falla la carga o ocurre OOM, marca `validation_status="failed"`, `availability_status="failed"`, limpia memoria/caché y registra diagnóstico sanitizado.
10. **Paso 10 — Ejecutar smoke tests reproducibles (`ModelValidationRunner.run_validation` -> `ModelValidationReport`):** `[PROPOSED]` sobre ABC `[IMPLEMENTED]`
    - Ejecuta una batería mínima y determinista específica de la familia del modelo (ver Sección 7) verificando salida válida, ausencia de NaNs/corrupción, latencia (`ttft_ms` / `render_ms` / `rtf`), consumo pico (`measured_vram_gb`) y descarga limpia (`post_unload_vram_gb` dentro de `±0.5 GB` del baseline en modelos `resident_on_demand`).
    - Genera `ModelValidationReport` inmutable con `verdict="passed" | "failed"` y `diagnostics`.
11. **Paso 11 — Registrar resultados (`ModelOnboardingCoordinator.record_validation_result`):** `[PROPOSED]` sobre ABC `[IMPLEMENTED]`
    - Persiste el `ModelValidationReport` (tabla de reportes / MinIO JSON auditado) junto con la `revision`, `engine_version` y métricas medidas.
    - Actualiza en `ModelRecordORM`:
      - Si `verdict == "passed"`: `validation_status="validated"`, `availability_status="validated"`, **`enabled=False`** (nunca auto-habilita).
      - Si `verdict == "failed"`: `validation_status="failed"`, `availability_status="failed"`, `enabled=False`, `failure_reason`.
12. **Paso 12 — Enviar a aprobación administrativa (`ModelOnboardingCoordinator.request_admin_approval` -> `AdminApprovalRequest`):** `[PROPOSED]` sobre ABC `[IMPLEMENTED]`
    - Crea solicitud `AdminApprovalRequest(model_id=..., validation_report=..., approved=False)` visible en consola administrativa (`/admin/models/onboarding`).
    - Adjunta verificación de cumplimiento de licencia (ej. aviso responsable Wan 2.2, confirmación pendiente de archivo `LICENSE` en `Qwen3-Embedding`/`Reranker`) y resultados de calidad humana cuando aplique (ej. evaluación MOS/acento ES-MX en `Qwen3-TTS`).
13. **Paso 13 — Activar solo cuando TODOS los criterios pasan:** `[IMPLEMENTED]` (guarda) + `[PROPOSED]` (endpoint/coordinador)
    - Al recibir `approved=True` de un actor `require_admin` (`AuditLog` obligatorio con `approved_by_user_id`), el coordinador re-verifica todas las precondiciones:
      - `download_status == "downloaded"`
      - `validation_status == "validated"`
      - `supported_by_active_adapter == True` (o adaptador multimodal habilitado en el release activo)
      - `ResourceCheckResult.passed == True` en el perfil activo
      - `execution_restricted == False`
    - Solo entonces transiciona `availability_status="available"`, `enabled=True`, `status="configured"` -> ejecuta `check_health()` del endpoint del worker -> al confirmar `runtime_available=True` y `health_status="healthy"`, `is_model_governance_routable(row)` pasa a **`True`**.

---

## 5. Cobertura Explícita de Todas las Familias de Modelos (Sin Asumir `vLLM` para Todo)

La selección de runtime en el Paso 6 parte de una matriz determinista por familia, arquitectura y formato de pesos. Ninguna familia no-LLM/no-VLM se fuerza sobre `vLLM`.

| # | Familia de Modelo | `model_family` en Catálogo / ORM | Runtime Objetivo (`SupportedRuntime`) | Modelos de Referencia | Estado Adaptador en NIRA Core | Particularidades Críticas de Onboarding y Aislamiento |
|---|---|---|---|---|---|---|
| **1** | **Language** *(Texto / Razonamiento / Código / Agentes)* | `language`, `language_multimodal` | `vllm` *(prod)*, `ollama` *(dev)* | `Qwen/Qwen3.6-35B-A3B-FP8`, `Qwen/Qwen3.6-35B-A3B` (`BF16`), `Qwen2.5-72B`, `Qwen2.5-Coder-32B`, `qwen2.5:0.5b` | `[IMPLEMENTED]` (`VLLMAdapter`, `OllamaAdapter`) | En H200 para Qwen3.6 exige `vllm>=0.19.0`, flags `--reasoning-parser qwen3 --tool-call-parser qwen3_coder`, soporte Hopper FP8 bloque-128 (`F8_E4M3` + `BF16` en `visual`/`mtp`). Residente permanente en GPU 0 (`TP=1`) o `TP=2` con NVLink si es `BF16` 72B. |
| **2** | **Vision** *(VLM `image-text-to-text`)* | `language_multimodal`, `vision` | `vllm` *(prod multimodal)*, `ollama` *(dev)* | `Qwen/Qwen3.6-35B-A3B-FP8`, `Qwen2.5-VL-32B-Instruct`, `llava:7b` | `[IMPLEMENTED]` (parcial: texto/base `image_url` en `VLLMAdapter`; OCR/tablas `[PENDING]` validación H200) | Verificar bloque visual `model.visual.*` en `BF16` y soporte `image_url` / `image_base64` sin superar contexto/memoria visual. Distinto de generación/edición de imágenes. |
| **3** | **Image Generation** *(Text-to-Image / futura edición)* | `image_generation` | `diffusers` | `Qwen/Qwen-Image-2512` *(T2I only)*; futuro `Qwen-Image-Edit*` | `[PENDING]` (`MediaGenerationAdapter` + worker `diffusers` aislado) | **Nunca `vLLM`.** Requiere `diffusers>=0.36.0.dev0` (`QwenImagePipeline`), estructura multi-carpeta (`text_encoder` + `transformer` + `vae` `53.74 GiB` BF16). Validar que `modalities.input=["text"]` (no ofrecer edición de imagen hasta catalogar `Qwen-Image-Edit*`). Lease en GPU 1 (`tasks:media`). |
| **4** | **Video Generation** *(T2V / I2V / TI2V)* | `video_generation` | `wan2.2-pytorch` *(primario oficial; `-Diffusers` solo si se cataloga repo espejo)* | `Wan-AI/Wan2.2-TI2V-5B`, `Wan-AI/Wan2.2-T2V-A14B`, `Wan-AI/Wan2.2-I2V-A14B` | `[PENDING]` (`MediaGenerationAdapter` + worker `wan2.2-pytorch` aislado) | **Nunca `vLLM`.** Checkpoints primarios mezclan `.safetensors` + `.pth` (`umT5-XXL`, `Wan2.x_VAE.pth`); requieren `Wan-Video/Wan2.2` + `FlashAttention3` en Hopper. Los modelos `A14B` (`117.5 GiB`) exigen **lease exclusivo de GPU 1** (`--offload_model True --convert_model_dtype`) y RAM host `>=256 GB`. |
| **5** | **Video Understanding** *(Análisis multimodal de video subido)* | `video_understanding` *(pipeline compuesto sobre `language_multimodal` + `audio_recognition`)* | `vllm` *(VLM)* + `qwen-asr` + `ffmpeg` *(orquestación en worker dedicado)* | `Qwen3.6-35B-A3B-*` + `FFmpeg` + `Qwen3-ASR-1.7B` (+ opt. `ForcedAligner-0.6B`) | `[PENDING]` (`VideoUnderstandingAdapter`) | Estrictamente separado de generación de video. El onboarding valida el worker orquestador comprobando: binario `ffmpeg` presente, límite `224k` video tokens / FPS adaptativo, extracción WAV 16 kHz para `qwen-asr` y alineación temporal `[t_start, t_end]`. |
| **6** | **ASR** *(Speech-to-Text)* | `audio_recognition` | `qwen-asr` *(worker aislado con backend `vllm` o `transformers`)* | `Qwen/Qwen3-ASR-1.7B` (+ opcional `Qwen/Qwen3-ForcedAligner-0.6B`) | `[PENDING]` (`AudioAdapter.transcribe`) | **No usar `VLLMAdapter` de chat.** Requiere paquete oficial `qwen-asr` en worker aislado. El onboarding verifica soporte de 30 idiomas (incluido `Spanish`) y valida contrato de marcas de tiempo: `timestamps` solo disponibles en modo offline si `ForcedAligner-0.6B` (`<=5 min`) está co-onboarded; `null` en streaming. |
| **7** | **TTS** *(Text-to-Speech)* | `audio_generation` | `qwen-tts` *(worker aislado `Transformers + FA2`)* | `Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice` *(alt. `-VoiceDesign` / `-Base`)* | `[PENDING]` (`AudioAdapter.synthesize`) | **Nunca `vLLM` estándar.** Incluye `speech_tokenizer/` (`4.21 GiB`). El onboarding valida latencia de primer paquete Dual-Track (`~97 ms` doc.) y exige **nota de revisión humana obligatoria** para español mexicano (sus 9 timbres preset son nativos zh/en/ja/ko). |
| **8a** | **Embeddings (RAG)** | `rag_embedding` | `tei` *(primario H200)*, `sentence-transformers`, `vllm` *(pooler)*, `ollama` *(dev)* | `Qwen/Qwen3-Embedding-0.6B`, `mxbai-embed-large:latest` *(dev)* | `[PENDING]` (`RetrievalAdapter.embed` en prod; `Ollama` dev parcial) | **Preferir `tei>=1.7.2`** (o `vllm>=0.8.5` / `sentence-transformers>=2.7.0`). El onboarding verifica que la dimensión de salida configurada sea `1024` (MRL `32–1024`) para coincidir exactamente con `DocumentChunk.embedding = Vector(1024)` en PostgreSQL. |
| **8b** | **Reranking (RAG)** | `rag_reranking` | `sentence-transformers` *(CrossEncoder)* | `Qwen/Qwen3-Reranker-8B` | `[PENDING]` (`RetrievalAdapter.rerank`) | **Incompatible con `tei` nativo sin conversión:** usa `Qwen3ForCausalLM` con `1_LogitScore/` (`yes`/`no` logits) y `Transformers>=4.51.0`. El paso 6 prohíbe asignar `tei` a este modelo salvo manifiesto explícito convertido y validado. |

---

## 6. Esquema Versionado de Manifiesto (`schema_version`) y Ejemplos Multi-Runtime

### 6.1 Contrato del Manifiesto (`ModelManifestSpec` `v1.0` -> `v1.1` `[PROPOSED]`)

La base `schema_version: "1.0"` ya existe en [`ModelManifestSpec`](../../backend/app/core/registry/onboarding.py) (`[IMPLEMENTED]`). Para soportar automatización completa de los 13 pasos en las 8+ familias sin perder retrocompatibilidad con `1.0`, se especifica la extensión retrocompatible `1.1` (`[PROPOSED]`):

| Campo | Versión | Tipo / Restricción | Propósito en Onboarding |
|---|---|---|---|
| `schema_version` | `1.0` `[IMPLEMENTED]` | `Literal["1.0", "1.1"]` | Control de esquema y migración de parseo. |
| `model_id`, `name`, `model_family`, `provider` | `1.0` `[IMPLEMENTED]` | `str` | Identidad canónica en `ModelRecordORM` (`models.id`). |
| `runtime` | `1.0` `[IMPLEMENTED]` | `SupportedRuntime` | Motor objetivo verificado (nunca inferido ciegamente a `vllm`). |
| `runtime_model_id`, `revision`, `source_url`, `license` | `1.0` `[IMPLEMENTED]` | `str`, SHA commit HF, URL | Procedencia inmutable, descarga reproducible y auditoría legal. |
| `modalities`, `capabilities` | `1.0` `[IMPLEMENTED]` | `ModelModalities`, `list[str]` | Modalidades exactas (`input`, `output`) y capacidades canónicas. |
| `architecture`, `parameter_count`, `precision`, `quantization`, `engine_version` | `1.0` `[IMPLEMENTED]` | `str` | Validación técnica de formato, pesos y versión mínima de worker. |
| `minimum_vram_gb`, `recommended_vram_gb`, `gpu_assignment`, `supported_profiles` | `1.0` `[IMPLEMENTED]` | `float`, `GPUAssignment`, `list[str]` | Validación de recursos por GPU (`141.0 GB` H200 / `8.0 GB` dev) y `TP`/`NVLink`. |
| `context_window`, `maximum_resolution`, `maximum_video_duration_sec`, `max_concurrency`, `usage_mode` | `1.0` `[IMPLEMENTED]` | `int \| None`, `str \| None`, `float \| None` | Restricciones de ejecución y `context_window=None` para no-LLMs. |
| `artifact_size_gb` / `artifact_checksums` | `1.1` `[PROPOSED]` | `float`, `dict[str, str]` | Verificación de espacio en NVMe y checksum SHA-256 de archivos clave. |
| `residency_policy`, `gpu_lease_mode` | `1.1` `[PROPOSED]` | `always_resident \| resident_on_demand`, `shared \| exclusive` | Expresa exclusividad de GPU 1 (ej. `Wan2.2-A14B` = `exclusive`). |
| `worker_requirements` | `1.1` `[PROPOSED]` | `{python_packages, system_bins, min_cuda_arch, min_host_ram_gb}` | Entrada formal al Paso 7 (`check_dependencies`) y Paso 8. |
| `smoke_test_profile` | `1.1` `[PROPOSED]` | `{suite, inputs_ref, assertions, max_ttft_ms, max_peak_vram_gb}` | Define el smoke test reproducible del Paso 10 por familia. |
| `license_restrictions` | `1.1` `[PROPOSED]` | `{spdx_id, gated, root_license_present, human_review_required, policy_notes}` | Gate legal/calidad previo a Paso 12 (`AdminApprovalRequest`). |

### 6.2 Ejemplos Realistas de Manifiestos por Runtime

#### Ejemplo A — `vllm` (`Qwen/Qwen3.6-35B-A3B-FP8`: Lenguaje + Visión + Video Understanding)

```yaml
schema_version: "1.1"
model_id: "qwen3-6-35b-a3b-fp8"
name: "Qwen3.6 35B-A3B (FP8)"
model_family: "language_multimodal"
provider: "Qwen (Alibaba Cloud)"
runtime: "vllm"
runtime_model_id: "Qwen/Qwen3.6-35B-A3B-FP8"
revision: "c653bba46dfa"
source_url: "https://huggingface.co/Qwen/Qwen3.6-35B-A3B-FP8"
license: "apache-2.0"
architecture: "Qwen3_5MoeForConditionalGeneration"
parameter_count: "35.95B total (~3B active MoE; 34.45B F8_E4M3 + 1.50B BF16)"
precision: "FP8_E4M3 + BF16 (visual/MTP/norms)"
quantization: "FP8 (block-128 E4M3)"
engine_version: ">=0.19.0"
artifact_size_gb: 37.49
minimum_vram_gb: null
recommended_vram_gb: 75.0
gpu_assignment:
  device_ids: [0]
  tensor_parallel_size: 1
  nvlink_required: false
  max_vram_gb: 126.9
residency_policy: "always_resident"
gpu_lease_mode: "shared"
supported_profiles: ["h200-catalog-fp8-primary"]
modalities:
  input: ["text", "image", "video"]
  output: ["text"]
capabilities: ["text", "chat", "streaming", "tool_calling", "reasoning", "vision", "video_analysis", "json_mode", "agent"]
context_window: 262144
maximum_resolution: "native Qwen3.6 vision encoder (224k video tokens override)"
maximum_video_duration_sec: null
max_concurrency: 16
usage_mode: "both"
worker_requirements:
  python_packages: ["vllm>=0.19.0"]
  system_bins: ["ffmpeg"]
  min_cuda_arch: "sm_90"
  launch_flags: ["--reasoning-parser", "qwen3", "--tool-call-parser", "qwen3_coder", "--quantization", "fp8"]
smoke_test_profile:
  suite: "vlm_chat_tools_v1"
  max_peak_vram_gb: 95.0
  assertions: ["sse_stream_non_empty", "valid_tool_call_json", "image_ocr_es_mx"]
```

#### Ejemplo B — `diffusers` (`Qwen/Qwen-Image-2512`: Generación de Imágenes T2I)

```yaml
schema_version: "1.1"
model_id: "qwen-image-2512"
name: "Qwen Image 2512 (T2I)"
model_family: "image_generation"
provider: "Qwen (Alibaba Cloud)"
runtime: "diffusers"
runtime_model_id: "Qwen/Qwen-Image-2512"
revision: "25468b98e327"
source_url: "https://huggingface.co/Qwen/Qwen-Image-2512"
license: "apache-2.0"
architecture: "QwenImagePipeline"
parameter_count: "20.43B MMDiT + Qwen2.5-VL text_encoder (15.45 GiB) + VAE (0.24 GiB)"
precision: "BF16"
quantization: "none"
engine_version: ">=0.36.0.dev0"
artifact_size_gb: 57.70
minimum_vram_gb: null
recommended_vram_gb: 68.0
gpu_assignment:
  device_ids: [1]
  tensor_parallel_size: 1
  nvlink_required: false
  max_vram_gb: 126.9
residency_policy: "resident_on_demand"
gpu_lease_mode: "shared"
supported_profiles: ["h200-catalog-fp8-primary", "h200-catalog-media-lease"]
modalities:
  input: ["text"]
  output: ["image"]
capabilities: ["image_generation"]
context_window: null
maximum_resolution: "1664x928 (16:9), 1328x1328 (1:1), 928x1664 (9:16)"
maximum_video_duration_sec: null
max_concurrency: 1
usage_mode: "both"
worker_requirements:
  python_packages: ["torch>=2.5", "diffusers>=0.36.0.dev0", "transformers>=4.51.0", "safetensors"]
  min_cuda_arch: "sm_90"
smoke_test_profile:
  suite: "image_t2i_v1"
  resolution: "1328x1328"
  steps: 4
  max_peak_vram_gb: 85.0
  assertions: ["valid_png_output", "non_black_image", "vram_released_post_unload"]
```

#### Ejemplo C — `wan2.2-pytorch` (`Wan-AI/Wan2.2-T2V-A14B`: Generación de Video Exclusiva GPU 1)

```yaml
schema_version: "1.1"
model_id: "wan2-2-t2v-a14b"
name: "Wan 2.2 T2V A14B"
model_family: "video_generation"
provider: "Wan-AI (Alibaba Wan Team)"
runtime: "wan2.2-pytorch"
runtime_model_id: "Wan-AI/Wan2.2-T2V-A14B"
revision: "c8c270b13ee0"
source_url: "https://huggingface.co/Wan-AI/Wan2.2-T2V-A14B"
license: "apache-2.0"
architecture: "Wan2_2_MoE_T2V"
parameter_count: "27B MoE total (14B active/step) + umT5-XXL + Wan2.1-VAE"
precision: "BF16 (.safetensors + .pth)"
quantization: "none"
engine_version: "Wan-Video/Wan2.2 main"
artifact_size_gb: 126.20
minimum_vram_gb: 80.0
recommended_vram_gb: 120.0
gpu_assignment:
  device_ids: [1]
  tensor_parallel_size: 1
  nvlink_required: false
  max_vram_gb: 126.9
residency_policy: "resident_on_demand"
gpu_lease_mode: "exclusive"
supported_profiles: ["h200-catalog-video-exclusive"]
modalities:
  input: ["text"]
  output: ["video"]
capabilities: ["video_generation"]
context_window: null
maximum_resolution: "1280x720"
maximum_video_duration_sec: 5.0
max_concurrency: 1
usage_mode: "both"
worker_requirements:
  python_packages: ["torch>=2.5", "flash-attn>=2.7", "xfuser", "decord"]
  min_cuda_arch: "sm_90"
  min_host_ram_gb: 256
  runtime_flags: ["--offload_model", "True", "--convert_model_dtype"]
license_restrictions:
  spdx_id: "Apache-2.0"
  gated: false
  root_license_present: false
  policy_notes: "Requiere moderacion conforme clausula de uso responsable Wan 2.2"
smoke_test_profile:
  suite: "video_t2v_v1"
  resolution: "832x480"
  duration_sec: 2.0
  max_peak_vram_gb: 126.0
  assertions: ["valid_mp4_container", "non_zero_frames", "exclusive_lease_released"]
```

#### Ejemplo D — `qwen-asr`, `qwen-tts`, `tei` y `sentence-transformers` (Audio y RAG en JSON/YAML)

```json
{
  "schema_version": "1.1",
  "manifests": [
    {
      "model_id": "qwen3-asr-1-7b",
      "name": "Qwen3 ASR 1.7B",
      "model_family": "audio_recognition",
      "provider": "Qwen (Alibaba Cloud)",
      "runtime": "qwen-asr",
      "runtime_model_id": "Qwen/Qwen3-ASR-1.7B",
      "revision": "7278e1e70fe2",
      "license": "apache-2.0",
      "modalities": { "input": ["audio"], "output": ["text"] },
      "capabilities": ["audio_transcription", "language_detection"],
      "precision": "BF16",
      "quantization": "none",
      "engine_version": "qwen-asr>=0.1.0",
      "recommended_vram_gb": 10.0,
      "gpu_assignment": { "device_ids": [1], "tensor_parallel_size": 1, "nvlink_required": false, "max_vram_gb": 126.9 },
      "context_window": null,
      "max_concurrency": 16,
      "usage_mode": "both"
    },
    {
      "model_id": "qwen3-tts-12hz-1-7b-customvoice",
      "name": "Qwen3 TTS 12Hz 1.7B CustomVoice",
      "model_family": "audio_generation",
      "provider": "Qwen (Alibaba Cloud)",
      "runtime": "qwen-tts",
      "runtime_model_id": "Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice",
      "revision": "0c0e3051f131",
      "license": "apache-2.0",
      "modalities": { "input": ["text"], "output": ["audio"] },
      "capabilities": ["audio_generation", "streaming"],
      "precision": "BF16",
      "quantization": "none",
      "engine_version": "QwenLM/Qwen3-TTS main",
      "recommended_vram_gb": 8.0,
      "gpu_assignment": { "device_ids": [1], "tensor_parallel_size": 1, "nvlink_required": false, "max_vram_gb": 126.9 },
      "context_window": null,
      "max_concurrency": 8,
      "usage_mode": "both"
    },
    {
      "model_id": "qwen3-embedding-0-6b",
      "name": "Qwen3 Embedding 0.6B",
      "model_family": "rag_embedding",
      "provider": "Qwen (Alibaba Cloud)",
      "runtime": "tei",
      "runtime_model_id": "Qwen/Qwen3-Embedding-0.6B",
      "revision": "97b0c614be4d",
      "license": "apache-2.0",
      "modalities": { "input": ["text"], "output": ["embedding"] },
      "capabilities": ["embedding"],
      "precision": "BF16",
      "quantization": "none",
      "engine_version": "tei>=1.7.2",
      "recommended_vram_gb": 3.5,
      "gpu_assignment": { "device_ids": [1], "tensor_parallel_size": 1, "nvlink_required": false, "max_vram_gb": 126.9 },
      "context_window": 32768,
      "max_concurrency": 64,
      "usage_mode": "both"
    },
    {
      "model_id": "qwen3-reranker-8b",
      "name": "Qwen3 Reranker 8B",
      "model_family": "rag_reranking",
      "provider": "Qwen (Alibaba Cloud)",
      "runtime": "sentence-transformers",
      "runtime_model_id": "Qwen/Qwen3-Reranker-8B",
      "revision": "77d193c791ed",
      "license": "apache-2.0",
      "modalities": { "input": ["text"], "output": ["rerank_score"] },
      "capabilities": ["rerank"],
      "precision": "BF16",
      "quantization": "none",
      "engine_version": "sentence-transformers>=3.0.0",
      "recommended_vram_gb": 22.0,
      "gpu_assignment": { "device_ids": [1], "tensor_parallel_size": 1, "nvlink_required": false, "max_vram_gb": 126.9 },
      "context_window": 32768,
      "max_concurrency": 16,
      "usage_mode": "both"
    }
  ]
}
```

---

## 7. Contratos de Validación, Smoke Tests y Aprobación Administrativa

### 7.1 Contratos Base (`[IMPLEMENTED]` en `onboarding.py`) y Extensiones (`[PROPOSED]`)

Los siguientes contratos ya existen en [`backend/app/core/registry/onboarding.py`](../../backend/app/core/registry/onboarding.py) y son la columna vertebral del pipeline:

1. **`DetectedModelArtifact` `[IMPLEMENTED]`:** salida del Paso 1 (`model_name`, `source_path`, `source_kind`, `revision`, `architecture`, `parameter_count`, `quantization`, `precision`, `artifact_size_gb`, `checksum_sha256`, `detected_modalities`, `manifest_present`).
2. **`ModelManifestSpec` `[IMPLEMENTED]`:** salida validada del Paso 2 (`schema_version`, `model_id`, `runtime`, `modalities`, `gpu_assignment`, `recommended_vram_gb`, `context_window`, `maximum_resolution`, `maximum_video_duration_sec`, `usage_mode`).
3. **`RuntimeCompatibilityResult` `[IMPLEMENTED]`:** salida del Paso 6 (`runtime`, `compatible`, `supported_by_active_adapter`, `required_engine_version`, `reasons`) — alineado con `test_b1_governance_routing.py`.
4. **`DependencyCheckResult` `[IMPLEMENTED]`:** salida del Paso 7 (`runtime`, `passed`, `missing_dependencies`, `notes`).
5. **`ResourceCheckResult` `[IMPLEMENTED]`:** salida del Paso 8 (`passed`, `required_vram_gb`, `available_vram_gb`, `target_device_ids`, `reasons`).
6. **`ModelValidationReport` `[IMPLEMENTED]`:** salida de los Pasos 9–10 (`model_id`, `revision`, `runtime`, `load_ok`, `inference_ok`, `measured_vram_gb`, `ttft_ms`, `verdict`, `diagnostics`, `failure_reason`, `validated_at`).
7. **`AdminApprovalRequest` `[IMPLEMENTED]`:** entrada al Paso 12 (`model_id`, `requested_availability`, `validation_report`, `approved`, `approved_by_user_id`, `reason`).

Extensiones `[PROPOSED]` para la implementación concreta (Bloques B5/B6+):
- **`ModelValidationReportRecordORM` `[PROPOSED]`:** tabla hija `model_validation_reports` (`id`, `model_id` FK, `revision`, `runtime`, `engine_version`, `hardware_snapshot`, `vram_baseline_gb`, `vram_peak_gb`, `vram_post_unload_gb`, `load_time_s`, `unload_time_s`, `smoke_metrics` JSONB, `verdict`, `report_uri`, `created_at`) para conservar historial inmutable alineado con [`MODEL_BENCHMARK_PLAN.md`](../../docs/MODEL_BENCHMARK_PLAN.md).
- **`WorkerCapabilityProbe` `[PROPOSED]`:** contrato HTTP interno `GET /internal/capabilities` y `POST /internal/validate` expuesto únicamente en `nira-internal` por cada worker GPU aislado, devolviendo versiones de paquetes instalados, estado NVML, y ejecutando carga + smoke test + descarga limpia sin que FastAPI toque CUDA.

### 7.2 Matriz de Smoke Tests Reproducibles por Familia (Paso 10) `[PROPOSED]`

| Familia / Runtime | Prueba Mínima de Carga e Inferencia | Criterio de Éxito (`verdict = "passed"`) |
|---|---|---|
| **Language (`vllm` / `ollama`)** | Prompt chat + stream SSE + 1 llamada `tool_calling` JSON estricto | `load_ok=True`, `ttft_ms` registrado, stream sin errores, JSON parseable, `measured_vram_gb <= max_budget`. |
| **Vision (`vllm` / `ollama`)** | Imagen sintética con texto conocido + prompt OCR | `load_ok=True`, texto esperado presente en salida, `measured_vram_gb <= max_budget`. |
| **Image Gen (`diffusers`)** | Prompt corto T2I (`4` pasos en smoke / resolución base) + descarga VRAM | Imagen PNG/WebP válida no vacía, `vram_post_unload` dentro de `±0.5 GB` del baseline. |
| **Video Gen (`wan2.2-pytorch`)** | Clip corto (`480p`, `2s`, lease exclusivo GPU 1) + descarga VRAM | MP4 decodificable con `>0` frames, `vram_peak <= 126.9 GB`, `vram_post_unload` dentro de `±0.5 GB`, lock Redis liberado. |
| **Video Understanding (Pipeline)** | Clip MP4 sintético `5s` con tono/voz + texto superpuesto | `FFmpeg` extrae frames + WAV 16 kHz, `qwen-asr` transcribe y `vLLM` emite `VideoTimeline` temporal válido. |
| **ASR (`qwen-asr`)** | Audio WAV 16 kHz en español (`"Prueba de transcripción NIRA"`) | Transcripción no vacía en `es`, WER acotado en muestra fija; si `ForcedAligner` está activo, timestamps monótonos. |
| **TTS (`qwen-tts`)** | Frase corta con `language="Spanish"` en modo streaming | Primer chunk `< 500 ms` en smoke (comparar vs `~97 ms`), PCM/WAV válido no silencioso; flag `human_es_mx_review_pending` adjunto. |
| **Embeddings (`tei` / `st` / `vllm`)** | Batch de 2 textos (español/inglés) | Exactamente 2 vectores normalizados de dimensión `1024` (`len == 1024`, sin `NaN`). |
| **Reranking (`sentence-transformers`)** | Query + 2 documentos (1 relevante, 1 distractor) | Scores ordenan `doc_relevante > doc_distractor` en `[0.0, 1.0]` vía logit `yes`/`no`. |

---

## 8. Plan de Integración Segura sobre Block 1 (Sin Regresiones)

1. **Promover `H200CatalogManifest` `[PROPOSED]`:** mover la validación de [`test_model_catalog_h200.py`](../../backend/tests/unit/test_model_catalog_h200.py) a `backend/app/config/model_catalog.py` y unificar el mapeo de campos hacia `ModelManifestSpec` (`runtime`, `estimated_size_gb`, `estimated_vram_gb`, `gpu_assignment`, `max_concurrency`).
2. **Ampliar `ModelProfileEntry` y `Settings` `[PROPOSED]`:** extender `ModelProfileEntry.runtime` en [`model_profiles.py`](../../backend/app/config/model_profiles.py) a `SupportedRuntime` y hacer `context_window` `int | None`, manteniendo intactos los perfiles productivos actuales (`prod-h200-dual`, `prod-h200-bf16-sequential`).
3. **Implementar proveedores concretos de Onboarding `[PENDING]`:**
   - `FilesystemDiscoveryProvider` (`backend/app/core/registry/discovery.py`) para escanear `HF_HUB_CACHE` / directorios de modelos / `Ollama`.
   - `HostCompatibilityChecker` (`backend/app/core/registry/compatibility.py`) consultando workers vía HTTP interno (`httpx`, cero imports GPU en FastAPI).
   - `WorkerValidationRunner` (`backend/app/core/registry/validation.py`) y `PostgresOnboardingCoordinator` (`backend/app/core/registry/coordinator.py`).
4. **Exponer endpoints admin dedicados `[PENDING]`:** bajo [`models.py`](../../backend/app/gateway/routes/models.py) con `require_admin` + `write_audit_log`:
   - `POST /api/v1/models/onboarding/discover`
   - `POST /api/v1/models/{model_id}/onboarding/validate`
   - `POST /api/v1/models/{model_id}/onboarding/approve`
5. **Conectar adaptadores multimodales `[PENDING]`:** a medida que cada worker aislado entre en servicio (`diffusers`, `wan2.2-pytorch`, `qwen-asr`, `qwen-tts`, `tei`, `sentence-transformers`), registrar su fábrica en `AdapterManager` (o en sus adaptadores especializados de media/audio/retrieval) para que `supported_by_active_adapter` pase de `False` a `True`.

---

## 9. Criterios de Aceptación y Pruebas Obligatorias `[PROPOSED]`

Ninguna implementación del módulo de onboarding podrá considerarse completa sin superar todas las pruebas siguientes:

1. **Invariante de aislamiento de dependencias:** test automatizado verifica que importar toda la app FastAPI (`app.main`) no importa `torch`, `vllm`, `diffusers`, `transformers`, `qwen_asr`, `qwen_tts` ni `sentence_transformers`, y `backend/pyproject.toml` mantiene cero dependencias GPU pesadas.
2. **Invariante no-enrutable post-descubrimiento y post-validación:**
   - Un modelo detectado en Paso 1–2 se registra con `enabled=False`, `availability_status="catalogued"` (o `"downloaded"` tras SHA OK) y `routable=False`.
   - Un modelo que aprueba Paso 10–11 pasa a `validation_status="validated"`, `availability_status="validated"`, **`enabled=False`** y **`routable=False`**.
   - `ModelSelector` y `CoreInferenceService` rechazan cualquier ejecución hasta completar el Paso 13 (`approved=True` por admin + runtime `healthy`).
3. **No asunción de `vLLM` para multimodales:** test paramétrico sobre las 8+ familias comprueba que `determine_runtime` selecciona `diffusers` para `Qwen-Image-2512`, `wan2.2-pytorch` para `Wan2.2-*`, `qwen-asr` para `Qwen3-ASR-1.7B`, `qwen-tts` para `Qwen3-TTS`, `tei` para `Qwen3-Embedding-0.6B` y `sentence-transformers` para `Qwen3-Reranker-8B` (rechazando asignar `tei` a `Qwen3-Reranker-8B` o `vllm` a difusión/TTS).
4. **Validación estricta de recursos y conflictos GPU:**
   - En `development`, bloquea VRAM `> 8.0 GB`, `TP > 1` y `gemma4:12b`.
   - En `production` (`2× H200`), rechaza superar `126.9 GB` utilizables por GPU, rechaza `TP > 1` sin `nvlink_required=True` y detecta conflicto entre `Wan2.2-A14B` (`exclusive`) y `Qwen-Image-2512` en GPU 1.
5. **Fallos y limpieza segura:** ante fallo de SHA-256, dependencia faltante en worker, OOM simulado o fallo de smoke test, el coordinador persiste `validation_status="failed"`, `availability_status="failed"`, `enabled=False`, libera locks/leases en Redis y escribe entrada en `AuditLog`.
6. **Gobernanza administrativa y `AuditLog`:** un actor sin rol `admin` recibe HTTP `403` en `approve`; aprobar un modelo con `verdict="failed"`, `download_status!="downloaded"` o `supported_by_active_adapter=False` es rechazado con HTTP `422` y cero cambios en `routable`.
```

He verificado todos los archivos reales de `feature/prelaunch-block-1-governance` en modo estrictamente de solo lectura (`git status` y archivos de trabajo intactos). Todos los enlaces internos usan rutas relativas `../../...` válidas desde `docs/parallel/MODEL_ONBOARDING_DESIGN.md`.
