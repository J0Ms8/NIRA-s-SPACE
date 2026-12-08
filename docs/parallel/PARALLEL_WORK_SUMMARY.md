# NIRA SPACE — Resumen Ejecutivo de Coordinación Paralela (`Bloques 1–7`)

- **Rama base auditada:** `feature/prelaunch-block-1-governance` (`f9f8e0e`, derivada de `main` `566966a`)
- **Alcance de esta entrega:** Coordinación de los **5 frentes simultáneos** (Bloque 1 completado/verificado + especificaciones técnicas de Bloques 2–7 generadas por 4 agentes de investigación en modo estricto de solo lectura). **No se implementó código de los Bloques 2–7.**

---

## 1. Frentes Trabajados y Documentos Generados

| Frente / Agente | Rol | Documento Generado / Actualizado | Estado |
|---|---|---|---|
| **Agente Principal (Bloque 1)** | Gobernanza Catalog & Lifecycle | [`BLOCK_1_IMPLEMENTATION_AUDIT.md`](../BLOCK_1_IMPLEMENTATION_AUDIT.md) + código en rama `feature/prelaunch-block-1-governance` | **`IMPLEMENTED` y verificado** |
| **Agente 2** | Identidad, Uso y Plataforma Externa | [`IDENTITY_EXTERNAL_PLATFORM_DESIGN.md`](IDENTITY_EXTERNAL_PLATFORM_DESIGN.md) | **`PROPOSED`** *(diseño técnico)* |
| **Agente 3** | Context Manager y Continuidad Multimodal | [`CONTEXT_MANAGER_IMPLEMENTATION_DESIGN.md`](CONTEXT_MANAGER_IMPLEMENTATION_DESIGN.md) | **`PROPOSED`** *(diseño técnico)* |
| **Agente 4** | Incorporación Automatizada de Modelos | [`MODEL_ONBOARDING_DESIGN.md`](MODEL_ONBOARDING_DESIGN.md) | **`PROPOSED`** *(sobre contratos `B1`)* |
| **Agente 5** | Frontend y Experiencia de Producto | [`FRONTEND_PRODUCT_DESIGN.md`](FRONTEND_PRODUCT_DESIGN.md) | **`PROPOSED`** *(auditoría + diseño UX/API)* |
| **Coordinación Final** | Integración Bloques 2–7 | `docs/parallel/PARALLEL_WORK_SUMMARY.md` *(este documento)* | **`PROPOSED`** |

---

## 2. Contratos Compartidos Entre los 5 Frentes

Los cuatro diseños de Bloques 2–7 convergen sobre contratos comunes ya anclados en el código real de `feature/prelaunch-block-1-governance`:

1. **Vector único de correlación por ejecución (`CorrelationContext` / `ExecutionTraceContext`):**
   - `user_id` (`IMPLEMENTED` en `AuthActor`, `Conversation`, `FileRecord`, `Task`, `RoutingLog`, `AuditLog`) + futuro mapeo `external_user_id` (Agente 2).
   - `conversation_id` (`IMPLEMENTED` en `ChatCompletionRequest`, `Conversation`, `Message`, `RoutingLog`).
   - `request_id` (`IMPLEMENTED` en `X-Request-ID` / `request_id_ctx` / `RoutingLog.request_id`; pendiente promover a columna en `audit_logs` y propagar `external_operation_id`).
   - `execution_id` (`PROPOSED` compartido por Agente 2 y Agente 3): `UUID` único por **cada invocación real de motor o herramienta** (un `request_id` multi-motor genera `N` `execution_id`). Sirve simultáneamente como clave idempotente de consumo/liquidación (Agente 2) y traza en `messages`/`files`/`tasks`/`routing_logs` (Agente 3).
   - `message_id` y `artifact_ids` (`PROPOSED` Agente 3): enlazan turnos con salidas multimodales en MinIO/PostgreSQL sin re-ejecutar ni re-facturar artefactos previos.
   - `model_id` (`IMPLEMENTED` `ModelRecordORM.id`) y `engine_id` (`PROPOSED` compartido por Agentes 2, 3 y 4: `language_inference`, `vision_understanding`, `image_generation`, `video_generation`, `audio_asr`, `audio_tts`, `rag_retrieval`, `tool_sandbox`, junto a `SupportedRuntime`).
