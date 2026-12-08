# NIRA SPACE — Diseño de Implementación del Context Manager Persistente Multi-Motor

- **Archivo destino:** `docs/parallel/CONTEXT_MANAGER_IMPLEMENTATION_DESIGN.md`
- **Rama auditada:** `feature/prelaunch-block-1-governance` (derivada de `main` `566966a`)
- **Documento base relacionado:** [`docs/CONTEXT_MANAGER_DESIGN.md`](../CONTEXT_MANAGER_DESIGN.md)
- **Estado global del subsistema:** **`PROPOSED`** *(esquema SQL base **`IMPLEMENTED`** parcialmente; servicio `ContextManagerService`, `ArtifactManager`, memoria/resúmenes y endpoints CRUD **`PENDING`**)*
- **Convención de etiquetas de estado usadas en este documento:**
  - **`IMPLEMENTED`**: Existe y es verificable en el código actual de la rama inspeccionada.
  - **`PROPOSED`**: Contrato, esquema o arquitectura diseñada en este documento para implementación inmediata.
  - **`PENDING`**: Capacidad o dependencia reconocida como faltante y aún no implementada en código ni migraciones.

> **Principio rector:** **El contexto pertenece a NIRA SPACE, nunca a un modelo ni a un motor individual.** La conversación, su memoria, sus resúmenes y sus artefactos multimodales viven bajo el dominio aislado del usuario en PostgreSQL + MinIO, proyectándose de forma selectiva y acotada en presupuesto de tokens hacia el motor adecuado en cada turno.

---

## 1. Auditoría Honesta del Estado Actual en Código

Esta auditoría refleja exactamente lo encontrado en el código fuente actual de `backend/app/`, `backend/alembic/` y `docs/`.

### 1.1 Matriz de Auditoría por Componente

