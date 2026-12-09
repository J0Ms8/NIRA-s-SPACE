# NIRA SPACE — Manual Model Capability Governance Specification

- **Estado:** Especificación de diseño aprobada para implementación P0/P1 (sin cambios aplicados todavía en código).
- **Relación con documentos previos:** Complementa [CAPABILITY_MATCHING_DESIGN.md](../CAPABILITY_MATCHING_DESIGN.md) y [RUNTIME_MODEL_DISCOVERY.md](RUNTIME_MODEL_DISCOVERY.md), consolidando el vocabulario operativo de 18 capacidades, el modelo tri-estado y la procedencia administrativa.

---

## 1. Principios de Gobernanza

1. **Declaración funcional vs. rendimiento:** Marcar manualmente una capacidad como `supported` constituye una **declaración administrativa** de capacidad funcional; **no equivale** a un benchmark de calidad o precisión (`benchmark_verified`).
2. **Desconfianza por defecto (`unknown`):** Toda capacidad no verificada ni declarada explícitamente debe iniciar en estado `unknown`. El sistema nunca debe asumir que una capacidad `unknown` está soportada.
3. **Prohibición de auto-habilitación:** El descubrimiento de modelos en Ollama o vLLM (`Discover Installed Models`) nunca habilita ni vuelve `routable` a un modelo automáticamente. Debe completarse el flujo:
   `discovered → registered → validated → approved → enabled → routable`
4. **Precedencia de configuración manual:** Una entrada con `source = "manual"` prevalece sobre inferencias automáticas (`inferred`) o declaraciones de runtime/YAML (`declared`), salvo evidencia explícita de benchmark (`benchmark_verified`) gestionada separadamente. Ni `seed_from_active_profile()` ni `check_health()` deben sobrescribir declaraciones `manual`.
5. **Edición directa sin YAML ni SQL manual:** El administrador debe poder configurar y editar capacidades directamente desde `/admin/models` y mediante la API REST (`/api/v1/models`).

---

## 2. Vocabulario Canónico de Capacidades (18 Capacidades)

| # | Clave Canónica | Descripción Funcional | Mapeo / Equivalencia Legacy (`ModelCapabilities` / tags) |
|---|---|---|---|
| 1 | `general_language` | Conversación general, redacción y comprensión lingüística base | `chat`, `text`, `completion`, `generate` |
| 2 | `reasoning` | Razonamiento lógico, analítico, científico o multi-paso | `reasoning`, `thinking` |
| 3 | `mathematics` | Álgebra, cálculo, ecuaciones diferenciales, probabilidad y pruebas | `math` |
| 4 | `programming` | Generación, depuración, revisión y explicación de código | `code` |
| 5 | `research` | Investigación estructurada, síntesis documental y contraste | `web_research` (cuando aplica con tools) |
| 6 | `structured_output` | Respuestas en JSON estricto, esquemas y salidas estructuradas | `json_mode` |
| 7 | `tool_calling` | Llamada nativa de herramientas / function calling | `tool_calling`, `tools` |
| 8 | `data_analysis` | Análisis tabular, estadístico y extracción numérica | — |
| 9 | `data_visualization` | Generación de especificaciones gráficas / interpretación de charts | — |
| 10 | `translation` | Traducción multilingüe precisa | — |
| 11 | `summarization` | Síntesis y condensación de textos y documentos | — |
| 12 | `vision_understanding` | Comprensión de imágenes, capturas, diagramas y OCR | `vision`, `ocr` |
| 13 | `image_generation` | Generación/edición de imágenes (ejecución asíncrona) | `image_generation` |
| 14 | `audio_input` | Comprensión directa de entradas de audio | `audio` |
| 15 | `speech_recognition` | Transcripción ASR / Speech-to-Text | `audio_transcription` |
| 16 | `audio_output` | Síntesis de voz TTS / generación de audio | `audio_generation` |
| 17 | `embeddings` | Generación de vectores densos para RAG / similitud | `embedding`, `embeddings` |
| 18 | `reranking` | Re-ranking semántico de pasajes candidatos | `rerank`, `reranking` |

> **Nota de compatibilidad:** El campo legacy `capabilities: list[str]` de `ModelRecordORM` debe derivarse/sincronizarse de forma determinista desde las capacidades con estado `supported` (incluyendo etiquetas operativas como `streaming` y `agent` cuando corresponda) para no romper integraciones existentes mientras migra `ModelSelector`.

---

## 3. Modelo de Estado y Procedencia

Cada capacidad del modelo se representa mediante una entrada tipada:

```json
{
  "status": "supported | unsupported | unknown",
  "source": "manual | declared | inferred | benchmark_verified",
  "confidence": 1.0,
  "updated_by": "admin-uuid-or-system",
  "updated_at": "2026-12-09T14:45:20Z",
  "notes": "Validado manualmente en pruebas locales de cálculo"
}
```

### 3.1 Semántica de los tres estados

- **`supported`**: El modelo soporta la capacidad (por declaración administrativa, declaración de runtime/catálogo o verificación de benchmark). Elegible para cumplir requisitos obligatorios o preferidos.
- **`unsupported`**: El modelo **no** soporta la capacidad. Bloquea de forma dura cualquier solicitud que requiera esta capacidad como obligatoria.
- **`unknown`**: Estado inicial para toda capacidad no verificada. **Nunca** se trata como `supported` ante un requisito obligatorio ni como evidencia confirmada.

