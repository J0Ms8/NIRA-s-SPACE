# NIRA SPACE — Diseño de Identidad, Medición por Operación e Integración con Plataforma Externa

- **Documento:** `docs/parallel/IDENTITY_EXTERNAL_PLATFORM_DESIGN.md`
- **Rama base auditada:** `feature/prelaunch-block-1-governance` (ramificada desde `main` `566966a`, con diseño pre-lanzamiento `8f0147e` y gobernanza B1 `74692c5` / `9c0735d`).
- **Autor / Rol:** Agente 2 (*Identity & External Platform Architect*).
- **Convención de etiquetas de estado usadas en este documento:**
  - `IMPLEMENTED`: Existe y está verificado en el código fuente actual del repositorio.
  - `PROPOSED`: Contrato, tabla, adaptador o flujo propuesto para NIRA SPACE sin duplicar responsabilidades de la plataforma externa.
  - `PENDING`: Definición dependiente de la plataforma externa (protocolos, endpoints, payloads, esquemas de autenticación/cuotas/facturación que deben confirmarse con el equipo externo; **prohibido inventar endpoints o payloads de la plataforma externa**).

---

## 0. Principios Rectores y Regla de No Duplicación

1. **Cero duplicación con la Plataforma Externa:** La plataforma externa ya gestiona **protocolos de plataforma, uso/consumo (usage/consumption), gestión de operaciones/solicitudes (operation/request management)** y potencialmente **autenticación, usuarios, cuotas y facturación (auth/users/quotas/billing)**. NIRA SPACE **no debe construir un segundo sistema paralelo de billing, ni un segundo motor de cuotas comerciales, ni un segundo portal de recargas/pagos**, sino actuar como **Plano de Ejecución e Inferencia IA** conectado mediante un puerto/adaptador explícito (`ExternalPlatformGateway` `PROPOSED`) al plano de control externo.
2. **Alineación con diseño previo local ([IDENTITY_BILLING_DESIGN.md](../../docs/IDENTITY_BILLING_DESIGN.md)):** El diseño previo en [IDENTITY_BILLING_DESIGN.md](../../docs/IDENTITY_BILLING_DESIGN.md) asumía que NIRA SPACE sería propietario de `plans`, `billing_accounts`, `credit_reservations`, `ledger_entries`, `rate_card_versions` y `payment_transactions`. Bajo la arquitectura integrada con la plataforma externa:
   - NIRA SPACE conserva **identidad local mínima/enlazada** (o mapeo federado hacia `external_user_id`), **aislamiento estricto de datos por usuario** (`user_id`), **ejecución técnica segura**, **enrutamiento/gobernanza**, **observabilidad local** y **medición exacta por operación** (`UsageMetering`).
   - La **autorización financiera/cuota**, **reserva**, **liquidación**, **liberación de saldo** y **registro contable oficial** se delegan al protocolo de la plataforma externa (`PENDING` confirmación de contratos exactos).
3. **Prohibición de inventar contratos externos:** Ningún endpoint HTTP, nombre de cola, cabecera propietaria ni JSON exacto de la plataforma externa se da por existente. Toda frontera hacia la plataforma externa se modela con interfaces abstractas internas en NIRA SPACE (`PROPOSED`) y preguntas concretas en la Sección 7 (`PENDING`).

---

## 1. Auditoría del Estado Actual en Código (`main` / `B1`)

### 1.1 Identidad, Autenticación, Roles, JWT, Sesiones y API Keys

