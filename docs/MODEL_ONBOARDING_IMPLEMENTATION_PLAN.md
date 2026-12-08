# NIRA SPACE — Plan de Implementación Técnica: Model Onboarding Automatizado Multi-Runtime

> **Rama auditada:** `feature/post-b1-platform-integration` (sobre Bloque 1 `B1` completado).  
> **Naturaleza del documento:** Especificación arquitectónica y plan de implementación directamente ejecutable para el siguiente bloque backend de NIRA SPACE.  
> **Principio rector:** Cero registros paralelos; toda automatización opera sobre la tabla única [`models`](../backend/app/storage/models.py#L89-L147) y la guarda de gobernanza [`is_model_governance_routable`](../backend/app/core/registry/service.py#L82-L100), manteniendo los procesos web FastAPI estrictamente aislados de dependencias GPU (`torch`, `vllm`, `diffusers`, `transformers`, `qwen_asr`, `qwen_tts`, `sentence_transformers`).

---

## Tabla de Contenidos

1. [Estado Real Auditado en Bloque 1 (`B1`) y Discrepancias Detectadas](#1-estado-real-auditado-en-bloque-1-b1-y-discrepancias-detectadas)
2. [Normalización Completa: `h200_catalog.yaml` ↔ `ModelManifestSpec` ↔ `ModelRecordORM`](#2-normalización-completa-h200_catalogyaml--modelmanifestspec--modelrecordorm)
3. [Flujo Automatizado End-to-End de 15 Pasos](#3-flujo-automatizado-end-to-end-de-15-pasos)
4. [Especificación Multi-Runtime (Contratos, Health Checks, Smoke Tests y Artefactos)](#4-especificación-multi-runtime-contratos-health-checks-smoke-tests-y-artefactos)
5. [Rollback Transaccional y Cuarentena](#5-rollback-transaccional-y-cuarentena)
6. [Plan de Implementación, API, Colas Redis y Matriz de Pruebas](#6-plan-de-implementación-api-colas-redis-y-matriz-de-pruebas)

---

## 1. Estado Real Auditado en Bloque 1 (`B1`) y Discrepancias Detectadas

### 1.1 Inventario Exacto de Símbolos, Esquemas, Enums e Invariantes Existentes

#### A. Persistencia ORM y Migración `0005`
- **Modelo ORM [`ModelRecordORM`](../backend/app/storage/models.py#L89-L147)** (`__tablename__ = "models"`):
  - **Identidad y runtime:** `id` (`String(128)`, PK), `name` (`String(255)`), `description` (`Text`, default `""`), `provider` (`String(64)`), `runtime` (`String(64)`), `runtime_model_id` (`String(255)`), `endpoint` (`String(512)`).
  - **Capacidades y recursos base:** `modalities` (`PortableJSON`), `capabilities` (`PortableJSON`), `estimated_size_gb` (`Float`), `estimated_vram_gb` (`Float`), `quantization` (`String(64)`, default `"unknown"`), `gpu_assignment` (`PortableJSON`), `residency_policy` (`String(64)`), `priority` (`Integer`, default `50`), `context_window` (`Integer`, **`nullable=True`**), `max_concurrency` (`Integer`, default `1`), `experimental_local` (`Boolean`, default `False`), `inference_config` (`PortableJSON`, default `dict`).
  - **Estado operativo legado/runtime:** `status` (`String(32)`, default `"configured"`), `enabled` (`Boolean`, default `False`), `runtime_available` (`Boolean`, default `False`), `is_active` (`Boolean`, default `False`), `health_status` (`String(32)`, default `"unknown"`), `last_health_check_at` (`DateTime(timezone=True)`, nullable).
  - **14 columnas de gobernanza añadidas en [`0005_model_catalog_governance.py`](../backend/alembic/versions/0005_model_catalog_governance.py#L21-L82):**
    - Metadatos de procedencia y hardware: `model_family` (`String(64)`), `revision` (`String(64)`), `source_url` (`String(512)`), `license` (`String(128)`), `parameter_count` (`String(128)`), `precision` (`String(64)`), `engine_version` (`String(128)`), `minimum_vram_gb` (`Float`), `supported_profiles` (`PortableJSON` / `JSONB` `server_default='[]'::jsonb`), `maximum_resolution` (`String(128)`), `maximum_video_duration_sec` (`Float`).
    - Ejes de ciclo de vida: `download_status` (`String(32)`, default `"not_downloaded"`), `validation_status` (`String(32)`, default `"unvalidated"`), `availability_status` (`String(32)`, default `"catalogued"`).
  - **Índice compuesto ([`models.py`](../backend/app/storage/models.py#L359-L365)):** `ix_models_governance_routable` sobre `("enabled", "download_status", "validation_status", "availability_status")`.
- **Tablas auxiliares ya disponibles para auditoría y colas ([`models.py`](../backend/app/storage/models.py#L228-L355)):**
  - `Task` (`tasks`): `task_type`, `queue_lane`, `status`, `priority`, `assigned_model_id`, `input_payload`, `result_payload`, `error_message`, `started_at`, `completed_at`.
  - `AuditLog` (`audit_logs`): registrada mediante [`write_audit_log()`](../backend/app/observability/audit.py#L9-L32).
  - `DocumentChunk` (`document_chunks`): columna `embedding` de tipo `Vector(1024)` en PostgreSQL (`pgvector`).

#### B. Enums y Esquemas de Registro ([`backend/app/core/registry/schemas.py`](../backend/app/core/registry/schemas.py))
- **`SupportedRuntime`** (`L10-L20`): `"ollama" | "vllm" | "diffusers" | "wan2.2-pytorch" | "qwen-asr" | "qwen-tts" | "tei" | "sentence-transformers" | "future"`.
- **`DownloadStatus`** (`L21`): `"not_downloaded" | "downloading" | "downloaded" | "failed"`.
- **`ValidationStatus`** (`L22`): `"unvalidated" | "validating" | "validated" | "failed"`.
- **`AvailabilityStatus`** (`L23-L31`): `"catalogued" | "downloaded" | "validated" | "available" | "unavailable" | "failed" | "disabled"`.
- **`UsageMode`** (`L32`): `"both" | "auto" | "manual"`.
- **Esquemas de API existentes:** `ModelRegisterRequest` (`L35-L83`, con `@model_validator` `validate_vram_limit` que impide que `estimated_vram_gb` o `minimum_vram_gb` superen `gpu_assignment.max_vram_gb * tensor_parallel_size`), `ModelUpdateRequest` (`L85-L115`), `ModelPublicResponse` (`L118-L162`, oculta `endpoint` interno y expone `routable: bool`), `RuntimeHealthSummary` (`L165-L173`), `ModelsHealthResponse` (`L176-L179`).

#### C. Contratos Puros de Onboarding ([`backend/app/core/registry/onboarding.py`](../backend/app/core/registry/onboarding.py))
- **7 DTOs Pydantic v2:**
  - `DetectedModelArtifact` (`L16-L33`): `model_name`, `source_path`, `source_kind` (`"local_dir" | "huggingface_cache" | "ollama_manifest" | "custom"`), `revision`, `architecture`, `parameter_count`, `quantization`, `precision`, `artifact_size_gb`, `checksum_sha256`, `detected_modalities`, `manifest_present`.
  - `ModelManifestSpec` (`L35-L64`): `schema_version` (default `"1.0"`), `model_id`, `name`, `model_family`, `provider`, `runtime: SupportedRuntime`, `runtime_model_id`, `revision`, `source_url`, `license`, `modalities: ModelModalities`, `capabilities`, `architecture`, `parameter_count`, `precision`, `quantization` (default `"unknown"`), `engine_version`, `minimum_vram_gb`, `recommended_vram_gb` (`gt=0.0`), `gpu_assignment: GPUAssignment`, `supported_profiles`, `context_window`, `maximum_resolution`, `maximum_video_duration_sec`, `max_concurrency` (`ge=1`), `usage_mode: UsageMode = "both"`.
  - `RuntimeCompatibilityResult` (`L66-L73`): `runtime`, `compatible`, `supported_by_active_adapter`, `required_engine_version`, `reasons`.
  - `DependencyCheckResult` (`L76-L82`): `runtime`, `passed`, `missing_dependencies`, `notes`.
  - `ResourceCheckResult` (`L85-L92`): `passed`, `required_vram_gb`, `available_vram_gb`, `target_device_ids`, `reasons`.
  - `ModelValidationReport` (`L95-L108`): `model_id`, `revision`, `runtime`, `load_ok`, `inference_ok`, `measured_vram_gb`, `ttft_ms`, `verdict` (`"passed" | "failed"`), `diagnostics`, `failure_reason`, `validated_at`.
  - `AdminApprovalRequest` (`L111-L119`): `model_id`, `requested_availability: AvailabilityStatus = "available"`, `validation_report`, `approved: bool = False`, `approved_by_user_id`, `reason`.
- **4 Interfaces ABC (`L122-L192`):**
  - `ModelDiscoveryProvider`: `detect_installed_models()`, `read_manifest(artifact)`.
  - `ModelCompatibilityChecker`: `determine_runtime(manifest, artifact=None)`, `check_dependencies(runtime)`, `check_resources(manifest)`.
  - `ModelValidationRunner`: `run_validation(manifest, *, endpoint)`.
  - `ModelOnboardingCoordinator`: `register_discovered_model(manifest, *, downloaded=False)`, `record_validation_result(model_id, report)`, `request_admin_approval(request)`.

#### D. Invariantes de Gobernanza en Servicio ([`backend/app/core/registry/service.py`](../backend/app/core/registry/service.py))
- **`is_model_governance_routable(row)` (`L82-L100`)** devuelve `True` únicamente si se cumplen **todas** estas condiciones:
  1. `not cfg.get("execution_restricted", False)` y sin `cfg.get("restricted_reason")`.
  2. `get_model_usage_mode(row)` (`L57-L79`) retorna `mode_ok == True` (sin conflictos entre `usage_mode`, `allow_auto` y `allow_manual`).
  3. `row.enabled is True` y `row.status != "disabled"`.
  4. `row.download_status == "downloaded"`.
  5. `row.validation_status == "validated"`.
  6. `row.availability_status == "available"`.
  7. `row.runtime_available is True` y `row.health_status == "healthy"`.
  8. `bool((row.endpoint or "").strip())` y `bool((row.runtime_model_id or "").strip())`.
  9. `row.max_concurrency >= 1`.
- **`evaluate_eligibility(...)` (`L602-L716`)** agrega sobre lo anterior:
  - `self.adapter_manager.supports_runtime(row.runtime)` (`L628`).
  - Validación de `ModelModalities` (`L635`) y `GPUAssignment` (`L652`).
  - Compatibilidad con `usage_mode` solicitado (`"auto"` vs `"manual"`, `L647-L650`).
  - Restricciones de entorno (`L668-L682`): en `development`/`test` impide `estimated_vram_gb > local_gpu_max_vram_gb` (`8.0 GB`), `tensor_parallel_size != 1` y `gemma4:12b`; en `production` impide `(estimated_vram_gb / tensor_parallel_size) > 141.0` y `tensor_parallel_size > 1` sin `nvlink_required=True`.
  - Límites de `context_window` (`max_tokens > row.context_window` cuando `context_window is not None`), `required_output_modalities` y `validate_capabilities()`.
- **`assert_execution_eligible(...)` (`L718-L795`)** recarga la fila fresca (`populate_existing=True` en `L730`) justo antes de ejecutar inferencia (`CoreInferenceService._reverify_pre_execution`), cerrando la ventana de condición de carrera entre selección del router e invocación del adaptador.
- **`check_health()` (`L435-L530`):** comentario explícito en `L494-L496` — sincroniza metadatos operativos (`context_window`, `quantization`, `_merge_measured_capabilities`) solo para `ollama`/`vllm`, pero **nunca** autopromueve `download_status`, `validation_status` ni `availability_status`.

---

### 1.2 Discrepancias, Brechas y Riesgos Auditados en el Código Real

| # | Componente / Archivo | Discrepancia o Brecha Exacta Verificada | Impacto en Onboarding y Solución Requerida |
|---|---|---|---|
| **D1** | Ruta de catálogos vs prompt (`config/models/h200_catalog.yaml`, `backend/config/`) | `h200_catalog.yaml` reside en [`config/models/h200_catalog.yaml`](../config/models/h200_catalog.yaml) (verificado en [`test_model_catalog_h200.py#L11`](../backend/tests/unit/test_model_catalog_h200.py#L11)), **no** en `backend/config/h200_catalog.yaml`. Además, el perfil dev se llama [`models.development.yaml`](../backend/config/models.development.yaml) (no `models.dev.yaml`). | Configurar `Settings.h200_catalog_path` apuntando a `WORKSPACE_ROOT / "config" / "models" / "h200_catalog.yaml"` y no asumir `BACKEND_ROOT / "config"`. |
| **D2** | Estado terminal `"routable"` vs `"available"` ([`schemas.py#L23-L31`](../backend/app/core/registry/schemas.py#L23-L31), [`service.py#L93`](../backend/app/core/registry/service.py#L93)) | `AvailabilityStatus` solo admite `"catalogued" \| "downloaded" \| "validated" \| "available" \| "unavailable" \| "failed" \| "disabled"`. **No existe** un literal `"routable"` ni `"active"` en `availability_status`. `routable` es el predicado booleano calculado por `is_model_governance_routable(row)` cuando `availability_status == "available"` + `enabled=True` + `download_status="downloaded"` + `validation_status="validated"` + `runtime_available=True` + `health_status="healthy"`. | El coordinador de onboarding debe persistir `availability_status="available"` (y nunca `"routable"`) al aprobar en el Paso 14, y exponer `routable: bool` en `ModelPublicResponse`. |
| **D3** | `ModelProfileEntry` limitado en [`model_profiles.py#L28-L49`](../backend/app/config/model_profiles.py#L28-L49) | `ModelProfileEntry.runtime` (`L33`) restringe a `Literal["ollama", "vllm", "future"]`; `context_window` (`L45`) exige `int = Field(gt=0)` (no nullable); `status` (`L43`) solo admite `"available" \| "unavailable" \| "degraded"`; faltan las 14 columnas de gobernanza. | Ampliar `ModelProfileEntry.runtime` a `SupportedRuntime` y `context_window` a `int \| None = Field(default=None, gt=0)` sin alterar `models.production.h200.yaml` ni `models.development.yaml`. |
| **D4** | `seed_from_active_profile()` en [`service.py#L181-L258`](../backend/app/core/registry/service.py#L181-L258) | Al encontrar fila existente (`L198-L217`), actualiza atributos básicos pero ignora los 14 campos de gobernanza. Al insertar en `development`/`test` (`L218-L224`), si `entry.status == "available"`, marca directamente `downloaded`/`validated`/`available`/`enabled=True`, saltándose `ModelValidationReport` en dev. | Mantener compatibilidad dev para `seed_from_active_profile()`, pero prohibir cualquier auto-promoción cuando `environment == "production"` o al ingestar desde `h200_catalog.yaml` / `POST /onboard`. |
| **D5** | Brecha de campos en `ModelManifestSpec` vs `ModelRecordORM` ([`onboarding.py#L35-L64`](../backend/app/core/registry/onboarding.py#L35-L64) vs [`models.py#L89-L147`](../backend/app/storage/models.py#L89-L147)) | `ModelRecordORM` exige `NOT NULL` en `estimated_size_gb` (`L101`), `residency_policy` (`L105`), `endpoint` (`L98`), `description` (`L94`) e `inference_config` (`L115`). Ninguno de esos 5 campos existe en `ModelManifestSpec` v1.0 (`onboarding.py:35-64`). Además `ModelManifestSpec` carece de `artifact_checksums`, `gpu_lease_mode`, `worker_requirements`, `smoke_test_profile` y `license_restrictions`. | Extender `ModelManifestSpec` a versión retrocompatible `"1.1"` con valores por defecto seguros (`residency_policy="resident_on_demand"`, `endpoint=""`, `description=""`, `inference_config={}`, `artifact_size_gb: float \| None`) manteniendo `"1.0"` válido. |
| **D6** | `CatalogModelEntry` aislado en test ([`test_model_catalog_h200.py#L38-L78`](../backend/tests/unit/test_model_catalog_h200.py#L38-L78)) | Los esquemas Pydantic `H200CatalogManifest` y `CatalogModelEntry` solo existen dentro de un test unitario; no están en `backend/app/config/`. Además usan nombres de campo distintos a `ModelManifestSpec` y `ModelRecordORM` (detallado en Sección 2). | Promover `H200CatalogManifest` / `CatalogModelEntry` a `backend/app/config/model_catalog.py` junto con un normalizador determinista `catalog_entry_to_manifest_spec()`. |
| **D7** | Vocabulario de modalidad de salida en Reranker (`rerank_score` vs `ranking`) | [`h200_catalog.yaml#L365`](../config/models/h200_catalog.yaml#L365) y [`MODEL_ONBOARDING_DESIGN.md#L464`](../docs/parallel/MODEL_ONBOARDING_DESIGN.md#L464) declaran `["rerank_score"]`, mientras [`test_b1_governance_routing.py#L694`](../backend/tests/unit/test_b1_governance_routing.py#L694) instancia `out_mods=["ranking"]`. | Normalizar en `CatalogNormalizer` aceptando ambos alias (`"ranking"` / `"rerank_score"` -> canónico `"rerank_score"` o mapa de equivalencia en `evaluate_eligibility`). |
| **D8** | Desalineación `model_name` vs `runtime_model_id` ([`schemas.py#L41,L126`](../backend/app/core/registry/schemas.py#L41) vs [`models.py#L97`](../backend/app/storage/models.py#L97)) | `ModelRegisterRequest.model_name` y `ModelPublicResponse.model_name` mapean a `ModelRecordORM.runtime_model_id` (`service.py:312,112`). En cambio, `h200_catalog.yaml` usa `model_name` para el repo HF (`"Qwen/..."`) y omite un `name` legible separado. | El normalizador debe derivar `name` legible cuando falte (p. ej. `Qwen/Qwen3.6-35B-A3B-FP8` -> `"Qwen3.6 35B-A3B (FP8)"` o tabla explícita) y mapear `model_name` -> `runtime_model_id`. |
| **D9** | `RuntimeCompatibilityResult` y nota documental histórica ([`onboarding.py#L71`](../backend/app/core/registry/onboarding.py#L71) vs [`test_b1_governance_routing.py#L718`](../backend/tests/unit/test_b1_governance_routing.py#L718)) | `onboarding.py:71` define `supported_by_active_adapter: bool`. `test_b1_governance_routing.py:718` ya usa el nombre exacto `supported_by_active_adapter=False` (a diferencia de la nota antigua en `MODEL_ONBOARDING_DESIGN.md:50`). | Conservar `supported_by_active_adapter` tal cual en `onboarding.py` sin romper el test B1 existente. |
| **D10** | `AdapterManager` solo soporta `"ollama"` y `"vllm"` ([`factory.py#L22-L29`](../backend/app/inference/factory.py#L22-L29)) | `AdapterManager.supports_runtime(rt)` devuelve `False` para `diffusers`, `wan2.2-pytorch`, `qwen-asr`, `qwen-tts`, `tei`, `sentence-transformers` y `future`. Además [`InferenceAdapter`](../backend/app/inference/base.py#L14-L42) solo cubre `generate`/`chat` de texto/VLM. | El onboarding debe permitir validar en workers aislados (`validation_status="validated"`) aun si `supported_by_active_adapter=False`, pero **bloquear** la transición a `available`/`enabled=True` hasta que el adaptador correspondiente esté registrado en `AdapterManager` (o en `CapabilityAdapterRegistry`). |
| **D11** | `update_model()` vs `check_health()` en campo legado `status` ([`service.py#L408-L416,L487-L492`](../backend/app/core/registry/service.py#L408-L416)) | En `update_model()` (`L408-L416`), cambiar `availability_status="available"` sin enviar `enabled=True` deja `enabled=False`. En `check_health()` (`L487-L492`), si `enabled=True` y `in_runtime=True`, escribe `status="available"` aunque `validation_status != "validated"`; aunque `is_model_governance_routable` lo sigue bloqueando correctamente (`L91-L93`), el campo `status` visual queda engañoso. | En `check_health()`, asignar `row.status = "available"` únicamente si `is_model_governance_routable` prerequisites (`downloaded` + `validated` + `available`) se cumplen, o mantener `status="configured"` hasta completar gobernanza. |
| **D12** | Ausencia de persistencia de jobs, reportes, checksums y cuarentena ([`models.py`](../backend/app/storage/models.py), [`settings.py`](../backend/app/config/settings.py)) | No existen tablas `onboarding_jobs` ni `model_validation_reports`; no hay columnas de `checksum_sha256`, `artifact_path` ni `quarantined` en `models`; `Settings` (`settings.py:96-125`) no declara rutas de caché de modelos ni endpoints internos de workers multimodales. | Añadir migración Alembic `0006_model_onboarding_jobs.py` (tablas `onboarding_jobs`, `model_validation_reports` + columnas en `models`) y ampliar `Settings`. |

---

## 2. Normalización Completa: `h200_catalog.yaml` ↔ `ModelManifestSpec` ↔ `ModelRecordORM`

### 2.1 Tabla Completa de Mapeo Campo a Campo

La siguiente tabla resuelve **cada diferencia de vocabulario** observada en [`config/models/h200_catalog.yaml`](../config/models/h200_catalog.yaml), [`backend/config/models.production.h200.yaml`](../backend/config/models.production.h200.yaml), [`backend/app/config/model_profiles.py`](../backend/app/config/model_profiles.py), [`backend/app/core/registry/onboarding.py`](../backend/app/core/registry/onboarding.py), [`backend/app/core/registry/schemas.py`](../backend/app/core/registry/schemas.py) y [`backend/app/storage/models.py`](../backend/app/storage/models.py).

| Concepto | `h200_catalog.yaml` (`CatalogModelEntry`) | `models.*.yaml` (`ModelProfileEntry`) | `ModelManifestSpec` (`onboarding.py` v1.0 → v1.1) | `ModelRegisterRequest` (`schemas.py`) | `ModelRecordORM` (`models.py`) | Regla Exacta de Normalización |
|---|---|---|---|---|---|---|
| **ID canónico del registro** | `model_id` (ej. `"qwen3-6-35b-a3b-fp8"`) | `id` (ej. `"nira-prime"`) | `model_id` (`min_length=2, max_length=128`) | `model_id` | `id` (PK `String(128)`) | Normalizar a `slug` minúscula `strip()`; debe ser idéntico entre catálogo, manifiesto y ORM. |
| **Nombre legible (UI)** | *(ausente)* | `name` | `name` (`min_length=2, max_length=255`) | `name` | `name` (`String(255)`) | Si proviene de `h200_catalog.yaml`, usar mapa explícito o derivar desde `model_name.split("/")[-1]` + sufijo de precisión (`"Qwen3.6-35B-A3B-FP8"`). |
| **Descripción** | `notes` *(parcial)* | `description` | *(falta en v1.0)* → `description: str = ""` *(v1.1)* | `description` | `description` (`Text`, `NOT NULL`, default `""`) | Mapear `notes` -> `description` si no se provee descripción explícita; nunca `None` en ORM. |
| **Familia de modelo** | `model_family` (ej. `"language_multimodal"`, `"image_generation"`) | *(ausente)* | `model_family` (`min_length=2, max_length=64`) | `model_family` (`str \| None`) | `model_family` (`String(64) \| None`) | Copiar 1:1 en minúsculas; validar contra taxonomía canónica (ver Sección 2.2). |
| **Proveedor** | `provider` (ej. `"Qwen (Alibaba Cloud)"`) | `provider` (ej. `"vllm"`, `"ollama"`) | `provider` (`min_length=2, max_length=64`) | `provider` | `provider` (`String(64)`) | Truncar/normalizar `<= 64` chars preservando identificador de organización. |
| **Motor de ejecución** | `inference_engine` (`"vllm"`, `"diffusers"`, `"wan2.2-pytorch"`, `"qwen-asr"`, `"qwen-tts"`, `"tei"`, `"sentence-transformers"`) | `runtime` (`ollama \| vllm \| future` — ampliar a `SupportedRuntime`) | `runtime: SupportedRuntime` | `runtime: SupportedRuntime` | `runtime` (`String(64)`) | `inference_engine` -> `runtime` validado contra `SupportedRuntime`; rechazar valores fuera del enum. |
| **ID en el runtime / HF repo** | `model_name` (ej. `"Qwen/Qwen3.6-35B-A3B-FP8"`) | `runtime_model_id` | `runtime_model_id` | `model_name` *(ojo: mapea a `runtime_model_id`)* | `runtime_model_id` (`String(255)`) | `CatalogModelEntry.model_name` == `ModelManifestSpec.runtime_model_id` == `ModelRegisterRequest.model_name` == `ModelRecordORM.runtime_model_id`. |
| **Endpoint interno** | *(ausente)* | `endpoint` (`"${VLLM_PRIME_ENDPOINT}"`) | *(falta en v1.0)* → `endpoint: str = ""` *(v1.1)* | `endpoint` (`default=""`) | `endpoint` (`String(512)`, `NOT NULL`) | Resolver desde `Settings` según `runtime` y `gpu_assignment`, o `""` mientras esté `catalogued`/`downloaded`. |
| **Revisión pineada** | `revision` (SHA 12-40 hex) | *(ausente)* | `revision` (`str \| None`, `max_length=64`) | `revision` | `revision` (`String(64) \| None`) | Obligatoria para descarga automatizada en producción; si `source_url` es HF, exigir commit SHA verificado (no `"main"`). |
| **URL origen / Código** | `source_url` + `code_repo_url` | *(ausente)* | `source_url` *(y `code_repo_url` en `inference_config`)* | `source_url` | `source_url` (`String(512) \| None`) | `source_url` 1:1; guardar `code_repo_url` en `inference_config["code_repo_url"]`. |
| **Licencia y detalles** | `license` + `license_verified_details` | *(ausente)* | `license` + `license_restrictions` *(v1.1)* | `license` | `license` (`String(128) \| None`) | `license` 1:1; persistir `license_verified_details` en `inference_config["license_verified_details"]`. |
| **Modalidades I/O** | `modalities_input: list[str]`, `modalities_output: list[str]` | `modalities: {input, output}` | `modalities: ModelModalities` | `modalities: ModelModalities` | `modalities` (`PortableJSON`) | Construir `ModelModalities(input=[m.lower() ...], output=[normalize_out(m) ...])`; normalizar `"ranking"` ↔ `"rerank_score"`. |
| **Capacidades** | *(ausente; inferible por `model_family` + `modalities` + `notes`)* | `capabilities: list[str]` | `capabilities: list[str]` | `capabilities: list[str]` | `capabilities` (`PortableJSON`) | Derivar capacidades canónicas deterministas si no vienen explícitas (ver tabla en Sección 2.2) y validarlas en Paso 13. |
| **Arquitectura** | *(ausente; en `notes`/HF `config.json`)* | *(ausente)* | `architecture: str \| None` | *(guardar en `inference_config["architecture"]` o nueva columna en `0006`)* | *(ausente en `0005`; añadir en `0006` o `inference_config`)* | Extraer de `config.json` (`architectures[0]`) o `model_index.json` (`_class_name`) en Paso 4; guardar en `models.architecture` (`0006`) y `inference_config`. |
| **Conteo parámetros** | `parameter_count` | *(ausente)* | `parameter_count` | `parameter_count` | `parameter_count` (`String(128) \| None`) | Mapeo 1:1; verificable por suma de tensores en headers `.safetensors`. |
| **Precisión** | `precision` | *(ausente)* | `precision` | `precision` | `precision` (`String(64) \| None`) | Mapeo 1:1 (`"BF16"`, `"FP8_E4M3 + BF16 (visual/MTP/norms)"`, etc.). |
| **Cuantización** | `quantization` | `quantization` | `quantization` (default `"unknown"`) | `quantization` | `quantization` (`String(64)`) | Mapeo 1:1; normalizar `"none (BF16)"` / `"none"` manteniendo valor legible. |
| **Versión motor** | `engine_version` | *(ausente)* | `engine_version` | `engine_version` | `engine_version` (`String(128) \| None`) | Mapeo 1:1; en Paso 6 se evalúa semver contra `GET /internal/capabilities` del worker. |
| **Tamaño de artefacto** | `artifact_size` (`GiB`) + `artifact_size_unit` + `artifact_size_decimal_gb` (`GB` dec) + `artifact_size_source` | `estimated_size_gb` | *(falta en v1.0)* → `artifact_size_gb: float \| None` *(v1.1)* *(también en `DetectedModelArtifact.artifact_size_gb`)* | `estimated_size_gb` (`gt=0`) | `estimated_size_gb` (`Float`, `NOT NULL`) | Usar `artifact_size_decimal_gb` (GB decimales, o `artifact_size * 1.073741824` si solo viene `GiB`) -> `estimated_size_gb`; conservar `artifact_size_gib` y `artifact_size_source` en `inference_config`. |
| **VRAM mínima** | `minimum_vram` + `vram_minimum_source` | *(ausente)* | `minimum_vram_gb` | `minimum_vram_gb` | `minimum_vram_gb` (`Float \| None`) | `minimum_vram` -> `minimum_vram_gb`; `vram_minimum_source` en `inference_config`. |
| **VRAM recomendada / estimada** | `recommended_vram` + `vram_recommendation_source` | `estimated_vram_gb` | `recommended_vram_gb` | `estimated_vram_gb` | `estimated_vram_gb` (`Float`, `NOT NULL`) | `CatalogModelEntry.recommended_vram` == `ModelManifestSpec.recommended_vram_gb` == `ModelRecordORM.estimated_vram_gb`. |
| **Asignación de GPU** | `recommended_gpu: list[int]` (ej. `[0]`, `[1]`) | `gpu_assignment: GPUAssignment` | `gpu_assignment: GPUAssignment` | `gpu_assignment: GPUAssignment` | `gpu_assignment` (`PortableJSON`) | Convertir `recommended_gpu` -> `GPUAssignment(device_ids=recommended_gpu, tensor_parallel_size=len(recommended_gpu), nvlink_required=len(recommended_gpu) > 1, max_vram_gb=target_hw.vram_per_gpu_gb)`. En H200: `141.0` (tope operativo `126.9` validado en Paso 7). |
| **Perfiles soportados** | `supported_profiles: list[str]` | clave padre bajo `profiles:` (`dict[str, ModelProfileCollection]`) | `supported_profiles: list[str]` | `supported_profiles: list[str]` | `supported_profiles` (`PortableJSON`) | `CatalogModelEntry.supported_profiles` 1:1; en `models.*.yaml` poblar con `[profile_name]`. |
| **Política de residencia** | *(ausente; descrita en `notes`)* | `residency_policy` | *(falta en v1.0)* → `residency_policy` *(v1.1)* | `residency_policy` | `residency_policy` (`String(64)`) | Derivar de `recommended_gpu` y `model_family`: GPU `0` `language*` -> `"always_resident"`; GPU `1` media/audio/reranker -> `"resident_on_demand"`; embeddings ligeros -> `"resident_on_demand"` o `"always_resident"` según perfil. |
| **Ventana de contexto** | `maximum_context` (`int \| None`) | `context_window` (`int` en B1; corregir a `int \| None`) | `context_window` (`int \| None`) | `context_window` (`int \| None`) | `context_window` (`Integer \| None`) | `maximum_context` -> `context_window` (`None` para imagen, video, ASR, TTS). |
| **Resolución máxima** | `maximum_resolution` (`str \| None`) | *(ausente)* | `maximum_resolution` | `maximum_resolution` | `maximum_resolution` (`String(128) \| None`) | Mapeo 1:1. |
| **Duración máx. video** | `maximum_video_duration` (`float \| None`) | *(ausente)* | `maximum_video_duration_sec` | `maximum_video_duration_sec` | `maximum_video_duration_sec` (`Float \| None`) | Mapeo 1:1 en segundos. |
| **Concurrencia máxima** | `concurrency_limit` (`int >= 1`) | `max_concurrency` | `max_concurrency` (`ge=1`) | `max_concurrency` (`ge=1`) | `max_concurrency` (`Integer`, default `1`) | `concurrency_limit` -> `max_concurrency`. |
| **Modo de uso / Prioridad / Experimental** | *(ausente)* | `priority`, `experimental_local`, `inference_config.usage_mode` | `usage_mode` (`"both" \| "auto" \| "manual"`), *(+ `priority` en v1.1)* | `priority`, `experimental_local`, `inference_config` | `priority`, `experimental_local`, `inference_config["usage_mode"]` | Persistir `usage_mode` dentro de `inference_config["usage_mode"]`; defaults: `usage_mode="both"`, `priority=50`, `experimental_local=False`. |
| **Estado de descarga** | `download_status` | *(implícito en `status`)* | *(implícito en flujo)* | `download_status` | `download_status` | Valores: `not_downloaded \| downloading \| downloaded \| failed`. |
| **Estado de validación** | `validation_status` | *(ausente)* | *(resultado en `ModelValidationReport`)* | `validation_status` | `validation_status` | Valores: `unvalidated \| validating \| validated \| failed`. |
| **Estado de disponibilidad** | `availability_status` | `status` (`available\|unavailable\|degraded`) | *(gate en `AdminApprovalRequest`)* | `availability_status` | `availability_status` + `status` + `enabled` | Al ingestar desde catálogo o URL: **siempre** `not_downloaded` / `unvalidated` / `catalogued` / `enabled=False`. |
| **Enrutabilidad** | `routable: bool` (estático `False` en YAML) | *(ausente)* | *(prohibido auto-enrutar)* | *(no editable directamente)* | *(derivado por `is_model_governance_routable`)* | **Nunca** se almacena como booleano confiable en YAML; en runtime se computa exclusivamente vía [`is_model_governance_routable()`](../backend/app/core/registry/service.py#L82-L100). |

### 2.2 Tabla de Derivación Canónica de Capacidades y Familias (para Catálogos Sin `capabilities`)

Cuando un manifiesto proviene de `h200_catalog.yaml` (que declara `model_family` + `modalities_input` + `modalities_output` pero omite `capabilities`), el normalizador `CatalogNormalizer` aplica esta derivación determinista —marcando `inference_config["capabilities_source"] = "catalog_inferred"` hasta que el Paso 13 las verifique empíricamente:

| `model_family` | `modalities` (`input` -> `output`) | `runtime` (`SupportedRuntime`) | Capacidades Canónicas Iniciales |
|---|---|---|---|
| `language` / `language_multimodal` | `["text"] -> ["text"]` | `vllm` / `ollama` | `["text", "chat", "streaming", "json_mode"]` (+ `"tool_calling"`, `"reasoning"`, `"code"`, `"agent"` solo si constan en manifiesto o Paso 13) |
| `language_multimodal` / `vision` | `["text", "image", ...] -> ["text"]` | `vllm` / `ollama` | `["text", "chat", "streaming", "vision", "ocr"]` (+ `"video_analysis"` si `"video" in input` y worker soporta pipeline) |
| `image_generation` | `["text"] -> ["image"]` | `diffusers` | `["image_generation"]` *(prohibido agregar `"image_editing"` salvo `"image" in input`)* |
| `image_generation` | `["text", "image"] -> ["image"]` | `diffusers` | `["image_generation", "image_editing"]` |
| `video_generation` | `["text"] -> ["video"]` | `wan2.2-pytorch` | `["video_generation", "t2v"]` |
| `video_generation` | `["text", "image"] -> ["video"]` | `wan2.2-pytorch` | `["video_generation", "t2v", "i2v"]` *(o solo `"i2v"` si `input == ["image", "text"]` y es `I2V`)* |
| `audio_recognition` | `["audio"] -> ["text"]` | `qwen-asr` | `["audio_transcription", "language_detection"]` (+ `"word_timestamps"` si `ForcedAligner` acoplado) |
| `audio_generation` | `["text"] -> ["audio"]` | `qwen-tts` | `["audio_generation", "tts", "streaming"]` |
| `rag_embedding` | `["text"] -> ["embedding"]` | `tei` / `sentence-transformers` / `vllm` / `ollama` | `["embedding"]` |
| `rag_reranking` | `["text"] -> ["rerank_score"]` | `sentence-transformers` | `["rerank"]` |

---

## 3. Flujo Automatizado End-to-End de 15 Pasos

El flujo se ejecuta de manera **asíncrona** mediante un `OnboardingJob` persistido en PostgreSQL y encolado en Redis, con **máquina de estados estricta** y cero bloqueos sobre los workers web de FastAPI.

```mermaid
flowchart TD
    P1["1. Solicitud & Job (queued)"] --> P2["2. Validación esquema & licencia"]
    P2 --> P3["3. Normalización a catalogued"]
    P3 --> P4["4. Descubrimiento en caché/disco"]
    P4 --> P5["5. Selección runtime (sin asumir vLLM)"]
    P5 --> P6["6. Check deps aisladas en worker"]
    P6 --> P7["7. Preflight disco NVMe + VRAM/GPU"]
    P7 --> P8["8. Descarga pineada por revision (downloading)"]
    P8 --> P9["9. Checksum SHA-256 & layout (downloaded)"]
    P9 --> P10["10. Registro de endpoint & adaptador"]
    P10 --> P11["11. Arranque/carga & Health Check (validating)"]
    P11 --> P12["12. Smoke test reproducible por familia"]
    P12 --> P13["13. Verificación capacidades & Report (validated)"]
    P13 --> P14["14. Gate AdminApprovalRequest (available + enabled=True -> routable)"]
    P14 --> P15["15. AuditLog inmutable & cierre Job (completed)"]

    P2 -->|Fallo esquema/licencia| RB["Rollback / Quarantine (failed, enabled=False)"]
    P5 -->|Runtime no compatible| RB
    P6 -->|Deps faltantes| RB
    P7 -->|Disco/VRAM insuficiente| RB
    P8 -->|Error descarga/gated| RB
    P9 -->|Checksum corrupto| RB
    P11 -->|OOM/Boot/Health fail| RB
    P12 -->|Smoke test fail| RB
    P13 -->|Capacidad/dim mismatch| RB
```

### Especificación Detallada de los 15 Pasos

| Paso | Nombre | Entradas | Precondiciones | Actualizaciones de Persistencia | Modos de Fallo | Postcondiciones |
|---|---|---|---|---|---|---|
| **1** | **Envío y creación de `OnboardingJob`** | `OnboardModelRequest` (manifiesto inline `ModelManifestSpec`, `catalog_model_id` de `h200_catalog.yaml`, o `source_url` + `revision` + `runtime`). Actor `AuthActor` (`admin`). | Actor autenticado con `require_admin` y scope `models:write`. No existe otro `OnboardingJob` activo (`queued \| running`) para el mismo `model_id` (lock Redis `nira:onboarding:lock:{model_id}`). | Inserta fila en `onboarding_jobs` (`status="queued"`, `current_step=1`, `requested_by_user_id`, `source_payload`), escribe `AuditLog` (`action="models.onboard.submitted"`), encola `job_id` en Redis `nira:queue:tasks:onboarding`. | Lock duplicado (`HTTP 409`), payload malformado (`HTTP 422`), Redis caído (`HTTP 503`). | `job_id` retornado con `HTTP 202 Accepted`; registro del modelo aún intacto o no enrutable. |
| **2** | **Validación de esquema, política y licencia** | `OnboardModelRequest` + catálogo maestro si `catalog_model_id`. | `OnboardingJob` tomado por worker de control; `schema_version in ("1.0", "1.1")`. | Actualiza `onboarding_jobs` (`status="running"`, `current_step=2`, `step_history`). | `ValidationError` en Pydantic; `source_url` no pertenece a origen permitido (`huggingface.co`, `ollama`, `local://`); modelo explícitamente excluido en `dev` (`gemma4:12b`); licencia `gated` sin `HF_TOKEN` o licencia prohibida (`non-commercial` en perfil prod). | Manifiesto sintáctica y legalmente válido; si falla, pasa a cuarentena/fallo sin tocar pesos. |
| **3** | **Normalización canónica y alta/actualización `catalogued`** | Payload validado + reglas de Sección 2. | Paso 2 aprobado; si `model_id` ya existe y está `enabled=True` y `routable=True`, exige bandera explícita `allow_reonboarding=True` (sin deshabilitarlo hasta reemplazo seguro, o rechaza). | Upsert en `ModelRecordORM` (`models`): **siempre** `enabled=False`, `download_status="not_downloaded"`, `validation_status="unvalidated"`, `availability_status="catalogued"`, `status="configured"`, `runtime_available=False`, `health_status="unknown"`. `onboarding_jobs.current_step=3`. | Conflicto de ID existente activo sin `allow_reonboarding`; violación de constraints SQL. | Fila en `models` creada en estado `catalogued` estrictamente **no enrutable** (`routable == False`). |
| **4** | **Descubrimiento de artefactos en disco/caché** | `model_id`, `runtime_model_id`, `revision`, rutas configuradas (`HF_HUB_CACHE`, `/models/*`, Ollama `/api/tags`). | Paso 3 completo; worker tiene lectura sobre volumen compartido (`nira_prod_hf_cache` / `MODEL_ARTIFACTS_DIR`). | Guarda `DetectedModelArtifact` serializado en `onboarding_jobs.artifact_snapshot`. Si existe completo en disco con `revision` coincidente, **aún no** marca `downloaded` hasta Paso 9 (SHA-256). | Path traversal fuera de raíces permitidas (bloqueado); permisos de lectura denegados; manifiesto en disco en conflicto de `revision`. | Se determina `cache_hit` (`True`/`False`) y lista de archivos presentes sin haber cargado nada en GPU. |
| **5** | **Selección determinista de runtime (`determine_runtime`)** | `ModelManifestSpec` + `DetectedModelArtifact` (si `cache_hit`). | Paso 4 completo. | Guarda `RuntimeCompatibilityResult` en `onboarding_jobs.compatibility_snapshot`; actualiza `models.runtime` si estaba pendiente de inferencia y `inference_config["supported_by_active_adapter"]`. | Arquitectura/formato incompatible con `runtime` declarado (ej. intentar asignar `vllm` a `QwenImagePipeline` o `Wan2_2_MoE_T2V`, o `tei` a `Qwen3-Reranker-8B` sin conversión). | `RuntimeCompatibilityResult.compatible == True` con motor nativo confirmado (`vllm`, `ollama`, `diffusers`, `wan2.2-pytorch`, `qwen-asr`, `qwen-tts`, `tei`, `sentence-transformers`). |
| **6** | **Verificación de dependencias aisladas en worker (`check_dependencies`)** | `RuntimeCompatibilityResult.runtime`, `manifest.engine_version`, `manifest.worker_requirements`. | Worker HTTP interno alcanzable en `nira-internal` (o daemon Ollama en dev). FastAPI **nunca** importa paquetes GPU. | Guarda `DependencyCheckResult` en `onboarding_jobs.dependency_snapshot`. | Worker objetivo inaccesible (timeout `5 s`); versión de `vllm`/`diffusers`/`transformers`/`tei` menor a `engine_version`; falta `flash-attn` o `ffmpeg`; GPU compute capability `< sm_90` para FP8 bloque-128. | `DependencyCheckResult.passed == True` confirmado por el worker remoto. |
| **7** | **Preflight de disco NVMe, RAM host y VRAM/GPU (`check_resources`)** | `manifest.estimated_size_gb`, `recommended_vram_gb`, `minimum_vram_gb`, `gpu_assignment`, `residency_policy`, `gpu_lease_mode`. | Paso 6 completo; acceso a telemetría real (`NVML` / `nvidia-smi` en worker y `shutil.disk_usage` + `psutil.virtual_memory`). | Guarda `ResourceCheckResult` en `onboarding_jobs.resource_snapshot`. | Espacio libre NVMe `< 1.15 × estimated_size_gb` (si no hay `cache_hit`); en `dev`, `VRAM > local_gpu_max_vram_gb` (`8.0 GB`) o `TP > 1`; en `prod`, `(VRAM/TP) > 126.9 GB` o `TP > 1` sin `nvlink_required`; suma `always_resident` por GPU `> 0.90`; `Wan2.2-A14B` sin `host_ram >= 256 GB` cuando requiere `--offload_model`. | Presupuesto de disco, RAM y GPU verificado con holgura explícita; `ResourceCheckResult.passed == True`. |
| **8** | **Descarga controlada por revisión pineada** | `source_url` / `runtime_model_id`, `revision` SHA, `HF_TOKEN` (opcional desde secreto env). | Paso 7 aprobado; si `cache_hit` completo con archivos en disco, salta descarga de blobs faltantes y solo completa delta. | Actualiza `models.download_status = "downloading"` y `onboarding_jobs.current_step = 8`. Escribe progreso (`bytes_done`, `bytes_total`, `pct`) en Redis `nira:onboarding:progress:{job_id}` (TTL 24h). Descarga siempre a staging temporal `staging/{model_id}/{revision}/`. | Error HTTP `401/403` (repo gated), `404` (revisión inexistente), timeout/corte de red tras reintentos con backoff, disco lleno durante descarga, señal de cancelación (`nira:onboarding:cancel:{job_id}`). | Todos los blobs declarados en el árbol del commit `revision` están presentes en staging/caché. |
| **9** | **Verificación SHA-256 e integridad estructural de artefactos** | Archivos descargados en staging/caché + manifest/LFS pointers de HF (`etag` / `sha256`) o digest Ollama. | Paso 8 completo. | Calcula SHA-256 en streaming por archivo (`.safetensors`, `.pth`, `config.json`, `tokenizer.json`, `model_index.json`). Promueve atómicamente de staging al caché final. Actualiza `models.download_status = "downloaded"`, `models.availability_status = "downloaded"`, `models.estimated_size_gb` (medido real), `models.checksum_sha256` (en `0006`), `models.artifact_path`. | Mismatch SHA-256 en cualquier shard; `.safetensors` truncado o header JSON corrupto; ausencia de `config.json`/`model_index.json`/`speech_tokenizer/` esperado. | Pesos verificados en disco; `download_status="downloaded"`, `availability_status="downloaded"`, **`enabled=False`**, **`routable=False`**. |
| **10** | **Registro de endpoint y configuración de adaptador** | `runtime`, `endpoint` resuelto (desde `Settings` o petición), `inference_config` de arranque (flags `vLLM`, `offload`, etc.). | Paso 9 completo. | Actualiza `models.endpoint`, `models.inference_config` (ej. `--reasoning-parser qwen3`, `gpu_lease_mode`), y actualiza caché en `AdapterManager` si el runtime ya posee adaptador activo en FastAPI. | `endpoint` inválido o fuera de red interna permitida (`http://`/`https://`); conflicto de puerto/alias con otro modelo activo en el mismo worker dedicado. | Registro apunta al endpoint interno real del worker destino sin estar aún validado ni habilitado. |
| **11** | **Arranque / carga en worker y Health/Readiness Check** | `model_id`, `runtime_model_id`, `artifact_path`, `gpu_assignment`, `inference_config`. | Paso 10 completo; para GPU 1 on-demand, adquiere **lease exclusivo temporal** (`nira:gpu:lease:1`) descargando residentes conflictivos vía `POST /internal/unload`. | Actualiza `models.validation_status = "validating"`, `onboarding_jobs.current_step = 11`. Invoca al worker (`POST /internal/load` o comprueba servidor `vLLM`/Ollama/TEI en `/health` + lista de modelos). Registra `vram_baseline_gb`, `vram_loaded_gb`, `load_time_s`. | Timeout de arranque (`start_period` excedido); OOM CUDA durante carga (`OutOfMemoryError` / exit `137`); `/health` responde `!= 200` o el modelo no aparece en `/v1/models` / `/api/tags` / `/internal/health`. | Worker saludable con el modelo cargado y listo para recibir el smoke test; VRAM medida dentro del presupuesto. |
| **12** | **Ejecución de Smoke Test reproducible por familia (`run_validation`)** | `smoke_test_profile` específico del runtime (ver Sección 4) + `ModelValidationRunner`. | Paso 11 exitoso (`load_ok=True`). | Ejecuta batería mínima determinista (sin tocar tráfico de usuarios). Mide `ttft_ms` / latencia, `peak_vram_gb`, `output_integrity` y, si `residency_policy == "resident_on_demand"`, ejecuta `POST /internal/unload` y verifica `post_unload_vram_gb` dentro de `±0.5 GB` del baseline. Libera lease GPU 1 en `finally`. | Error HTTP/excepción en inferencia; salida vacía/NaN/corrupta; formato binario inválido (PNG/MP4/WAV ilegible); dimensión embedding `!= 1024`; fuga VRAM post-unload `> 0.5 GB`; `peak_vram_gb > max_budget`. | `ModelValidationReport` completo generado con `verdict="passed"` y `diagnostics` reproducibles. |
| **13** | **Verificación de capacidades y persistencia de reporte (`record_validation_result`)** | `ModelValidationReport` + capacidades medidas (`_merge_measured_capabilities` / probe multimodal). | Paso 12 completo (`verdict == "passed"`). | Inserta fila inmutable en `model_validation_reports` y opcionalmente sube JSON completo a MinIO (`onboarding/reports/{model_id}/{revision}/{job_id}.json`). Actualiza `models`: `validation_status = "validated"`, `availability_status = "validated"`, `capabilities` verificadas, **`enabled = False`** (invariante estricto). | Contradicción fatal de capacidades requeridas (ej. modelo declarado `tool_calling` o `vision` falla test funcional; `embedding_dim != 1024`). | Modelo alcanza estado **`validated`**, con evidencia inmutable ligada a `revision` + `engine_version`, pero **`enabled=False` y `routable=False`**. |
| **14** | **Gate de aprobación administrativa (`request_admin_approval`) y activación** | `AdminApprovalRequest(model_id, approved=True, approved_by_user_id, reason)` emitido vía endpoint admin. | `validation_status == "validated"`, `download_status == "downloaded"`, `supported_by_active_adapter == True`, `ResourceCheckResult.passed == True`, `execution_restricted == False`, `quarantined == False`, confirmación de revisión humana/licencia si aplica. | Actualiza `models`: `availability_status = "available"`, `enabled = True`, `status = "configured"`. Ejecuta inmediatamente `ModelRegistryService.check_health(db)` -> verifica `runtime_available=True`, `health_status="healthy"`, `status="available"` -> **`is_model_governance_routable(row)` retorna `True`**. | Actor no admin (`HTTP 403`); precondición faltante o `supported_by_active_adapter == False` (`HTTP 422`); `/health` falla al activar (permanece `enabled=True`, `availability_status="unavailable"`/`status="unavailable"`, `routable=False`). | Modelo oficialmente **activo y enrutable** en `ModelSelector` (`nira-auto`) y selección manual (`resolve_model`). |
| **15** | **Auditoría inmutable y cierre del job** | `job_id`, `model_id`, `report_id`, `approved_by_user_id`. | Paso 14 completado (o fin en estado `validated` esperando aprobación si el endpoint se ejecutó en modo `validate_only`). | Actualiza `onboarding_jobs.status = "completed"` (o `"awaiting_approval"` tras Paso 13 si es flujo en dos fases), `completed_at = now()`. Registra `AuditLog` (`models.onboard.approved` / `models.onboard.completed`). Libera lock Redis `nira:onboarding:lock:{model_id}`. | Fallo transitorio de BD (reintento idempotente). | Trazabilidad end-to-end completa en PostgreSQL, MinIO y `AuditLog`. |

> **Nota de operación en 2 fases vs 1 flujo continuo:** Como la aprobación administrativa (Paso 14) requiere decisión humana explícita (`AdminApprovalRequest.approved=True`), el worker asíncrono ejecuta los Pasos **1 al 13** y deja el `OnboardingJob` en estado `"awaiting_approval"` (y el modelo en `validated`, `enabled=False`, `routable=False`). Cuando el administrador llama a `POST /api/v1/models/{model_id}/onboarding/approve`, el coordinador ejecuta los Pasos **14 y 15** sincrónicamente bajo transacción + `AuditLog`.

---

## 4. Especificación Multi-Runtime (Contratos, Health Checks, Smoke Tests y Artefactos)

Todos los runtimes GPU pesados se comunican con NIRA Core mediante HTTP interno autenticado en la red `nira-internal`. FastAPI jamás carga pesos ni importa librerías CUDA.

### 4.1 Contrato Interno Común de Workers de Onboarding

Cada worker especializado (o un *sidecar/agent* ligero junto a `vllm`/`tei` que no modifica su imagen base) expone bajo `nira-internal` los endpoints de control de onboarding:

| Endpoint Interno | Método | Propósito | Payload / Respuesta Clave |
|---|---|---|---|
| `/internal/capabilities` | `GET` | Paso 6 (`check_dependencies`) y Paso 7 (`check_resources`) | `{runtime, engine_version, packages: dict[str, str], system_bins: list[str], cuda_arch: str, gpus: [{index, name, total_vram_gb, free_vram_gb}], host_ram_gb, disk_free_gb}` |
| `/internal/load` | `POST` | Paso 11 (solo workers dinámicos GPU 1 o gestión on-demand) | `{model_id, runtime_model_id, artifact_path, device_ids, precision, quantization, extra_flags}` -> `{load_ok, vram_baseline_gb, vram_loaded_gb, load_time_s}` |
| `/internal/unload` | `POST` | Paso 12 y Rollback (liberar VRAM y `torch.cuda.empty_cache()`) | `{model_id}` -> `{unload_ok, vram_post_unload_gb, unload_time_s}` |
| `/internal/smoke-test` | `POST` | Paso 12 (ejecutado por worker o por `ModelValidationRunner` contra endpoint público interno del runtime) | `{model_id, runtime_model_id, smoke_profile}` -> `{inference_ok, metrics, measured_capabilities, vram_peak_gb, failure_reason}` |

---

### 4.2 Contratos Detallados por Runtime

#### 1. `vllm` (LLM y VLM — Producción 2× H200)
- **Modelos objetivo:** `Qwen/Qwen3.6-35B-A3B-FP8`, `Qwen/Qwen3.6-35B-A3B` (`BF16`), `Qwen/Qwen2.5-72B-Instruct`, `Qwen/Qwen2.5-Coder-32B-Instruct`, `Qwen/Qwen2.5-VL-32B-Instruct`.
- **Layout de artefactos en disco (`HF_HUB_CACHE` / `models--org--name/snapshots/{revision}/`):**
  - Obligatorios: `config.json`, `tokenizer.json`, `tokenizer_config.json`, `model-*.safetensors` + `model.safetensors.index.json` (si sharded).
  - Si es VLM (`image-text-to-text`): `preprocessor_config.json`, `video_preprocessor_config.json` (Qwen3.6).
  - Si es FP8 Hopper (`Qwen3.6-35B-A3B-FP8`): verificar en `config.json` `quantization_config.quant_method == "fp8"` y `modules_to_not_convert` (ej. `model.visual.*`, `mtp.*`), exigiendo `min_cuda_arch >= sm_90` y `vllm >= 0.19.0`.
- **Health & Readiness Check:**
  - `GET /health` -> HTTP `200` (implementado en [`VLLMAdapter.health_check()`](../backend/app/inference/vllm_adapter.py#L122-L190)).
  - `GET /v1/models` -> HTTP `200` con `data[].id == runtime_model_id` y `max_model_len >= context_window`.
  - Si `VLLM_API_KEY` está configurada, exigir `Authorization: Bearer ...` (HTTP `401/403` marca runtime `unavailable`).
- **Smoke Test Payloads:**
  - **LLM Texto + Streaming + Tool Calling:**
    ```json
    POST /v1/chat/completions
    {
      "model": "Qwen/Qwen3.6-35B-A3B-FP8",
      "messages": [{"role": "user", "content": "Calcula 17 * 23 usando la herramienta ping_math."}],
      "tools": [{"type": "function", "function": {"name": "ping_math", "parameters": {"type": "object", "properties": {"a": {"type": "integer"}, "b": {"type": "integer"}}, "required": ["a", "b"]}}}],
      "max_tokens": 64,
      "temperature": 0.0,
      "stream": true,
      "stream_options": {"include_usage": true}
    }
    ```
    *Aserciones:* SSE emite tokens válidos + `[DONE]`; `ttft_ms` medido; si `tool_calling` está en `capabilities`, `tool_calls[0].function.arguments` es JSON válido.
  - **VLM Visión (`"image" in modalities.input`):**
    `POST /v1/chat/completions` con imagen PNG sintética base64 `256×256` conteniendo texto `"NIRA-OK-42"` y prompt `"Transcribe exactamente el código visible en la imagen."` (`max_tokens: 32`, `temperature: 0.0`). *Aserción:* `"NIRA-OK-42"` presente en respuesta.

#### 2. `ollama` (Dev / Local Fallback — RTX 5050 8 GB)
- **Modelos objetivo:** `qwen2.5:0.5b`, `granite4:350m`, `granite4:7b-a1b-h`, `llama3.1:8b`, `deepseek-r1:7b`, `llava:7b`, `qwen2.5-coder:3b`, `mxbai-embed-large:latest`. (`gemma4:12b` excluido).
- **Layout de artefactos en disco (`OLLAMA_MODELS`):**
  - Manifiesto OCI en `manifests/registry.ollama.ai/library/<model>/<tag>` y blobs `sha256-*` verificados por el daemon Ollama (el discovery provider consulta `GET /api/tags` + `POST /api/show` sin asumir HF `.safetensors`).
- **Health & Readiness Check:**
  - `GET /api/tags` (`L179` de [`ollama_adapter.py`](../backend/app/inference/ollama_adapter.py#L176-L225)) -> `runtime_model_id in available_models`.
  - `POST /api/show` -> confirma `details.quantization_level`, `model_info.*.context_length` y `capabilities`.
  - Restricción dev: `estimated_vram_gb <= Settings.local_gpu_max_vram_gb` (`8.0`) y `tensor_parallel_size == 1`.
- **Smoke Test Payloads:**
  - **Chat (`"text" in output`):** `POST /api/chat` con `{"model": "<tag>", "messages": [{"role": "user", "content": "Responde solo: OK"}], "stream": false, "options": {"num_predict": 8, "temperature": 0}}`.
  - **Embeddings (`"embedding" in output`):** `POST /api/embed` (o `/api/embeddings`) con `{"model": "<tag>", "input": ["prueba de embedding"]}`. *Aserción:* vector numérico no vacío sin `NaN`.

#### 3. `diffusers` (Image Generation / Editing)
- **Modelos objetivo:** `Qwen/Qwen-Image-2512` (T2I), futuros `Qwen-Image-Edit*`.
- **Layout de artefactos en disco:**
  - Obligatorios: `model_index.json` (con `_class_name`, ej. `"QwenImagePipeline"`), subdirectorios `text_encoder/`, `transformer/`, `vae/`, `scheduler/`, `tokenizer/`.
  - Checksums verificados en todos los `.safetensors` dentro de `transformer/` y `text_encoder/`.
  - **Invariante de capacidad:** verificar `model_index.json` + `modalities.input`. Si `modalities.input == ["text"]`, prohibir tag `"image_editing"`.
- **Health & Readiness Check:**
  - `GET /health` -> `{status: "healthy", loaded_model_id, pipeline_class, cuda_device, free_vram_gb}`.
  - `GET /internal/capabilities` -> verifica `diffusers >= 0.36.0.dev0`, `torch >= 2.5`, `transformers >= 4.51.0`.
- **Smoke Test Payload:**
  ```json
  POST /internal/smoke-test
  {
    "model_id": "qwen-image-2512",
    "runtime_model_id": "Qwen/Qwen-Image-2512",
    "task": "text_to_image",
    "prompt": "Minimalist geometric blue cube on white background, studio lighting",
    "width": 512,
    "height": 512,
    "num_inference_steps": 4,
    "seed": 42
  }
  ```
  *Aserciones:* PNG válido (`magic bytes \x89PNG`), dimensiones exactas `512×512`, varianza de píxeles `> 0` (imagen no negra/NaN), `vram_peak_gb <= 126.9`, y `POST /internal/unload` devuelve `vram_post_unload_gb` dentro de `±0.5 GB` del baseline.

#### 4. `wan2.2-pytorch` (`wan` — Video Generation)
- **Modelos objetivo:** `Wan-AI/Wan2.2-TI2V-5B`, `Wan-AI/Wan2.2-T2V-A14B`, `Wan-AI/Wan2.2-I2V-A14B`.
- **Layout de artefactos en disco:**
  - Formato mixto oficial **no compatible con `vLLM` ni `Diffusers` estándar**: `config.json`, shards `.safetensors` (o subcarpetas `high_noise_model/` y `low_noise_model/` en `A14B` MoE), `models_t5_umt5-xxl-enc-bf16.pth`, `Wan2.2_VAE.pth` o `Wan2.1_VAE.pth`, `google/umt5-xxl/` tokenizer.
- **Health & Readiness Check & Lease Exclusivo:**
  - `GET /health` + `GET /internal/capabilities` verifica repo/paquete `Wan-Video/Wan2.2`, `flash_attn >= 2.7` (FA3 en Hopper), `decord`, `xfuser`, `min_host_ram_gb >= 256` para `A14B`.
  - Para `A14B` (`117.5 GiB` en disco), el Paso 11 adquiere **lease exclusivo** en GPU 1 (`nira:gpu:lease:1`), descarga cualquier modelo en conflicto (`Qwen-Image-2512`, `Reranker-8B`, etc.) y arranca con `--offload_model True --convert_model_dtype` (y `--t5_cpu` si es necesario).
- **Smoke Test Payload:**
  ```json
  POST /internal/smoke-test
  {
    "model_id": "wan2-2-t2v-a14b",
    "task": "t2v",
    "prompt": "Calm ocean waves at sunrise, cinematic slow motion",
    "resolution": "832x480",
    "num_frames": 17,
    "fps": 16,
    "sample_steps": 4,
    "seed": 42,
    "offload_model": true,
    "convert_model_dtype": true
  }
  ```
  *(Para `I2V` / `TI2V`, adjunta además `image_b64` sintético `832×480`.)*  
  *Aserciones:* Contenedor MP4 válido decodificable (`ffprobe`/`decord`), `frame_count >= 17`, `vram_peak_gb <= 126.9`, descarga limpia tras smoke test y liberación del lease exclusivo Redis en `finally`.

#### 5. `qwen-asr` (`asr` — Speech-to-Text)
- **Modelos objetivo:** `Qwen/Qwen3-ASR-1.7B` (+ compañero opcional `Qwen/Qwen3-ForcedAligner-0.6B`; extensible a `whisper` si se añade runtime/familia).
- **Layout de artefactos en disco:**
  - `config.json`, `model.safetensors`, `preprocessor_config.json`, `tokenizer_config.json`, `vocab.json` / `merges.txt`. Si incluye alineador temporal, subruta/referencia al snapshot verificado de `ForcedAligner-0.6B`.
- **Health & Readiness Check:**
  - `GET /health` -> `{status: "healthy", model_loaded, backend: "vllm"|"transformers", forced_aligner_loaded: bool}`.
  - `GET /internal/capabilities` -> verifica paquete `qwen-asr` y `ffmpeg`/`soundfile`.
- **Smoke Test Payload:**
  - Clip WAV PCM `16 kHz` mono (`~2 s`) generado sintéticamente o fixture fija de prueba en español (`"Prueba de transcripción NIRA"`).
  ```json
  POST /internal/smoke-test
  {
    "model_id": "qwen3-asr-1-7b",
    "audio_wav_b64": "<WAV_16KHZ_MONO_B64>",
    "language": "Spanish",
    "return_timestamps": true
  }
  ```
  *Aserciones:* texto transcrito no vacío en español; `detected_language` coherente; si `forced_aligner_loaded == False`, verificar contrato seguro `timestamps is None` + advertencia sin error; si `True`, verificar intervalos `[start_s, end_s]` monótonos no negativos.

#### 6. `qwen-tts` (`tts` — Text-to-Speech)
- **Modelos objetivo:** `Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice` (alt. `VoiceDesign` / `Base`).
- **Layout de artefactos en disco:**
  - `config.json`, `model.safetensors`, `generation_config.json`, `vocab.json`, **`speech_tokenizer/`** (`config.json` + `model.safetensors`, `4.21 GiB` totales). El Paso 9 debe fallar si falta `speech_tokenizer/`.
- **Health & Readiness Check:**
  - `GET /health` -> `{status: "healthy", model_loaded, sample_rate_hz, supported_speakers, dual_track_streaming: true}`.
  - `GET /internal/capabilities` -> verifica `qwen-tts` (`Transformers + FlashAttention2`).
- **Smoke Test Payload:**
  ```json
  POST /internal/smoke-test
  {
    "model_id": "qwen3-tts-12hz-1-7b-customvoice",
    "text": "Hola, esta es una prueba de síntesis de voz para NIRA.",
    "language": "Spanish",
    "speaker": "<default_verified_speaker>",
    "stream": true
  }
  ```
  *Aserciones:* primer chunk PCM/WAV recibido (`ttfb_ms < 500` en smoke; registrar contraste frente a `~97 ms`), duración de audio `> 0.5 s`, RMS `> 0` (no silencioso ni `NaN`). Adjuntar en `ModelValidationReport.diagnostics` la bandera `human_es_mx_review_required: true` para Paso 14 (`AdminApprovalRequest`).

#### 7. `tei` y `sentence-transformers` (RAG `embeddings` y `reranking`)
- **Modelos objetivo:**
  - **Embeddings (`tei` primario / `sentence-transformers` / `vllm`):** `Qwen/Qwen3-Embedding-0.6B` (`1024-d` MRL).
  - **Reranking (`sentence-transformers` CrossEncoder):** `Qwen/Qwen3-Reranker-8B` (arquitectura `Qwen3ForCausalLM` con `1_LogitScore/` para logits `yes`/`no`). **Regla de Paso 5:** prohibido asignar `tei` a `Qwen3-Reranker-8B` sin conversión validada explícita.
- **Layout de artefactos en disco:**
  - Embeddings: `config.json`, `model.safetensors`, `tokenizer.json`, `1_Pooling/config.json` (si aplica ST), `modules.json`.
  - Reranker: `config.json` (`max_position_embeddings: 40960`), `model-*.safetensors`, `tokenizer.json`, `1_LogitScore/` o configuración de tokens `yes`/`no`.
- **Health & Readiness Check:**
  - `tei`: `GET /health` (`200`) y `GET /info` (verifica `model_id`, `max_batch_tokens`, `max_client_batch_size`).
  - Worker `sentence-transformers`: `GET /health` + `GET /internal/capabilities` (`sentence-transformers >= 2.7.0` / `>= 3.0.0`, `transformers >= 4.51.0`).
- **Smoke Test Payloads:**
  - **Embeddings (`POST /embed` en TEI o `/internal/smoke-test`):**
    `{"inputs": ["NIRA SPACE plataforma multimodal", "Documento técnico de arquitectura"]}`
    *Aserción crítica de esquema BD:* `len(vectors) == 2` y **`len(vectors[0]) == 1024`** (coincidencia exacta con `DocumentChunk.embedding = Vector(1024)` en [`models.py#L24,L224`](../backend/app/storage/models.py#L24)), norma L2 `~1.0`, sin `NaN`/`Inf`.
  - **Reranking (`POST /internal/smoke-test` en worker ST CrossEncoder):**
    ```json
    {
      "model_id": "qwen3-reranker-8b",
      "query": "¿Qué GPU usa el perfil de producción de NIRA?",
      "documents": [
        "El perfil prod-h200-dual utiliza 2x NVIDIA H200 de 141 GB con NVLink.",
        "Receta tradicional de chilaquiles verdes con crema y queso."
      ]
    }
    ```
    *Aserción:* `len(scores) == 2`, `0.0 <= s <= 1.0` para todo `s`, y `scores[0] > scores[1]` con margen significativo.

---

## 5. Rollback Transaccional y Cuarentena

### 5.1 Invariante Absoluto de Seguridad
Ningún error en cualquier paso entre 1 y 15 puede dejar un modelo parcialmente configurado con `routable == True`. La combinación que habilita enrutamiento (`enabled=True` + `download_status="downloaded"` + `validation_status="validated"` + `availability_status="available"` + `runtime_available=True` + `health_status="healthy"`) **solo** puede alcanzarse en el Paso 14 tras `ModelValidationReport.verdict == "passed"` y `AdminApprovalRequest.approved == True`.

### 5.2 Matriz de Acciones Compensatorias y Cuarentena por Punto de Fallo

| Punto de Fallo | Pasos | Estado en `ModelRecordORM` Resultante | Acciones Compensatorias Exactas | ¿Entra en Cuarentena? |
|---|---|---|---|---|
| **Configuración / Esquema / Licencia inválida** | 2–3 | Si no existía: no se crea (o queda en `catalogued`, `enabled=False`, `execution_restricted=True`). | Abortar `OnboardingJob` (`status="failed"`), registrar `error_code="INVALID_CONFIG_OR_LICENSE"`, escribir `AuditLog` (`models.onboard.failed`), liberar lock Redis `nira:onboarding:lock:{model_id}`. | No *(rechazo pre-ingesta)* o `execution_restricted=True` si ya existía en catálogo. |
| **Runtime incompatible / Deps faltantes / Preflight GPU-Disco fallido** | 5–7 | `enabled=False`, `download_status="not_downloaded"`, `validation_status="failed"`, `availability_status="failed"`, `status="disabled"`. | NO iniciar descarga. Persistir diagnóstico (`DependencyCheckResult` o `ResourceCheckResult`) en `onboarding_jobs.error_detail`, liberar lock Redis, registrar `AuditLog`. | No *(reintentable tras actualizar worker o liberar disco)*. |
| **Fallo de descarga o cancelación** | 8 | `enabled=False`, `download_status="failed"`, `validation_status="unvalidated"`, `availability_status="failed"`, `status="disabled"`. | Eliminar directorio parcial `staging/{model_id}/{revision}/` (o conservar solo si `resumable=True` fuera de ruta final), limpiar clave progreso Redis, liberar lock Redis. | No *(reintentable vía `/retry`)*. |
| **Checksum SHA-256 corrupto o artefacto alterado** | 9 | `enabled=False`, `download_status="failed"`, `validation_status="failed"`, `availability_status="failed"`, `status="disabled"`, **`quarantined=True`**, `inference_config["execution_restricted"]=True`, `inference_config["restricted_reason"]="checksum_mismatch"`. | **Cuarentena inmediata:** mover artefacto corrupto desde staging/caché a carpeta aislada `quarantine/{model_id}/{job_id}/` (o borrar tras registrar hashes esperados vs observados), bloquear reintentos automáticos hasta intervención admin, escribir `AuditLog` (`severity/action="models.quarantine"`). | **Sí (Cuarentena obligatoria)** |
| **Fallo de arranque de runtime, OOM o timeout en `/health`** | 11 | `enabled=False`, `download_status="downloaded"`, `validation_status="failed"`, `availability_status="failed"`, `runtime_available=False`, `health_status="unavailable"`, `status="disabled"`. | Invocar `POST /internal/unload` (si el worker responde) o reiniciar contenedor worker si salió con `137`/CUDA corrupto; **liberar lease GPU `nira:gpu:lease:{gpu_id}` en bloque `finally`**; conservar pesos ya verificados por SHA en disco para no re-descargar en `/retry`; registrar `ModelValidationReport(load_ok=False, verdict="failed")`. | Sí si falla `>= max_retries` (ej. 3 OOM consecutivos -> `quarantined=True`). |
| **Fallo de Smoke Test o incompatibilidad de capacidades/dimensión** | 12–13 | `enabled=False`, `download_status="downloaded"`, `validation_status="failed"`, `availability_status="failed"`, `status="disabled"`, `quarantined=True` (si emite `NaN`, dimensión incompatible o leak VRAM `> 0.5 GB`). | Ejecutar `POST /internal/unload` y verificar liberación de VRAM; liberar lease GPU; persistir `ModelValidationReport(load_ok=True, inference_ok=False, verdict="failed")` inmutable en PostgreSQL/MinIO; registrar `AuditLog`. | **Sí** cuando hay corrupción numérica (`NaN`), fuga de VRAM o incompatibilidad de esquema (`dim != 1024`). |
| **Re-onboarding fallido sobre modelo previamente activo** | 3–13 | El registro **productivo activo** conserva su `revision` previa estable y NO se sobreescribe en `models` hasta el Paso 14. | El job trabaja sobre un registro sombra/staging (`onboarding_jobs`) y staging en disco; si falla, el modelo activo previo sigue sirviendo sin interrupción. | El candidato nuevo queda en `failed`/cuarentena sin afectar el modelo previo. |

### 5.3 Salida de Cuarentena
Un modelo con `quarantined=True` (o `execution_restricted=True`) **no** puede ejecutar `/retry` directamente. Requiere primero una llamada explícita de un administrador a `POST /api/v1/models/onboarding/{job_id}/quarantine/release` (con `reason` obligatorio y registrado en `AuditLog`), lo cual limpia `quarantined=False`, `execution_restricted=False` y retorna el modelo a `catalogued` (si `download_status="failed"`) o `downloaded` (si los pesos tienen SHA válido).

---

## 6. Plan de Implementación, API, Colas Redis y Matriz de Pruebas

### 6.1 Plan Concreto de Archivos a Crear y Modificar (Siguiente Bloque Backend)

| Acción | Archivo | Responsabilidad Exacta |
|---|---|---|
| **Crear** | `backend/alembic/versions/0006_model_onboarding_jobs.py` | Migración reversible (`down_revision = "0005_model_catalog_governance"`): crea tablas `onboarding_jobs` y `model_validation_reports`, y añade a `models` columnas opcionales `architecture` (`String(128)`), `checksum_sha256` (`String(64)`), `artifact_path` (`String(1024)`), `quarantined` (`Boolean`, default `False`), `quarantine_reason` (`Text`). |
| **Modificar** | [`backend/app/storage/models.py`](../backend/app/storage/models.py) | Añadir `OnboardingJobORM`, `ModelValidationReportORM` y las 5 columnas en `ModelRecordORM`. |
| **Crear** | `backend/app/config/model_catalog.py` | Promover `CatalogHardwareConstraints`, `CatalogModelEntry`, `H200CatalogManifest` desde [`test_model_catalog_h200.py`](../backend/tests/unit/test_model_catalog_h200.py) e implementar `CatalogNormalizer` (Sección 2). |
| **Modificar** | [`backend/app/config/model_profiles.py`](../backend/app/config/model_profiles.py) | Ampliar `ModelProfileEntry.runtime` a `SupportedRuntime`, `context_window` a `int \| None` y `status` a `"configured" \| "available" \| "unavailable" \| "degraded"`. |
| **Modificar** | [`backend/app/config/settings.py`](../backend/app/config/settings.py) | Añadir `h200_catalog_path`, `model_artifacts_dir`, `hf_hub_cache_dir`, `onboarding_staging_dir`, `onboarding_quarantine_dir`, `onboarding_max_retries`, y endpoints internos opcionales de workers (`diffusers_endpoint`, `wan_endpoint`, `asr_endpoint`, `tts_endpoint`, `tei_endpoint`, `reranker_endpoint`). |
| **Modificar** | [`backend/app/core/registry/onboarding.py`](../backend/app/core/registry/onboarding.py) | Extender `ModelManifestSpec` a `"1.0" \| "1.1"` retrocompatible (añadiendo `description`, `estimated_size_gb`, `residency_policy`, `endpoint`, `inference_config`, `gpu_lease_mode`, `worker_requirements`, `smoke_test_profile`, `license_restrictions`, `artifact_checksums`). Añadir DTOs API/Job (`OnboardModelRequest`, `OnboardingJobResponse`, `OnboardingStepTrace`, `QuarantineRequest`). |
| **Crear** | `backend/app/core/registry/discovery.py` | Implementación concreta `FilesystemAndRuntimeDiscoveryProvider(ModelDiscoveryProvider)` (lee `HF_HUB_CACHE`, directorios locales, manifiestos `nira.manifest.yaml`, Ollama `/api/tags` + `/api/show`, headers `.safetensors` sin importar `torch`). |
| **Crear** | `backend/app/core/registry/compatibility.py` | Implementación concreta `HostCompatibilityChecker(ModelCompatibilityChecker)` (`determine_runtime`, `check_dependencies` vía `GET /internal/capabilities`, `check_resources` con reglas dev `8 GB` y H200 `126.9 GB/GPU` + exclusividad GPU 1). |
| **Crear** | `backend/app/core/registry/validation.py` | Implementación concreta `WorkerValidationRunner(ModelValidationRunner)` con suites reproducibles por runtime (`vllm`, `ollama`, `diffusers`, `wan2.2-pytorch`, `qwen-asr`, `qwen-tts`, `tei`, `sentence-transformers`). |
| **Crear** | `backend/app/core/registry/coordinator.py` | Implementación concreta `PostgresOnboardingCoordinator(ModelOnboardingCoordinator)` que orquesta los 15 pasos, transacciones SQLAlchemy, rollback, cuarentena y `AuditLog`. |
| **Crear** | `backend/app/workers/onboarding_worker.py` | Consumidor asíncrono de la cola Redis `nira:queue:tasks:onboarding` que ejecuta los pasos 2–13 sin bloquear FastAPI y gestiona leases GPU en Redis. |
| **Modificar** | [`backend/app/storage/redis_client.py`](../backend/app/storage/redis_client.py) | Añadir lane `"onboarding"` en `QueueNamespaces.VALID_TASK_LANES` y helpers de lock/lease GPU (`nira:gpu:lease:{gpu_id}`, `nira:onboarding:lock:{model_id}`, `nira:onboarding:progress:{job_id}`, `nira:onboarding:cancel:{job_id}`). |
| **Modificar** | [`backend/app/core/registry/service.py`](../backend/app/core/registry/service.py) | En `check_health()`, respetar estado de gobernanza antes de poner `status = "available"`; en `is_model_governance_routable()`, verificar también `not row.quarantined`; soportar alias de capacidades multimodales si aplica. |
| **Modificar** | [`backend/app/gateway/routes/models.py`](../backend/app/gateway/routes/models.py) | Añadir endpoints de onboarding, consulta de job, retry, cuarentena, descubrimiento y aprobación administrativa. |
| **Modificar** | [`backend/app/main.py`](../backend/app/main.py) | Instanciar `PostgresOnboardingCoordinator` en `app.state.onboarding_coordinator`. |

---

### 6.2 Endpoints API y Esquemas Pydantic

Todos los endpoints exigen `Depends(require_admin)`, `Depends(require_scopes("models:write" | "models:read"))`, `Depends(enforce_rate_limit)` y emiten entrada en `AuditLog`.

| Método y Ruta | Propósito | Request Schema | Response / Status |
|---|---|---|---|
| `POST /api/v1/models/onboard` | Inicia flujo automatizado (Pasos 1–13 en cola; espera Paso 14). Acepta manifiesto inline, `catalog_model_id` de `h200_catalog.yaml` o `source_url` + `revision` + `runtime`. | `OnboardModelRequest` | `202 Accepted` -> `OnboardingJobResponse` |
| `GET /api/v1/models/onboarding/{job_id}` | Consulta estado, paso actual (`1..15`), progreso de descarga desde Redis, snapshots (`artifact`, `compatibility`, `dependency`, `resource`) y `validation_report`. | Path `job_id: UUID` | `200 OK` -> `OnboardingJobResponse` |
| `GET /api/v1/models/onboarding` | Lista jobs de onboarding filtrables por `status`, `model_id`, `quarantined`. | Query params | `200 OK` -> `list[OnboardingJobResponse]` |
| `POST /api/v1/models/onboarding/{job_id}/retry` | Reintenta un job fallido (no en cuarentena) desde el paso seguro (`step_resume`). | `OnboardingRetryRequest` | `202 Accepted` -> `OnboardingJobResponse` (`409` si en cuarentena) |
| `POST /api/v1/models/onboarding/{job_id}/quarantine` | Coloca manualmente un modelo/job en cuarentena (`quarantined=True`, `enabled=False`) o libera de cuarentena (`/quarantine/release`). | `QuarantineActionRequest` | `200 OK` -> `OnboardingJobResponse` |
| `POST /api/v1/models/onboarding/discover` | Ejecuta Paso 4 en modo solo-lectura (`detect_installed_models`) y devuelve `list[DetectedModelArtifact]` sin modificar `routable`. | `DiscoverModelsRequest` (opcional `sources`) | `200 OK` -> `list[DetectedModelArtifact]` |
| `POST /api/v1/models/{model_id}/onboarding/approve` | Ejecuta Paso 14–15 (`AdminApprovalRequest`): valida todas las precondiciones + `supported_by_active_adapter` y promueve a `available` + `enabled=True`. | `AdminApprovalPayload` (`approved: bool`, `reason: str \| None`) | `200 OK` -> `ModelPublicResponse` (`422` si faltan prerequisitos) |

#### Definición de Esquemas Pydantic Clave

```python
class OnboardModelRequest(BaseModel):
    source_kind: Literal["manifest", "catalog", "huggingface", "local_dir"]
    manifest: ModelManifestSpec | None = None
    catalog_model_id: str | None = Field(default=None, max_length=128)
    model_id: str | None = Field(default=None, max_length=128)
    runtime_model_id: str | None = Field(default=None, max_length=255)
    runtime: SupportedRuntime | None = None
    revision: str | None = Field(default=None, max_length=64)
    source_url: str | None = Field(default=None, max_length=512)
    endpoint: str | None = Field(default=None, max_length=512)
    auto_load_and_validate: bool = True
    allow_reonboarding: bool = False

class OnboardingStepTrace(BaseModel):
    step: int = Field(ge=1, le=15)
    name: str
    status: Literal["pending", "running", "passed", "failed", "skipped"]
    started_at: datetime | None = None
    completed_at: datetime | None = None
    detail: str | None = None

class OnboardingJobResponse(BaseModel):
    job_id: uuid.UUID
    model_id: str
    runtime: SupportedRuntime
    status: Literal["queued", "running", "awaiting_approval", "completed", "failed", "quarantined", "cancelled"]
    current_step: int = Field(ge=1, le=15)
    steps: list[OnboardingStepTrace]
    download_progress_pct: float | None = Field(default=None, ge=0.0, le=100.0)
    quarantined: bool = False
    quarantine_reason: str | None = None
    failure_reason: str | None = None
    validation_report: ModelValidationReport | None = None
    created_at: datetime
    updated_at: datetime
    completed_at: datetime | None = None
```

---

### 6.3 Integración con Redis y Cola de Tareas

1. **Carril dedicado en [`QueueNamespaces`](../backend/app/storage/redis_client.py#L10-L34):**
   - Ampliar `AsyncTaskLane` a `Literal["prime", "media", "documents", "onboarding"]` -> cola `nira:queue:tasks:onboarding`.
   - Mantener aislamiento estricto respecto a `nira:queue:inference:*` para no degradar latencia de chat interactivo, y reflejar su profundidad en `GET /api/v1/system/queues`.
   - Cada `OnboardingJob` se vincula opcionalmente a un registro `Task` (`task_type="model_onboarding"`, `queue_lane="onboarding"`) o se gestiona directamente en `onboarding_jobs` + lista Redis `LPUSH` / `BRPOZ` (`BLMOVE`).
2. **Claves Redis de Coordinación:**
   - `nira:onboarding:lock:{model_id}` (`SET NX EX 3600` con renovación): evita dos onboardings concurrentes sobre el mismo modelo.
   - `nira:gpu:lease:{gpu_id}` (TTL + heartbeat `10 s`): coordina la exclusividad temporal en GPU 1 durante los Pasos 11–12 (`diffusers`, `wan2.2-pytorch`), drenando/descargando residentes incompatibles antes de cargar `Wan2.2-A14B` y liberando siempre en `finally`.
   - `nira:onboarding:progress:{job_id}` (Hash `bytes_done`, `bytes_total`, `pct`, TTL `86400 s`): telemetría en tiempo real sin saturar PostgreSQL con escrituras por cada chunk descargado.
   - `nira:onboarding:cancel:{job_id}` (`"1"`, TTL `3600 s`): bandera cooperativa revisada entre bloques de descarga y pasos de validación.

---

### 6.4 Matriz de Pruebas Obligatorias (Unitarias + Integración)

| ID Prueba | Tipo | Archivo Destino | Escenario y Aserciones Verificadas |
|---|---|---|---|
| **T-NORM-01** | Unit | `tests/unit/test_onboarding_normalization.py` | Normaliza los **10 modelos** de [`config/models/h200_catalog.yaml`](../config/models/h200_catalog.yaml) a `ModelManifestSpec` v1.1 y `ModelRegisterRequest`; verifica conversión `GiB` -> `estimated_size_gb`, `inference_engine` -> `runtime`, `recommended_gpu` -> `GPUAssignment`, `maximum_context` nullable, `concurrency_limit` -> `max_concurrency`, y que **todos** nacen con `not_downloaded`/`unvalidated`/`catalogued`/`enabled=False`/`routable=False`. |
| **T-NORM-02** | Unit | `tests/unit/test_onboarding_normalization.py` | Verifica compatibilidad retroactiva con `ModelManifestSpec` v1.0 y normalización de alias `"ranking"` ↔ `"rerank_score"` en `Qwen3-Reranker-8B`. |
| **T-RT-01** | Unit | `tests/unit/test_onboarding_compatibility.py` | Parametrización sobre los 8 runtimes (`vllm`, `ollama`, `diffusers`, `wan2.2-pytorch`, `qwen-asr`, `qwen-tts`, `tei`, `sentence-transformers`): verifica selección determinista en Paso 5 y rechazo explícito si se intenta forzar `vllm` en `Qwen-Image-2512`/`Wan2.2`/`Qwen3-TTS` o `tei` en `Qwen3-Reranker-8B`. |
| **T-RES-01** | Unit | `tests/unit/test_onboarding_compatibility.py` | Preflight Paso 7: en `dev`, rechaza VRAM `> 8.0 GB`, `TP > 1` y `gemma4:12b`; en `production` H200, rechaza `(VRAM/TP) > 126.9 GB`, `TP > 1` sin `nvlink_required=True`, disco NVMe insuficiente y falta de `RAM >= 256 GB` para `Wan2.2-A14B` offload. |
| **T-FLOW-01** | Unit (Mock HTTPX Workers + SQLite) | `tests/unit/test_onboarding_pipeline.py` | Ejecución completa Pasos 1–13 para `vllm` (`Qwen3.6-35B-A3B-FP8`), `diffusers` (`Qwen-Image-2512`), `wan2.2-pytorch` (`Wan2.2-T2V-A14B`), `qwen-asr`, `qwen-tts`, `tei` (`dim == 1024`) y `sentence-transformers`: verifica que tras Paso 13 `validation_status="validated"`, `availability_status="validated"`, **`enabled=False`**, **`routable=False`**. |
| **T-GATE-01** | Unit | `tests/unit/test_onboarding_pipeline.py` | Paso 14: usuario no admin recibe `403`; aprobar un modelo con `supported_by_active_adapter=False` (ej. `diffusers` antes de registrar adaptador) o `verdict="failed"` devuelve `422` y mantiene `routable=False`; aprobar como admin con adaptador activo + `check_health` `healthy` transiciona a `routable=True` y escribe `AuditLog`. |
| **T-RB-01** | Unit | `tests/unit/test_onboarding_rollback_quarantine.py` | Inyecta fallos en cada etapa: (a) licencia gated `403`, (b) mismatch SHA-256 -> `quarantined=True` + limpieza staging, (c) OOM en Paso 11 -> `POST /internal/unload` + liberación de `nira:gpu:lease:1` en Redis, (d) smoke test `dim != 1024` o leak VRAM `> 0.5 GB` -> `validation_status="failed"`, `quarantined=True`, **`routable=False`**, `ModelSelector` nunca lo selecciona. |
| **T-RB-02** | Unit | `tests/unit/test_onboarding_rollback_quarantine.py` | Verifica bloqueo de `/retry` mientras `quarantined=True` (`HTTP 409`) y liberación controlada mediante `/quarantine/release` por admin con `AuditLog`. |
| **T-ISO-01** | Unit | `tests/unit/test_onboarding_isolation.py` | Importa `app.main.create_app` y todo `app.core.registry.*` y verifica `sys.modules` libre de `torch`, `vllm`, `diffusers`, `transformers`, `qwen_asr`, `qwen_tts`, `sentence_transformers`. |
| **T-INT-01** | Integration (`RUN_INFRA_TESTS=1`) | `tests/integration/test_onboarding_postgres_redis.py` | Prueba end-to-end contra PostgreSQL 16 + Redis 7 + MinIO reales: migración `0006` `upgrade`/`downgrade`/`re-upgrade`, `POST /api/v1/models/onboard` -> worker en `nira:queue:tasks:onboarding` -> reporte JSON en MinIO -> `ModelValidationReportORM` en PG -> `approve` -> `AuditLog`. |