2. **Regla unificada de no doble cobro y continuidad multi-motor (Agentes 2 + 3):**
   - Cada generación o procesamiento nuevo crea un `execution_id` medible con `MetricProvenance` (`measured | estimated | unavailable`).
   - Turnos posteriores que leen `FileRecord.summary_text`, `transcript_text`, `extracted_text` o metadatos de `MessageArtifact` no re-invocan ni re-cobran el motor previo.
3. **Contrato único de elegibilidad y ciclo de vida de modelos (Bloque 1 + Agentes 4 + 5):**
   - `GET /api/v1/models?routable_only=true` y `ModelPublicResponse` (`download_status`, `validation_status`, `availability_status`, `enabled`, `routable`, `inference_config.usage_mode`) alimentan directamente tanto al Modo Manual/Auto del Frontend (Agente 5) como al flujo de aprobación administrativa de Onboarding (Agente 4).
   - Contratos `backend/app/core/registry/onboarding.py` (`IMPLEMENTED` en B1) sirven de base directa para Agente 4.
4. **Contrato HTTP/SSE unificado (`chat.py` + `CancelScope(shield=True)`):**
   - `event: "start"` entrega `RoutingDecision` (`nira.routing`), `execution_id`, `engine_id`, `model_id` al Frontend (Agente 5) antes del primer delta.
   - En cierre o desconexión TCP SSE, `CancelScope(shield=True)` persiste de forma atómica `Message` (solo en completitud), `AuditLog` y medición/liquidación hacia la plataforma externa (Agentes 2 y 3).

---

## 3. Dependencias Entre Bloques y Conflictos / Desajustes Detectados

### 3.1 Conflictos y Tensiones Detectadas Entre Frentes

| # | Desajuste / Conflicto Detectado | Documentos / Código Implicados | Resolución Propuesta |
|---|---|---|---|
| **C-1** | **Frontera Billing Local vs. Plataforma Externa:** `FRONTEND_PRODUCT_DESIGN.md` (retomando [`IDENTITY_BILLING_DESIGN.md`](../IDENTITY_BILLING_DESIGN.md)) incluye pantallas y endpoints locales de ledger/planes/tarifas (`/billing`, `/admin/rates`), mientras `IDENTITY_EXTERNAL_PLATFORM_DESIGN.md` establece que la plataforma externa ya administra consumos y posiblemente cuotas/billing. | Agente 2 vs Agente 5 vs [`IDENTITY_BILLING_DESIGN.md`](../IDENTITY_BILLING_DESIGN.md) | Adoptar la regla de **cero duplicación** de Agente 2: NIRA implementa medición exacta por `execution_id` + `execution_metering_outbox` + adaptador `ExternalPlatformGateway`; el frontend lee saldo/cuota/consumo desde la fachada definida con la plataforma externa y suprime `/billing/topup` o `/admin/rates` locales si son 100 % externos. |
| **C-2** | **Propiedad del historial conversacional (`split-brain`):** si la plataforma externa también almacena historial de chat, enviar `messages[]` completo + `conversation_id` duplicaría contexto. | Agente 2 vs Agente 3 | Ya resuelto en diseño por Agente 3 mediante `context_ownership_mode` (`server_canonical | client_stateless | hybrid_sync`) y parámetro retrocompatible `use_server_context`. Requiere confirmación externa antes de codificar B4. |
| **C-3** | **Vocabulario de `h200_catalog.yaml` vs `ModelManifestSpec` (`onboarding.py`):** `h200_catalog.yaml` usa `inference_engine`, `artifact_size`, `recommended_vram`, `recommended_gpu`, `concurrency_limit`, `rerank_score`; `ModelManifestSpec` / `ModelRecordORM` usan `runtime`, `recommended_vram_gb`, `gpu_assignment`, `max_concurrency`, `ranking`. | B1 (`onboarding.py`, `models.py`) vs Agente 4 (`MODEL_ONBOARDING_DESIGN.md`) | Normalizar ambos vocabularios dentro de `ModelDiscoveryProvider.read_manifest()` al promover `H200CatalogManifest` a `backend/app/config/model_catalog.py`, manteniendo compatibilidad con `schema_version: "1.0" / "1.1"`. |
| **C-4** | **`AuditLog` en error síncrono (`chat_completion`):** hoy `chat_completion()` registra `AuditLog(status="error")` en la sesión `db` del request antes de relanzar `InferenceError`, por lo que `get_db_session()` hace `rollback()` en errores HTTP y puede perder el registro (a diferencia de `chat_stream` que usa `session_factory` blindada). | Agente 2 + Agente 3 sobre [`inference_service.py`](../../backend/app/core/inference_service.py) | Corregir en Bloque 2/3 usando sesión dedicada de `session_factory` + `CancelScope(shield=True)` para `audit_logs` y liquidación también en fallos de `chat_completion()`. |
| **C-5** | **Brecha `refresh_token` y `scopes=["*"]` en Auth actual:** `frontend/src/app/auth/page.tsx` descarta `refresh_token` en recargas de página; `dependencies.py` otorga `scopes=["*"]` a cualquier JWT válido. | Agente 2 + Agente 5 | Exponer scopes reales según rol/claims externos en `get_current_actor()` (Bloque 2) y unificar `AuthProvider` + refresco atómico `401` en Frontend. |
| **C-6** | **Colisión de `model_profiles.py` con runtimes multimodales:** `ModelProfileEntry.runtime` sigue acotado a `Literal["ollama", "vllm", "future"]` y `context_window` es obligatorio `gt=0`. | B1 vs Agente 4 | Al abordar el bloque de Onboarding, ampliar `ModelProfileEntry.runtime` a `SupportedRuntime` y hacer `context_window: int | None` (reutilizando lo ya hecho en `ModelRecordORM` / `schemas.py` en B1). |