| Componente | Estado | Hallazgo Verificado en Código | Referencia Exacta |
|---|---|---|---|
| **Modelo `User`** | `IMPLEMENTED` | Tabla `users`: `id` (`UUID` PK), `email` (`String(255)`, unique, index), `password_hash` (`String(255)`, Argon2id vía `pwdlib.PasswordHash.recommended()`), `role` (`String(32)`, default `"user"` o `"admin"`), `is_active` (`Boolean`, default `True`), `created_at`, `updated_at`. No posee campo `external_user_id`, `tenant_id`, `org_id` ni `plan_id`. | [models.py](../../backend/app/storage/models.py#L31-L50), [security.py](../../backend/app/gateway/auth/security.py#L11-L20) |
| **Modelo `Session` y Refresh Tokens** | `IMPLEMENTED` | Tabla `sessions`: `id` (`UUID` PK), `user_id` (`FK users.id` `CASCADE`, index), `refresh_token_hash` (SHA-256 hex, unique), `ip_address`, `user_agent`, `expires_at`, `revoked_at`, `created_at`. `POST /api/v1/auth/refresh` verifica firma JWT `type="refresh"`, hash en BD, vigencia y `user.is_active`, revoca la sesión anterior y emite nuevo par access+refresh en el mismo commit atómico. | [models.py](../../backend/app/storage/models.py#L72-L86), [auth.py](../../backend/app/gateway/routes/auth.py#L305-L350) |
| **Tokens JWT** | `IMPLEMENTED` | Algoritmo configurable (`HS256` por defecto en `Settings`), firmado con `jwt_secret_key`. Access token claims: `sub` (`str(user.id)`), `role`, `type="access"`, `iat`, `exp` (`60 min` default). Refresh token claims: `sub`, `sid` (`session_id`), `type="refresh"`, `jti`, `iat`, `exp` (`7 days` default). No incluye `iss`, `aud`, `tenant_id`, `external_user_id` ni `scopes` en el JWT. | [security.py](../../backend/app/gateway/auth/security.py#L34-L76), [settings.py](../../backend/app/config/settings.py#L67-L70) |
| **Modelo `ApiKey`** | `IMPLEMENTED` | Tabla `api_keys`: `id` (`UUID` PK), `user_id` (`FK users.id` `CASCADE`), `name`, `key_prefix` (`String(24)`), `key_hash` (`String(64)` SHA-256 unique), `scopes` (`PortableJSON`), `rate_limit_rpm` (`Integer`, default `120`), `expires_at`, `revoked_at`, `last_used_at`, `created_at`. Prefijo `nira_sk_` + `secrets.token_urlsafe(32)`. Aceptada vía header `X-API-Key` o `Authorization: Bearer nira_sk_...`. | [models.py](../../backend/app/storage/models.py#L52-L70), [security.py](../../backend/app/gateway/auth/security.py#L26-L32), [dependencies.py](../../backend/app/gateway/auth/dependencies.py#L76-L130) |
| **`AuthActor` y RBAC / Scopes** | `IMPLEMENTED` | Dataclass `AuthActor(user_id, email, role, auth_type, api_key_id, scopes, rate_limit_rpm)` inyectada en `request.state.actor`. Soporta `require_admin` (`actor.role == "admin"`) y `require_scopes(*accepted)` (`*` o `namespace:*`). **Hallazgo clave:** cuando `auth_type == "jwt"`, `get_current_actor` asigna `scopes=["*"]` hardcoded; en `api_key`, solo `actor.role != "admin"` bloquea la creación de scopes privilegiados (`_PRIVILEGED_API_KEY_SCOPES` en `auth.py`), aunque `require_admin` sigue protegiendo `/models` (escritura) y `/system/*`. | [dependencies.py](../../backend/app/gateway/auth/dependencies.py#L17-L178), [auth.py](../../backend/app/gateway/routes/auth.py#L39-L48) |
| **Registro y Bootstrap Admin** | `IMPLEMENTED` | `POST /api/v1/auth/register` condicionado a `settings.public_registration_enabled` (`False` automático si `environment == "production"` salvo `ALLOW_PUBLIC_REGISTRATION` explícito), siempre asigna `role="user"`. `POST /api/v1/auth/bootstrap-admin` protegido por `X-Bootstrap-Token` (`hmac.compare_digest`) y permite solo 1 admin vía API; CLI `bootstrap_admin.py` soporta `--force-promote`. | [auth.py](../../backend/app/gateway/routes/auth.py#L122-L255), [settings.py](../../backend/app/config/settings.py#L136-L140), [bootstrap_admin.py](../../backend/app/cli/bootstrap_admin.py) |
| **Rate Limiting** | `IMPLEMENTED` | `RateLimiter` por ventana fija de minuto (`int(time.time() // 60)`) sobre Redis (`nira:rl:{actor_key}:{bucket}`) o memoria. Clave `key:{api_key_id}` o `user:{user_id}` para actores autenticados, y `auth:{route_tag}:{client_ip}` para rutas auth no autenticadas. Emite `X-RateLimit-Limit`, `X-RateLimit-Remaining`, `X-RateLimit-Reset` y `Retry-After` en `429`. Fail-open a memoria si Redis falla. **Falta:** semáforo de concurrencia simultánea por usuario y cuotas por consumo/créditos. | [rate_limit.py](../../backend/app/gateway/middleware/rate_limit.py#L11-L112), [redis_client.py](../../backend/app/storage/redis_client.py#L31-L34) |

### 1.2 Aislamiento de Datos (`user_id`) y Almacenamiento

| Tabla / Recurso | Columna `user_id` y Política | Estado | Hallazgo Verificado |
|---|---|---|---|
| `conversations` | `user_id` (`UUID`, `FK users.id` `CASCADE`, `NOT NULL`, index) | `IMPLEMENTED` | Validada en `CoreInferenceService._validate_conversation()` y `routes/router.py::_check_conversation_access()` (`conv.user_id != actor.user_id` → `404`). |
| `messages` | Sin columna `user_id` directa; depende de `conversation_id` (`FK conversations.id` `CASCADE`) | `IMPLEMENTED` | **Brecha observada:** `_persist_chat_messages()` solo persiste cuando `conversation_id is not None` y no guarda `execution_id`, `engine_id` ni `request_id`. |
| `files` (`FileRecord`) | `user_id` (`UUID`, `FK users.id` `CASCADE`, `NOT NULL`, index) | `IMPLEMENTED` | Tabla existe en BD, pero **no hay rutas `/api/v1/files/*` montadas** en `main.py` todavía. |
| `document_chunks` | `user_id` (`UUID`, `FK users.id` `CASCADE`, `NOT NULL`, index) + `file_id` | `IMPLEMENTED` | Incluye `embedding: PortableVector` (`Vector(1024)`). Sin endpoints RAG aún. |
| `tasks` | `user_id` (`UUID`, `FK users.id` `CASCADE`, `NOT NULL`, index) | `IMPLEMENTED` | Tabla existe con `task_type`, `queue_lane`, `assigned_model_id`, `input_payload`, `result_payload`. Sin workers ni rutas `/api/v1/tasks/*` aún. |
| `agent_runs` / `agent_steps` | `AgentRun.user_id` (`NOT NULL`); `AgentStep` ligado a `agent_run_id` | `IMPLEMENTED` | Tablas creadas; ejecución NIRA Prime pendiente. |
| `routing_logs` | `user_id` (`UUID | None`, `FK users.id` `SET NULL`), `conversation_id`, `request_id` | `IMPLEMENTED` | `request_id` es columna indexada de primer nivel. |
| `audit_logs` | `user_id` (`UUID | None`, `SET NULL`), `api_key_id` (`UUID | None`, `SET NULL`) | `IMPLEMENTED` | Registra acciones `auth.*`, `models.*`, `inference.chat`, `inference.stream`. `request_id` se guarda solo dentro de `details["request_id"]` en `CoreInferenceService`, no como columna dedicada ni en `auth.py`. |

### 1.3 Logging de Requests, Auditoría, Métricas y Telemetría

- **`RequestContextMiddleware` (`IMPLEMENTED`):** Lee `X-Request-ID` del request entrante o genera `str(uuid.uuid4())`, lo asigna a `request_id_ctx` (`contextvars.ContextVar`), lo devuelve en el header `X-Request-ID` de la respuesta y registra `"{method} {path} -> {status} ({elapsed_ms} ms)"` ([request_context.py](../../backend/app/gateway/middleware/request_context.py#L14-L38)).
- **Logging JSON (`IMPLEMENTED`):** `JsonFormatter` emite `timestamp`, `level`, `logger`, `message`, `request_id` (desde `request_id_ctx`) y `exception` ([logging.py](../../backend/app/observability/logging.py#L11-L23)).
- **Métricas de Inferencia (`IMPLEMENTED` parcial):**
  - `TokenUsage` ([schemas.py](../../backend/app/inference/schemas.py#L97-L102)) contiene únicamente `prompt_tokens`, `completion_tokens`, `total_tokens` y `source` (`"measured" | "estimated" | "unavailable"`). **No modela** `cached_input_tokens`, `cache_creation_tokens`, `reasoning_tokens` ni métricas de imagen/audio/video/embeddings/tools.
  - `VLLMAdapter` ([vllm_adapter.py](../../backend/app/inference/vllm_adapter.py#L107-L120)) envía `stream_options={"include_usage": True}`, pero `_parse_usage` ignora `prompt_tokens_details` (cache) y `completion_tokens_details` (reasoning).
  - `OllamaAdapter` ([ollama_adapter.py](../../backend/app/inference/ollama_adapter.py#L162-L174)) lee `prompt_eval_count` y `eval_count`.
  - `CoreInferenceService.chat_stream` (`IMPLEMENTED`) observa el stream con `anyio.CancelScope(shield=True)` en `finally`, distingue `stream_status` (`"success" | "cancelled" | "error"`), nunca persiste respuestas incompletas del asistente en `messages` cuando se cancela o falla, y registra `AuditLog(action="inference.stream")` con `chars_generated`, `completed` y `metrics.usage` si el runtime alcanzó a emitir el chunk final ([inference_service.py](../../backend/app/core/inference_service.py#L353-L538)).
- **Telemetría de Sistema (`IMPLEMENTED`):** `build_system_health` y `collect_queue_lanes` miden PostgreSQL (`pgvector`), Redis, Object Store, Ollama, endpoints vLLM, `ffmpeg`, host CPU/RAM, GPUs vía `nvidia-smi` (nunca mockeadas) y profundidad de colas `nira:queue:inference:*` y `nira:queue:tasks:{prime|media|documents}` ([telemetry.py](../../backend/app/observability/telemetry.py)).
- **Gobernanza B1 (`IMPLEMENTED` en rama actual):** `ModelRecordORM` incluye las 14 columnas de gobernanza, `context_window` nullable, `is_model_governance_routable` y re-verificación pre-ejecución `_reverify_pre_execution()` antes de invocar al adaptador ([BLOCK_1_IMPLEMENTATION_AUDIT.md](../../docs/BLOCK_1_IMPLEMENTATION_AUDIT.md)).

### 1.4 Inventario Exacto de Endpoints Existentes (`IMPLEMENTED`)

Todos montados en [main.py](../../backend/app/main.py#L119-L124):

| Método y Ruta | Auth / Scopes / Role | Propósito Actual | Referencia |
|---|---|---|---|
| `GET /api/v1/system/live` | Pública (sin auth) | Liveness mínimo (`status`, `environment`) | [system.py](../../backend/app/gateway/routes/system.py#L11-L15) |
| `GET /api/v1/system/health` | `require_admin` + `system:read` + RL | Telemetría GPU/infra/colas completa | [system.py](../../backend/app/gateway/routes/system.py#L18-L31) |
| `GET /api/v1/system/queues` | `require_admin` + `system:read` + RL | Profundidad de colas Redis | [system.py](../../backend/app/gateway/routes/system.py#L34-L42) |
| `POST /api/v1/auth/register` | Pública (si habilitada) + Auth RL | Registro de usuario estándar (`role="user"`) | [auth.py](../../backend/app/gateway/routes/auth.py#L122-L173) |
| `POST /api/v1/auth/bootstrap-admin` | `X-Bootstrap-Token` + Auth RL | Creación controlada del primer admin | [auth.py](../../backend/app/gateway/routes/auth.py#L176-L254) |
| `POST /api/v1/auth/login` | Pública + Auth RL | Login email/password → JWT access + refresh | [auth.py](../../backend/app/gateway/routes/auth.py#L257-L302) |
| `POST /api/v1/auth/refresh` | Pública (refresh token) + Auth RL | Rotación atómica de `Session` | [auth.py](../../backend/app/gateway/routes/auth.py#L305-L350) |
| `POST /api/v1/auth/logout` | Actor autenticado + RL | Revoca `Session` por `refresh_token` | [auth.py](../../backend/app/gateway/routes/auth.py#L353-L378) |
| `GET /api/v1/auth/me` | Actor autenticado + RL | Perfil básico del usuario actual | [auth.py](../../backend/app/gateway/routes/auth.py#L381-L396) |
| `POST /api/v1/auth/api-keys` | Actor + `auth:keys` / `*` + RL | Crear API key `nira_sk_` | [auth.py](../../backend/app/gateway/routes/auth.py#L399-L461) |
| `GET /api/v1/auth/api-keys` | Actor + `auth:keys` / `*` + RL | Listar API keys propias | [auth.py](../../backend/app/gateway/routes/auth.py#L464-L489) |
| `DELETE /api/v1/auth/api-keys/{key_id}` | Actor + `auth:keys` / `*` + RL | Revocar API key propia | [auth.py](../../backend/app/gateway/routes/auth.py#L492-L518) |
| `GET /api/v1/models` | Actor + `models:read` + RL | Listar catálogo (`enabled_only`, `routable_only`) | [models.py](../../backend/app/gateway/routes/models.py#L29-L45) |
| `GET /api/v1/models/health` | Actor + `models:read` + RL | Salud de runtimes y modelos | [models.py](../../backend/app/gateway/routes/models.py#L48-L56) |
| `GET /api/v1/models/{model_id}` | Actor + `models:read` + RL | Detalle público de un modelo | [models.py](../../backend/app/gateway/routes/models.py#L59-L72) |
| `POST /api/v1/models` | `require_admin` + `models:write` + RL | Registrar modelo en catálogo | [models.py](../../backend/app/gateway/routes/models.py#L75-L102) |
| `PATCH /api/v1/models/{model_id}` | `require_admin` + `models:write` + RL | Actualizar gobernanza/estado de modelo | [models.py](../../backend/app/gateway/routes/models.py#L105-L135) |
| `DELETE /api/v1/models/{model_id}` | `require_admin` + `models:write` + RL | Deshabilitar o borrar modelo | [models.py](../../backend/app/gateway/routes/models.py#L138-L165) |
| `POST /api/v1/router/classify` | Actor + `router:invoke` / `chat:invoke` + RL | Clasificación de tarea (`TaskAnalysis`) | [router.py](../../backend/app/gateway/routes/router.py#L37-L57) |
| `POST /api/v1/router/resolve` | Actor + `router:invoke` / `chat:invoke` + RL | Selección de modelo desde `TaskAnalysis` | [router.py](../../backend/app/gateway/routes/router.py#L60-L76) |
| `GET /api/v1/router/health` | Actor + `router:read` / `models:read` + RL | Salud de Laya Decision Engine | [router.py](../../backend/app/gateway/routes/router.py#L79-L87) |
| `POST /api/v1/router/preview` | Actor + `router:invoke` / `chat:invoke` + RL | Previsualizar `RoutingDecision` | [router.py](../../backend/app/gateway/routes/router.py#L90-L111) |
| `POST /api/v1/chat/completions` | Actor + `chat:invoke` + RL | Chat/inferencia sync o SSE (`nira-auto` o explícito) | [chat.py](../../backend/app/gateway/routes/chat.py#L240-L335) |
| `POST /api/v1/chat/stream` | Actor + `chat:invoke` + RL | Chat/inferencia SSE explícita | [chat.py](../../backend/app/gateway/routes/chat.py#L338-L383) |

---

## 2. Matriz de Frontera de Responsabilidades (NIRA SPACE vs. Plataforma Externa)

Para evitar **doble fuente de verdad** (*dual source of truth*), la separación se rige por una regla simple: **la Plataforma Externa gobierna la relación comercial/operativa del usuario (protocolos de plataforma, uso/consumo, gestión de operaciones/solicitudes y potencialmente auth/cuotas/billing); NIRA SPACE gobierna la ejecución IA, el contexto conversacional, la gobernanza de modelos y la medición técnica exacta.**

| Dominio / Capacidad | Fuente de Verdad Oficial | Qué hace NIRA SPACE | Qué hace la Plataforma Externa | Estado |
|---|---|---|---|---|
| **Protocolos de comunicación y contratos de plataforma** | **Plataforma Externa** | Consume/implementa el protocolo oficial mediante un adaptador desacoplado (`ExternalPlatformClient`). No inventa protocolos paralelos. | Define esquemas oficiales de reserva, eventos de consumo, tracking de operación y webhooks/callbacks. | `PENDING` (definición externa) / `PROPOSED` (adaptador) |
| **Identidad primaria, cuentas, planes, cuotas y billing/saldo** | **Plataforma Externa** *(si ya los posee — confirmar)* / **Híbrido federado** | Opción A (preferida si la plataforma externa es IdP): valida token/aserción externa y resuelve/sincroniza un registro sombra `User(external_user_id)` en PostgreSQL para FKs (`conversations`, `files`, `tasks`) y aislamiento SQL. Opción B (si NIRA gestiona login propio): enlaza `users.external_account_id` contra la plataforma externa. **Nunca** mantiene un segundo saldo paralelo autoritativo. | Emite identidad canónica (o vincula `external_user_id`), posee planes, cuotas comerciales, tarifas, saldo, reservas y ledger contable oficial. | `PENDING` |
| **Autenticación técnica de API Keys `nira_sk_` y JWT local** | **NIRA SPACE** *(o delegada según Opción A/B)* | Hoy `IMPLEMENTED` para acceso directo al gateway de inferencia (`AuthActor`). Si la plataforma externa es el único frente público (BFF/API Gateway), NIRA valida credenciales S2S + identidad delegada del usuario final (`external_user_id`). | Si expone el gateway público, autentica al usuario final y propaga el contexto de identidad/operación hacia NIRA SPACE. | `IMPLEMENTED` (local) / `PENDING` (modo S2S/federado) |
| **Aislamiento de datos (`conversations`, `messages`, `files`, `document_chunks`, `memory_items`)** | **NIRA SPACE** | Dueño exclusivo. Toda consulta filtra por `actor.user_id` (y devuelve `404` anti-enumeración). MinIO almacena binarios bajo `users/{user_id}/...`. | No almacena historial conversacional IA ni vectores `pgvector` ni chunks internos. | `IMPLEMENTED` (SQL base) / `PROPOSED` (Context Manager) |
| **Gestión de operaciones / solicitudes de plataforma** | **Plataforma Externa** (ciclo de vida comercial/operativo) + **NIRA SPACE** (traza de ejecución IA) | Propaga `external_operation_id` / `request_id`, registra ejecuciones locales (`execution_id`, `RoutingLog`, `AuditLog`, `Task`), reporta cambios de estado (`started`, `completed`, `cancelled`, `failed`) y respeta cancelaciones externas. | Registra la operación a nivel de plataforma, asigna `operation_id` / presupuesto / SLA y consolida el ciclo de vida global. | `PENDING` (protocolo) / `PROPOSED` (correlación) |
| **Gobernanza de modelos, Laya Router y Capability Matcher** | **NIRA SPACE** | Dueño exclusivo del catálogo `models`, predicado `routable`, VRAM/GPU residency, Laya Decision Engine y selección de `model_id` / `engine_id`. | Puede consultar catálogo público habilitado o recibir `model_id` / `engine_id` ejecutado para tarifación. | `IMPLEMENTED` (`B1`) |
| **Rate limiting de protección de infraestructura y semáforo GPU** | **NIRA SPACE** (protección de runtime GPU/vLLM) + **Plataforma Externa** (cuota comercial) | Protege estabilidad del nodo (RPM por actor en Redis y futura concurrencia GPU por usuario/lane) independientemente del saldo. | Aplica límites comerciales de plan, cuota mensual/diaria y bloqueo por saldo insuficiente. | `IMPLEMENTED` (RPM Redis) / `PENDING` (cuota comercial) |
| **Medición técnica por operación (tokens, cache, media, duración, errores)** | **NIRA SPACE** (productor autoritativo de la medición cruda) | Mide y normaliza exactamente lo ejecutado por cada motor (`ExecutionUsageRecord` `PROPOSED`), con `provenance` (`measured | estimated | unavailable`), y lo envía de forma idempotente y blindada (`CancelScope(shield=True)`). | Recibe el reporte de consumo (`usage/consumption`), aplica reglas tarifarias/precios y liquida la reserva. | `PROPOSED` (normalización) / `PENDING` (ingesta externa) |
| **Precios / Tarifas / Ledger / Facturación / Pasarelas de pago** | **Plataforma Externa** | **Cero tarifas comerciales hardcodeadas, cero ledger financiero duplicado y cero pasarelas locales** mientras la plataforma externa sea dueña del billing. NIRA solo envía unidades técnicas medidas (o pide pre-autorización/reserva por estimación técnica). | Calcula importes monetarios/créditos, administra `rate_card`, ejecuta el ledger contable y procesa pagos. | `PENDING` |

> **Nota crítica de transición respecto a [IDENTITY_BILLING_DESIGN.md](../../docs/IDENTITY_BILLING_DESIGN.md):** Si la Plataforma Externa **ya** provee consumo, reserva/liquidación de créditos y gestión de operaciones, los componentes de `billing_accounts`, `ledger_entries`, `rate_card_versions` y `payment_transactions` descritos en [IDENTITY_BILLING_DESIGN.md](../../docs/IDENTITY_BILLING_DESIGN.md) **NO deben duplicarse en PostgreSQL de NIRA SPACE**. NIRA SPACE únicamente debe mantener un **Outbox de Consumo / Ledger de Idempotencia Técnica** (`execution_metering_records` `PROPOSED`) para garantizar entrega *at-least-once* con clave idempotente ante caídas temporales de red hacia la plataforma externa.

---

## 3. Alineación de IDs de Correlación (`main`/`B1` vs. Propuesta)

La tabla siguiente verifica exactamente qué campos existen hoy en el código de `main` / `feature/prelaunch-block-1-governance` y define el mapeo canónico sin colisiones:

| Identificador | Estado en `main` / `B1` | Tipo y Origen Actual en Código | Mapeo y Uso Propuesto (NIRA ↔ Plataforma Externa) |
|---|---|---|---|
| **`user_id`** | `IMPLEMENTED` | `uuid.UUID` en `User.id`, `AuthActor.user_id`, `Conversation.user_id`, `FileRecord.user_id`, `Task.user_id`, `AgentRun.user_id`, `RoutingLog.user_id`, `AuditLog.user_id`. | Identificador interno UUID de aislamiento en NIRA SPACE. `PROPOSED`: añadir `external_user_id: str | None` (único, indexado) en `users` (o mapear 1:1 determinístico si el IdP externo emite UUIDs) para no romper FKs locales ni acoplar el esquema interno al formato de ID externo. |
| **`conversation_id`** | `IMPLEMENTED` | `uuid.UUID | None` en `ChatCompletionRequest.conversation_id`, `Conversation.id`, `Message.conversation_id`, `FileRecord.conversation_id`, `Task.conversation_id`, `RoutingLog.conversation_id`, `AuditLog.details["conversation_id"]`. | Identificador de continuidad conversacional propiedad de NIRA SPACE (`nullable=True` para llamadas API stateless o batch RAG/media). Se propaga como metadato de correlación a la plataforma externa; **nunca** es la unidad de cobro (la unidad de cobro es cada ejecución individual). |
| **`request_id`** | `IMPLEMENTED` | `str` (`X-Request-ID` o `uuid4()` en `RequestContextMiddleware`), almacenado en `request_id_ctx`, logs JSON, `RoutingLog.request_id` (`String(64)`), `RoutingDecision.request_id` y `AuditLog.details["request_id"]` (solo en `CoreInferenceService`). | Identificador de petición HTTP/API en el Gateway de NIRA SPACE. **Brecha `PROPOSED`:** propagarlo también en `AuditLog` de `auth.py`/`models.py` (o promover `request_id` a columna indexada en `audit_logs`), añadir `external_operation_id: str | None` si la plataforma externa asigna su propio ID de operación/request antes de llamar a NIRA, y devolver siempre `X-Request-ID` en respuestas y eventos SSE. |
| **`execution_id`** | **No existe** (`PROPOSED`) | Hoy no existe `execution_id`. `GenerationResponse.id` / `StreamChunk.id` usan el ID efímero del runtime/adaptador (`vllm-chat-...` o `nira-chat-...`), que no es un UUID canónico ni persiste en `Message`, `RoutingLog` ni `AuditLog`. | `uuid.UUID` generado por NIRA SPACE **una sola vez por cada invocación real a un motor o herramienta**. Si un único `request_id` encadena 3 motores (ej. `ASR -> VLM -> LLM` o `LLM -> Tool -> LLM`), existen **3 `execution_id` distintos** bajo el mismo `request_id`. Es la **clave primaria de medición e idempotencia** (`idempotency_key` por ejecución) enviada a la plataforma externa. |
| **`model_id`** | `IMPLEMENTED` | `ModelRecordORM.id` (`String(128)`, ej. `qwen3.6-35b-a3b-fp8`), `RoutingDecision.selected_model`, `RoutingLog.selected_model_id`, `Message.model_used_id`, `AuditLog.resource_id` (`resource_type="model"`). | Identificador lógico del modelo en el Model Registry de NIRA SPACE (`model_id`). **No confundir** con `runtime_model_id` (nombre en vLLM/Ollama/HF, ej. `Qwen/Qwen3.6-35B-A3B-FP8`). Se envía `model_id` (y opcionalmente `runtime_model_id`) en todo reporte de estimación/consumo para que la plataforma externa aplique la tarifa correcta. |
| **`engine_id`** | **Parcial / Implícito** (`PROPOSED`) | Hoy solo existe `ModelRecordORM.runtime` (`String(64)`: `"ollama" | "vllm" | "diffusers" | "wan2.2-pytorch" | "qwen-asr" | "qwen-tts" | "tei" | "sentence-transformers" | "future"`), `RoutingLog.selected_runtime` y `AuditLog.details["runtime"]`. No existe `engine_id` como campo explícito ni en `Message` ni en `ExecutionUsageRecord`. | `engine_id: str` (`PROPOSED`) que identifica al **motor especializado lógico/físico** que ejecutó la operación (alineado con [MULTIMODAL_ENGINE_ARCHITECTURE.md](../../docs/MULTIMODAL_ENGINE_ARCHITECTURE.md): `llm_vllm`, `vlm_vllm`, `image_diffusers`, `video_wan22`, `asr_qwen`, `tts_qwen`, `rag_embedding_tei`, `rag_reranker`, `tool_sandbox`, `ollama_dev`), complementado por `runtime` (`vllm`, `diffusers`, etc.). Permite distinguir costos de infraestructura cuando un mismo modelo o familia se ejecuta en distintos pipelines (ej. LLM texto vs. VLM video understanding). |

### Relación Jerárquica de Correlación (`PROPOSED`)

```text
external_user_id (Plataforma Externa, PENDING) ◀──▶ user_id (NIRA SPACE, IMPLEMENTED)
  └── conversation_id (NIRA SPACE, opcional/nullable, IMPLEMENTED)
        └── request_id (Gateway X-Request-ID, IMPLEMENTED) + external_operation_id (PENDING)
              └── execution_id (NIRA SPACE UUID único por paso de motor/tool, PROPOSED)
                    ├── model_id (ModelRecordORM.id, IMPLEMENTED)
                    ├── engine_id (Motor especializado, PROPOSED) + runtime (IMPLEMENTED)
                    └── reservation_id / settlement_id (Plataforma Externa, PENDING)
```

---

## 4. Contrato Integral de Medición y Consumo por Operación (`Usage Metering`)

Todo consumo en NIRA SPACE se emite mediante un contrato normalizado por **`execution_id`** (`ExecutionUsageRecord` `PROPOSED`). La fuente de cada métrica debe respetar estrictamente el principio de veracidad del código (`MetricProvenance = "measured" | "estimated" | "unavailable"` en [observability/schemas.py](../../backend/app/observability/schemas.py#L6)): **nunca reportar una estimación como dato `"measured"`**.

### 4.1 Tabla de Métricas por Tipo de Operación (`operation_type`)

| `operation_type` | Estado en Código | Unidades Medidas / Capturadas | Reglas de Provenance, Cache y Particularidades |
|---|---|---|---|
| **`llm_chat` / `llm_completion`** | `IMPLEMENTED` (parcial) / `PROPOSED` (extendido) | `input_tokens`, `output_tokens`, `total_tokens`, **`cached_input_tokens`** (`PROPOSED`), **`reasoning_tokens`** (`PROPOSED`), `ttft_ms`, `duration_ms`. | `input_tokens` incluye **todo el `ContextPackage` efectivamente enviado al runtime** (system prompt, resumen, memoria, snippets RAG, historial). `VLLMAdapter._parse_usage` debe extenderse (`PROPOSED`) para extraer `usage.prompt_tokens_details.cached_tokens` y `usage.completion_tokens_details.reasoning_tokens` cuando el runtime los devuelva (si el runtime no los reporta, quedan en `None` con `cache_source="unavailable"`). En streaming, exige `stream_options={"include_usage": True}` (ya `IMPLEMENTED` en `VLLMAdapter`). |
| **`vision_analysis`** (VLM imagen) | `PROPOSED` (en `VLLMAdapter` multimodal) | `input_tokens` (texto + tokens visuales del encoder), `cached_input_tokens`, `output_tokens`, `reasoning_tokens`, `images_processed_count`, `total_input_pixels` / `image_resolutions`, `duration_ms`. | Si el runtime multimodal reporta `prompt_tokens` unificados (texto + parches de imagen), se reporta `input_tokens` medidos **más** el desglose `images_processed_count` y dimensiones para auditoría o tarifa por imagen si la plataforma externa así lo tarifa. **Regla anti-doble cobro:** turnos posteriores de solo texto que leen el resultado VLM guardado no disparan `vision_analysis`. |
| **`image_generation`** | `PROPOSED` (worker `Diffusers`) | `images_requested`, `images_generated`, `width`, `height`, `megapixels`, `steps`, `seed_image_used` (`bool`, T2I vs. futuro I2I/edit), `execution_seconds`. | Solo se factura `images_generated` realmente producidas y almacenadas en MinIO (`FileRecord`). Si falla en el paso `k/N` sin producir imagen válida, `images_generated = 0`. **Un turno posterior que referencia o muestra la imagen ya generada NO emite una nueva operación `image_generation`.** |
| **`audio_transcription` (ASR)** | `PROPOSED` (`Qwen3-ASR` / `ForcedAligner`) | `audio_duration_seconds`, `billed_audio_seconds` (redondeo si aplica regla externa `PENDING`), `input_bytes`, `output_characters`, `output_tokens` (si aplica), `timestamps_generated` (`bool`), `streaming_mode` (`bool`), `duration_ms`. | La transcripción resultante se guarda en `FileRecord.extracted_text` / `message_artifacts`. Turnos posteriores que pregunten sobre el audio consumen solo tokens LLM de ese texto ya guardado, **cero** nueva operación ASR. |
| **`audio_generation` (TTS)** | `PROPOSED` (`Qwen3-TTS`) | `input_characters`, `input_tokens` (si aplica), `generated_audio_seconds`, `sample_rate_hz`, `streaming_mode` (`bool`), `output_bytes`, `duration_ms`. | Se mide por caracteres de entrada enviados al sintetizador y segundos reales de audio generados. Si un stream TTS se cancela antes de entregar audio útil, se reportan solo los segundos/chunks efectivamente emitidos (o `0` si no salió audio). |
| **`video_understanding`** (Comprensión de video) | `PROPOSED` (`FFmpeg` + `VLM` + `ASR`) | Compuesto multi-ejecución bajo el mismo `request_id`: (a) `frames_extracted`, `frames_analyzed`, `video_duration_seconds` + tokens VLM; (b) `execution_id` separado para `audio_transcription` si tuvo pista de audio; (c) `execution_id` separado si un LLM final sintetiza. | Cada sub-motor emite su propio `ExecutionUsageRecord` con su `execution_id`, `model_id` y `engine_id`, todos ligados por `request_id` (y `parent_execution_id` si hubo orquestador). Nunca se cobra tarifa de `video_generation`. |
| **`video_generation`** | `PROPOSED` (`Wan 2.2` worker GPU 1) | `duration_seconds_requested`, `duration_seconds_generated`, `width`, `height`, `fps`, `frames_generated`, `generation_steps`, `mode` (`t2v | i2v`), `seed_image_used` (`bool`), `gpu_execution_seconds`. | Ejecución asíncrona vía `Task` (`nira:queue:tasks:media`). Solo se liquida sobre `frames_generated` / video MP4 válido persistido en MinIO; si el job es cancelado antes de producir entregable o falla por OOM/timeout, `settlement_outcome = "released_zero_charge"`. |
| **`embedding`** | `PROPOSED` (`TEI` / `Qwen3-Embedding`) | `input_tokens`, `texts_count` / `chunks_count`, `embedding_dimensions` (`1024`), `duration_ms`. | Aplica tanto a ingesta RAG de documentos (`tasks:documents`) como a vectorización de consultas en tiempo real. |
| **`rerank`** | `PROPOSED` (`CrossEncoder` / `Qwen3-Reranker`) | `query_count`, `documents_ranked`, `input_tokens` (si el motor expone conteo), `duration_ms`. | Se mide por par `(query, documents_ranked)` e `input_tokens` cuando esté disponible (`measured` vs `unavailable`). |
| **`tool_execution`** (Web / Docs / Sandbox) | `PROPOSED` (`NIRA Prime` / Tools) | `tool_name`, `invocations_count`, `cpu_seconds`, `duration_ms`, `input_bytes`, `output_bytes`, `external_api_calls` (ej. búsqueda web). | Cada llamada a herramienta ejecutada dentro de un `AgentRun` (`AgentStep`) produce su propio `execution_id` y registro de uso, separado de los turnos LLM del agente. |

### 4.2 Manejo de Cancelaciones, Desconexión SSE, Errores y Reintentos

| Escenario | Comportamiento Real en NIRA SPACE | Qué Reporta NIRA SPACE a la Plataforma Externa | Política de Liquidación Esperada (`PENDING` confirmar) |
|---|---|---|---|
| **Cancelación SSE tras recibir tokens/audio parciales** | `CoreInferenceService.chat_stream` captura `asyncio.CancelledError` / `GeneratorExit` en `CancelScope(shield=True)` (`IMPLEMENTED`). No guarda mensaje incompleto en BD (`IMPLEMENTED`). | `execution_status = "cancelled"`, `delivered_partial_output = True`, `output_chars_delivered`, y `usage` real si el motor devolvió uso antes del corte; si el runtime abortó antes del chunk final de `usage`, se reporta `input_tokens` medido/estimado + conteo local de tokens/caracteres realmente enviados al cliente etiquetado `usage_source = "estimated"`. | Liquidar únicamente lo efectivamente procesado/entregado hasta la desconexión y liberar el saldo no utilizado. |
| **Cancelación SSE antes del primer token / byte útil (`TTFT` no alcanzado)** | `chars_generated == 0` y `completion_tokens == 0` (`IMPLEMENTED` en lógica de auditoría). | `execution_status = "cancelled"`, `delivered_partial_output = False`, `billable_units = 0` (con `input_tokens` solo informativo para telemetría interna). | **`released_zero_charge`** (liberación del 100 % de la reserva, salvo política explícita de la plataforma externa para prefill pesado — punto en Sección 7). |
| **Error interno / Runtime caído / OOM / Timeout / Fallo de pre-verificación B1** | `_reverify_pre_execution()` o adaptador lanza `InferenceError` (`IMPLEMENTED`). En B1, el modelo no elegible **ni siquiera invoca al adaptador**. | Si falló antes de ejecutar: cancelar/liberar reserva inmediatamente (`execution_status = "aborted_pre_execution"`, `0` consumo). Si falló a mitad sin entregable válido: `execution_status = "error"` o `"timeout"`, `delivered_partial_output = False`. | **`released_zero_charge`** (liberación del 100 % de la reserva; el usuario jamás paga fallos de infraestructura). |
| **Reintento del cliente con mismo `Idempotency-Key` / `external_operation_id`** | Hoy `ChatCompletionRequest` **no lee** `Idempotency-Key` (`BRECHA`). `PROPOSED`: interceptor idempotente por `(user_id, idempotency_key)` en NIRA + propagación a plataforma externa. | Si la ejecución original sigue en curso → `409 Conflict` sin abrir segunda reserva. Si terminó con éxito → devolver resultado/estado cacheado o error determinista sin re-ejecutar GPU. Si falló antes de ejecutar/entregar → permitir nuevo `execution_id` solo si el cliente rota clave o bajo política explícita de reintento. | Cero doble reserva y cero doble cobro. |
| **Fallback interno de modelo antes de ejecutar** | `ModelSelector` elige `fallback_model_id` en el router (`IMPLEMENTED`), **antes** de `prepare_execution` / reserva. | La estimación y reserva se hacen **después** de la selección final del modelo (`RoutingDecision.selected_model`), por lo que la reserva siempre usa el `model_id` y `engine_id` reales que van a ejecutar. | Sin desajuste entre modelo estimado y modelo ejecutado. |

---

## 5. Flujo Completo del Ciclo de Vida (6 Fases) y Regla Anti-Recobro

El flujo integra la arquitectura actual de NIRA SPACE (`Gateway -> Auth -> RateLimit -> Router/Laya -> B1 Pre-Execution Guard -> InferenceAdapter`) con el protocolo de la Plataforma Externa en 6 fases obligatorias:

1. **`ESTIMACIÓN`**: Tras resolver el contexto (`ContextPackage` `PROPOSED`) y elegir exactamente `model_id` y `engine_id` (luego del filtro B1 `routable`), NIRA calcula la estimación técnica máxima acotada (ej. `estimated_input_tokens`, `max_output_tokens`, `image_count` + `resolution`, `audio_seconds` / `video_duration`, `rate_card_hint` si aplica).
2. **`RESERVA`**: **Antes de invocar ningún motor GPU**, NIRA SPACE solicita a la Plataforma Externa la validación de cuota/saldo y reserva (`authorize_and_reserve`) enviando `external_user_id`, `request_id`, `execution_id`, `idempotency_key`, `model_id`, `engine_id` y la estimación técnica. Si la plataforma externa rechaza (saldo/cuota insuficiente o cuenta suspendida) → NIRA devuelve `402 Payment Required` / `403 Forbidden` (según código contractual `PENDING`) **con 0 llamadas a vLLM/Ollama/workers**.
3. **`EJECUCIÓN`**: NIRA ejecuta `_reverify_pre_execution()` (B1, verificando que el modelo siga `routable=true` en BD fresca) y despacha la tarea al motor (`vLLM`, `Ollama`, o worker asíncrono `Diffusers`/`Wan2.2`/`ASR`/`TTS`/`RAG`) con el `execution_id` asignado.
4. **`MEDICIÓN`**: En `CancelScope(shield=True)` (tanto para sync como SSE o callbacks de worker async), NIRA recolecta el consumo real del motor (`ExecutionUsageRecord`: tokens input/cache/output/reasoning, imágenes, segundos de audio/video, chunks, tool calls, `execution_status`, `provenance`).
5. **`LIQUIDACIÓN`**: NIRA envía `ExecutionUsageRecord` a la Plataforma Externa mediante llamada idempotente por `execution_id` (`settle_execution`), respaldada por un **Outbox persistente local** en PostgreSQL (`execution_metering_outbox` `PROPOSED`) para reintentos automáticos en segundo plano si la plataforma externa responde `5xx` o timeout de red.
6. **`LIBERACIÓN DE SALDO NO UTILIZADO`**: En la misma operación de liquidación (o mediante llamada explícita de liberación si la plataforma externa separa ambos pasos, `PENDING`), la Plataforma Externa liquida únicamente el consumo real (o `0` si hubo error/timeout/cancelación antes del primer token) y libera el excedente reservado. Un TTL de expiración en la reserva externa protege contra caídas totales de proceso (*crash* de nodo).

### 5.1 Regla Estricta de Facturación por Operación (Multi-Turno y Multi-Motor)

> **Regla invariante:** *Se mide y liquida exclusivamente cada nueva ejecución real de motor o herramienta; nunca se vuelve a cobrar un artefacto ni una inferencia ya completada y persistida en turnos anteriores.*

**Ejemplo concreto verificado (Imagen generada o analizada + turno posterior de texto):**
1. **Turno `T` (Generación de imagen):** El usuario pide *"Genera un diagrama de arquitectura estilo blueprint"*.
   - NIRA enruta a `image_diffusers` (`Qwen-Image-2512`).
   - Se genera `execution_id = exec-001` (`operation_type = "image_generation"`).
   - Ciclo completo `Estimación → Reserva → Ejecución → Medición (1 imagen 1664×928) → Liquidación (1 imagen) → Liberación sobrante`.
   - La imagen queda persistida en MinIO + `files` (`FileRecord`) y vinculada al mensaje del Turno `T` (`message_artifacts`).
2. **Turno `T+1` (Seguimiento solo texto que referencia esa imagen):** El usuario escribe *"Basado en la imagen que acabas de generar, redacta 5 viñetas explicando sus ventajas para un pitch."*
   - El Context Manager (`PROPOSED`) recupera el historial y la descripción/prompt/caption ya guardados del artefacto de `T` **sin re-ejecutar `Qwen-Image-2512`**.
   - Laya enruta a un LLM de texto (`llm_vllm`, ej. `Qwen3.6-35B-A3B-FP8`).
   - Se genera `execution_id = exec-002` (`operation_type = "llm_chat"`).
   - **NO** se emite ningún `ExecutionUsageRecord` de `image_generation` ni se recobra la imagen del Turno `T`.
   - **SÍ** se miden y liquidan los `input_tokens` (incluyendo el contexto inyectado en el `ContextPackage`) y `output_tokens` del LLM en `exec-002`.
3. **Variante Turno `T+1` (Si el usuario pregunta por detalles visuales no guardados de esa imagen):** Ej. *"¿Qué texto exacto aparece en la esquina superior izquierda de esa imagen?"*
   - Si no existe análisis previo suficiente y el router despacha el **VLM** (`vision_analysis`) enviando la imagen de MinIO al motor visual:
   - Se crea un nuevo `execution_id = exec-003` (`operation_type = "vision_analysis"`).
   - **Tampoco se recobra `image_generation`**, pero **sí se mide y liquida la nueva ejecución VLM** (`input_tokens` + `images_processed_count = 1` + `output_tokens`).

### 5.2 Diagrama de Secuencia del Ciclo de Vida (`Mermaid`)

```mermaid
sequenceDiagram
    autonumber
    actor U as Usuario / Cliente
    participant GW as NIRA Gateway (Auth + RequestCtx + RL)
    participant CTX as Context Manager (PROPOSED)
    participant RTR as NIRA Router + B1 Registry Guard
    participant EXT as Plataforma Externa (PENDING API)
    participant ENG as Motor IA (vLLM / Media / Audio / RAG)
    participant OB as Outbox + AuditLog (PostgreSQL)

    U->>GW: POST /api/v1/chat/completions (X-Request-ID, Idempotency-Key)
    GW->>GW: Validar JWT/API Key + RateLimit Redis
    GW->>CTX: Cargar historial/artefactos previos (solo lectura BD/MinIO)
    CTX-->>GW: ContextPackage (sin re-ejecutar motores previos)
    GW->>RTR: Clasificar intención + filtrar routable=true (B1)
    RTR-->>GW: model_id + engine_id + operation_type

    Note over GW,EXT: Fase 1: ESTIMACIÓN y Fase 2: RESERVA
    GW->>GW: Construir UsageEstimate (execution_id = UUID nuevo)
    GW->>EXT: Solicitar autorización + reserva (external_user_id, request_id, execution_id, model_id, estimación)
    alt Saldo/cuota insuficiente o bloqueado
        EXT-->>GW: Denegado (insufficient_balance / quota_exceeded)
        GW-->>U: HTTP 402/403 (0 llamadas a GPU)
    else Reserva aprobada (reservation_id)
        EXT-->>GW: Reserva confirmada (reservation_id)
        GW->>RTR: _reverify_pre_execution(model_id) [B1]
        Note over GW,ENG: Fase 3: EJECUCIÓN
        GW->>ENG: Invocar runtime con execution_id

        alt Éxito (Sync o SSE completo)
            ENG-->>GW: Respuesta + métricas reales
            Note over GW,EXT: Fase 4: MEDICIÓN -> 5: LIQUIDACIÓN -> 6: LIBERACIÓN
            GW->>OB: CancelScope(shield=True) Persistir Message + AuditLog + Outbox
            GW->>EXT: Reportar ExecutionUsageRecord(status=success) -> Liquidar real y liberar sobrante
            GW-->>U: Respuesta / SSE [DONE]
        else Cancelación SSE del cliente
            U--xGW: Desconexión TCP/SSE
            ENG-->>GW: Métricas parciales o corte sin tokens
            GW->>OB: CancelScope(shield=True) AuditLog(cancelled) + Outbox (NO guarda mensaje parcial)
            GW->>EXT: Reportar ExecutionUsageRecord(status=cancelled, delivered_partial_output) -> Liquidar parcial o 0 y liberar sobrante
        else Error / Timeout / OOM del motor
            ENG--xGW: InferenceError / Timeout
            GW->>OB: CancelScope(shield=True) AuditLog(error) + Outbox
            GW->>EXT: Reportar ExecutionUsageRecord(status=error, billable=0) -> Liberar 100% reserva
            GW-->>U: HTTP 502/503/504 o SSE event:error
        end
    end
```

---

## 6. Contratos de Datos Propuestos (Estilo Pydantic — `PROPOSED`)

Estos modelos viven en la frontera interna de NIRA SPACE (`backend/app/platform/schemas.py` o `backend/app/metering/schemas.py`, `PROPOSED`) y se traducirán al protocolo exacto de la Plataforma Externa dentro de `ExternalPlatformAdapter` una vez respondidas las preguntas de la Sección 7:

```python
from datetime import UTC, datetime
from typing import Any, Literal
import uuid
from pydantic import BaseModel, Field

MetricProvenance = Literal["measured", "estimated", "unavailable"]

OperationType = Literal[
    "llm_chat",
    "llm_completion",
    "vision_analysis",
    "video_understanding",
    "image_generation",
    "video_generation",
    "audio_transcription",
    "audio_generation",
    "embedding",
    "rerank",
    "tool_execution",
]

ExecutionStatus = Literal[
    "success",
    "cancelled",
    "timeout",
    "error",
    "aborted_pre_execution",
]


class CorrelationContext(BaseModel):
    user_id: uuid.UUID
    external_user_id: str | None = None
    api_key_id: uuid.UUID | None = None
    conversation_id: uuid.UUID | None = None
    request_id: str
    external_operation_id: str | None = None
    execution_id: uuid.UUID = Field(default_factory=uuid.uuid4)
    parent_execution_id: uuid.UUID | None = None
    idempotency_key: str | None = None
    model_id: str
    runtime_model_id: str | None = None
    engine_id: str
    runtime: str


class ExtendedTokenUsage(BaseModel):
    prompt_tokens: int | None = None
    cached_input_tokens: int | None = None
    cache_creation_tokens: int | None = None
    completion_tokens: int | None = None
    reasoning_tokens: int | None = None
    total_tokens: int | None = None
    source: MetricProvenance = "unavailable"
    cache_source: MetricProvenance = "unavailable"
    reasoning_source: MetricProvenance = "unavailable"


class MediaAndToolUsage(BaseModel):
    # Vision / Image Gen
    images_processed_count: int = 0
    images_generated_count: int = 0
    width: int | None = None
    height: int | None = None
    steps: int | None = None
    seed_image_used: bool = False
    # Audio (ASR / TTS)
    audio_input_seconds: float | None = None
    audio_output_seconds: float | None = None
    input_characters: int | None = None
    output_characters: int | None = None
    # Video (Understanding / Gen)
    video_input_seconds: float | None = None
    video_output_seconds: float | None = None
    frames_processed: int | None = None
    frames_generated: int | None = None
    fps: float | None = None
    # RAG (Embeddings / Rerank)
    chunks_count: int | None = None
    documents_ranked: int | None = None
    query_count: int | None = None
    # Tool Execution
    tool_name: str | None = None
    tool_invocations: int = 0
    cpu_seconds: float | None = None
    output_bytes: int | None = None
    source: MetricProvenance = "unavailable"


class UsageEstimate(BaseModel):
    """Fase 1 (Estimación) enviada para Fase 2 (Reserva) antes de invocar GPU."""
    correlation: CorrelationContext
    operation_type: OperationType
    estimated_input_tokens: int | None = None
    reserved_max_output_tokens: int | None = None
    requested_images: int = 0
    requested_width: int | None = None
    requested_height: int | None = None
    requested_audio_seconds: float | None = None
    requested_input_characters: int | None = None
    requested_video_seconds: float | None = None
    requested_chunks: int | None = None
    requested_documents_to_rerank: int | None = None
    estimated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class ReservationDecision(BaseModel):
    """Respuesta normalizada desde el adaptador de la Plataforma Externa."""
    approved: bool
    reservation_id: str | None = None
    external_operation_id: str | None = None
    denial_code: str | None = None  # ej. insufficient_balance | quota_exceeded | account_suspended
    denial_reason: str | None = None
    expires_at: datetime | None = None


class ExecutionUsageRecord(BaseModel):
    """Fase 4 (Medición) -> Fase 5/6 (Liquidación + Liberación) por execution_id."""
    correlation: CorrelationContext
    reservation_id: str | None = None
    operation_type: OperationType
    execution_status: ExecutionStatus
    delivered_partial_output: bool = False
    is_billable: bool = True
    token_usage: ExtendedTokenUsage = Field(default_factory=ExtendedTokenUsage)
    media_tool_usage: MediaAndToolUsage = Field(default_factory=MediaAndToolUsage)
    ttft_ms: float | None = None
    duration_ms: float | None = None
    error_code: str | None = None
    error_detail: str | None = None
    started_at: datetime
    finished_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    extra_metadata: dict[str, Any] = Field(default_factory=dict)
```

### Puerto Abstracto de Integración (`PROPOSED`)

```python
from abc import ABC, abstractmethod

class ExternalPlatformGateway(ABC):
    """Puerto desacoplado hacia la Plataforma Externa (implementación PENDING respuestas Sec. 7)."""

    @abstractmethod
    async def resolve_identity(self, credentials: dict[str, str]) -> dict[str, Any]: ...

    @abstractmethod
    async def authorize_and_reserve(self, estimate: UsageEstimate) -> ReservationDecision: ...

    @abstractmethod
    async def report_usage_and_settle(self, record: ExecutionUsageRecord) -> None: ...

    @abstractmethod
    async def release_reservation(
        self, *, reservation_id: str, execution_id: uuid.UUID, reason: str
    ) -> None: ...
```

---

## 7. Riesgos Técnicos y Preguntas Concretas Pendientes para el Equipo de Plataforma Externa

### 7.1 Riesgos Identificados

1. **Doble fuente de verdad en Auth/Usuarios/Planes:** Si NIRA SPACE mantiene registro propio en `/api/v1/auth/register` y tablas de saldo/planes paralelas a la plataforma externa, los estados (`suspended`, cambio de plan, revocación) divergirán. **Mitigación:** definir un único IdP/autoridad de cuentas (`PENDING` pregunta 1) y deshabilitar flujos duplicados en producción.
2. **Fuga de saldo reservado ante fallo de red o caída del worker:** Si el proceso FastAPI muere o falla la petición HTTP hacia la plataforma externa durante la liquidación, la reserva quedaría bloqueada indefinidamente. **Mitigación doble:** (a) patrón `CancelScope(shield=True)` + tabla local `execution_metering_outbox` con reintento idempotente; (b) TTL de expiración automática en las reservas de la plataforma externa.
3. **Desconexión SSE antes de que vLLM envíe el chunk final `usage`:** En streams abortados por el cliente, `vLLM` puede no haber emitido el último evento con `prompt_tokens` y `completion_tokens`. **Mitigación:** registrar `chars_generated` / chunks reales enviados en NIRA, etiquetar `usage_source="estimated"` si faltó el chunk de cierre, y acordar con la plataforma externa la regla exacta de cobro para cancelaciones parciales vs. pre-primer-token.
4. **JWT con `scopes=["*"]` en `dependencies.py`:** Hoy todo JWT válido obtiene `scopes=["*"]` en `get_current_actor()` ([dependencies.py](../../backend/app/gateway/auth/dependencies.py#L160)). Aunque `require_admin` frena rutas administrativas, conviene restringir scopes de JWT según rol/permisos del token externo si la plataforma externa emite scopes granulares.
5. **Sobrecosto entre estimación y consumo real en texto/razonamiento:** Si el cliente omite `max_tokens` en `ChatCompletionRequest`, el modelo puede generar hasta `context_window` excediendo la reserva estimada. **Mitigación:** cuando falte `max_tokens`, fijar un tope efectivo de reserva por operación (o acotar `max_tokens` al presupuesto reservado aprobado).
6. **Reintentos duplicados del cliente sin `Idempotency-Key`:** Hoy `chat.py` no exige ni procesa `Idempotency-Key`. Sin deduplicación previa a la reserva, un doble click o reintento de red puede disparar dos inferencias GPU y dos reservas.

### 7.2 Preguntas Concretas para el Equipo de la Plataforma Externa (`PENDING`)

1. **Identidad y Autenticación:**
   - ¿La plataforma externa actúa como **Identity Provider (IdP)** único (emitiendo JWT OIDC/OAuth2 o firmando cabeceras S2S hacia NIRA SPACE), o NIRA SPACE debe autenticar usuarios directamente y solo sincronizar un `external_user_id`?
   - En caso de SSO/JWT externo: ¿qué claims exactos trae el token (`sub`, `email`, `roles`, `scopes`, `tenant_id`/`org_id`, `plan_id`), cuál es el algoritmo/JWKS URL y su TTL?
   - ¿La gestión de API Keys programáticas (`nira_sk_...`) vivirá en la plataforma externa o permanece en NIRA SPACE vinculada al `external_user_id`?
2. **Protocolo de Gestión de Operaciones y Solicitudes:**
   - ¿La plataforma externa asigna un `operation_id` / `request_id` antes de enrutar hacia NIRA SPACE (vía cabecera o payload) que NIRA deba reflejar en cada evento de ejecución, o NIRA genera `request_id` / `execution_id` y los registra en la plataforma?
   - ¿Existen webhooks/señales de **cancelación desde la plataforma externa** hacia una operación en curso (especialmente jobs largos de imagen/video/agentes en `tasks`), o solo cancelación por cierre de conexión HTTP/SSE?
3. **Reserva, Cuotas y Liquidación (Flujo de 6 Pasos):**
   - ¿Cuál es el contrato oficial (protocolo, transporte HTTP/gRPC/cola, autenticación S2S, payloads y códigos de error) para:
     1. Pre-autorizar / reservar saldo antes de ejecutar?
     2. Liquidar consumo real (`settle`) y liberar el saldo no utilizado (`release`), o ambos ocurren en un solo endpoint de liquidación?
   - ¿Cuál es el **TTL máximo** de una reserva activa en la plataforma externa antes de auto-liberarse (crítico para jobs de video/agentes de varios minutos)?
   - ¿Qué sucede si la ejecución real excede ligeramente la estimación reservada (por ejemplo, si el conteo real de tokens del tokenizer supera el heurístico previo): se ajusta al máximo reservado, se hace débito diferencial o NIRA debe acotar `max_tokens` estrictamente al saldo reservado?
4. **Reglas de Tarifación y Medición por Modalidad:**
   - ¿Cómo factura/consume la plataforma externa cada modalidad:
     - **LLM/VLM:** ¿separa `input_tokens`, `cached_input_tokens`, `output_tokens` y `reasoning_tokens`?
     - **Visión:** ¿cobra por tokens visuales dentro de `input_tokens` o por cantidad/resolución de imágenes?
     - **Generación de imagen / video:** ¿por unidad/resolución/pasos o por segundos de GPU/video?
     - **ASR / TTS:** ¿por segundos de audio (y con qué redondeo) o por caracteres?
     - **Embeddings / Rerank / Tools:** ¿por tokens, chunks, documentos rankeados o invocación?
   - En **cancelación SSE del cliente**: si ocurre **antes del primer token**, ¿confirman cargo `0` (`released_zero_charge`)? Si ocurre **a mitad del stream** tras entregar tokens útiles, ¿se cobra lo entregado o también requiere alguna regla mínima de prefill?
   - Si una llamada encadena varios motores bajo una misma solicitud del usuario (ej. `ASR + VLM + LLM`), ¿la plataforma espera **una reserva/liquidación por cada `execution_id` individual** o una **reserva agregada a nivel de `operation_id`** con sub-eventos de consumo por `execution_id`?
5. **Idempotencia, Reintentos y Resiliencia:**
   - ¿Qué clave de idempotencia espera la plataforma externa en reserva y liquidación (`execution_id`, `request_id` o `Idempotency-Key` del cliente) y cuál es su ventana de retención?
   - ¿Qué código HTTP / respuesta devuelve cuando recibe una liquidación duplicada por reintento de Outbox (`200 OK` idempotente vs `409 Conflict`)?
