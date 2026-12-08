# NIRA SPACE — Auditoría Final de Implementación y Aceptación: Bloque 1 (`B1`)

---

## 1. Estado Inicial del Repositorio

- **Rama base canónica:** `main` en commit `566966a` (*docs(merge): add H200 model catalog merge report*), intacta sin modificaciones.
- **Rama documental paralela previa en el workspace:** `docs/platform-integration-audit` (`2f0877b`), con árbol de trabajo limpio antes de retomar el Bloque 1.
- **Estado previo de `feature/prelaunch-block-1-governance`:** Ya existía en commit `9c0735d` (`8f0147e` → `74692c5` → `9c0735d`) con la migración `0005`, endurecimiento de `routable` y guarda de condición de carrera. Siguiendo la regla de no duplicar ni rehacer implementaciones correctas, se reutilizó dicha rama y se completaron únicamente los elementos faltantes solicitados (`AvailabilityStatus` completo con `unavailable`/`failed`, Condiciones #9 y #10 de elegibilidad incluyendo `usage_mode` `auto`/`manual`/`both`, contratos puros de Fase 3 en `onboarding.py` y pruebas ampliadas de Fase 5).

---

## 2. Rama y Commits Utilizados

- **Rama de trabajo:** `feature/prelaunch-block-1-governance` (origen `main` `566966a`).
- **Cadena de commits de Bloque 1:**
  - `8f0147e`: `docs(prelaunch): add pre-launch architecture audit, designs, and roadmap`
  - `74692c5`: `feat(b1): add catalog governance migration and harden routable predicate`
  - `9c0735d`: `docs(b1): add Block 1 implementation audit report`
  - **Cierre de Bloque 1 (este incremento):**
    - `feat(b1): enforce usage_mode eligibility and add automated onboarding contracts`
    - `docs(b1): update Block 1 acceptance audit report`

---

## 3. Archivos Inspeccionados

- ORM y migraciones: `backend/app/storage/models.py`, `backend/alembic/versions/0002_model_registry_states.py`, `0004_decision_engine_trace_fields.py`, `0005_model_catalog_governance.py`, `backend/alembic/env.py`.
- Registry, Router, Decision e Inferencia: `backend/app/core/registry/{schemas,service}.py`, `backend/app/core/router/selector.py`, `backend/app/core/inference_service.py`, `backend/app/core/decision/{schemas,service}.py`, `backend/app/inference/factory.py`, `backend/app/gateway/routes/{models,chat,router}.py`.
- Configuración y catálogo: `backend/app/config/{model_profiles,settings}.py`, `config/models/h200_catalog.yaml`, `docs/MODEL_CATALOG.md`, `docs/DECISIONS/005-inference-adapters-and-registry-state-model.md`.
- Pruebas: `backend/tests/unit/{test_model_registry,test_b1_governance_routing,test_model_catalog_h200}.py`, `backend/tests/integration/{test_b1_postgres_governance,test_phase1_infrastructure}.py`, `backend/tests/router/{test_llm_classifier_and_fallback,test_policy_and_fallback}.py`.

---

## 4. Archivos Modificados y Añadidos en Bloque 1

- **Modificados (11 archivos existentes de código/pruebas):**
  - [`backend/app/storage/models.py`](../backend/app/storage/models.py): 14 columnas de gobernanza, `context_window` anulable, `enabled` por defecto `False` e índice `ix_models_governance_routable`.
  - [`backend/app/core/registry/schemas.py`](../backend/app/core/registry/schemas.py): `SupportedRuntime`, `DownloadStatus`, `ValidationStatus`, `AvailabilityStatus` (`catalogued`, `downloaded`, `validated`, `available`, `unavailable`, `failed`, `disabled`), `UsageMode` (`both`, `auto`, `manual`), los 14 campos de gobernanza y `context_window` anulable.
  - [`backend/app/core/registry/service.py`](../backend/app/core/registry/service.py): `get_model_usage_mode`, `is_model_governance_routable`, `evaluate_eligibility`, `assert_execution_eligible`, `resolve_model`, `validate_capabilities` y preservación de gobernanza en `check_health`/`seed_from_active_profile`.
  - [`backend/app/core/router/selector.py`](../backend/app/core/router/selector.py): Delegación de compatibilidad a `evaluate_eligibility(..., usage_mode="auto")`, `_matches_spec_only`, sondeo consciente de gobernanza y fallback determinístico.
  - [`backend/app/core/inference_service.py`](../backend/app/core/inference_service.py): `_reverify_pre_execution()` previo a `adapter.chat()` y `adapter.chat_stream()` con `usage_mode` (`"auto"` / `"manual"`) y protección de `context_window` anulable.
  - [`backend/app/inference/factory.py`](../backend/app/inference/factory.py): `AdapterManager.supports_runtime(runtime)`.
  - [`backend/app/core/decision/schemas.py`](../backend/app/core/decision/schemas.py) & [`service.py`](../backend/app/core/decision/service.py): Ajustes mínimos de coherencia sin tocar lógica experimental de Laya (`CandidateModelInfo.context_window: int | None = 4096` y `routable=is_model_governance_routable(row)`).
  - [`backend/tests/unit/test_model_registry.py`](../backend/tests/unit/test_model_registry.py), [`backend/tests/router/test_llm_classifier_and_fallback.py`](../backend/tests/router/test_llm_classifier_and_fallback.py), [`backend/tests/router/test_policy_and_fallback.py`](../backend/tests/router/test_policy_and_fallback.py): Actualización mínima en fixtures mock Ollama para declarar estado gobernado completo.
- **Añadidos en Bloque 1 (5 archivos):**
  - [`backend/alembic/versions/0005_model_catalog_governance.py`](../backend/alembic/versions/0005_model_catalog_governance.py)
  - [`backend/app/core/registry/onboarding.py`](../backend/app/core/registry/onboarding.py) *(contratos puros Fase 3)*
  - [`backend/tests/unit/test_b1_governance_routing.py`](../backend/tests/unit/test_b1_governance_routing.py)
  - [`backend/tests/integration/test_b1_postgres_governance.py`](../backend/tests/integration/test_b1_postgres_governance.py)
  - `docs/BLOCK_1_IMPLEMENTATION_AUDIT.md` *(este informe)*

---

## 5. Migración Alembic Creada (`0005_model_catalog_governance`)

- **Archivo:** [`backend/alembic/versions/0005_model_catalog_governance.py`](../backend/alembic/versions/0005_model_catalog_governance.py) (`down_revision = "0004_decision_engine_trace"`).
- **Cambios en `upgrade()`:**
  - Añade sin recreación destructiva de tabla las 14 columnas de gobernanza sobre `models`: `model_family`, `revision`, `source_url`, `license`, `parameter_count`, `precision`, `engine_version`, `minimum_vram_gb`, `supported_profiles` (`JSONB` default `'[]'::jsonb`), `maximum_resolution`, `maximum_video_duration_sec`, `download_status` (`String(32)` default `'not_downloaded'`), `validation_status` (`String(32)` default `'unvalidated'`), `availability_status` (`String(32)` default `'catalogued'`).
  - Altera `models.context_window` a `nullable=True` para modelos de imagen/video/audio sin ventana conversacional.
  - Crea índice compuesto `ix_models_governance_routable` sobre `["enabled", "download_status", "validation_status", "availability_status"]`.
- **Reversibilidad en `downgrade()`:** Elimina `ix_models_governance_routable`, rellena `UPDATE models SET context_window = 4096 WHERE context_window IS NULL`, restaura `nullable=False` en `context_window` y elimina las 14 columnas añadidas.
- **Protección del catálogo H200:** Los 10 modelos de `config/models/h200_catalog.yaml` **no** se activaron ni ingirieron automáticamente.

---

## 6. Estados y Transiciones del Ciclo de Vida

El esquema representa sin ambigüedad los **10 estados operativos** diferenciados mediante la combinación de `download_status`, `validation_status`, `availability_status`, `health_status` y `enabled`:

| Estado del modelo | `download_status` | `validation_status` | `availability_status` | `enabled` | `health_status` | `routable` |
|---|---|---|---|---|---|---|
| **Catalogado / No descargado** | `not_downloaded` | `unvalidated` | `catalogued` | `false` | `unknown` | **`false`** |
| **Descargando** | `downloading` | `unvalidated` | `catalogued` | `false` | `unknown` | **`false`** |
| **Descargado (sin validar)** | `downloaded` | `unvalidated` | `downloaded` | `false` | `unknown` | **`false`** |
| **Validando** | `downloaded` | `validating` | `downloaded` | `false` | `unknown` | **`false`** |
| **Validado (sin habilitar)** | `downloaded` | `validated` | `validated` | `false` | `unknown`/`healthy` | **`false`** |
| **Disponible y habilitado** | `downloaded` | `validated` | `available` | `true` | `healthy` (`runtime_available=true`) | **`true`** |
| **No disponible (caído/ausente)** | `downloaded` | `validated` | `unavailable` *(o `health_status="unavailable"`)* | `true`/`false` | `unavailable` | **`false`** |
| **Fallido** | `failed` | `failed` | `failed` | `false`/`true` | `unavailable` | **`false`** |
| **Deshabilitado administrativamente** | *(cualquiera)* | *(cualquiera)* | `disabled` *(o `status="disabled"`)* | `false` | *(cualquiera)* | **`false`** |

`check_health()` nunca autopromueve `download_status`, `validation_status` ni `availability_status`.

---

## 7. Reglas de Elegibilidad del Router y Ejecución (10 Condiciones)

`ModelRegistryService.evaluate_eligibility()` es la única fuente de verdad usada por `ModelSelector` (modo `auto`), `resolve_model()` (modo `manual` y `nira-auto`) y `assert_execution_eligible()`. Exige simultáneamente:

1. Modelo registrado en PostgreSQL (`ModelNotFoundError` en caso contrario).
2. Habilitado administrativamente (`enabled=True`, `status != "disabled"`, `availability_status != "disabled"`).
3. Pesos descargados (`download_status == "downloaded"`).
4. Validación técnica superada (`validation_status == "validated"`).
5. Disponibilidad operativa (`availability_status == "available"` y `runtime_available=True`, `health_status == "healthy"`).
6. Runtime instalado y soportado por `AdapterManager.supports_runtime(row.runtime)`.
7. Modalidades de entrada/salida y capacidades requeridas compatibles (`validate_capabilities` + verificación de `output`).
8. Recursos GPU/VRAM suficientes (`estimated_vram_gb`, `minimum_vram_gb`, `local_gpu_max_vram_gb` en dev, `<= 141.0 GB`/GPU y `nvlink_required` en `production`) y `max_tokens <= context_window` cuando aplica.
9. Configuración de ejecución válida (`endpoint` no vacío, `runtime_model_id` no vacío, `GPUAssignment` y `ModelModalities` válidos, `max_concurrency >= 1`, `usage_mode` válido y sin flag `execution_restricted`).
10. Modo de uso permitido (`usage_mode`: `"both"` | `"auto"` | `"manual"`, rechazando modelos solo-`manual` en `ModelSelector` y rechazando modelos solo-`auto` en selección manual).

El **fallback determinístico** opera únicamente entre candidatos elegibles en modo `auto`; si no existen candidatos elegibles, devuelve `execution_supported=False`, `selected_model=None` y errores HTTP/SSE sanitizados (`403`/`404`/`422`/`503`).

---

## 8. Protección contra Condiciones de Carrera

- `CoreInferenceService.chat_completion()` y `CoreInferenceService.chat_stream()` ejecutan `await self._reverify_pre_execution(...)` inmediatamente después de `prepare_execution()` y **antes** de invocar `adapter.chat()` / `adapter.chat_stream()`.
- `_reverify_pre_execution()` invoca `ModelRegistryService.assert_execution_eligible(..., populate_existing=True)` sobre `db` con el `usage_mode` exacto (`"auto"` vs `"manual"`), recargando la fila fresca desde base de datos.
- Si entre la selección del Router y la ejecución el modelo fue deshabilitado, invalidado o cambió de estado/modo, se aborta la ejecución con `0` llamadas al adaptador de inferencia.

---

## 9. Interfaces Preparadas para Incorporación Automatizada (`Fase 3`)

Creadas en [`backend/app/core/registry/onboarding.py`](../backend/app/core/registry/onboarding.py) como contratos Pydantic v2 y ABCs puros sin dependencias pesadas ni lógica de descarga:
- **Esquemas:** `DetectedModelArtifact`, `ModelManifestSpec` (`schema_version="1.0"`, soporta `context_window=None` y todos los `SupportedRuntime`), `RuntimeCompatibilityResult`, `DependencyCheckResult`, `ResourceCheckResult`, `ModelValidationReport`, `AdminApprovalRequest` (`approved: bool = False`).
- **Interfaces:** `ModelDiscoveryProvider` (`detect_installed_models`, `read_manifest`), `ModelCompatibilityChecker` (`determine_runtime`, `check_dependencies`, `check_resources`), `ModelValidationRunner` (`run_validation`), `ModelOnboardingCoordinator` (`register_discovered_model`, `record_validation_result`, `request_admin_approval`).

---

## 10. Pruebas Ejecutadas y Resultados Reales

| Verificación | Comando ejecutado | Resultado exacto observado |
|---|---|---|
| **Ruff Lint (`backend/`)** | `uv run ruff check .` | `All checks passed!` (`RUFF=0`) |
| **Pytest Unit + Router (`backend/`)** | `uv run pytest -v` | **`64 passed, 9 skipped, 1 warning in 17.19s`** (`PYTEST=0`; los 9 omitidos requieren flags de entorno live) |
| **Pruebas B1 dirigidas (`5/5`)** | `uv run pytest tests/unit/test_b1_governance_routing.py -v` | **`5 passed in 2.07s`** (`B1=0`; cubre los 10 estados, modalidades, recursos, restricciones, fallback con/sin secundarios, carrera en chat/stream, `usage_mode` `auto`/`manual`/inválido, runtime `diffusers` no soportado y contratos de onboarding) |
| **Integración PostgreSQL + Redis + MinIO live** | `RUN_INFRA_TESTS=1 uv run pytest tests/integration/test_b1_postgres_governance.py tests/integration/test_phase1_infrastructure.py -v` *(contra BD aislada `nira_b1_migration_test`)* | **`2 passed, 1 warning in 2.94s`** (`PG_INT=0`) |
| **Migración Alembic upgrade / downgrade / re-upgrade (PostgreSQL 16 real)** | `alembic upgrade 0004` → `INSERT pre-0005-existing` → `alembic upgrade head` (`0005`) → `INSERT downgrade-null-ctx (NULL)` → `alembic downgrade 0004` → `alembic upgrade head` → `DROP DATABASE` | `UP04=0 INS1=0 UP05=0 INS2=0 DOWN04=0 UP_RE=0`; legado conservado con defaults conservadores; `context_window=NULL` backfilled a `4096` y `is_nullable='NO'` en rollback |
| **Docker Compose Validation** | `docker compose -f infra/docker-compose.yml --env-file .env.development config --quiet` y `...production.yml --env-file .env.production.example config --quiet` | **`DEV_C=0`, `PROD_C=0`** (`nira-postgres`, `nira-redis`, `nira-minio` `Healthy`) |
| **Límite de alcance Git** | `git diff main -- legacy/ backend/config/models.production.h200.yaml infra/docker-compose.production.yml frontend/ tools/` | Vacío (`BND=0`) |

---

## 11. Compatibilidad PostgreSQL

- Probada directamente sobre **PostgreSQL 16 (`pgvector/pgvector:pg16`)** en contenedor real:
  - Tipos `JSONB` (`supported_profiles` server default `'[]'::jsonb`) y `String(32)`/`Float`/`Integer` compatibles con `asyncpg` y `psycopg`/Alembic.
  - Índice `ix_models_governance_routable` creado y eliminado limpiamente.
  - Compatibilidad verificada con filas creadas antes de la migración `0005` y reversibilidad comprobada con `context_window IS NULL`.

---

## 12. Riesgos Pendientes, Limitaciones Conocidas y Verificación de Alcance

- **Riesgos y limitaciones conocidas:**
  1. La base de desarrollo local `nira_space` y la imagen del contenedor `nira-backend` conservan su estado pre-B1 mientras no se autorice reconstrucción/migración del entorno dev (la verificación live se ejecutó limpiamente en la base aislada `nira_b1_migration_test`).
  2. La detección real de modelos en disco, smoke-test runner y transición automática de aprobación administrativa quedan preparadas vía interfaces en `onboarding.py`, pendientes de implementación en su bloque correspondiente.
  3. Laya sigue intencionadamente en `laya_experimental_mode=True` sin cambios en sus pesos o lógica.
  4. `CapabilityMismatchError` / `InvalidInferenceRequestError` / `ModelDisabledError` / `RuntimeUnavailableError` quedan cubiertos, pero el catálogo `h200_catalog.yaml` sigue sin ingerirse en PostgreSQL.
- **Evidencia de alcance respetado (`BND=0`):** Sin cambios en Billing, Usuarios, Context Manager, Capability Matcher completo, Laya, Frontend, Scheduler, descargas de modelos, H200 deploy, `legacy/main.py` ni `tools/`. Sin merge a `main` ni push remoto.
