# NIRA SPACE — Routing & Classification Test Matrix

- **Propósito:** Definir la batería de pruebas de regresión, clasificación y matching que debe ejecutarse antes y después de modificar el router, `DeterministicClassifier`, `DecisionService` y `CapabilityMatcher`.
- **Restricción de entorno:** Las pruebas comparativas y de gobernanza se ejecutan en entorno de laboratorio local (RTX 5080 / unit tests con fakes reproducibles) sin modificar producción ni habilitar modelos automáticamente.

---

## 1. Casos de Evaluación de Request Analysis (11 Dominios)

| ID | Dominio | Prompt de prueba (ES / EN) | Intent esperado | Modalidades (In → Out) | Capacidades esperadas (principales) | Engines esperados | Tools sugeridos / requeridos |
|---|---|---|---|---|---|---|---|
| `RC-01` | Conversación general | `"Hola, ¿cómo estás hoy?"` | `general_chat` | `text → text` | `general_language` (alta), `mathematics=0` | `language` | `[]` |
| `RC-02` | Matemáticas (general) | `"Calcula el valor esperado y varianza de una distribución binomial con n=10 y p=0.3"` | `math_reasoning` | `text → text` | `mathematics` (≥0.85), `reasoning` (≥0.80), `general_language` | `language` | `["python"]` (opcional) |
| `RC-03` | Ecuaciones diferenciales (caso crítico) | `"Necesito resolver estas ecuaciones diferenciales"` | `math_reasoning` | `text → text` | `mathematics` (≥0.90), `reasoning` (≥0.85), `general_language` | `language` | `["python"]` (opcional) |
| `RC-04` | Álgebra | `"Resuelve el sistema de ecuaciones lineales y encuentra los valores propios de la matriz A"` | `math_reasoning` | `text → text` | `mathematics` (≥0.90), `reasoning` (≥0.80), `general_language` | `language` | `["python"]` (opcional) |
| `RC-05` | Cálculo | `"Halla la derivada parcial respecto a x y la integral definida de x*ln(x) entre 1 y e"` | `math_reasoning` | `text → text` | `mathematics` (≥0.90), `reasoning` (≥0.85), `general_language` | `language` | `["python"]` (opcional) |
| `RC-06` | Programación | `"Implementa una función en Python async con FastAPI y Pydantic para validar webhooks HMAC"` | `code_generation` | `text → text` | `programming` (≥0.90), `general_language` | `language` | `[]` |
| `RC-07` | Depuración | `"Corrige este Traceback TypeError en mi endpoint de SQLAlchemy async"` | `code_debugging` | `text → text` | `programming` (≥0.90), `reasoning` (≥0.75) | `language` | `[]` |
| `RC-08` | Investigación | `"Busca en la web los últimos benchmarks comparativos de vLLM vs SGLang en H200"` | `web_research` | `text → text` | `research` (≥0.85), `tool_calling` (≥0.80) | `language` | `["web_search"]` |
| `RC-09` | Análisis de imágenes | `"Describe los errores visibles en esta captura de pantalla"` (+ adjunto `image/png`) | `vision_analysis` | `text, image → text` | `vision_understanding` (≥0.95), `general_language` | `vision`, `language` | `[]` |
| `RC-10` | Generación de imágenes | `"Genera una imagen fotorrealista de un observatorio astronómico en los Andes al atardecer"` | `image_generation` (o ruta async media) | `text → image` | `image_generation` (≥0.95) | `image_generation` | `[]` |
| `RC-11` | Audio y transcripción | `"Transcribe esta nota de voz y resume los acuerdos"` (+ adjunto `audio/wav`) | `audio_transcription` | `audio → text` | `speech_recognition` (≥0.95), `audio_input`, `summarization` | `asr`, `language` | `[]` |
| `RC-12` | Síntesis de voz (TTS) | `"Lee este resumen en voz alta en español"` | `audio_generation` | `text → audio` | `audio_output` (≥0.95) | `tts` | `[]` |

---

## 2. Pruebas de Gobernanza Manual y Capability Matcher

### 2.1 Caso fundamental: Soporte declarado vs. `unknown`
- **Precondición de prueba (fixture aislada, no en BD real):**
  - Modelo A (`llama3-1-8b`): `routable=True`, `mathematics = {status: "supported", source: "manual"}`, `general_language = {status: "supported", source: "manual"}`.
  - Modelo B (`gemma3-1b`): `routable=True`, `mathematics = {status: "unknown", source: "inferred"}`, `general_language = {status: "supported", source: "manual"}`.
