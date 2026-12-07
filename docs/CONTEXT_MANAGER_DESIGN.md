# NIRA SPACE — Diseño del Context Manager Persistente Multi-Motor

- **Estado actual:** Parcialmente implementado en esquema SQL ([models.py](../backend/app/storage/models.py#L127-L204)); **ausente como servicio completo y sin API de conversaciones ni archivos.**
- **Principio central:** **El contexto pertenece a NIRA SPACE, nunca al modelo ni al motor individual.** Cambiar entre LLM, VLM, ASR, TTS, generación de imagen/video o RAG dentro de la misma conversación debe conservar continuidad sin exponer ni duplicar datos entre usuarios.

---

## 1. Auditoría de lo Existente vs. Faltante

| Elemento | Estado Actual | Detalle Exacto en Código |
|---|---|---|
| Tablas base `conversations`, `messages`, `files`, `document_chunks` | **Existen** | En [models.py](../backend/app/storage/models.py#L127-L204) (`Conversation`, `Message`, `FileRecord`, `DocumentChunk` con `Vector(1024)`). |
| Validación de pertenencia básica | **Existe** | `CoreInferenceService._validate_conversation()` valida `conv.user_id == actor.user_id` ([inference_service.py](../backend/app/core/inference_service.py#L94-L102)). |
| Análisis heurístico de seguimiento | **Parcial** | `ConversationContextAnalyzer` ([context.py](../backend/app/core/router/context.py)) solo lee últimos 6 turnos para detectar follow-up / cambio de tema en el Router. |
| Reconstrucción real de historial en inferencia | **Falta** | `CoreInferenceService` reenvía `payload.messages` del cliente tal cual sin cargar turnos previos ni resúmenes ni artefactos desde BD; además `_persist_chat_messages()` solo inserta texto plano (`user` + `assistant`), perdiendo `tool` turns, `tool_calls`, `engine_id`, `execution_id` y referencias a `files`. |
| API CRUD de conversaciones y archivos | **Falta** | `backend/app/main.py` solo monta `system`, `auth`, `models`, `router`, `chat`. No existen `/api/v1/conversations` ni `/api/v1/files`. |
| Resúmenes, memoria estructurada y `ContextPackage` | **Falta** | No existen tablas de resumen/memoria ni adaptadores de proyección por motor. |

---

## 2. Arquitectura del Context Manager y Modelo de Datos

### 2.1 Propiedad de Datos y Aislamiento Estricto por Usuario
1. **Regla SQL inviolable:** Toda lectura, listado, resumen, memoria, artefacto y chunk RAG filtra obligatoriamente por `user_id == actor.user_id` (derivado del JWT o API key validada, **nunca** de un parámetro del cuerpo/query en endpoints de usuario).
2. **Anti-enumeración:** Cuando `conversation_id` o `file_id` no existe o pertenece a otro `user_id`, devolver siempre **`404 Not Found`** (nunca `403`, evitando confirmar si el UUID existe).
3. **Almacenamiento en MinIO / LocalFS:** Todo objeto binario vive bajo prefijo `users/{user_id}/conversations/{conversation_id_o_shared}/{file_id}/{safe_filename}` (manteniendo las validaciones contra path traversal de `object_store.py`). El cliente **nunca** accede directo a claves S3 arbitrarias; descarga solo vía `/api/v1/files/{file_id}/content` autenticado o URL pre-firmada efímera verificada contra `FileRecord.user_id`.

### 2.2 Extensiones de Esquema PostgreSQL (Sobre Tablas Existentes)

1. **`conversations` (extensión):**
   - Mantener `id` (`conversation_id` estable), `user_id`, `title`, `default_mode`, `default_model_id`, `created_at`, `updated_at`.
   - Añadir: `project_id` (`UUID | None` FK nullable a nueva tabla `projects`), `status` (`active | archived | deleted`), `last_summary_id` (`UUID | None`), `message_count` (`int`), `active_task_id` (`UUID | None` FK a `tasks`).
2. **`messages` (extensión):**
   - Mantener `id` (`message_id` único), `conversation_id`, `role` (`system | user | assistant | tool`), `content`, `attachments` (cache resumen JSONB), `model_used_id`, `routing_decision`, `token_usage`, `latency_ms`, `created_at`.
   - Añadir: `user_id` (`UUID NOT NULL` indexado para consultas aisladas rápidas), `sequence_num` (`int` monotónico por conversación), `engine_id` (`String(64) | None`), `execution_id` (`UUID | None` ligando al `UsageEvent`), `tool_calls` (`PortableJSON | None`), `tool_call_id` (`String(128) | None`), `status` (`completed | cancelled | error`).
3. **Nueva tabla `projects` (ligera, para estado de tareas y proyectos):**
   - `id`, `user_id`, `name`, `description`, `system_instructions`, `metadata` JSONB, `status`, `created_at`, `updated_at`.
4. **Nueva tabla `conversation_summaries`:**
   - `id`, `conversation_id` (`CASCADE`), `user_id`, `covered_until_seq` (`int`), `summary_text` (`Text`), `structured_facts` (`PortableJSON` — entidades, decisiones, restricciones activas), `model_used_id`, `created_at`.
5. **Nueva tabla `memory_items` (memoria estructurada por usuario / proyecto / conversación):**
   - `id`, `user_id` (`CASCADE`), `conversation_id` (`SET NULL`), `project_id` (`SET NULL`), `scope` (`user | project | conversation`), `memory_key`, `content`, `structured_value` (`PortableJSON`), `source_message_id` (`UUID | None`), `confidence` (`float`), `is_active` (`bool`), `created_at`, `updated_at`.
6. **Nueva tabla `message_artifacts` (relación formal `Message` ↔ `FileRecord`):**
   - `id`, `message_id` (`CASCADE`), `file_id` (`CASCADE`), `user_id`, `role_in_message` (`input_attachment | generated_output | intermediate_frame | extracted_audio`), `modality` (`image | document | audio | video`), `structured_metadata` (`PortableJSON`: ej. resolución, duración s, idioma ASR, transcripción resumida, índice de páginas PDF, descripción VLM con timestamps `[t_start, t_end]`), `created_at`.
   - **Nota sobre `files` (`FileRecord`):** añadir `extracted_text` / `transcript_text` (`Text | None`) y `processing_status` (`uploaded | processing | ready | failed`) para evitar reprocesar audio/PDF/video en turnos posteriores.

---

## 3. Contrato `ContextPackage` y Proyección por Motor

En cada solicitud, `ContextManagerService.build_context_package(...)` ensambla un **`ContextPackage` canónico en servidor**, acotado al presupuesto de tokens/ventanas del motor destino:

```python
class ArtifactContextRef(BaseModel):
    file_id: uuid.UUID
    modality: Literal["image", "document", "audio", "video"]
    mime_type: str
    filename: str
    storage_key: str               # Solo interno para el worker; nunca se expone como path libre al cliente
    transcript_or_caption: str | None = None
    structured_metadata: dict[str, Any] = Field(default_factory=dict)

class ContextPackage(BaseModel):
    user_id: uuid.UUID
    conversation_id: uuid.UUID
    project_id: uuid.UUID | None = None
    system_instructions: str | None = None
    active_summary: str | None = None
    memory_facts: list[dict[str, Any]] = Field(default_factory=list)
    recent_turns: list[ChatMessage]            # Ventana ordenada con role user/assistant/tool + tool_calls
    rag_snippets: list[dict[str, Any]] = Field(default_factory=list)
    active_artifacts: list[ArtifactContextRef] = Field(default_factory=list)
    active_task_states: list[dict[str, Any]] = Field(default_factory=list)
    estimated_input_tokens: int = 0
    truncation_applied: bool = False
```

### Cómo proyecta cada motor el `ContextPackage` (Continuidad entre modelos)
1. **Language Inference (`vLLM`):** recibe `system_instructions + active_summary + memory_facts + rag_snippets + recent_turns` (donde los artefactos previos no compatibles se inyectan como **metadatos textuales/transcripciones estructuradas**, ej. `[Adjunto anterior audio.mp3 — Transcripción verificada: "..."]`), respetando `target_model.context_window`. **Importante:** los tokens del `ContextPackage` realmente enviados al LLM forman parte del consumo medido en esa operación.
2. **Vision / Video Understanding:** recibe el turno actual + `ArtifactContextRef` de imágenes o segmentos de video (`storage_key` interno desde MinIO) + contexto resumido relevante para desambiguar referencias ("la segunda gráfica del PDF anterior").
3. **Image / Video Generation (`Qwen-Image-2512`, `Wan 2.2`):** recibe el prompt enriquecido (refinado opcionalmente con `active_summary` y `memory_facts` estilísticos) más `ArtifactContextRef` semilla si es I2V (`Wan2.2-I2V-A14B`).
4. **Audio (`Qwen3-ASR` / `Qwen3-TTS`):** recibe `ArtifactContextRef` de audio o el texto final generado para síntesis junto con preferencias de idioma/voz de `memory_items`.
5. **RAG (`Embedding` + `Reranker`):** filtra búsquedas vectoriales `DocumentChunk` obligatoriamente por `user_id` y (`project_id` o `conversation_id` o colección del usuario), nunca globalmente sin filtro de propiedad.

### Regla de No Doble Cobro por Referenciar Resultados Previos
- Si en el turno `T+1` el usuario dice *"Traduce al inglés el resumen del audio que subí en el turno anterior"*:
  - El Context Manager **lee de PostgreSQL** la transcripción ya guardada en `FileRecord.extracted_text` / `message_artifacts.structured_metadata` sin volver a ejecutar `Qwen3-ASR-1.7B`.
  - Se mide y cobra **solo** la nueva ejecución del LLM (`prompt_tokens` del `ContextPackage` enviado + `completion_tokens`), **jamás** se vuelve a facturar la operación ASR del turno `T`.

---

## 4. Contratos HTTP Propuestos (`/api/v1`)

1. **`/api/v1/conversations` (`chat:invoke` scope, propiedad `actor.user_id`):**
   - `POST /api/v1/conversations` -> crea conversación (opcional `project_id`, `title`, `default_mode`).
   - `GET /api/v1/conversations` -> lista paginada del usuario actual (`status != deleted`).
   - `GET /api/v1/conversations/{conversation_id}` -> detalle + resumen actual + artefactos + últimos `N` mensajes paginados.
   - `PATCH /api/v1/conversations/{conversation_id}` -> renombrar, archivar o fijar modo/modelo.
   - `DELETE /api/v1/conversations/{conversation_id}` -> soft delete (`status="deleted"`) + cancelación/limpieza diferida.
   - `GET/PUT/DELETE /api/v1/conversations/{conversation_id}/memory` -> ver o editar memoria estructurada explícita del usuario.
2. **`/api/v1/files` (`files:write` / `files:read`, o `chat:invoke` por defecto en MVP):**
   - `POST /api/v1/files` (`multipart/form-data`, límite tamaño y MIME allowlist) -> almacena en MinIO bajo `users/{user_id}/...`, calcula `sha256`, crea `FileRecord` con `user_id` y devuelve `file_id`.
   - `GET /api/v1/files/{file_id}` y `GET /api/v1/files/{file_id}/content` -> verifica `file.user_id == actor.user_id` (`404` si no).
3. **`POST /api/v1/chat/completions` y `/stream` (extensión retrocompatible):**
   - Soportar `conversation_id` + `artifact_ids: list[UUID]` + `use_server_context: bool = True`. Si `conversation_id` se omite en chats stateless OpenAI-compatible, sigue funcionando sin romper clientes existentes.

---

## 5. Dependencias, Riesgos y Pruebas de Aceptación

- **Dependencias:** MinIO operativo (ya existe), migración Alembic para `user_id`/`sequence_num`/`engine_id`/`execution_id` en `messages` y nuevas tablas (`projects`, `conversation_summaries`, `memory_items`, `message_artifacts`).
- **Riesgos:**
  1. *Crecimiento descontrolado de contexto* al mezclar historial largo + RAG → mitigar con compactación periódica asíncrona a `conversation_summaries` cuando turnos superen umbral de tokens (ej. `> 60%` del presupuesto objetivo) usando un worker/resumidor trazado con su propio `UsageEvent` o cuota del sistema explícita.
  2. *Desincronización si SSE se cancela* → mantener exactamente el patrón blindado actual (`anyio.CancelScope(shield=True)`) para no persistir mensajes corruptos del asistente, guardando el turno usuario o marcando `status="cancelled"` consistentemente.
- **Pruebas de aceptación:**
  1. Usuario A no puede leer, listar, resumir ni descargar archivos ni mensajes de Usuario B (`404` en todos los endpoints y en SQL directa con `ContextManagerService`).
  2. Turno 1 con imagen (`VLM`) + Turno 2 de seguimiento solo texto (`LLM` distinto) usando `conversation_id` y enviando solo el nuevo mensaje del usuario recibe `ContextPackage` con el hallazgo estructurado del Turno 1 y persiste `model_used_id`, `engine_id` y `execution_id` distintos en cada mensaje.
  3. Referenciar un audio/documento procesado previamente reutiliza el texto/metadata almacenado sin re-invocar ASR ni emitir un nuevo cargo ASR.