### 3.2 Archivos de Código Compartidos con Alto Riesgo de Conflicto al Implementar Bloques 2–7

Si múltiples agentes/bloques editaran el backend en paralelo sin secuenciar, estos **7 puntos** concentrarían colisiones directas:
1. [`backend/app/storage/models.py`](../../backend/app/storage/models.py) y [`backend/alembic/versions/`](../../backend/alembic/versions/0005_model_catalog_governance.py) (revisión encadenada estricta).
2. [`backend/app/core/inference_service.py`](../../backend/app/core/inference_service.py) (punto único de entrada para contexto, router, guarda B1, metering y auditoría).
3. [`backend/app/gateway/routes/chat.py`](../../backend/app/gateway/routes/chat.py) (esquemas request/response, SSE `start`/`done`, `Idempotency-Key`, manejo `402`/`409`).
4. [`backend/app/gateway/auth/dependencies.py`](../../backend/app/gateway/auth/dependencies.py) y [`routes/auth.py`](../../backend/app/gateway/routes/auth.py) (identidad federada/externa vs local).
5. [`backend/app/core/registry/`](../../backend/app/core/registry/service.py) y [`routes/models.py`](../../backend/app/gateway/routes/models.py) (onboarding endpoints + `AdapterManager` multimodales).
6. [`backend/app/main.py`](../../backend/app/main.py) (registro de servicios en `app.state` y routers).
7. [`frontend/src/lib/api.ts`](../../frontend/src/lib/api.ts) y [`frontend/src/types/api.ts`](../../frontend/src/types/api.ts).

---

## 4. Secuencia Recomendada de Implementación (`Post-Bloque 1`)

```mermaid
flowchart LR
    B1["Bloque 1 [DONE]\nGobernanza Catálogo & Guarda Routable\n(Alembic 0005 + onboarding.py)"]
    B2["Bloque 2\nIdentidad Externa, Correlación\n& Medición / Outbox (Agente 2)"]
    B3["Bloque 3\nContext Manager, /conversations\n& /files MinIO (Agente 3)"]
    B4["Bloque 4\nOnboarding Runner, Workers H200\n& Scheduler/Leases (Agente 4)"]
    B5["Bloque 5\nFrontend Producto Completo\n(Agente 5 — MVP ya parcial tras B1)"]

    B1 --> B2 --> B3 --> B4
    B1 -. "Chat MVP / Admin System+Models ya desbloqueados" .-> B5
    B2 --> B5
    B3 --> B5
    B4 --> B5
```