| Componente / Capacidad | Estado | Evidencia Real en Código | Brecha Real / Limitación Detectada |
|---|---|---|---|
| **Modelo `Conversation`** | **`IMPLEMENTED`** *(básico)* | [`backend/app/storage/models.py#L149-L164`](../../backend/app/storage/models.py#L149-L164) | Solo tiene `id`, `user_id`, `title`, `default_mode`, `default_model_id`, `created_at`, `updated_at`. Faltan `project_id`, `status` (`active\|archived\|deleted`), `last_summary_id`, `message_count`, `active_task_id`, `context_ownership_mode` y `deleted_at`. |
| **Modelo `Message`** | **`IMPLEMENTED`** *(parcial)* | [`backend/app/storage/models.py#L167-L183`](../../backend/app/storage/models.py#L167-L183) | Tiene `id`, `conversation_id`, `role`, `content`, `attachments` (JSON), `model_used_id`, `routing_decision`, `token_usage`, `latency_ms`, `created_at`. Faltan `user_id` directo, `sequence_num` monotónico, `request_id`, `execution_id`, `engine_id`, `tool_calls`, `tool_call_id`, `status` (`completed\|cancelled\|error`) y vínculo relacional con artefactos. |
| **Modelo `FileRecord` (`files`)** | **`IMPLEMENTED`** *(solo esquema)* | [`backend/app/storage/models.py#L186-L206`](../../backend/app/storage/models.py#L186-L206) | Define `id`, `user_id`, `conversation_id`, `original_filename`, `mime_type`, `size_bytes`, `sha256`, `storage_backend`, `storage_key` (unique), `kind`, `metadata` (`file_metadata`), `created_at`. **No hay servicio ni rutas HTTP** que escriban o lean esta tabla; faltan `modality`, `processing_status`, `extracted_text`, `transcript_text`, `summary_text`, `source_engine_id`, `source_model_id`, `source_execution_id`, `expires_at` y `deleted_at`. |
| **PostgreSQL + `pgvector` (`DocumentChunk`)** | **`IMPLEMENTED`** *(solo esquema)* | [`backend/app/storage/models.py#L209-L225`](../../backend/app/storage/models.py#L209-L225), [`backend/alembic/versions/0001_initial_schema.py#L23`](../../backend/alembic/versions/0001_initial_schema.py#L23) | La extensión `vector` se crea en migración `0001` y `DocumentChunk.embedding` usa `Vector(1024)` (en PostgreSQL) / `JSON` (en tests SQLite). **No existe** índice vectorial (`HNSW`/`IVFFlat`), filtro por `conversation_id`/`project_id`, pipeline de chunking/embedding ni servicio de recuperación RAG. |
| **MinIO / ObjectStore** | **`IMPLEMENTED`** *(base operativa)* | [`backend/app/storage/object_store.py#L10-L145`](../../backend/app/storage/object_store.py#L10-L145), [`backend/app/main.py#L30-L39`](../../backend/app/main.py#L30-L39) | `ObjectStore` (`MinIOObjectStore` y `LocalFilesystemObjectStore` con bloqueo de *path traversal*) se instancia en `app.state.object_store`. Faltan: constructor estricto de prefijos por usuario (`users/{user_id}/...`), streaming de subida/descarga para archivos grandes (audio/video), allowlist MIME/tamaño y limpieza de temporales/huérfanos. |
| **`ConversationContextAnalyzer`** | **`IMPLEMENTED`** *(heurística de router)* | [`backend/app/core/router/context.py#L43-L156`](../../backend/app/core/router/context.py#L43-L156), [`backend/app/core/router/classifier.py#L659-L716`](../../backend/app/core/router/classifier.py#L659-L716), [`backend/app/core/router/schemas.py#L61-L67`](../../backend/app/core/router/schemas.py#L61-L67) | Solo carga los últimos `limit=6` mensajes `user`/`assistant` (prefiriendo `inline_messages` del cliente si `len > 1`, y consultando BD si no) únicamente para inferir `is_follow_up`, `topic_shifted` e `inherited_intent` con regex. **No** construye el historial del modelo, **no** lee resúmenes, memoria ni artefactos y **no** gestiona presupuesto de tokens. |
| **Validación de propiedad de conversación** | **`IMPLEMENTED`** *(parcial)* | [`backend/app/core/inference_service.py#L94-L102`](../../backend/app/core/inference_service.py#L94-L102), [`backend/app/gateway/routes/router.py#L24-L34`](../../backend/app/gateway/routes/router.py#L24-L34) | `_validate_conversation` y `_check_conversation_access` verifican `conv.user_id == actor.user_id` y devuelven `404` si no coincide. Sin embargo, si no hay API para crear `Conversation`, ningún usuario estándar puede obtener un `conversation_id` válido vía HTTP. |
| **Reconstrucción de contexto en inferencia** | **`PENDING`** *(brecha crítica)* | [`backend/app/core/inference_service.py#L137-L232`](../../backend/app/core/inference_service.py#L137-L232), [`backend/app/gateway/routes/chat.py#L33-L45`](../../backend/app/gateway/routes/chat.py#L33-L45) | `CoreInferenceService.prepare_execution()` envía `messages` del payload cliente tal cual a `GenerationRequest`. **Nunca** consulta turnos previos, resúmenes, memoria ni artefactos en PostgreSQL para ensamblar contexto del servidor. |
| **Persistencia Sync vs. SSE (`chat_completion` vs `chat_stream`)** | **`IMPLEMENTED`** *(asimétrica y limitada)* | [`backend/app/core/inference_service.py#L104-L135`](../../backend/app/core/inference_service.py#L104-L135), [`#L327-L351`](../../backend/app/core/inference_service.py#L327-L351), [`#L353-L537`](../../backend/app/core/inference_service.py#L353-L537) | Ver análisis detallado en §1.2. `_persist_chat_messages()` solo persiste texto plano del último mensaje `user` (`_flatten_message_text`) y `assistant`, perdiendo `attachments`, `tool_calls`, mensajes `tool`, `artifact_ids`, `execution_id` y `engine_id`. |
| **Trazabilidad en `Task`, `AgentRun`, `AgentStep`, `RoutingLog`, `AuditLog`** | **`IMPLEMENTED`** *(desconectada)* | [`backend/app/storage/models.py#L228-L355`](../../backend/app/storage/models.py#L228-L355), [`backend/app/core/router/service.py#L175-L261`](../../backend/app/core/router/service.py#L175-L261) | `RoutingLog` guarda `request_id`, `user_id`, `conversation_id`, `selected_model_id`, `selected_runtime`, pero **no** `message_id`, `execution_id`, `engine_id` ni `artifact_ids`. `Task`/`AgentRun` existen en esquema pero no tienen rutas ni enlace con `Message`/`FileRecord`. |
| **APIs CRUD de conversaciones, memoria y archivos** | **`PENDING`** | [`backend/app/main.py#L119-L124`](../../backend/app/main.py#L119-L124) | `main.py` solo registra `system`, `auth`, `models`, `router` y `chat`. **No existen** `/api/v1/conversations/*`, `/api/v1/files/*`, `/api/v1/artifacts/*` ni `/api/v1/projects/*`. |

### 1.2 Auditoría Detallada: Persistencia Sync vs. SSE (Completado, Error y Cancelación)

El comportamiento real en [`CoreInferenceService`](../../backend/app/core/inference_service.py) y [`chat.py`](../../backend/app/gateway/routes/chat.py) presenta fortalezas importantes en cancelación SSE, pero brechas funcionales clave:

1. **Flujo Síncrono (`chat_completion`, [`inference_service.py#L267-L351`](../../backend/app/core/inference_service.py#L267-L351)):**
   - Valida `conversation_id` y re-verifica elegibilidad del modelo antes de llamar a `adapter.chat(gen_req)`.
   - Si `adapter.chat()` lanza excepción: llama `_record_execution_audit(..., status="error")` sobre `db` y relanza la excepción. **Nota crítica:** `get_db_session()` en [`db.py#L24-L35`](../../backend/app/storage/db.py#L24-L35) ejecuta `rollback()` cuando la ruta propaga `HTTPException`, por lo que el `AuditLog` de error en flujo síncrono puede perderse en BD si no se usa una sesión independiente o `commit()` previo/blindado (a diferencia de SSE, donde sí usa `session_factory` independiente).
   - Si `adapter.chat()` tiene éxito y `conversation_id is not None`: ejecuta `_persist_chat_messages()` agregando dos filas `Message` (`user` y `assistant`) sin `message_id` retornado al cliente, sin `execution_id`, sin `engine_id` y sin enlaces a artefactos.
2. **Flujo Streaming SSE (`chat_stream` + `_finalize_stream_persistence`, [`inference_service.py#L353-L537`](../../backend/app/core/inference_service.py#L353-L537) y [`chat.py#L164-L237`](../../backend/app/gateway/routes/chat.py#L164-L237)):**
   - Antes de abrir el stream, hace `await db.commit()` para liberar cualquier transacción de escritura abierta durante la generación larga.
   - Si el stream termina normalmente (`chunk.done == True`), se marca `stream_completed = True` y `stream_status = "success"`.
   - Si el cliente corta la conexión (`request.is_disconnected()` en `_sse_generator` o `asyncio.CancelledError`/`GeneratorExit` en `_observed_stream`), `stream_status = "cancelled"`.
   - En `finally:`, bajo `anyio.CancelScope(shield=True)` + `anyio.fail_after(5.0)` y usando una sesión nueva de `self.session_factory()`, ejecuta `_finalize_stream_persistence()`:
     - **Regla actual:** solo llama `_persist_chat_messages()` cuando `stream_status == "success" and stream_completed and conversation_id is not None`. Si se cancela o falla, **no** guarda la respuesta parcial del asistente (evita corromper el historial), pero **tampoco** guarda el turno del usuario ni registra un `Message` con `status="cancelled"`/`error`, dejando únicamente el `AuditLog`.
     - **Brecha:** el evento SSE `start` y `done` de [`chat.py#L177-L219`](../../backend/app/gateway/routes/chat.py#L177-L219) no expone `request_id`, `execution_id`, `message_id`, `engine_id` ni `artifact_ids` generados o referenciados.

---

## 2. Arquitectura del Context Manager Persistente Multi-Motor

### 2.1 Principios de Diseño

1. **Fuente de verdad en servidor:** Cuando existe `conversation_id`, NIRA SPACE es propietario del estado canónico (turnos, resúmenes, memoria, artefactos y estado de tareas). El cliente solo necesita enviar el nuevo turno (`messages[-1]`) y opcionalmente `artifact_ids`.
2. **Proyección selectiva por presupuesto:** Nunca se vuelca el historial completo sin filtro. `ContextManagerService` ensambla un `ContextPackage` respetando el presupuesto de tokens del modelo destino y proyecta solo las partes relevantes en el formato nativo que ese motor entiende (`text`, `image_url`, `storage_key`, `transcript_or_caption`, `rag_snippets`).
3. **Continuidad multi-motor sin re-ejecución innecesaria:** Todo resultado intermedio o final producido por cualquier motor (caption VLM, prompt/metadatos de imagen generada, transcripción ASR, texto extraído de PDF, timeline de video) se persiste ligado al `Message` y al `FileRecord` para reutilizarse en turnos posteriores en otros motores sin re-invocar ni re-facturar el motor previo.
4. **Aislamiento estricto por `user_id`:** Ninguna consulta SQL, búsqueda vectorial `pgvector` ni lectura en MinIO puede ocurrir sin filtro explícito por `actor.user_id`.

### 2.2 Diagrama de Arquitectura (`PROPOSED`)

```mermaid
flowchart TB
    subgraph Client["Cliente / API Consumer"]
        UI["Frontend Next.js / SDK OpenAI-Compatible"]
    end

    subgraph Gateway["API Gateway & Auth (backend/app/gateway)"]
        MW["RequestContextMiddleware (request_id)"]
        AUTH["AuthActor (JWT / API Key -> user_id)"]
        CONV_API["/api/v1/conversations/* [PROPOSED]"]
        FILE_API["/api/v1/files/* & /artifacts/* [PROPOSED]"]
        CHAT_API["/api/v1/chat/completions & /stream [IMPLEMENTED + EXT]"]
    end

    subgraph ContextDomain["Context Manager Domain (backend/app/core/context) [PROPOSED]"]
        CMS["ContextManagerService"]
        CSVC["ConversationService"]
        MSVC["MessageService"]
        AMGR["ArtifactManager"]
        COMP["SummaryCompactor & MemoryExtractor"]
        RET["SelectiveContextRetriever (Budget + RAG + Topic Filter)"]
    end

    subgraph RoutingExec["Router & Orchestration"]
        LY["NiraRouterService / Laya + ContextSummary"]
        CORE["CoreInferenceService / Multimodal Orchestrator"]
        BL["UsageMetering + BillingLedger (execution_id)"]
    end

    subgraph Engines["Motores Especializados"]
        LLM["Language Engine (vLLM Qwen3.6)"]
        VLM["Vision / Video Understanding (vLLM + FFmpeg)"]
        IMG["Image Gen Engine (Diffusers Qwen-Image-2512)"]
        VID["Video Gen Engine (Wan2.2)"]
        AUD["Audio Engines (Qwen3-ASR / Qwen3-TTS)"]
        RAG["Embedding / Reranker (Qwen3-Emb / Reranker)"]
    end

    subgraph Storage["Persistencia Aislada por user_id"]
        PG["PostgreSQL + pgvector\n(conversations, messages, files, message_artifacts,\nconversation_summaries, memory_items, document_chunks)"]
        MINIO["MinIO / LocalObjectStore\n(users/{user_id}/conversations/{conv_id}/...)"]
        REDIS["Redis\n(colas async + locks + cache resumen corto)"]
    end

    UI --> MW --> AUTH
    AUTH --> CONV_API & FILE_API & CHAT_API
    CONV_API --> CSVC & MSVC
    FILE_API --> AMGR
    CHAT_API --> CORE

    CORE --> CMS
    CMS --> CSVC & MSVC & AMGR & COMP & RET
    CMS --> PG
    AMGR --> PG & MINIO
    RET --> PG & RAG

    CORE --> LY
    LY --> CMS
    CORE --> BL
    CORE --> LLM & VLM & IMG & VID & AUD
    IMG & VID & AUD --> AMGR
```

---

## 3. Modelo de Datos y Extensiones de Esquema PostgreSQL

> **Estado:** Tablas base `conversations`, `messages`, `files`, `document_chunks`, `tasks`, `agent_runs`, `agent_steps`, `routing_logs`, `audit_logs` están **`IMPLEMENTED`**. Las columnas adicionales y nuevas tablas aquí detalladas están **`PROPOSED`** para la migración Alembic `0006_context_manager_persistence` (encadenada después de `0005_model_catalog_governance`).

### 3.1 Extensiones sobre Tablas Existentes (`PROPOSED`)

1. **`conversations`** (extiende [`models.py#L149-L164`](../../backend/app/storage/models.py#L149-L164)):
   - Mantener: `id`, `user_id` (`CASCADE`), `title`, `default_mode`, `default_model_id`, `created_at`, `updated_at`.
   - Agregar:
     - `project_id: UUID | None` (`FK -> projects.id`, `ON DELETE SET NULL`, indexado)
     - `status: String(24)` (`active | archived | deleted`, default `"active"`, indexado)
     - `context_ownership_mode: String(24)` (`server_canonical | client_stateless | hybrid_sync`, default `"server_canonical"`)
     - `last_summary_id: UUID | None` (`FK -> conversation_summaries.id`, `ON DELETE SET NULL`)
     - `message_count: Integer` (`default=0`, `nullable=False`)
     - `active_task_id: UUID | None` (`FK -> tasks.id`, `ON DELETE SET NULL`)
     - `last_message_at: DateTime(timezone=True) | None`
     - `deleted_at: DateTime(timezone=True) | None`
   - Índice compuesto: `ix_conversations_user_status_updated (user_id, status, updated_at DESC)`.

2. **`messages`** (extiende [`models.py#L167-L183`](../../backend/app/storage/models.py#L167-L183)):
   - Mantener: `id`, `conversation_id` (`CASCADE`), `role` (`system | user | assistant | tool`), `content`, `attachments` (cache ligero de resumen para lectura rápida), `model_used_id`, `routing_decision`, `token_usage`, `latency_ms`, `created_at`.
   - Agregar:
     - `user_id: UUID` (`FK -> users.id`, `ON DELETE CASCADE`, `nullable=False`, indexado)
     - `sequence_num: Integer` (`nullable=False` — monotónico por conversación, `UNIQUE (conversation_id, sequence_num)`)
     - `request_id: String(64) | None` (indexado)
     - `execution_id: UUID | None` (indexado — correlaciona con `UsageEvent` y `Task`)
     - `engine_id: String(64) | None` (ej. `language_inference`, `image_generation`, `vision_understanding`, `audio_asr`, `audio_tts`, `video_generation`)
     - `status: String(24)` (`pending | completed | cancelled | error`, default `"completed"`)
     - `tool_calls: PortableJSON | None`
     - `tool_call_id: String(128) | None`
     - `token_estimate: Integer` (`default=0`, `nullable=False` — costo estimado en tokens para presupuesto de ventana)
     - `metadata: PortableJSON` (`default=dict`, `nullable=False` — parámetros relevantes no binarios, idioma, finish_reason)
   - Índices: `uq_messages_conv_seq (conversation_id, sequence_num)`, `ix_messages_user_conv (user_id, conversation_id, sequence_num)`, `ix_messages_execution_id (execution_id)`.

3. **`files` (`FileRecord`)** (extiende [`models.py#L186-L206`](../../backend/app/storage/models.py#L186-L206)):
   - Mantener: `id`, `user_id`, `conversation_id`, `original_filename`, `mime_type`, `size_bytes`, `sha256`, `storage_backend`, `storage_key`, `kind` (`upload | generated_output | derived_intermediate`), `file_metadata`, `created_at`.
   - Agregar:
     - `modality: String(24)` (`image | document | audio | video | other`, indexado)
     - `processing_status: String(24)` (`uploaded | processing | ready | failed`, default `"uploaded"`, indexado)
     - `extracted_text: Text | None` (texto extraído de PDF/DOCX/XLSX/OCR)
     - `transcript_text: Text | None` (transcripción ASR verificada)
     - `summary_text: Text | None` (descripción visual/VLM, caption o resumen estructurado para inyección compacta)
     - `source_engine_id: String(64) | None`
     - `source_model_id: String(128) | None`
     - `source_execution_id: UUID | None`
     - `source_request_id: String(64) | None`
     - `expires_at: DateTime(timezone=True) | None` (TTL para temporales/derivados intermedios)
     - `deleted_at: DateTime(timezone=True) | None`
   - Índices: `ix_files_user_conv_created (user_id, conversation_id, created_at DESC)`, `ix_files_user_sha256 (user_id, sha256)`.

4. **`document_chunks`** (extiende [`models.py#L209-L225`](../../backend/app/storage/models.py#L209-L225)):
   - Mantener: `id`, `file_id`, `user_id`, `chunk_index`, `content`, `chunk_metadata`, `embedding` (`Vector(1024)`), `created_at`.
   - Agregar:
     - `conversation_id: UUID | None` (`FK -> conversations.id`, `ON DELETE SET NULL`, indexado)
     - `project_id: UUID | None` (`FK -> projects.id`, `ON DELETE SET NULL`, indexado)
     - `embedding_model_id: String(128) | None` (traza del modelo usado, ej. `qwen3-embedding-0-6b`)
     - `token_count: Integer` (`default=0`, `nullable=False`)
   - Índice vectorial PostgreSQL (`pgvector`): `CREATE INDEX ix_document_chunks_embedding_hnsw ON document_chunks USING hnsw (embedding vector_cosine_ops)` (condicionado a PostgreSQL en migración Alembic).

5. **`routing_logs`, `tasks`, `agent_runs`** (extiende [`models.py#L228-L335`](../../backend/app/storage/models.py#L228-L335)):
   - Agregar en `routing_logs`: `message_id: UUID | None`, `execution_id: UUID | None`, `engine_id: String(64) | None`, `artifact_ids: PortableJSON` (`default=list`).
   - Agregar en `tasks`: `request_id: String(64) | None`, `execution_id: UUID | None`, `engine_id: String(64) | None`, `source_message_id: UUID | None`, `result_message_id: UUID | None`, `input_artifact_ids: PortableJSON`, `output_artifact_ids: PortableJSON`.

### 3.2 Nuevas Tablas (`PROPOSED`)

1. **`projects`**:
   - `id` (UUID PK), `user_id` (`FK users.id CASCADE`, indexado), `name` (`String(255)`), `description` (`Text`), `system_instructions` (`Text | None`), `metadata` (`PortableJSON`), `status` (`active | archived | deleted`), `created_at`, `updated_at`.
2. **`conversation_summaries`**:
   - `id` (UUID PK), `conversation_id` (`FK conversations.id CASCADE`, indexado), `user_id` (`FK users.id CASCADE`, indexado), `covered_from_seq` (`Integer`), `covered_until_seq` (`Integer`), `summary_text` (`Text`), `structured_facts` (`PortableJSON` — decisiones, entidades, preferencias, artefactos clave referenciados), `token_count` (`Integer`), `model_used_id` (`String(128) | None`), `engine_id` (`String(64) | None`), `execution_id` (`UUID | None`), `is_active` (`Boolean`, default `True`), `created_at`.
3. **`memory_items`**:
   - `id` (UUID PK), `user_id` (`FK users.id CASCADE`, indexado), `conversation_id` (`FK conversations.id SET NULL`, nullable, indexado), `project_id` (`FK projects.id SET NULL`, nullable, indexado), `scope` (`String(24)`: `user | project | conversation`), `memory_key` (`String(128)`, indexado), `content` (`Text`), `structured_value` (`PortableJSON`), `source_message_id` (`UUID | None`), `source_artifact_id` (`UUID | None`), `confidence` (`Float`, default `1.0`), `origin` (`String(24)`: `user_explicit | system_extracted`), `is_active` (`Boolean`, default `True`), `created_at`, `updated_at`.
   - Índice único parcial recomendado para claves activas por alcance: `(user_id, scope, COALESCE(project_id, ...), COALESCE(conversation_id, ...), memory_key)` cuando `is_active = true`.
4. **`message_artifacts`** (vínculo relacional M:N formal `Message` ↔ `FileRecord`):
   - `id` (UUID PK), `user_id` (`FK users.id CASCADE`, indexado), `conversation_id` (`FK conversations.id CASCADE`, indexado), `message_id` (`FK messages.id CASCADE`, indexado), `file_id` (`FK files.id CASCADE`, indexado), `role_in_message` (`String(32)`: `input_attachment | generated_output | referenced_artifact | intermediate_frame | extracted_audio`), `modality` (`String(24)`: `image | document | audio | video`), `order_index` (`Integer`, default `0`), `caption_or_summary` (`Text | None`), `structured_metadata` (`PortableJSON` — prompt usado, dimensiones, seed, páginas PDF, duración, timestamps `[t_start, t_end]`, idioma), `created_at`.
   - `UNIQUE (message_id, file_id, role_in_message)`.

---

## 4. Contratos Tipados Pydantic v2 y Servicios (`PROPOSED`)

Todos los modelos siguientes se diseñan en estilo Pydantic v2 compatible con [`backend/app/inference/schemas.py`](../../backend/app/inference/schemas.py) y [`backend/app/core/router/schemas.py`](../../backend/app/core/router/schemas.py).

### 4.1 Contratos de Trazabilidad, Artefactos y `ContextPackage`

```python
from datetime import UTC, datetime
from typing import Any, Literal
import uuid
from pydantic import BaseModel, Field

from app.inference.schemas import ChatMessage

ArtifactModality = Literal["image", "document", "audio", "video"]
ArtifactProcessingStatus = Literal["uploaded", "processing", "ready", "failed"]
ArtifactRoleInMessage = Literal[
    "input_attachment",
    "generated_output",
    "referenced_artifact",
    "intermediate_frame",
    "extracted_audio",
]
ContextOwnershipMode = Literal["server_canonical", "client_stateless", "hybrid_sync"]
MessageStatus = Literal["pending", "completed", "cancelled", "error"]
MemoryScope = Literal["user", "project", "conversation"]


class ExecutionTraceContext(BaseModel):
    """Trazabilidad obligatoria en toda ejecución NIRA SPACE."""

    user_id: uuid.UUID
    conversation_id: uuid.UUID | None = None
    message_id: uuid.UUID | None = None
    request_id: str
    execution_id: uuid.UUID
    model_id: str
    engine_id: str
    artifact_ids: list[uuid.UUID] = Field(default_factory=list)


class ArtifactContextRef(BaseModel):
    """Referencia persistente a un artefacto multimodal dentro de ContextPackage."""

    file_id: uuid.UUID
    message_id: uuid.UUID | None = None
    sequence_num: int | None = None
    role_in_message: ArtifactRoleInMessage = "input_attachment"
    modality: ArtifactModality
    mime_type: str
    filename: str
    size_bytes: int
    sha256: str
    # Solo para consumo interno de workers/adaptadores; NUNCA exponer en respuestas al cliente.
    internal_storage_key: str
    # URL lógica autenticada de API para cliente/prompts trazables: /api/v1/files/{file_id}/content
    api_content_path: str
    processing_status: ArtifactProcessingStatus = "ready"
    source_engine_id: str | None = None
    source_model_id: str | None = None
    source_execution_id: uuid.UUID | None = None
    caption_or_description: str | None = None
    transcript_or_text_excerpt: str | None = None
    structured_metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime


class MemoryFactRef(BaseModel):
    id: uuid.UUID
    scope: MemoryScope
    memory_key: str
    content: str
    structured_value: dict[str, Any] = Field(default_factory=dict)
    confidence: float = 1.0
    source_message_id: uuid.UUID | None = None
    source_artifact_id: uuid.UUID | None = None


class RagSnippetRef(BaseModel):
    chunk_id: uuid.UUID
    file_id: uuid.UUID
    filename: str
    chunk_index: int
    content: str
    score: float
    chunk_metadata: dict[str, Any] = Field(default_factory=dict)


class TaskStateRef(BaseModel):
    task_id: uuid.UUID
    task_type: str
    status: str
    assigned_model_id: str | None = None
    engine_id: str | None = None
    summary: str | None = None
    output_artifact_ids: list[uuid.UUID] = Field(default_factory=list)


class ContextBudgetAllocation(BaseModel):
    target_model_id: str
    target_engine_id: str
    model_context_window: int | None = None
    reserved_output_tokens: int = 1024
    total_input_budget_tokens: int = 16384
    used_system_tokens: int = 0
    used_summary_tokens: int = 0
    used_memory_tokens: int = 0
    used_artifact_tokens: int = 0
    used_rag_tokens: int = 0
    used_recent_turns_tokens: int = 0
    estimated_total_input_tokens: int = 0
    dropped_message_count: int = 0
    truncation_applied: bool = False
    compaction_recommended: bool = False


class ContextPackage(BaseModel):
    """Paquete canónico ensamblado en servidor antes de proyectar al motor destino."""

    user_id: uuid.UUID
    conversation_id: uuid.UUID | None = None
    project_id: uuid.UUID | None = None
    request_id: str
    system_instructions: str | None = None
    active_summary: str | None = None
    summary_covered_until_seq: int | None = None
    memory_facts: list[MemoryFactRef] = Field(default_factory=list)
    recent_turns: list[ChatMessage] = Field(default_factory=list)
    rag_snippets: list[RagSnippetRef] = Field(default_factory=list)
    active_artifacts: list[ArtifactContextRef] = Field(default_factory=list)
    active_task_states: list[TaskStateRef] = Field(default_factory=list)
    referenced_artifact_ids: list[uuid.UUID] = Field(default_factory=list)
    topic_shifted: bool = False
    budget: ContextBudgetAllocation
    assembled_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class EngineProjectedPayload(BaseModel):
    """Proyección específica para un motor concreto a partir de ContextPackage."""

    engine_id: str
    model_id: str
    messages: list[ChatMessage] = Field(default_factory=list)
    prompt_text: str | None = None
    input_artifact_refs: list[ArtifactContextRef] = Field(default_factory=list)
    estimated_input_tokens: int = 0
    reused_cached_derivatives: list[uuid.UUID] = Field(default_factory=list)
```

### 4.2 Contratos de Servicios Principales (`PROPOSED`)

#### A. `ConversationService` (`backend/app/core/context/conversation_service.py`)
Responsable exclusivo del ciclo de vida de conversaciones y proyectos bajo aislamiento `actor.user_id`.

```python
class ConversationCreateRequest(BaseModel):
    title: str = Field(default="New Conversation", min_length=1, max_length=255)
    project_id: uuid.UUID | None = None
    default_mode: Literal["AUTO", "EXPLICIT"] = "AUTO"
    default_model_id: str | None = None
    context_ownership_mode: ContextOwnershipMode = "server_canonical"
    initial_memory: list[dict[str, Any]] = Field(default_factory=list)


class ConversationUpdateRequest(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=255)
    status: Literal["active", "archived"] | None = None
    default_mode: Literal["AUTO", "EXPLICIT"] | None = None
    default_model_id: str | None = None
    project_id: uuid.UUID | None = None


class ConversationPublic(BaseModel):
    id: uuid.UUID
    user_id: uuid.UUID
    project_id: uuid.UUID | None = None
    title: str
    status: str
    default_mode: str
    default_model_id: str | None = None
    context_ownership_mode: ContextOwnershipMode
    message_count: int
    last_summary_id: uuid.UUID | None = None
    active_task_id: uuid.UUID | None = None
    last_message_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class ConversationService:
    async def create_conversation(
        self, db: AsyncSession, *, actor: AuthActor, payload: ConversationCreateRequest
    ) -> ConversationPublic: ...

    async def get_owned_conversation(
        self, db: AsyncSession, *, actor: AuthActor, conversation_id: uuid.UUID
    ) -> Conversation:
        """Devuelve 404 si no existe, status == 'deleted', o conv.user_id != actor.user_id."""
        ...

    async def list_conversations(
        self,
        db: AsyncSession,
        *,
        actor: AuthActor,
        status_filter: Literal["active", "archived", "all"] = "active",
        project_id: uuid.UUID | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[ConversationPublic], int]: ...

    async def update_conversation(
        self,
        db: AsyncSession,
        *,
        actor: AuthActor,
        conversation_id: uuid.UUID,
        payload: ConversationUpdateRequest,
    ) -> ConversationPublic: ...

    async def soft_delete_conversation(
        self, db: AsyncSession, *, actor: AuthActor, conversation_id: uuid.UUID
    ) -> None: ...
```

#### B. `MessageService` (`backend/app/core/context/message_service.py`)
Gestiona escritura atómica con `sequence_num` monotónico, soporte completo de roles `system | user | assistant | tool`, `tool_calls`, trazas de ejecución y enlaces M:N a `MessageArtifact`.

```python
class MessageCreateInput(BaseModel):
    conversation_id: uuid.UUID
    user_id: uuid.UUID
    role: Literal["system", "user", "assistant", "tool"]
    content: str
    status: MessageStatus = "completed"
    request_id: str | None = None
    execution_id: uuid.UUID | None = None
    model_used_id: str | None = None
    engine_id: str | None = None
    routing_decision: dict[str, Any] | None = None
    token_usage: dict[str, Any] | None = None
    latency_ms: float | None = None
    tool_calls: list[dict[str, Any]] | None = None
    tool_call_id: str | None = None
    artifact_links: list[dict[str, Any]] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class MessagePublic(BaseModel):
    id: uuid.UUID
    conversation_id: uuid.UUID
    sequence_num: int
    role: str
    content: str
    status: MessageStatus
    request_id: str | None = None
    execution_id: uuid.UUID | None = None
    model_used_id: str | None = None
    engine_id: str | None = None
    tool_calls: list[dict[str, Any]] | None = None
    tool_call_id: str | None = None
    token_usage: dict[str, Any] | None = None
    latency_ms: float | None = None
    artifacts: list[ArtifactContextRef] = Field(default_factory=list)
    created_at: datetime


class MessageService:
    async def append_turn_pair(
        self,
        db: AsyncSession,
        *,
        actor: AuthActor,
        conversation_id: uuid.UUID,
        user_msg: MessageCreateInput,
        assistant_msg: MessageCreateInput | None,
        intermediate_tool_msgs: list[MessageCreateInput] | None = None,
    ) -> list[MessagePublic]:
        """Bloquea fila Conversation con SELECT ... FOR UPDATE para asignar sequence_num sin colisiones."""
        ...

    async def list_messages(
        self,
        db: AsyncSession,
        *,
        actor: AuthActor,
        conversation_id: uuid.UUID,
        before_seq: int | None = None,
        limit: int = 50,
    ) -> list[MessagePublic]: ...
```

#### C. `ArtifactManager` (`backend/app/core/context/artifact_manager.py`)
Encapsula `ObjectStore` (`MinIOObjectStore` / `LocalFilesystemObjectStore`), `FileRecord`, `MessageArtifact`, validación MIME/tamaño, cálculo `sha256` y persistencia de outputs multimodales.

```python
class ArtifactUploadResult(BaseModel):
    file_id: uuid.UUID
    user_id: uuid.UUID
    conversation_id: uuid.UUID | None = None
    original_filename: str
    mime_type: str
    modality: ArtifactModality
    size_bytes: int
    sha256: str
    kind: Literal["upload", "generated_output", "derived_intermediate"]
    processing_status: ArtifactProcessingStatus
    api_content_path: str
    created_at: datetime


class GeneratedArtifactInput(BaseModel):
    user_id: uuid.UUID
    conversation_id: uuid.UUID | None = None
    filename: str
    mime_type: str
    modality: ArtifactModality
    data: bytes
    source_engine_id: str
    source_model_id: str
    source_execution_id: uuid.UUID
    source_request_id: str
    caption_or_description: str | None = None
    extracted_text: str | None = None
    transcript_text: str | None = None
    structured_metadata: dict[str, Any] = Field(default_factory=dict)


class ArtifactManager:
    def build_storage_key(
        self,
        *,
        user_id: uuid.UUID,
        conversation_id: uuid.UUID | None,
        file_id: uuid.UUID,
        filename: str,
    ) -> str:
        """Prefijo estricto: users/{user_id}/conversations/{conv_or_shared}/{file_id}/{safe_name}."""
        ...

    async def store_user_upload(
        self,
        db: AsyncSession,
        *,
        actor: AuthActor,
        filename: str,
        mime_type: str,
        data: bytes,
        conversation_id: uuid.UUID | None = None,
    ) -> ArtifactUploadResult: ...

    async def persist_generated_artifact(
        self,
        db: AsyncSession,
        *,
        payload: GeneratedArtifactInput,
    ) -> ArtifactContextRef: ...

    async def link_artifacts_to_message(
        self,
        db: AsyncSession,
        *,
        user_id: uuid.UUID,
        conversation_id: uuid.UUID,
        message_id: uuid.UUID,
        links: list[tuple[uuid.UUID, ArtifactRoleInMessage, str | None, dict[str, Any]]],
    ) -> list[ArtifactContextRef]: ...

    async def update_derived_knowledge(
        self,
        db: AsyncSession,
        *,
        user_id: uuid.UUID,
        file_id: uuid.UUID,
        processing_status: ArtifactProcessingStatus,
        extracted_text: str | None = None,
        transcript_text: str | None = None,
        summary_text: str | None = None,
        structured_metadata_patch: dict[str, Any] | None = None,
    ) -> None: ...

    async def get_owned_file(
        self, db: AsyncSession, *, actor: AuthActor, file_id: uuid.UUID
    ) -> FileRecord: ...

    async def read_owned_bytes(
        self, db: AsyncSession, *, actor: AuthActor, file_id: uuid.UUID
    ) -> tuple[FileRecord, bytes]: ...
```

#### D. `ContextManagerService` (`backend/app/core/context/service.py`)
Orquestador central entre `Gateway`, `NiraRouterService`, `CoreInferenceService` y workers asíncronos.

```python
class ContextManagerService:
    def __init__(
        self,
        *,
        conversations: ConversationService,
        messages: MessageService,
        artifacts: ArtifactManager,
        # opcionales para RAG y compactación
        retrieval_adapter: Any | None = None,
        summary_compactor: Any | None = None,
    ) -> None: ...

    async def build_context_package(
        self,
        db: AsyncSession,
        *,
        actor: AuthActor,
        conversation_id: uuid.UUID | None,
        current_messages: list[ChatMessage],
        attached_artifact_ids: list[uuid.UUID] | None = None,
        target_model: ModelRecordORM | None = None,
        target_engine_id: str | None = None,
        use_server_context: bool = True,
        max_output_tokens: int | None = None,
    ) -> ContextPackage: ...

    def project_for_engine(
        self,
        package: ContextPackage,
        *,
        target_model: ModelRecordORM,
        target_engine_id: str,
        current_user_message: ChatMessage,
    ) -> EngineProjectedPayload:
        """Proyecta ContextPackage al formato nativo del motor destino sin volcar binarios incompatibles."""
        ...

    async def persist_execution_turn(
        self,
        db: AsyncSession,
        *,
        actor: AuthActor,
        trace: ExecutionTraceContext,
        user_message: ChatMessage,
        assistant_content: str,
        status: MessageStatus,
        routing_decision: dict[str, Any] | None = None,
        token_usage: dict[str, Any] | None = None,
        latency_ms: float | None = None,
        tool_calls: list[dict[str, Any]] | None = None,
        intermediate_tool_messages: list[ChatMessage] | None = None,
        generated_artifacts: list[GeneratedArtifactInput] | None = None,
        referenced_artifact_ids: list[uuid.UUID] | None = None,
    ) -> list[MessagePublic]: ...

    async def maybe_compact_summary(
        self,
        db: AsyncSession,
        *,
        actor: AuthActor,
        conversation_id: uuid.UUID,
    ) -> uuid.UUID | None: ...
```

---

## 5. Recuperación Selectiva de Contexto, Resúmenes y Memoria Estructurada (`PROPOSED`)

**Regla estricta:** NIRA SPACE **nunca** vuelca todo el historial bruto de la conversación en cada turno. Hacerlo degrada latencia (prefill), dispara costo GPU y provoca fallos por desbordamiento de `context_window` al mezclar código, documentos RAG y resultados multimodales.

### 5.1 Algoritmo de Ensamblado Selectivo y Presupuesto de Tokens

Dado un `target_model.context_window` (o presupuesto lógico por defecto `16,384` si el motor destino es no-LLM o aún no se resolvió modelo en pre-routing):

1. **Cálculo de presupuesto disponible:**
   `input_budget = min(model_context_window - reserved_output_tokens, plan_max_context_budget)` (con piso seguro de `2048`).
2. **Asignación por cubetas con prioridad (de mayor a menor invariante):**
   - **Cubeta 1 (Invariante — máx. 15%):** `system_instructions` del proyecto + reglas de sistema del turno.
   - **Cubeta 2 (Alta prioridad — máx. 15%):** `active_summary` (`conversation_summaries` más reciente, cubriendo hasta `covered_until_seq`) + `memory_facts` relevantes al alcance `(user, project, conversation)`.
   - **Cubeta 3 (Alta prioridad si hay referencia o adjunto — máx. 20%):** `active_artifacts` (`ArtifactContextRef` de artefactos adjuntos en el turno actual + artefactos recientes de los últimos `K=5` turnos o referenciados explícitamente / por similitud léxica de nombre/tipo/descripción).
   - **Cubeta 4 (Condicional RAG — máx. 25%):** `rag_snippets` recuperados de `document_chunks` filtrados obligatoriamente por `user_id == actor.user_id` y (`conversation_id` o `project_id`), solo cuando el turno consulta documentos o conocimiento indexado.
   - **Cubeta 5 (Ventana deslizante reciente — resto del presupuesto, mín. últimos 2–6 turnos):** `recent_turns` posteriores a `summary_covered_until_seq`, cargados en orden cronológico (`sequence_num ASC`) recortando por el extremo más antiguo si superan el presupuesto remanente. Si `topic_shifted == True` (detectado por `ConversationContextAnalyzer` / Laya), la ventana de turnos crudos se reduce a los últimos `2` turnos y se priorizan `memory_facts` de usuario/proyecto en lugar de ruido del tema anterior.
3. **Resolución de artefactos en turnos de seguimiento:**
   - Si el mensaje actual menciona anáforas (*"ese logo"*, *"la imagen anterior"*, *"el audio"*, *"el PDF"*), `SelectiveContextRetriever` inspecciona los `message_artifacts` más recientes de la conversación (ordenados por `sequence_num DESC`) y promueve sus `ArtifactContextRef` a `active_artifacts` con su `caption_or_description`, `transcript_or_text_excerpt` y `structured_metadata`.

### 5.2 Compactación Incremental de Resúmenes (`conversation_summaries`)

- **Disparador:** cuando `conversation.message_count - last_summary.covered_until_seq >= 12` **o** los turnos no resumidos superan el `60%` del presupuesto de historial (`compaction_recommended=True`).
- **Ejecución asíncrona:** se encola un job ligero en `nira:queue:tasks:documents` (o `prime`) con su propio `execution_id` y `UsageEvent` del sistema (o imputado según política del plan), **sin bloquear** la respuesta SSE del usuario.
- **Contenido del resumen:** `summary_text` (máx. 600–900 tokens) + `structured_facts` JSON (`{"decisions": [...], "constraints": [...], "artifacts_created": [{"file_id": ..., "kind": ..., "summary": ...}], "open_questions": [...]}`).
- **Inmutabilidad / Auditoría:** cada compactación crea una nueva fila en `conversation_summaries` marcando la anterior como `is_active = False` y actualizando `conversations.last_summary_id`.

### 5.3 Memoria Estructurada (`memory_items`)

- **Tres alcances (`scope`):**
  1. `user`: preferencias persistentes del usuario (idioma `es-MX`, tono de marca, formato preferido de código/reportes).
  2. `project`: glosario de marca, restricciones técnicas, guía de estilo de un proyecto.
  3. `conversation`: decisiones concretas de la sesión actual (ej. *"paleta azul marino y dorado para el logo de NovaTech"*).
- **Control del usuario:** endpoints explícitos `GET/PUT/DELETE /api/v1/conversations/{id}/memory` (y futuro `/api/v1/projects/{id}/memory`) para inspeccionar, corregir o borrar hechos de memoria.

### 5.4 Proyección por Motor y Regla de Persistencia Multimodal

| Motor / `engine_id` | Modelos Típicos | Qué Recibe desde `ContextPackage` | Qué Persiste al Finalizar |
|---|---|---|---|
| `language_inference` | `qwen3-6-35b-a3b-fp8` (`vllm`) | `system_instructions + active_summary + memory_facts + rag_snippets + recent_turns`. Los artefactos previos se inyectan como bloques de contexto estructurado textual (`caption_or_description`, `transcript_or_text_excerpt`, `api_content_path`, `structured_metadata`), **nunca** como bytes binarios de video/audio ni prompts para re-generar imagen. | `Message(assistant)` + `token_usage` + `execution_id` + `engine_id` + enlaces si generó texto estructurado. |
| `vision_understanding` | `qwen3-6-35b-a3b-fp8` (`vllm` + `FFmpeg`) | Turno actual + `ArtifactContextRef` de imagen(es) o fotogramas clave (leídos por `internal_storage_key` desde MinIO) + `active_summary` para desambiguar referencias. | `Message(assistant)` + actualización en `FileRecord.summary_text` (`caption_or_description`) y `MessageArtifact.structured_metadata` (OCR, timestamps `[t_start, t_end]`) para que turnos LLM posteriores lo lean sin re-ejecutar VLM. |
| `image_generation` | `qwen-image-2512` (`diffusers`) | Prompt refinado opcionalmente con `memory_facts` de estilo/marca + `conversation_id`. No recibe historial largo de chat si no aporta al prompt visual. | Imagen PNG/WebP en MinIO (`users/{user_id}/...`) + `FileRecord(kind="generated_output", modality="image", source_engine_id="image_generation")` + `Message(assistant)` con resumen textual del diseño generado + `MessageArtifact(role_in_message="generated_output", caption_or_summary=..., structured_metadata={"prompt_used", "width", "height", "seed", "style_tags"})`. |
| `video_generation` | `wan2-2-ti2v-5b`, `wan2-2-*-a14b` (`wan2.2-pytorch`) | Prompt de video + `ArtifactContextRef` semilla si es I2V (`Wan2.2-I2V-A14B`). | MP4 en MinIO + `FileRecord(kind="generated_output", modality="video")` + `MessageArtifact` con duración, resolución, fps, prompt y frame resumen. |
| `audio_asr` | `qwen3-asr-1-7b` (`qwen-asr`) | `ArtifactContextRef` de audio (`internal_storage_key`) + idioma preferido si existe en `memory_facts`. | `FileRecord.transcript_text` + `FileRecord.processing_status="ready"` + `MessageArtifact` con idioma detectado, duración en segundos y segmentos. |
| `audio_tts` | `qwen3-tts-12hz-1-7b-customvoice` (`qwen-tts`) | Texto a sintetizar (propio o respuesta de turno previo) + preferencias de voz/idioma desde `memory_facts`. | Audio WAV/Opus en MinIO + `FileRecord(kind="generated_output", modality="audio")` + `MessageArtifact` con duración, speaker e idioma. |
| `rag_retrieval` | `qwen3-embedding-0-6b`, `qwen3-reranker-8b` | Query reescrita con `active_summary` + filtro obligatorio `user_id` (+ `conversation_id`/`project_id`). | Chunks en `document_chunks` (`Vector(1024)`) + `FileRecord.extracted_text` + `FileRecord.processing_status="ready"`. |

---

## 6. Campos de Trazabilidad Obligatorios en Cada Ejecución (`PROPOSED`)

Toda ejecución real (síncrona, streaming SSE o trabajo asíncrono en cola Redis) debe propagar y persistir los **8 campos obligatorios**:

| Campo | Tipo | Origen Canónico | Dónde Debe Persistirse y Propagarse |
|---|---|---|---|
| `user_id` | `UUID` | `AuthActor.user_id` (derivado de JWT / API Key) | `conversations`, `messages`, `files`, `message_artifacts`, `conversation_summaries`, `memory_items`, `document_chunks`, `routing_logs`, `audit_logs`, `tasks`, `usage_events`, logs JSON. |
| `conversation_id` | `UUID \| null` | `ChatCompletionRequest.conversation_id` / `/conversations` | `conversations.id`, `messages`, `files`, `message_artifacts`, `routing_logs`, `audit_logs.details`, `tasks`, `usage_events`, SSE `start`/`done`, `NiraCompletionMetadata`. |
| `message_id` | `UUID \| null` | Generado por `MessageService` al persistir el turno | `messages.id`, `message_artifacts.message_id`, `routing_logs.message_id`, `memory_items.source_message_id`, `audit_logs.details`, `NiraCompletionMetadata`, SSE `done`. |
| `request_id` | `str` | `RequestContextMiddleware` (`X-Request-ID` o UUID) | `request_id_ctx`, header HTTP `X-Request-ID`, `messages.request_id`, `files.source_request_id`, `routing_logs.request_id`, `audit_logs.details`, `tasks.request_id`, `usage_events.request_id`, logs JSON. |
| `execution_id` | `UUID` | Generado por cada invocación real de motor (`1..K` por request si hay pipeline) | `messages.execution_id`, `files.source_execution_id`, `routing_logs.execution_id`, `tasks.execution_id`, `audit_logs.details`, `usage_events.execution_id`, `NiraCompletionMetadata`, SSE `start`/`done`. |
| `model_id` | `str` | `ModelRecordORM.id` seleccionado (`qwen3-6-35b-a3b-fp8`, `qwen-image-2512`, etc.) | `messages.model_used_id`, `files.source_model_id`, `routing_logs.selected_model_id`, `audit_logs.resource_id`, `usage_events.model_id`, SSE, `ChatCompletionResponse`. |
| `engine_id` | `str` | Identificador lógico del motor (`language_inference`, `image_generation`, `vision_understanding`, `video_generation`, `audio_asr`, `audio_tts`, `rag_retrieval`) | `messages.engine_id`, `files.source_engine_id`, `routing_logs.engine_id`, `tasks.engine_id`, `audit_logs.details.engine_id`, `usage_events.engine_id`, SSE, `NiraCompletionMetadata`. |
| `artifact_ids` | `list[UUID]` | Artefactos de entrada (`input_attachment` / `referenced_artifact`) + artefactos producidos (`generated_output`) | `message_artifacts` (`file_id`), `messages.attachments` (cache resumen), `routing_logs.artifact_ids`, `tasks.input_artifact_ids`/`output_artifact_ids`, `audit_logs.details.artifact_ids`, `NiraCompletionMetadata`, SSE `done`. |

---

## 7. Continuidad Multi-Motor End-to-End: Walkthrough Concreto (Logo → Slogan)

### 7.1 Escenario de Negocio

Dentro de la **misma conversación** (`conversation_id = conv_01`) perteneciente al usuario `user_A`:

1. **Turno 1 (Motor de Imagen):** El usuario envía *"Genera un logo minimalista para mi cafetería 'Bruma Café' en tonos terracota y crema, con un grano de café estilizado"*.
   - NIRA Router clasifica la intención como generación de imagen (`engine_id = "image_generation"`, `model_id = "qwen-image-2512"`, runtime `diffusers`).
   - El motor genera el PNG, `ArtifactManager` lo guarda en MinIO bajo `users/{user_A}/conversations/{conv_01}/artifacts/{file_logo}/bruma-logo.png`, crea el `FileRecord` y `MessageService` persiste el `Message` del asistente + `MessageArtifact` con `caption_or_summary` y `structured_metadata` ricos (prompt efectivo, paleta de colores, estilo, dimensiones `1328x1328`, seed).
2. **Turno 2 (Motor de Lenguaje — Continuidad sin re-ejecución):** En el siguiente turno, el usuario **solo** envía `conversation_id = conv_01` y el texto *"Ahora dame 5 slogans cortos en español que combinen con ese logo"*.
   - `ConversationContextAnalyzer` + `NiraRouterService` detectan intención de escritura creativa / lenguaje (`engine_id = "language_inference"`, `model_id = "qwen3-6-35b-a3b-fp8"`, runtime `vllm`), **no** generación de imagen.
   - `ContextManagerService.build_context_package()` lee de PostgreSQL la descripción estructurada y el enlace del artefacto `file_logo` (sin descargar los bytes PNG hacia el LLM solo-texto ni volver a ejecutar `qwen-image-2512`).
   - `ContextManagerService.project_for_engine(..., target_engine_id="language_inference")` inyecta el contexto del artefacto como referencia textual estructurada verificada (`[Artefacto generado en Turno 1 | file_id={file_logo} | api=/api/v1/files/{file_logo}/content | tipo=image/png 1328x1328 | descripción="Logo minimalista para 'Bruma Café' con grano de café estilizado en paleta terracota (#C26A4A) y crema (#F5EFE6)" | estado=ready]`).
   - El LLM genera los 5 slogans alineados al concepto visual real del logo.
   - Se emite **únicamente** el `UsageEvent` del LLM para el Turno 2 (`execution_id_2`), con `0` ejecuciones y `0` cargos nuevos en el motor de imagen.

### 7.2 Diagrama de Secuencia (Logo → Slogan entre Motores Distintos)

```mermaid
sequenceDiagram
    autonumber
    participant U as Usuario (user_A)
    participant GW as Gateway (X-Request-ID + AuthActor)
    participant CM as ContextManagerService + ArtifactManager
    participant RT as NiraRouter (Laya + Selector)
    participant IMG as Image Gen Engine (qwen-image-2512)
    participant LLM as Language Engine (vLLM Qwen3.6)
    participant DB as PostgreSQL (Messages/Artifacts/Logs)
    participant S3 as MinIO ObjectStore

    rect rgb(240, 247, 255)
        Note over U,S3: Turno 1 — Generación de Logo (engine_id=image_generation)
        U->>GW: POST /api/v1/chat/completions {conv_01, "Genera un logo minimalista para Bruma Café..."}
        GW->>CM: build_context_package(user_A, conv_01) -> verifica ownership + carga memory_facts
        CM->>DB: SELECT conversations WHERE id=conv_01 AND user_id=user_A
        DB-->>CM: OK (ContextPackage vacio/inicial)
        GW->>RT: route(message, ContextPackage)
        RT-->>GW: RoutingDecision(model="qwen-image-2512", engine="image_generation") + RoutingLog
        GW->>IMG: generate_image(prompt, execution_id=exec_1, request_id=req_1)
        IMG-->>GW: PNG bytes + metadata {1328x1328, seed, prompt_used, visual_summary}
        GW->>CM: persist_execution_turn(trace_1, generated_artifacts=[PNG])
        CM->>S3: put_bytes("users/user_A/conversations/conv_01/artifacts/file_logo/bruma-logo.png")
        CM->>DB: INSERT FileRecord(file_logo) + Message(msg_1_user, msg_1_asst, exec_1, img) + MessageArtifact(generated_output)
        GW-->>U: 200 OK {message_id=msg_1_asst, execution_id=exec_1, engine_id="image_generation", artifact_ids=[file_logo]}
    end

    rect rgb(243, 252, 245)
        Note over U,S3: Turno 2 — Slogans sobre ese Logo (engine_id=language_inference, SIN re-generar imagen)
        U->>GW: POST /api/v1/chat/stream {conv_01, "Ahora dame 5 slogans cortos que combinen con ese logo"}
        GW->>CM: build_context_package(user_A, conv_01)
        CM->>DB: Carga active_summary + memory_facts + recent_turns + message_artifacts(conv_01)
        DB-->>CM: msg_1_user, msg_1_asst + ArtifactContextRef(file_logo, summary="Logo Bruma Café terracota/crema...")
        CM-->>GW: ContextPackage (active_artifacts=[file_logo], referenced_artifact_ids=[file_logo])
        GW->>RT: route(message, ContextPackage)
        Note right of RT: Intención: generación creativa de texto.<br/>NO dispara image_generation.
        RT-->>GW: RoutingDecision(model="qwen3-6-35b-a3b-fp8", engine="language_inference") + RoutingLog
        GW->>CM: project_for_engine(ContextPackage, target_engine="language_inference")
        CM-->>GW: EngineProjectedPayload(messages con descripción + link /api/v1/files/file_logo/content)
        GW->>LLM: chat_stream(EngineProjectedPayload, execution_id=exec_2, request_id=req_2)
        loop SSE Stream
            LLM-->>U: SSE delta (5 slogans coherentes con "Bruma Café", tono cálido/minimalista)
        end
        Note over GW,DB: Post-ejecución en CancelScope(shield=True)
        GW->>CM: persist_execution_turn(trace_2, referenced_artifact_ids=[file_logo])
        CM->>DB: INSERT Message(msg_2_user, msg_2_asst, exec_2, language_inference) + MessageArtifact(referenced_artifact -> file_logo)
        GW-->>U: SSE done {message_id=msg_2_asst, execution_id=exec_2, engine_id="language_inference", artifact_ids=[file_logo]}
    end
```

### 7.3 Contrato de Metadatos del Artefacto Entre Turnos

Para que el Turno 2 no dependa ni de re-generar la imagen ni de invocar un VLM innecesariamente si la descripción ya fue capturada al generarla:

1. Al producir `file_logo`, `ImageGenerationAdapter` + `ArtifactManager` rellenan en `FileRecord.summary_text` y `MessageArtifact.caption_or_summary`:
   - `prompt_original` y `prompt_effective`
   - `visual_elements`: sujeto, estilo, paleta cromática, composición
   - `dimensions`: `{"width": 1328, "height": 1328}`
   - `api_content_path`: `/api/v1/files/{file_logo}/content`
2. Si en un Turno 3 el usuario pregunta *"¿Qué dice exactamente el detalle de la esquina del logo?"* (consulta visual fina no respondible con el caption inicial), **entonces** Laya/Router enruta a `vision_understanding`, y `ContextManagerService.project_for_engine(..., target_engine_id="vision_understanding")` sí adjunta el bloque visual desde `internal_storage_key` (`MinIO`) para inspección VLM real y enriquece `FileRecord.summary_text`.

---

## 8. Aislamiento Estricto por Usuario, Manejo Multimodal y Propiedad de Historial

### 8.1 Reglas de Aislamiento y Guardas contra Acceso No Autorizado

1. **Identidad derivada exclusivamente del token/clave:** `actor.user_id` proviene únicamente de [`get_current_actor`](../../backend/app/gateway/auth/dependencies.py#L69-L169) (JWT verificado o API Key hash SHA-256). Nunca se acepta `user_id` del body JSON ni de query params en rutas de usuario.
2. **Regla anti-enumeración `404 Not Found`:** Si `conversation_id`, `file_id`, `project_id` o `memory_id` no existe, fue eliminado lógicamente o pertenece a otro `user_id`, **todos** los servicios y endpoints devuelven **`404 Not Found`** (nunca `403`, que revelaría existencia de UUIDs ajenos). Esto extiende el patrón ya presente en [`_validate_conversation`](../../backend/app/core/inference_service.py#L94-L102).
3. **Aislamiento en rutas de archivos y MinIO:**
   - Todo objeto en MinIO / LocalFS usa clave determinista `users/{user_id}/conversations/{conversation_id|"shared"}/{file_id}/{sanitized_filename}`.
   - Sanitización estricta de nombre de archivo (strip de `/`, `\`, `..`, caracteres de control) + validación contra *path traversal* ya existente en [`LocalFilesystemObjectStore`](../../backend/app/storage/object_store.py#L117-L137).
   - El campo `internal_storage_key` **jamás** se serializa en respuestas públicas (`FilePublicResponse`, `MessagePublic`, `NiraCompletionMetadata`). El cliente accede solo vía `GET /api/v1/files/{file_id}/content` autenticado.
4. **Aislamiento en `pgvector` y RAG:** Toda consulta SQL sobre `document_chunks` incluye obligatoriamente `WHERE document_chunks.user_id = :actor_user_id` antes del operador de distancia coseno `<=>`, además de filtrar por `conversation_id` o `project_id` cuando aplique.
5. **Validación en referencias cruzadas de payload:** Si un cliente envía `artifact_ids: [uuid_ajeno]` en `/api/v1/chat/completions`, `ContextManagerService` valida que **cada** `file_id` pertenezca a `actor.user_id` (y sea accesible en la conversación/proyecto) antes de ejecutar el router o cualquier motor, abortando con `404` si falla cualquiera.

### 8.2 Ciclo de Vida de Artefactos Multimodales (Imágenes, Documentos, Audio y Video)

| Modalidad | MIME Allowlist Inicial (MVP) | Límite Sugerido (Configurable en `Settings`) | Procesamiento & Derivados Persistidos | Política de Reutilización en Turnos Futuros |
|---|---|---|---|---|
| **Imágenes** (`image`) | `image/png`, `image/jpeg`, `image/webp`, `image/gif` | `20 MiB` | Dimensiones, formato, `sha256`; si es entrada analizada o salida generada, `summary_text` (caption/OCR) en `FileRecord` + `MessageArtifact`. | Motor de texto lee `summary_text` + link; motor VLM o I2V lee bytes vía `internal_storage_key`. |
| **Documentos** (`document`) | `application/pdf`, `text/plain`, `text/markdown`, `text/csv`, `application/vnd.openxmlformats-officedocument.*` (`.docx`, `.xlsx`, `.pptx`) | `50 MiB` | Extracción de texto (`extracted_text`), conteo de páginas/hojas, chunking + embeddings `Vector(1024)` en `document_chunks` (`processing_status: uploaded -> processing -> ready`). | Turnos posteriores usan `rag_snippets` + `extracted_text` sin re-parsear ni re-vectorizar mientras `sha256` coincida. |
| **Audio** (`audio`) | `audio/wav`, `audio/mpeg` (`.mp3`), `audio/mp4` (`.m4a`), `audio/ogg`, `audio/flac`, `audio/webm` | `100 MiB` | Duración, sample rate, idioma detectado, transcripción verificada en `FileRecord.transcript_text` + segmentos opcionales en `MessageArtifact.structured_metadata`. | Turnos posteriores (*"traduce el audio"*, *"resume lo que dijo"*) leen `transcript_text` de PostgreSQL; **0** re-invocaciones y **0** re-cobros de ASR. |
| **Video** (`video`) | `video/mp4`, `video/quicktime` (`.mov`), `video/webm`, `video/x-matroska` (`.mkv`) | `500 MiB` *(streaming upload)* | Duración, resolución, fps; pista audio demuxada + transcripción ASR + `VideoTimeline` JSON (`[{start_s, end_s, visual_events, transcript, ocr_text}]`) en `summary_text`/`structured_metadata`. Frames temporales con `expires_at` en MinIO. | Turnos de seguimiento sobre eventos o diálogo consultan el `VideoTimeline` persistido; solo se re-inspeccionan frames si el usuario pide un rango temporal no cubierto. |

### 8.3 Coordinación con Propiedad Externa del Historial (`External Platform History Ownership`)

Si NIRA SPACE se integra detrás de una plataforma externa (p. ej. portal B2B, BFF propio de un cliente o un cliente OpenAI-compatible que mantiene su propia base de datos de historial de chat), puede producirse un **conflicto de propiedad (*split-brain*)** donde tanto la plataforma externa como NIRA SPACE intenten almacenar, truncar o mutar la misma conversación.

Para resolverlo limpiamente sin duplicar mensajes ni romper compatibilidad OpenAI:

1. **`context_ownership_mode` explícito por conversación / llamada:**
   - `server_canonical` *(por defecto cuando el cliente usa `/api/v1/conversations` + `conversation_id`)*: NIRA SPACE es la fuente de verdad. El cliente envía **solo el turno nuevo** (`messages: [último_user_msg]`) y opcionalmente `artifact_ids`. Si el cliente envía un arreglo histórico completo por error, el servidor identifica la cola nueva mediante `idempotency_key` / hash de último turno o rechaza desincronizaciones con `409 Conflict` si `expected_last_seq` no coincide.
   - `client_stateless` *(cuando se omite `conversation_id` en `/api/v1/chat/completions`)*: Modo 100% compatible con SDKs OpenAI estándar. La plataforma externa es dueña del historial; NIRA SPACE no persiste `Conversation` ni `Message` (solo `RoutingLog`, `AuditLog` y `UsageEvent` por `user_id`/`request_id`/`execution_id`) y evalúa únicamente `payload.messages` + `artifact_ids` efímeros autorizados del usuario.
   - `hybrid_sync` *(plataforma externa dueña del UI thread, pero delega memoria/artefactos/RAG a NIRA SPACE)*: La plataforma externa mantiene su `external_thread_id` mapeado 1:1 en `conversations.metadata` (`external_thread_id`), envía `conversation_id` + `external_message_id` idempotente, y puede pasar `use_server_context: true` (dejando que NIRA SPACE gestione resúmenes, memoria y artefactos) o `use_server_context: false` (inyectando su propia ventana de mensajes mientras NIRA SPACE solo resuelve `artifact_ids` y registra trazabilidad).
2. **Regla de oro:** **Nunca mezclar silenciosamente** un historial completo enviado en `payload.messages` con los turnos ya guardados en PostgreSQL (evita duplicar los mismos mensajes en el prompt del modelo). Si `use_server_context=True` y `conversation_id` está presente, `ContextManagerService` toma únicamente el último turno de usuario nuevo de `payload.messages` (o sincroniza por `external_message_id` idempotente).

---

## 9. Contratos HTTP REST Propuestos (`/api/v1`) (`PROPOSED`)

Todos los endpoints requieren autenticación (`AuthActor` vía `Bearer JWT` o `X-API-Key`), respetan `enforce_rate_limit` y aplican aislamiento estricto por `actor.user_id`.

### 9.1 Endpoints de Conversaciones, Mensajes, Memoria y Resúmenes

| Método y Ruta | Scope Requerido | Propósito | Códigos de Respuesta |
|---|---|---|---|
| `POST /api/v1/conversations` | `chat:invoke` | Crea conversación (`title`, `project_id`, `default_mode`, `default_model_id`, `context_ownership_mode`). | `201`, `404` (`project_id` ajeno), `422` |
| `GET /api/v1/conversations` | `chat:read` *(o `chat:invoke`)* | Lista paginada (`limit`, `offset`, `status`, `project_id`) filtrada por `user_id`. | `200` |
| `GET /api/v1/conversations/{conversation_id}` | `chat:read` *(o `chat:invoke`)* | Detalle + `active_summary` + últimos `N` mensajes + `artifacts` ligados. | `200`, `404` |
| `PATCH /api/v1/conversations/{conversation_id}` | `chat:invoke` | Renombrar, archivar/reactivar, cambiar `default_mode` o `default_model_id`. | `200`, `404`, `422` |
| `DELETE /api/v1/conversations/{conversation_id}` | `chat:invoke` | Soft delete (`status="deleted"`, `deleted_at=now()`), auditoría y programación de limpieza diferida. | `204`, `404` |
| `GET /api/v1/conversations/{conversation_id}/messages` | `chat:read` *(o `chat:invoke`)* | Paginación por cursor (`before_seq`, `limit`) incluyendo `artifacts`, `model_used_id`, `engine_id`, `execution_id`. | `200`, `404` |
| `GET /api/v1/conversations/{conversation_id}/summary` | `chat:read` *(o `chat:invoke`)* | Consulta resumen activo (`conversation_summaries`) y estado de compactación. | `200`, `404` |
| `POST /api/v1/conversations/{conversation_id}/summary/compact` | `chat:invoke` | Dispara compactación manual/forzada (encola job asíncrono trazado). | `202`, `404` |
| `GET /api/v1/conversations/{conversation_id}/memory` | `chat:read` *(o `chat:invoke`)* | Lista `memory_items` activos asociados a la conversación (y opcionalmente proyecto/usuario). | `200`, `404` |
| `PUT /api/v1/conversations/{conversation_id}/memory` | `chat:invoke` | Crea/actualiza ítem de memoria explícita (`memory_key`, `content`, `structured_value`, `scope`). | `200`, `404`, `422` |
| `DELETE /api/v1/conversations/{conversation_id}/memory/{memory_id}` | `chat:invoke` | Desactiva (`is_active=False`) un ítem de memoria del usuario. | `204`, `404` |

### 9.2 Endpoints de Archivos y Artefactos (`/api/v1/files`)

| Método y Ruta | Scope Requerido | Propósito | Códigos de Respuesta |
|---|---|---|---|
| `POST /api/v1/files` | `files:write` *(o `chat:invoke`)* | Upload `multipart/form-data` (`file`, opcional `conversation_id`), valida MIME/tamaño, calcula `sha256`, sube a MinIO bajo `users/{user_id}/...`, crea `FileRecord` y opcionalmente dispara ingesta (ej. chunking/RAG). | `201`, `404` (`conversation_id` ajeno), `413` (tamaño), `415` (MIME no permitido) |
| `GET /api/v1/files` | `files:read` *(o `chat:invoke`)* | Lista paginada de archivos/artefactos del usuario (filtros: `conversation_id`, `modality`, `kind`). | `200` |
| `GET /api/v1/files/{file_id}` | `files:read` *(o `chat:invoke`)* | Metadatos públicos del artefacto (`processing_status`, `summary_text`, `transcript_text`, **sin** `internal_storage_key`). | `200`, `404` |
| `GET /api/v1/files/{file_id}/content` | `files:read` *(o `chat:invoke`)* | Descarga autenticada con streaming desde MinIO verificando `file.user_id == actor.user_id` y `Content-Disposition` seguro. | `200`, `404` |
| `DELETE /api/v1/files/{file_id}` | `files:write` *(o `chat:invoke`)* | Soft delete en BD + borrado en MinIO (si no está bloqueado por tarea activa) + `AuditLog`. | `204`, `404`, `409` |

### 9.3 Extensión Retrocompatible de `/api/v1/chat/completions` y `/api/v1/chat/stream`

Extensión sobre [`ChatCompletionRequest`](../../backend/app/gateway/routes/chat.py#L33-L45) y [`NiraCompletionMetadata`](../../backend/app/gateway/routes/chat.py#L65-L72):

```python
class ChatCompletionRequestV2(BaseModel):
    model: str = Field(default="nira-auto", min_length=1, max_length=128)
    messages: list[ChatMessage] = Field(min_length=1)
    stream: bool = False
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    top_p: float | None = Field(default=None, gt=0.0, le=1.0)
    max_tokens: int | None = Field(default=None, ge=1, le=262144)
    stop: list[str] | None = None
    tools: list[dict[str, Any]] | None = None
    response_format: dict[str, Any] | Literal["json"] | None = None
    conversation_id: uuid.UUID | None = None
    # Nuevos campos retrocompatibles [PROPOSED]
    artifact_ids: list[uuid.UUID] = Field(default_factory=list)
    use_server_context: bool = True
    expected_last_seq: int | None = Field(default=None, ge=0)
    external_message_id: str | None = Field(default=None, max_length=128)
    timeout_seconds: float = Field(default=60.0, gt=0.0, le=600.0)


class NiraCompletionMetadataV2(BaseModel):
    request_id: str
    execution_id: uuid.UUID
    message_id: uuid.UUID | None = None
    model_id: str
    engine_id: str
    runtime: str
    runtime_model_id: str
    selection_mode: Literal["auto", "explicit"]
    conversation_id: uuid.UUID | None = None
    artifact_ids: list[uuid.UUID] = Field(default_factory=list)
    metrics: InferenceMetrics
    routing: RoutingDecision | None = None
```

- **Retrocompatibilidad garantizada:** si un cliente omite `conversation_id`, `artifact_ids`, `expected_last_seq` y `external_message_id`, el comportamiento stateless OpenAI-compatible actual permanece intacto.
- **SSE (`_sse_generator`):** el frame `event: "start"` incluye `request_id`, `execution_id`, `engine_id`, `model_id`, `conversation_id`; el último chunk (`done: true`) incluye `message_id`, `execution_id`, `engine_id`, `artifact_ids` y `metrics`.

---

## 10. Flujo de Cancelación, Errores y Sincronización Transaccional (`PROPOSED`)

Sobre el patrón ya existente en [`CoreInferenceService._finalize_stream_persistence`](../../backend/app/core/inference_service.py#L353-L432):

1. **Antes de ejecutar el motor (`prepare_execution`):**
   - `ContextManagerService.build_context_package()` valida `conversation_id` y `artifact_ids` del usuario (`404` si alguno no pertenece a `actor.user_id`).
   - `NiraRouterService` resuelve `model_id` y `engine_id`, persiste `RoutingLog` (incluyendo `request_id`, `execution_id`, `engine_id`, `artifact_ids`) y comitea la transacción previa al streaming.
2. **Durante streaming SSE (`chat_stream`):**
   - No se mantiene abierta ninguna transacción de escritura en PostgreSQL durante la generación.
3. **Al finalizar (`CancelScope(shield=True)` + `session_factory` independiente):**
   - **Éxito completo (`stream_completed=True`):** persiste `Message(user)` + `Message(assistant, status="completed")` + `MessageArtifact` (entradas + salidas generadas) + `AuditLog(status="success")` + `UsageEvent`. Si superó umbral de compactación, encola tarea asíncrona de resumen.
   - **Cancelación de cliente (`stream_status="cancelled"`):**
     - **Política recomendada:** persistir `Message(user)` (con `status="completed"`) y, si hubo tokens útiles parciales que se deban auditar sin contaminar futuros prompts, guardar `Message(assistant, status="cancelled")` **excluido** por defecto de `recent_turns` en `ContextManagerService` (o no persistir mensaje asistente parcial, preservando el turno del usuario), además de `AuditLog(status="cancelled")` y liquidación proporcional en Billing (`UsageEvent`).
   - **Error / Timeout de motor (`stream_status="error"`):** no persiste respuesta corrupta en el historial activo del LLM; persiste `AuditLog(status="error")` en sesión blindada independiente (corrigiendo la pérdida potencial en `chat_completion` síncrono señalada en §1.2) y libera el 100% de la reserva de saldo.

---

## 11. Riesgos Técnicos y Mitigaciones

| Riesgo | Impacto | Probabilidad | Mitigación Concreta |
|---|---|---|---|
| **1. Duplicación de historial (`split-brain`)** cuando el cliente envía `messages` completos + `conversation_id` | Alto (tokens duplicados, respuestas incoherentes) | Alta | Implementar `context_ownership_mode` explícito; en `server_canonical` extraer solo el nuevo turno `user` o deduplicar por `external_message_id` / `expected_last_seq`. |
| **2. Crecimiento descontrolado del `ContextPackage`** al combinar historial + RAG + transcripciones largas | Alto (latencia TTFB, OOM/overflow de `context_window`) | Alta | Presupuesto estricto por cubetas (`ContextBudgetAllocation`), truncado determinista por recencia y compactación asíncrona a `conversation_summaries` al superar `60%` de ventana. |
| **3. Fuga de datos entre usuarios en RAG (`pgvector`) o MinIO** | Crítico (seguridad/privacidad) | Media | Filtro obligatorio `WHERE user_id = :actor_user_id` en SQL/ORM de repositorios; claves MinIO con prefijo `users/{user_id}/`; bloqueo de `404` anti-enumeración; nunca exponer `internal_storage_key`. |
| **4. Artefactos huérfanos en MinIO tras fallo o cancelación** | Medio (consumo de disco) | Media | Escribir en MinIO con clave única y registrar `FileRecord` en la misma unidad lógica; job periódico de garbage collection que borra objetos `expires_at < now()` o huérfanos sin `FileRecord` tras ventana de gracia. |
| **5. Pérdida de `AuditLog` de error en flujo síncrono (`chat_completion`)** | Medio (auditoría incompleta) | Alta *(hoy existe)* | Ejecutar `_record_execution_audit(..., status="error")` en `session_factory` independiente con `CancelScope(shield=True)` igual que en `chat_stream`. |
| **6. Desincronización de `sequence_num` bajo peticiones concurrentes** en la misma conversación | Medio (error de PK/orden o mezcla de turnos) | Media | Adquirir lock de fila `SELECT ... FROM conversations WHERE id = :cid FOR UPDATE` dentro de `MessageService.append_turn_pair()` o generar `sequence_num` atómicamente con lock en Redis + constraint `UNIQUE (conversation_id, sequence_num)`. |

---

## 12. Pruebas de Aceptación Obligatorias (`PENDING` — Criterio de Cierre)

Para considerar implementado y cerrado el subsistema de Context Manager, todas las siguientes pruebas deben ejecutarse sobre **PostgreSQL + `pgvector` reales y MinIO/ObjectStore real** (no solo mocks en memoria):

1. **Aislamiento estricto multi-usuario (`404` anti-enumeración):**
   - `user_B` intenta `GET/PATCH/DELETE /api/v1/conversations/{conv_A}`, `GET /api/v1/conversations/{conv_A}/messages`, `GET /api/v1/files/{file_A}/content`, o enviar `conversation_id=conv_A` / `artifact_ids=[file_A]` en `/api/v1/chat/completions`.
   - **Resultado esperado:** `404 Not Found` en todos los casos, `0` bytes filtrados, `0` chunks RAG de `user_A` retornados a `user_B` y `0` llamadas a adaptadores de inferencia.
2. **Continuidad cross-engine sin re-ejecución (Logo → Slogan):**
   - Turno 1: petición de generación de logo en `conv_A` -> persiste PNG en MinIO, `FileRecord`, `Message(assistant)` con `engine_id="image_generation"`, `model_id="qwen-image-2512"`, `execution_id=exec_1` y `MessageArtifact(generated_output)`.
   - Turno 2: petición *"Dame 5 slogans que combinen con ese logo"* enviando únicamente `conversation_id=conv_A` y el nuevo texto -> `ContextPackage` proyecta descripción + referencia de `file_logo` hacia `engine_id="language_inference"` (`execution_id=exec_2`), el adaptador de imagen recibe **`0` llamadas** y `MessageArtifact(referenced_artifact)` queda enlazado al `Message` del Turno 2.
3. **Reutilización de derivados multimedia sin doble cobro:**
   - Upload de audio -> Turno 1 transcribe con `audio_asr` guardando `FileRecord.transcript_text`. Turno 2 pide traducir o resumir ese audio -> `ContextManagerService` inyecta `transcript_text` desde PostgreSQL; el adaptador ASR recibe **`0` llamadas** en el Turno 2 y se registra `0` eventos ASR nuevos.
4. **Presupuesto selectivo y compactación de historial largo:**
   - Conversación con > 25 turnos + documento RAG indexado; al construir `ContextPackage` para un modelo con `context_window=8192`, `estimated_total_input_tokens <= 8192 - reserved_output_tokens`, `truncation_applied` o `active_summary` activo, sin error de overflow ni volcado ciego de toda la historia.
5. **Integridad ante cancelación SSE y fallo síncrono:**
   - Cliente corta TCP a mitad del streaming SSE -> no se persiste respuesta corrupta del asistente como turno `completed`, `AuditLog(status="cancelled")` queda persistido con `request_id`/`execution_id` y la reserva asociada puede liquidarse/liberarse limpiamente.
   - Error simulado en `adapter.chat()` síncrono -> persiste `AuditLog(status="error")` en PostgreSQL aunque la petición HTTP devuelva `502`/`503`.
6. **Trazabilidad completa de los 8 campos:**
   - Verificar en BD (`messages`, `message_artifacts`, `routing_logs`, `audit_logs`) y en la respuesta HTTP/SSE la presencia coherente de `user_id`, `conversation_id`, `message_id`, `request_id`, `execution_id`, `model_id`, `engine_id` y `artifact_ids`.