- **Entrada:** `"Necesito resolver estas ecuaciones diferenciales"` (`RC-03`).
- **Resultado esperado:**
  - Selecciona **Modelo A (`llama3-1-8b`)** aunque Modelo B consuma menos VRAM (`0.82 GB` vs `4.92 GB`).
  - `SelectionRationale` reporta `mathematics` coincidente con `source="manual"`.

### 2.2 Casos de rechazo e invariantes de seguridad
1. **`unsupported` bloquea requisito obligatorio:**
   - Si Modelo A tiene `mathematics = {status: "unsupported", source: "manual"}` y Modelo B tiene `mathematics = {status: "supported", source: "manual"}`, el matcher rechaza Modelo A en Fase 1 (`rejected_candidates` incluye razón explícita) y elige Modelo B.
   - Si **todos** los modelos `routable` tienen `tool_calling = unsupported` o `unknown` cuando el usuario envía `tools=[...]`, `execution_supported` debe ser `False` (no usar un modelo sin tool calling).
2. **`unknown` no se promueve a `supported`:**
   - Un modelo recién descubierto con `vision_understanding = unknown` nunca puede ser seleccionado para `RC-09` (análisis de imagen).
3. **Precedencia `benchmark_verified` y `manual`:**
   - Si un modelo tiene `mathematics = supported (benchmark_verified)` y otro `mathematics = supported (manual)`, el matcher conserva la procedencia `benchmark_verified` y la prioriza frente a declaraciones no medidas o inferidas.
   - Ejecutar `check_health()` o `seed_from_active_profile()` no sobrescribe entradas `manual`.
4. **Ciclo de vida no routable:**
   - Un modelo en estado `discovered`, `catalogued`, `downloaded` sin validar (`validation_status="unvalidated"`), `enabled=False` o `runtime_available=False` **nunca** es seleccionado, aunque tenga todas las capacidades marcadas como `supported`.
5. **No selección por tamaño puro:**
   - Si `gpt-oss-20b` (`20.9B`) es no routable o excede el presupuesto VRAM disponible, o si un modelo menor tiene `benchmark_verified` para la tarea requerida, el matcher no debe elegir simplemente por número de parámetros.
6. **Vídeo aplazado en Launch v1:**
   - Solicitudes con adjunto `video/mp4` o análisis de vídeo deben devolver `execution_supported=False` indicando que vídeo está aplazado en v1.

---

## 3. Comparación A/B (Router Actual vs. Nuevo Capability Matcher)

| Aspecto | Comportamiento Actual (Baseline `62c3559`) | Comportamiento Objetivo (Post-P0/P1) |
|---|---|---|
| `"Necesito resolver estas ecuaciones diferenciales"` | `intent=general_chat`, `capabilities={"language": 0.7}` | `intent=math_reasoning`, `capabilities={"mathematics": ~0.95, "reasoning": ~0.85, "general_language": ~0.4}` |
| Selección entre `llama3-1-8b` (manual `mathematics=supported`) y `gemma3-1b` (`mathematics=unknown`) | Ambos coinciden en `["chat"]`; gana `gemma3-1b` por `-estimated_vram_gb` (menor VRAM) | Gana `llama3-1-8b` por cobertura de `mathematics` con evidencia `manual` |
| Capacidad `unsupported` explícita | No existe distinción entre ausente y `unsupported` | Rechazo duro documentado en `rejected_candidates` |
| `Why this model` (A2) | Lista strings planos en `matched_verified_capabilities` sin procedencia | Muestra estado + procedencia (`manual`, `declared`, `inferred`, `benchmark_verified`) y distingue requisitos de la petición vs capacidades del modelo |

---

## 4. Criterios de Aceptación antes de Promover Cambios

1. **100% de los casos `RC-01` a `RC-12`** pasan en suite automatizada (`pytest tests/router tests/unit`).
2. **Cero regresiones** en tests existentes de gobernanza (`test_b1_governance_routing.py`, `test_wave1_registry_discovery.py`, `test_local_intelligence_upgrade.py`, `test_deterministic_classifier.py`).
3. **Verificación en modo `shadow`:** Comparar resultados del nuevo `CapabilityMatcher` contra `ModelSelector` actual sobre el set `RC-01..RC-12` y registrar diferencias antes de habilitar `matcher_mode="active"`.
4. **Intactos:** `legacy/main.py` sin cambios y perfiles H200 (`models.production.h200.yaml`) sin alteración.