### 3.2 Reglas de procedencia (`source`)

| `source` | Significado | `confidence` típica | Prioridad / Precedencia |
|---|---|---|---|
| `benchmark_verified` | Confirmada por suite reproducible (`MODEL_BENCHMARK_PLAN` / evaluación controlada) | Medida (`0.0–1.0`) o `1.0` | Máxima evidencia técnica; conserva referencia de benchmark y nunca se sobreescribe silenciosamente |
| `manual` | Configurada explícitamente por un administrador en Model Governance | `null` o declarada (`1.0`) | Prevalece siempre sobre `declared` e `inferred`; protegida ante `seed_from_active_profile` y `check_health` |
| `declared` | Declarada por el manifiesto del catálogo (`models.*.yaml`) o por el runtime (`/api/show` capabilities, ej. `tools`, `embedding`) | `0.85–1.0` | Prevalece sobre `inferred`, nunca sobre `manual` |
| `inferred` | Heurística conservadora al descubrir por nombre/familia (ej. `-coder`, `-vl`, `embed`) | `< 0.85` (ej. `0.6–0.75`) | Mínima prioridad; solo sugerencia inicial; nunca promueve capacidades críticas no confirmadas |

### 3.3 Reglas de fusión y protección

1. Si una capacidad tiene `source == "manual"`, ningún proceso automático (`discover`, `check_health`, `seed_from_active_profile`) puede cambiar su `status` ni su `source`.
2. Si el administrador cambia manualmente una capacidad en `/admin/models`, la entrada pasa a `source = "manual"`, registrando `updated_by` (UUID del admin autenticado), `updated_at` (UTC) y `notes` opcionales.
3. Si existe evidencia `benchmark_verified` y el admin no la revoca explícitamente, el perfil puede conservar el registro de benchmark (o permitir fallback a `manual` si el admin marca `unsupported` por incidente operativo, dejando trazabilidad de auditoría en `audit_logs`).

---

## 4. Diseño de Persistencia, API y UI

### 4.1 Persistencia en PostgreSQL (`models`)

Extender `ModelRecordORM` (`backend/app/storage/models.py`) mediante migración Alembic (`0010_model_capability_governance.py`):

- Añadir columna `capability_profile: Mapped[dict[str, Any]]` (`PortableJSON`, default `{}`) donde cada clave pertenece al vocabulario canónico de 18 capacidades y almacena `{status, source, confidence, updated_by, updated_at, notes}`.
- Opcionalmente complementar o sincronizar con `audit_logs` (`models.capabilities.update`) cada cambio administrativo para trazabilidad completa.
- Inicializar en la migración/backfill las capacidades actualmente presentes en `models.capabilities` como `supported` con `source = "declared"` (si provienen de perfil YAML o runtime `/api/show`) o `inferred`, dejando el resto de las 18 capacidades en `unknown`.

### 4.2 Contratos API (`backend/app/core/registry/schemas.py` y `routes/models.py`)

- **Esquemas Pydantic:**
  - `CapabilityStatus = Literal["supported", "unsupported", "unknown"]`
  - `CapabilitySource = Literal["manual", "declared", "inferred", "benchmark_verified"]`
  - `CapabilityEntry(status, source, confidence, updated_by, updated_at, notes)`
  - Incluir `capability_profile: dict[CanonicalCapability, CapabilityEntry]` en `ModelRegisterRequest`, `ModelUpdateRequest` y `ModelPublicResponse`.
- **Validación estricta:** Rechazar claves fuera del vocabulario canónico (422) o normalizar alias conocidos únicamente en lectura legacy.
- **Endpoints:**
  - `POST /api/v1/models` y `PATCH /api/v1/models/{model_id}` aceptan `capability_profile` y fijan `source = "manual"`, `updated_by = admin.user_id`, `updated_at = utcnow()`.
  - `POST /api/v1/models/discover` y `POST /api/v1/models/discover/onboard`: devuelven las capacidades detectadas con su procedencia (`declared` desde `/api/show` o `inferred` por heurística), manteniendo el resto como `unknown` y el modelo en estado no routable (`enabled=False`, `validation_status="unvalidated"`, `availability_status="catalogued"`).

### 4.3 Interfaz de Administración (`/admin/models`)

En `frontend/src/app/admin/models/page.tsx`:

1. **Sección `Capability Configuration` en creación y edición de modelos:**
   - Grid agrupado por dominio (Lenguaje/Razonamiento, Código/Datos, Multimodal Visión/Imagen/Audio, RAG/Embeddings) listando las 18 capacidades canónicas.
   - Control tri-estado por capacidad (`Supported`, `Unsupported`, `Unknown`).
   - Badge visible de procedencia (`manual`, `declared`, `inferred`, `benchmark_verified`), `confidence`, `updated_by`, `updated_at` y campo `notes`.
   - Botón opcional de creación manual de modelo (`Register Model`) con la misma sección `Capability Configuration`.
2. **Acción `Discover Installed Models`:**
   - Consulta Ollama (`/api/tags` + `/api/show`) y opcionalmente vLLM (`/v1/models`).
   - Muestra modelos detectados no registrados evitando duplicados por `(runtime, runtime_model_id)` y slug normalizado.
   - Permite iniciar el registro (`Register / Incorporate`) en estado no routable y abrir directamente la edición de gobernanza y `Capability Configuration`.
