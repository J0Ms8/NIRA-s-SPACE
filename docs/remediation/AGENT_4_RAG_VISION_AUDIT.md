# Auditoría Técnica Agent 4 — RAG, Embeddings y Visión Multimodal (Wave 1)

- **Agente:** Agent 4 (`RAG, Embeddings & Qwen Vision Engineer`)
- **Rama:** `feature/remediation-wave-1-h200-foundation`
- **Fecha:** 2026-12-09
- **Alcance exclusivo:** Contratos multimodales/embeddings, adaptadores (`Ollama`, `vLLM`, `TEI`, `Rerank`), pipeline RAG (`RagService` + rutas `/api/v1/embeddings` y `/api/v1/rag/*`), pipeline de Visión real (`ContextManagerService` + `CoreInferenceService`), pruebas unitarias con mocks y notas de cableado para Stage D.

---

## 1. Matriz de Estado y Evidencia

| Componente / Capacidad | Estado | Evidencia / Alcance |
|---|---|---|
| Contratos multimodales, `Embedding*`, `Rerank*`, `AdapterCapabilities` (`base.py`, `schemas.py`) | **Implementado** + **Probado con mocks** | `ChatMessage.content: str \| list[dict]`, `ModelCapabilities.reranking`, `AdapterCapabilities.supports_reranking`, métodos `embed()` / `rerank()` en `InferenceAdapter` con `NotImplementedError` por defecto sin romper mocks existentes. |
| `OllamaAdapter.embed()` + visión en `chat()` / `chat_stream()` (`ollama_adapter.py`) | **Implementado** + **Probado con mocks** | Llamada HTTP real a `/api/embed` (con fallback a `/api/embeddings` en Ollama antiguo), extracción de `prompt_eval_count` y envío de `images` base64 extraídas de bloques `image_url` / `image_base64`. |
| `VLLMAdapter.embed()`, capacidades en `list_models()` y Visión OpenAI (`vllm_adapter.py`) | **Implementado** + **Probado con mocks** | `POST /v1/embeddings` (`dimensions`, `usage`), inferencia de capacidades para `Qwen3.6` (visión), `Qwen3-Embedding` (`embeddings`), `bge-reranker` (`reranking`), preservación de `image_url` data URI y normalización de `image_base64`. |
| `TEIAdapter` (`tei_adapter.py`) | **Implementado** + **Probado con mocks** | Cliente HTTP para HuggingFace TEI (`POST /embed`, `GET /health`, `GET /info`) con validación estricta de dimensionalidad `1024-d`. |
| `RerankAdapter` (`rerank_adapter.py`) | **Implementado** + **Probado con mocks** | Cliente HTTP para `rerank-worker` (`POST /rerank`, `GET /health`, `GET /info`) con soporte dual CrossEncoder JSON y fallback automático al esquema TEI `/rerank`. |
| `RagService` (`backend/app/core/rag/service.py`) | **Implementado** + **Probado con mocks** | Extracción UTF-8 (texto, Markdown, JSON, código) y soporte opcional `pypdf` (en este venv `pypdf` no está instalado y rechaza PDF con `422` limpio), chunking determinista con solapamiento, validación estricta `1024-d`, persistencia en `DocumentChunk` (con `token_count` en `chunk_metadata`), aislamiento estricto por `user_id`, búsqueda coseno pgvector `<=>` en PostgreSQL y fallback coseno en Python para SQLite, reranking opcional y emisión de `OperationMeteringService` (`execution_id` único, `conversation_id=None`). |
| Rutas `/api/v1/embeddings`, `/api/v1/rag/ingest`, `/api/v1/rag/retrieve` (`embeddings.py`) | **Implementado** + **Probado con mocks** | Scopes (`chat:invoke`\|`rag:write`, `files:write`, `files:read`), anti-enumeración `404`, lazy init de `RagService` si `app.state.rag_service` no existe, `503` cuando el motor está offline o no enrutable. |
| Pipeline de Visión real (`context/manager.py`, `inference_service.py`) | **Implementado** + **Probado con mocks** | Lectura real de bytes desde `ArtifactManager.read_file_bytes()` para artefactos `image/*` propios, límite de tamaño (`20 MiB` por defecto), codificación `data:<mime>;base64,...` sin mutar `Message.content` en BD, validación `is_model_governance_routable` + `supports_vision`, errores `404`/`422` para imágenes faltantes/ajenas/sobredimensionadas y medición de `images_processed_count` + `execution_id` en `OperationMeteringService`. |
| Ejecución real en GPU NVIDIA H200 (`Qwen3.6-35B-A3B-FP8`, `Qwen3-Embedding-0.6B`, `Qwen3-Reranker-8B` / `bge-reranker-v2-m3`) y PostgreSQL HNSW | **Pendiente** | Requiere nodo H200 con pesos descargados, contenedores `vllm`/`tei`/`rerank-worker` levantados y PostgreSQL con extensión `pgvector` e índice `ix_document_chunks_embedding_hnsw`. |

