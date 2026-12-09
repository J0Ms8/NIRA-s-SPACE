# NIRA SPACE — Capability Matching & Request Analysis Rules

- **Estado:** Especificación de reglas de clasificación y matching para implementación P0/P1.
- **Objetivo:** Separar claramente las dimensiones de una solicitud (Modalidades, Capacidades, Engines, Tools), corregir la sub-clasificación de solicitudes matemáticas/técnicas y garantizar un matching determinista y explicable basado en capacidades gobernadas.

---

## 1. Separación de Dimensiones de la Solicitud (`RequestAnalysis`)

Toda solicitud entrante debe descomponerse en cuatro dimensiones independientes antes de seleccionar un modelo:

### A. Modalidades (`input_modalities` / `output_modalities`)
- `text`
- `image`
- `audio`
- `video` *(reservado/aplazado en Launch v1; debe producir rechazo controlado con `execution_supported=False` cuando `VIDEO_MODALITY_ENABLED=false`)*

### B. Capacidades (`capabilities: dict[str, float]`)
Vector ponderado en `[0.0, 1.0]` sobre el vocabulario canónico de 18 capacidades definido en [MANUAL_MODEL_CAPABILITY_GOVERNANCE.md](MANUAL_MODEL_CAPABILITY_GOVERNANCE.md).
- Una solicitud puede requerir **múltiples capacidades simultáneamente** con distinta intensidad.
- Cada capacidad requerida se clasifica además operativamente como:
  - **Obligatoria (`hard`):** imprescindible para responder correctamente (ej. `mathematics` en ecuaciones diferenciales, `vision_understanding` ante imagen adjunta, `tool_calling` cuando hay `tools`, `structured_output` con `response_format`).
  - **Preferida / de refuerzo (`soft`):** mejora la calidad de la respuesta (ej. `reasoning` complementando a `mathematics` o `programming`).

### C. Engines (`required_engines`)
- `language`
- `vision`
- `image_generation`
- `asr`
- `tts`
- `embeddings`
- `reranking`
- `code_execution`

### D. Tools (`required_tools`)
- `python`
- `web_search`
- `function_calling`
- Otros tools declarados en el registro de herramientas del gateway.

### Ejemplo conceptual de salida (valores ilustrativos)
Solicitud: *"Necesito resolver estas ecuaciones diferenciales"*
```json
{
  "capabilities": {
    "general_language": 0.40,
    "mathematics": 0.98,
    "reasoning": 0.90,
    "programming": 0.10
  },
  "modalities": {
    "input": ["text"],
    "output": ["text"]
  },
  "required_engines": ["language"],
  "required_tools": ["python"]
}
```
> Este análisis **describe la solicitud**, nunca las propiedades de un modelo candidato. En el código actual (`backend/app/core/router/classifier.py`), esta frase cae erróneamente en `general_chat` con `{'language': 0.7}` porque `_MATH_RE` no cubre infinitivos/plurales como `resolver`, `ecuaciones`, `diferenciales`.

---

## 2. Reglas de Clasificación Matemática y Técnica

1. **Cobertura léxica multilingüe (ES/EN) en `DeterministicClassifier` y `Laya`:**
   - Incluir variantes morfológicas y términos específicos de matemáticas: `resolver`, `resuelve`, `ecuación`, `ecuaciones`, `diferencial`, `diferenciales`, `álgebra`/`algebra`, `cálculo`/`calculo`, `derivada(s)`, `integral(es)`, `matriz`/`matrices`, `límite(s)`, `teorema`, `probabilidad`, `estadística`, `ecuación diferencial`, `EDO`/`ODE`, `PDE`, `Laplace`, `Fourier`, `eigenvalue`, `solve`, `differential equation`, `calculus`, `linear algebra`.
2. **Coexistencia de dimensiones:**
   - Una solicitud matemática nunca debe reducirse únicamente a `general_language: 0.70`. Debe emitir `mathematics` con peso alto, `reasoning` con peso alto, `general_language` como soporte base y, cuando corresponda cálculo simbólico/numérico verificable, sugerir `code_execution` / tool `python` como refuerzo opcional (sin bloquear si no hay sandbox activo salvo que se solicite explícitamente ejecutar código).
3. **Laya System 1 como motor principal:**
   - `LayaDecisionAdapter` y `DecisionService` conservan su rol System 1 (CPU-first).
   - Cuando Laya clasifique el dominio `reasoning` / intent `math_reasoning`, `DecisionService._merge_analysis_with_laya` debe emitir `mathematics` y `reasoning` en el perfil de capacidades requeridas/preferidas y no descartarlas en favor de un `chat` genérico.
   - Si Laya falla, excede timeout o abstiene por baja confianza/margen, `DecisionFallbackEngine` + `DeterministicClassifier` producen el mismo contrato estructurado.

---

## 3. Reglas Estrictas del `CapabilityMatcher`

El `CapabilityMatcher` (`backend/app/core/router/matcher.py`, integrado con `ModelSelector`) evalúa cada modelo registrado frente a los requisitos de la solicitud en **dos fases**:

### Fase 1 — Filtros Duros (Eliminación Auditable)

Un candidato pasa a `rejected_candidates` con razón explícita si incumple cualquiera de estas invariantes:

1. **Gobernanza y ciclo de vida (`is_model_governance_routable`):**
   - `enabled == True`
   - `download_status == "downloaded"`
   - `validation_status == "validated"`
   - `availability_status == "available"`
   - `runtime_available == True` y `health_status == "healthy"`
   - `usage_mode` compatible (`auto` o `both` en enrutamiento automático).
2. **Modalidades y Engine:**
   - El modelo soporta todas las `input_modalities` y `output_modalities` solicitadas y pertenece al runtime/engine requerido (`video` bloqueado mientras `VIDEO_MODALITY_ENABLED=false`).
3. **Regla estricta sobre `unsupported`:**
   - Si una capacidad obligatoria de la solicitud tiene estado `unsupported` en el `capability_profile` del modelo, el candidato es **rechazado inmediatamente**.
4. **Regla estricta sobre `unknown`:**
   - Una capacidad en estado `unknown` **nunca se considera `supported`** para satisfacer un requisito obligatorio si existe al menos otro criterio duro o si se exige soporte confirmado; ante requisitos obligatorios de capacidades especializadas (`vision_understanding`, `image_generation`, `speech_recognition`, `audio_output`, `embeddings`, `reranking`, `tool_calling`, `structured_output`), `unknown` rechaza el requisito obligatorio.
   - Para capacidades cognitivas de texto (`mathematics`, `programming`, `reasoning`, `data_analysis`, etc.), cuando ningún candidato elegible tenga `supported` explícito, el fallback controlado puede recurrir a un modelo general `routable` dejando registro explícito en `fallback` y `SelectionRationale` (ver §3.3).
5. **Restricciones de Hardware, VRAM y Contexto:**
   - `estimated_vram_gb` dentro del presupuesto del perfil (`local_gpu_max_vram_gb` en dev; presupuesto por GPU independiente de 141 GB en H200 sin NVLink).
   - `context_window >= min_context_tokens` (o `max_tokens`) cuando `context_window` está informado.
   - `max_concurrency >= 1` y respeto de política de residencia (`RESIDENT`).

### Fase 2 — Puntuación Determinista de Candidatos Elegibles

Entre los candidatos que superan la Fase 1, el ranking es completamente determinista y **nunca selecciona un modelo únicamente por su conteo de parámetros (`parameter_count`)**:

1. **Cobertura ponderada de capacidades requeridas (`capability_alignment`):**
   - Para cada capacidad `(cap, weight)` en `RequestAnalysis.capabilities`:
     - `supported` + `benchmark_verified`: factor `1.00` (máxima prioridad; conserva `source="benchmark_verified"`).
     - `supported` + `manual`: factor `0.90` (evidencia administrativa declarada; supera siempre a `unknown` e `inferred`).
     - `supported` + `declared`: factor `0.75`.
     - `supported` + `inferred`: factor `0.60`.
     - `unknown`: factor `0.00` (no suma evidencia; no se trata como soportado).
     - `unsupported`: penalización fuerte / excluido en requisitos obligatorios.
   - **Caso de referencia obligatorio:** Si `llama3-1-8b` tiene `mathematics=supported (source=manual)` y `gemma3-1b` tiene `mathematics=unknown`, y ambos están disponibles y elegibles, toda solicitud matemática debe puntuar por encima y seleccionar `llama3-1-8b`.
2. **Afinidad de especialidad / agente:** Evitar asignar modelos pesados o `agent` a saludos/chat trivial de baja complejidad si existe un modelo general `supported` más ligero y adecuado.
3. **Eficiencia de recursos y salud en memoria:** Preferencia por modelos ya residentes (`is_active=True`) y menor coste de VRAM (`-estimated_vram_gb`) únicamente como desempate cuando la cobertura de capacidades es equivalente.
4. **Prioridad administrativa (`priority`):** Desempate final determinista.

### 3.3 Fallback Determinista y Trazabilidad

- Si existe un especialista ideal registrado pero no elegible (deshabilitado, `unvalidated`, sin VRAM o runtime caído), se ejecuta **fallback determinista** al mejor candidato `routable` compatible con `general_language`, registrando `fallback.occurred = True`, `original_model_id`, `fallback_model_id` y `reason` (sin inventar explicaciones).
- Si ningún candidato `routable` satisface un engine/modalidad obligatoria (ej. `vision_understanding`, `image_generation`, `speech_recognition`, `audio_output`, `video`), se devuelve `execution_supported = False`, `selected_model = None` y `unsupported_reason` auditable.
- La salida del matcher alimenta directamente `SelectionRationale` (`Why this model` A2) con: modelo seleccionado, capacidades coincidentes con su procedencia exacta (`manual`, `declared`, `inferred`, `benchmark_verified`), restricciones de hardware/gobernanza aplicadas, candidatos descartados y motivo de fallback.