1. **Bloque 1 (`DONE` en rama `feature/prelaunch-block-1-governance`):** Gobernanza `0005`, `routable` endurecido, `_reverify_pre_execution()`, `usage_mode`, y contratos en `onboarding.py`. Listo para revisión e integración.
2. **Bloque 2 — Identidad Delegada/Enlazada, Correlación y Medición por Operación (`Agente 2`):**
   - Depende de respuestas de la plataforma externa.
   - Implementa `external_user_id`, `execution_id`, `engine_id`, `Idempotency-Key`, `ExtendedTokenUsage`, sesión blindada para errores síncronos en `chat_completion`, puerto `ExternalPlatformGateway` y `execution_metering_outbox` (`Alembic 0006`).
3. **Bloque 3 — Context Manager Persistente, Artefactos y Conversaciones (`Agente 3`):**
   - Implementa `ConversationService`, `MessageService`, `ArtifactManager`, `ContextManagerService`, `message_artifacts`, `conversation_summaries`, `memory_items` (`Alembic 0007`) y rutas `/api/v1/conversations/*` y `/api/v1/files/*`.
   - Emite `UsageEvent` / `ExecutionUsageRecord` usando los contratos cerrados en el Bloque 2 (evitando retrocesos en `inference_service.py`).
4. **Bloque 4 — Motores Multimodales, Scheduler GPU y Onboarding Automatizado (`Agente 4`):**
   - Implementa workers GPU aislados (`diffusers`, `wan2.2-pytorch`, `qwen-asr`, `qwen-tts`, `tei`, `sentence-transformers`), gestor de leases GPU en Redis, `FilesystemDiscoveryProvider`, `HostCompatibilityChecker`, `WorkerValidationRunner` (`Alembic 0008` `model_validation_reports`) y endpoints `/onboarding/{discover,validate,approve}`.
5. **Bloque 5 — Frontend Comercial y Consola Admin (`Agente 5`):**
   - *Nota táctica:* Un **Frontend MVP** (migración de `/` → `/admin/system`, `/admin/models` con lifecycle B1, `AuthProvider` con `refresh_token`, y Workspace `/chat` conectado a `/chat/stream` con `nira-auto` + `RoutingExplanationDrawer`) **ya puede iniciarse inmediatamente después de aprobar Bloque 1** sobre los 24 endpoints existentes, integrando incrementalmente conversaciones, archivos, consumos y cola de aprobación conforme cierren los Bloques 2–4.

---

## 5. Decisiones que Requieren Confirmación del Usuario e Información de la Plataforma Externa

### 5.1 Decisiones de Negocio/Arquitectura para el Usuario
1. **Propiedad del sistema de cuentas y API Keys:** confirmar si la plataforma externa reemplaza por completo a `/api/v1/auth/register` y `/api/v1/auth/api-keys` para usuarios finales o si NIRA mantiene autenticación propia sincronizada por `external_user_id`.
2. **Propiedad del historial conversacional:** confirmar modo por defecto (`server_canonical` en NIRA vs `hybrid_sync` si la UI externa ya guarda hilos).
3. **Prioridad de Frontend MVP vs Bloques Backend:** confirmar si tras integrar el Bloque 1 se inicia en paralelo el Frontend MVP sobre endpoints existentes mientras se reciben especificaciones externas para el Bloque 2.
4. **Política de almacenamiento y TTL de artefactos multimedia:** definir retención de imágenes/videos generados y frames temporales en MinIO (`expires_at`).

### 5.2 Información Técnica Indispensable de la Plataforma Externa (Antes de Codificar Bloque 2)
1. **Auth / IdP S2S:** protocolo exacto de validación de identidad (JWT OIDC/JWKS con sus claims exactos, o credencial S2S + cabecera de usuario delegado).
2. **Contrato de Consumo y Reserva (Flujo de 6 Fases):** endpoints/protocolo, headers S2S, payloads y códigos de respuesta para `authorize_and_reserve`, `settle` y `release`, **TTL máximo** de reserva activa, y comportamiento cuando un consumo excede ligeramente la estimación o llega duplicado por reintento.
3. **Reglas de Tarifación por Modalidad y Cancelaciones:** qué unidades exige reportar la plataforma por cada `operation_type` (tokens normales vs caché/razonamiento, imágenes, segundos de audio/video, chunks/rerank, tool calls), si cancelaciones SSE pre-primer-token tienen cargo `0` y si una operación compuesta multi-motor usa una reserva por `execution_id` o agregada por `operation_id`.
4. **Protocolo de Operaciones y Cancelación:** formato del `external_operation_id` entrante y si existen webhooks/señales de cancelación desde la plataforma externa para trabajos largos.
