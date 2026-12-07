# NIRA SPACE — Diseño de Capability Registry y Capability Matcher

- **Estado actual:** Parcialmente implementado (existe `ModelRecordORM`, `ModelCapabilities` de 9 flags, `LayaDecisionAdapter`, `DecisionPolicyEngine` y `ModelSelector` básico). **No modificado aún.**
- **Objetivo:** Describir capacidades reales verificadas vs. estimadas de cada modelo, hacer que Laya emita requisitos estructurados con importancia y nivel requerido, y seleccionar candidatos explicables sin romper el router actual.

---

## 1. Diagnóstico: Qué Existe vs. Qué Falta

| Componente | Estado | Detalle en Código Real |
|---|---|---|
| Registro persistente de modelos | **Existe** | `ModelRecordORM` ([models.py](../backend/app/storage/models.py#L89-L125)) + `ModelRegistryService` ([service.py](../backend/app/core/registry/service.py)). |
| Catálogo declarativo H200 | **Existe (solo YAML)** | [h200_catalog.yaml](../config/models/h200_catalog.yaml) con 26 campos y los 10 candidatos en estado `catalogued` / `routable: false`. |
| Decision Engine (`Laya`) | **Existe** | [laya_adapter.py](../backend/app/core/decision/laya_adapter.py), [taxonomy.py](../backend/app/core/decision/taxonomy.py), [decision/service.py](../backend/app/core/decision/service.py), [fallback.py](../backend/app/core/decision/fallback.py). |
| Selector de modelos | **Parcial** | `ModelSelector` ([selector.py](../backend/app/core/router/selector.py)) filtra por `capabilities` string y ordena por `(pref_matches, agent_bonus, -estimated_vram_gb, priority)`. |
| Guardas `downloaded` / `validated` | **Falta en BD y Matcher** | `orm_to_public`, `list_models(routable_only=True)` y `ModelSelector` solo revisan `enabled`, `runtime_available` y `health_status == "healthy"`. |
| Perfil de 17 capacidades (3 capas) | **Falta** | No hay distinción formal entre capacidad verificada por benchmark, estimada del proveedor y requisito de la petición. |

---

## 2. Arquitectura del Capability Registry (Extensión sobre `ModelRecordORM`)

**Regla:** No crear un segundo registro paralelo. Todo vive en la tabla `models` (y tablas hijas 1:N asociadas a `models.id`).

### 2.1 Las 17 Categorías Canónicas de Capacidad (`CapabilityCategory`)
Identificadores estables en inglés (con etiquetas UI en español):
1. `mathematics` (Matemáticas)
2. `programming` (Programación)
3. `science_engineering` (Ciencia e ingeniería)
4. `reasoning` (Razonamiento)
5. `planning` (Planificación)
6. `analysis` (Análisis)
7. `text` (Texto)
8. `vision` (Visión)
9. `audio` (Audio / comprensión)
10. `video` (Video / comprensión)
11. `image_generation` (Generación de imágenes)
12. `audio_generation` (Generación de audio / TTS)
13. `video_generation` (Generación de video)
14. `code_generation` (Generación de código)
15. `tool_use` (Uso de herramientas)
16. `structured_outputs` (Salidas estructuradas / JSON schema)
17. `languages` (Idiomas — incluye mapa por código ISO: `es`, `en`, `zh`, etc.)

### 2.2 Separación Estricta de las 3 Capas

> **Principio rector:** Una puntuación de capacidad (`0.0–4.0` o `0–100`) representa competencia relativa medida o declarada en rúbricas/benchmarks; **NUNCA debe interpretarse ni presentarse como probabilidad de éxito** de una solicitud individual.

1. **Capa 1 — Capacidades Verificadas por Benchmark (`model_capability_benchmarks`):**
   - Vinculadas a `model_id`, `revision` exacto de HF, `quantization`, `benchmark_suite`, `observed_at` y `provenance = "measured"`.
   - Solo se actualizan mediante corridas reproducibles del [MODEL_BENCHMARK_PLAN.md](MODEL_BENCHMARK_PLAN.md).
   - Incluye métricas operativas reales medidas: `tokens_per_sec_p50`, `ttft_ms_p50`, `ttft_ms_p95`, `peak_vram_gb_measured`, `max_tested_context`.
2. **Capa 2 — Capacidades Estimadas o Declaradas por el Proveedor (`models.declared_capabilities` JSONB):**
   - Cargadas desde el catálogo (`h200_catalog.yaml` o tarjeta oficial del proveedor) con `provenance = "estimated"` y `source_ref` (ej. SWE-bench declarado, MMTEB, idiomas oficiales).
   - También almacena metadatos técnicos del modelo: `context_window` (nullable), `estimated_vram_gb`, `minimum_vram_gb`, `hardware_requirements` (`gpu_arch`, `min_compute_capability`, `nvlink_required`), `runtime` / `engine_id`, `download_status`, `validation_status`, `availability_status`, y `license_restrictions` (`spdx_id`, `additional_terms_url`, `commercial_allowed`, `usage_policy_flags`).
3. **Capa 3 — Requisitos Detectados en la Solicitud (`RequestRequirements`, salida de Laya / Fallback):**
   - Estructurados por petición **sin** acoplarse a nombres concretos de modelos.

---

## 3. Contratos Propuestos (Pydantic v2 + PostgreSQL)

### 3.1 Extensión de BD (`models` + `model_capability_profiles`)
- **En `models`:** añadir las 14 columnas de gobernanza (`model_family`, `revision`, `source_url`, `license`, `license_restrictions` JSONB, `parameter_count`, `precision`, `engine_id`, `engine_version`, `minimum_vram_gb`, `supported_profiles`, `maximum_resolution`, `maximum_video_duration_sec`, `download_status`, `validation_status`, `availability_status`) + métricas operativas (`benchmark_tokens_per_sec`, `benchmark_ttft_p50_ms`, `benchmark_vram_peak_gb`, `metrics_provenance`) y hacer `context_window` `nullable=True`.
- **Nueva tabla `model_capability_assessments`:**
  - `id` UUID PK, `model_id` FK -> `models.id` (`CASCADE`)
  - `category` (`CapabilityCategory`), `provenance` (`"measured" | "estimated"`), `proficiency_level` (`0..4` escala discreta equivalente a básico/intermedio/avanzado/experto), `rubric_score` (`0..100` opcional), `languages_supported` (`list[str]` si `category == "languages"`), `benchmark_run_id`, `revision`, `notes`, `updated_at`.
  - Índice único `(model_id, category, provenance)`.

### 3.2 Contrato `RequestRequirements` (Emitido por `DecisionService` / Laya)
```python
class CapabilityRequirement(BaseModel):
    category: CapabilityCategory
    importance: Literal["mandatory", "high", "medium", "low"]
    required_level: int = Field(ge=0, le=4)  # 0=básico, 1=funcional, 2=sólido, 3=avanzado, 4=especialista
    required_languages: list[str] = Field(default_factory=list)
    note: str = ""

class RequestRequirements(BaseModel):
    request_id: str
    input_modalities: list[str]           # ["text"], ["text", "image"], ["audio"], ["video"]
    expected_output_modalities: list[str] # ["text"], ["image"], ["audio"], ["video"], ["embedding"]
    capabilities: list[CapabilityRequirement]
    min_context_tokens: int | None = None
    max_acceptable_latency_ms: float | None = None
    prefer_low_latency: bool = False
    prefer_high_quality: bool = False
    source_engine: Literal["laya", "laya_hybrid", "deterministic", "llm_assisted"]
    confidence: float | None = None
```
- **Cómo lo produce Laya sin romper latencia System 1:**
  - Stage 1 (existente en `taxonomy.py`) clasifica dominio, complejidad (`0..4`), ambigüedad y 5 flags `noul`.
  - Stage 2 refina `intent` y emite preguntas estructuradas acotadas (`<= 4` `ScoreQuestion`/`NoulQuestion` adicionales o mapeo determinista enriquecido por `complexity` + idioma detectado) para poblar `CapabilityRequirement` con `importance` y `required_level`.
  - Si Laya falla, excede timeout o tiene baja confianza/margen, `DecisionFallbackEngine` deriva el mismo contrato `RequestRequirements` de forma 100 % determinista a partir de `IntentCategory`, `attachments`, `tools` y `response_format`.

### 3.3 Contrato `MatchResult` (Salida del `CapabilityMatcher`)
```python
class CandidateEvaluation(BaseModel):
    model_id: str
    engine_id: str
    eligible: bool
    rejection_reasons: list[str] = Field(default_factory=list)
    total_score: float = 0.0  # Score de afinidad relativa, NO probabilidad de éxito
    breakdown: dict[str, float] = Field(default_factory=dict)  # proficiency, proven_bonus, latency, vram, availability
    capability_gaps: list[str] = Field(default_factory=list)
    source_summary: Literal["measured_preferred", "estimated_only", "mixed"] = "estimated_only"

class MatchResult(BaseModel):
    selected_model_id: str | None
    selected_engine_id: str | None
    selection_explanation: str
    ranked_candidates: list[CandidateEvaluation]
    rejected_candidates: list[CandidateEvaluation]
    fallback_used: bool = False
    matcher_mode: Literal["shadow", "active", "deterministic_legacy"]
```

---

## 4. Algoritmo del Capability Matcher (2 Fases)

### Fase 1 — Filtros Duros Obligatorios (Eliminación inmediata si falla cualquiera)
Un modelo se mueve a `rejected_candidates` con razón auditable si:
1. `download_status != "downloaded"` **o** `validation_status != "validated"` **o** `availability_status != "available"`.
2. `not enabled` **o** `not runtime_available` **o** `health_status != "healthy"`.
3. Falta alguna `input_modalities` o `expected_output_modalities` de la solicitud.
4. Alguna capacidad con `importance == "mandatory"` falta o tiene nivel `0` (o está por debajo de `required_level` cuando el requisito es duro, ej. `tool_use` con `tools` explícitos o `structured_outputs` con `response_format`).
5. Ventana de contexto insuficiente (`context_window is not None` y `< min_context_tokens` o `< max_tokens`), o idioma obligatorio no cubierto.
6. **Recursos / Hardware y Concurrencia:** `active_jobs_for_model >= max_concurrency`, GPU asignada con lease exclusivo activo de otro motor incompatible (ej. `Wan2.2-A14B` bloqueando GPU 1), o `estimated_vram_gb > gpu_free_budget_gb`.
7. **Restricciones de licencia / plan de usuario:** el plan del actor no permite el tier del modelo o la política de contenido/licencia bloquea la operación.

### Fase 2 — Puntuación Determinista de Candidatos Elegibles
Para cada modelo elegible (orden reproducible y explicable):
- **Alineación de capacidades (`0..50 pts`):** compara `required_level` con el perfil del modelo, dando prioridad a evidencia `measured` sobre `estimated` (ej. coeficiente de confianza `1.0` si `measured`, `0.75` si `estimated`) y penalizando déficits respecto a `high`/`medium` sin tratar el número como probabilidad.
- **Rendimiento y latencia (`0..25 pts`):** favorece menor `ttft_ms` y mayor `tokens_per_sec` cuando `prefer_low_latency=True`.
- **Eficiencia de recursos / VRAM (`0..15 pts`):** prefiere modelos más ligeros para complejidad baja/media (`VRAM` disponible y menor costo operativo) y modelos especialistas de mayor nivel para complejidad alta.
- **Disponibilidad inmediata en memoria (`0..10 pts`):** bonus a modelos ya cargados (`is_active == True`) frente a modelos `resident_on_demand` fríos que incurren en tiempo de carga.

---

## 5. Estrategia Segura de Migración (Sin Romper el Router Actual)

1. Implementar `CapabilityMatcher` en un módulo nuevo `backend/app/core/router/matcher.py` manteniendo intacto `ModelSelector` como respaldo.
2. Ejecutar primero en **`matcher_mode = "shadow"`** detrás de feature flag (`CAPABILITY_MATCHER_MODE=legacy|shadow|active`): `ModelSelector` sigue eligiendo el modelo en producción mientras `RoutingLog.decision_trace` registra la comparación lado a lado (`legacy_pick` vs. `matcher_pick`).
3. **Dependencias:** migración Alembic P1-2 + ampliación de respuestas de Laya en `taxonomy.py`.
4. **Riesgos:** sobre-filtrar modelos en desarrollo local (RTX 5050 con Ollama) donde no existen benchmarks H200; mitigación: en `development`, permitir evaluación sobre `estimated` explícito cuando no hay benchmark `measured`, conservando la separación de procedencia.

---

## 6. Pruebas de Aceptación del Subsistema

1. Ningún modelo en `catalogued`, `downloaded` sin validar, o `disabled` aparece jamás como `selected_model_id` ni `eligible=True`.
2. Solicitud con imagen + herramienta rechaza todo modelo sin `vision` + `tool_use` incluso si tiene prioridad `100`.
3. Ante timeout o salida inválida de Laya, `DecisionFallbackEngine` genera `RequestRequirements` válidos y el `CapabilityMatcher` selecciona deterministamente con explicación completa.
4. En suite de regresión sobre los casos actuales de `tests/router/`, `matcher_mode="active"` iguala o mejora todas las decisiones esperadas y devuelve `ranked_candidates` + `rejected_candidates` serializables.