---

## 2. Archivos Creados / Modificados (Propiedad Exclusiva)

- Modificados:
  - `backend/app/inference/base.py`
  - `backend/app/inference/schemas.py`
  - `backend/app/inference/ollama_adapter.py`
  - `backend/app/inference/vllm_adapter.py`
  - `backend/app/core/context/manager.py`
  - `backend/app/core/inference_service.py`
- Creados:
  - `backend/app/inference/tei_adapter.py`
  - `backend/app/inference/rerank_adapter.py`
  - `backend/app/core/rag/__init__.py`
  - `backend/app/core/rag/service.py`
  - `backend/app/gateway/routes/embeddings.py`
  - `backend/tests/unit/test_wave1_rag_vision.py`
  - `docs/remediation/AGENT_4_RAG_VISION_AUDIT.md`

Ningún archivo fuera de la matriz de propiedad exclusiva (`factory.py`, `main.py`, `models.py`, `settings.py`, etc.) fue modificado.

---

## 3. Verificación Ejecutada y Salidas Observadas

### 3.1 Linter (`ruff`)
Comando ejecutado tras la edición final:
```powershell
backend\.venv\Scripts\ruff.exe check backend\app\inference\base.py backend\app\inference\schemas.py backend\app\inference\ollama_adapter.py backend\app\inference\vllm_adapter.py backend\app\inference\tei_adapter.py backend\app\inference\rerank_adapter.py backend\app\core\rag\__init__.py backend\app\core\rag\service.py backend\app\gateway\routes\embeddings.py backend\app\core\context\manager.py backend\app\core\inference_service.py backend\tests\unit\test_wave1_rag_vision.py
```
Resultado observado:
```text
All checks passed!
```

### 3.2 Suite de Pruebas Unitarias e Integración con Mocks (`pytest`)
Comando ejecutado tras la edición final:
```powershell
backend\.venv\Scripts\python.exe -m pytest backend\tests\unit\test_wave1_rag_vision.py backend\tests\unit\test_b3_context_artifacts.py backend\tests\unit\test_chat_and_models_api.py backend\tests\unit\test_vllm_adapter.py backend\tests\unit\test_ollama_adapter.py backend\tests\unit\test_stream_persistence.py -v
```
Resultado observado:
- `26 passed, 1 warning in 14.14s` (`8 passed` en `test_wave1_rag_vision.py`, `6 passed` en `test_b3_context_artifacts.py`, `1 passed` en `test_chat_and_models_api.py`, `4 passed` en `test_vllm_adapter.py`, `3 passed` en `test_ollama_adapter.py`, `4 passed` en `test_stream_persistence.py`).
- Nota de entorno: en `backend/.venv` no están instalados `pypdf` ni `Pillow`; la extracción PDF tiene guardado limpio con `InvalidInferenceRequestError` (HTTP `422`) si `pypdf` falta en runtime.

### 3.3 Compilación SQL `pgvector`
Verificado mediante compilación directa con dialecto PostgreSQL (`sqlalchemy.dialects.postgresql.dialect()`) que `DocumentChunk.embedding.op("<=>", return_type=Float)(bindparam(..., type_=Vector(1024)))` genera:
```sql
ORDER BY (document_chunks.embedding <=> %(qvec)s) ASC LIMIT %(param_2)s::INTEGER
```
sin envolver `document_chunks.embedding` en `CAST(...)`, permitiendo el uso directo del índice HNSW `ix_document_chunks_embedding_hnsw`.

---

## 4. Notas de Integración para Stage D (`factory.py` y `main.py`)

1. **`backend/app/inference/factory.py`:**
   - Importar `RerankAdapter` desde `app.inference.rerank_adapter` y `TEIAdapter` desde `app.inference.tei_adapter`.
   - En `AdapterManager.__init__`, registrar en `self._factories`:
     ```python
     "tei": lambda endpoint: TEIAdapter(endpoint=endpoint, expected_dimensions=1024),
     "sentence-transformers": lambda endpoint: RerankAdapter(endpoint=endpoint),
     ```
2. **`backend/app/main.py`:**
   - Importar `RagService` desde `app.core.rag.service` y `router as embeddings_router` desde `app.gateway.routes.embeddings`.
   - Instanciar en `create_app`:
     ```python
     rag_service = RagService(
         registry=model_registry,
         adapter_manager=adapter_manager,
         artifact_manager=artifact_manager,
         metering_service=metering_service,
         settings=cfg,
     )
     ```
   - Asignar `app.state.rag_service = rag_service`.
   - Montar el router con `app.include_router(embeddings_router)` (ya define `prefix="/api/v1"`).
3. **Dependencia opcional PDF en `pyproject.toml` / imagen Docker:**
   - Si se requiere ingestión de archivos `.pdf` en producción, añadir `"pypdf>=5.0.0"` a las dependencias del backend en Stage D/infraestructura.
