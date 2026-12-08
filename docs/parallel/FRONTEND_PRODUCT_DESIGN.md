# NIRA SPACE — Diseño Integral de Producto Frontend (Next.js 15)

- **Rol:** Agente 5 — Frontend Product Architect
- **Rama base auditada:** `feature/prelaunch-block-1-governance` (ramificada desde `main` `566966a`)
- **Alcance:** Auditoría honesta del frontend actual, especificación UX/funcional completa de las 5 áreas de producto (Chat, Modo Manual, Modo Auto `nira-auto`, Panel de Usuario y Panel Administrativo), arquitectura de rutas y componentes, matriz RBAC, mapeo de contratos API, estados de resiliencia, dependencias por bloque y criterios de aceptación.
- **Convención de etiquetas obligatorias en todo el documento:**
  - `IMPLEMENTED`: Existe y está operativo hoy en el código real inspeccionado (`frontend/` o `backend/`).
  - `PROPOSED`: Diseño UX, ruta, componente o contrato nuevo propuesto para implementación en frontend/backend.
  - `PENDING`: Capacidad o endpoint aún inexistente en backend o pendiente de un bloque posterior (`B2`–`B8` / Post-Lanzamiento), que el frontend **no debe simular ni inventar**.

---

## 1. Auditoría Honesta del Frontend Existente

Se inspeccionaron todos los archivos fuente bajo [`frontend/`](../../frontend/package.json) y su acoplamiento real con el gateway FastAPI ([`backend/app/main.py`](../../backend/app/main.py)).

### 1.1 Stack y Configuración (`IMPLEMENTED`)

| Archivo | Estado | Hallazgo Técnico Exacto |
|---|---|---|
| [`frontend/package.json`](../../frontend/package.json) | `IMPLEMENTED` | Next.js `15.2.4`, React `19.0.0`, React DOM `19.0.0`, Tailwind CSS v4 (`@tailwindcss/postcss`), TypeScript `5`, ESLint `9` (`eslint-config-next`). **Cero librerías instaladas** para iconos, markdown/KaTeX, gráficos, tablas o parsing SSE avanzado. |
| [`frontend/next.config.ts`](../../frontend/next.config.ts) | `IMPLEMENTED` | Configura `output: "standalone"` para despliegue en contenedor Docker (`nira-frontend`). No define `images.remotePatterns` ni rewrites hacia `/api/v1`. |
| [`frontend/tsconfig.json`](../../frontend/tsconfig.json) | `IMPLEMENTED` | TypeScript estricto (`"strict": true`), alias `@/* -> ./src/*`, `moduleResolution: "bundler"`. |
| [`frontend/src/app/globals.css`](../../frontend/src/app/globals.css) | `IMPLEMENTED` | Importa Tailwind v4 (`@import "tailwindcss";`) y fija tema oscuro global (`color-scheme: dark`, fondo `#09090b`, texto `#f4f4f5`). |
| [`frontend/src/app/layout.tsx`](../../frontend/src/app/layout.tsx) | `IMPLEMENTED` | `<html lang="en" className="dark">`. Monta [`SidebarNav`](../../frontend/src/components/SidebarNav.tsx) de manera fija en todas las rutas (incluida `/auth`) dentro de un flex container `min-h-screen` con `<main className="flex-1 overflow-y-auto p-8">`. |

### 1.2 Páginas, Navegación y Flujo de Sesión Actual

1. **Raíz `/` — Consola de Infraestructura Admin ([`frontend/src/app/page.tsx`](../../frontend/src/app/page.tsx)) (`IMPLEMENTED` como consola técnica / `PROPOSED` reubicación a `/admin/system`):**
   - Llama directamente a `niraApi.getSystemHealth(token)` (`GET /api/v1/system/health`), endpoint protegido por `require_admin` + `require_scopes("system:read")` en [`system.py`](../../backend/app/gateway/routes/system.py).
   - Lee `window.sessionStorage.getItem("nira_access_token")` manualmente dentro de `refresh()`.
   - Si no hay sesión o el usuario tiene `role="user"`, captura el error, consulta `GET /api/v1/system/live` y muestra: `Admin telemetry requires administrator login (...)`. **Impacto comercial:** la ruta principal `/` está rota para cualquier cliente final.
   - Sí implementa correctamente la política de **procedencia de métricas** (`measured` | `estimated` | `unavailable`), GPUs reales vía `nvidia-smi` (`gpu_probe_status`), `host_resources`, `services` y `queue_lanes`.

2. **Autenticación y API Keys `/auth` ([`frontend/src/app/auth/page.tsx`](../../frontend/src/app/auth/page.tsx)) (`IMPLEMENTED` básico / `PROPOSED` endurecimiento):**
   - Formulario `login` / `register` contra `POST /api/v1/auth/login` y `POST /api/v1/auth/register`.
   - **Brecha crítica de sesión:** solo persiste `window.sessionStorage.setItem("nira_access_token", res.access_token)`. **Descarta `res.refresh_token`** (solo vive en el estado local React `tokens`). Al recargar la página o expirar el JWT (`jwt_access_token_expire_minutes = 60` en [`settings.py`](../../backend/app/config/settings.py)), el estado `tokens` se vuelve `null`, `/auth` vuelve a mostrar el formulario de login aunque exista `nira_access_token` en `sessionStorage`, y `handleLogout()` ni siquiera puede ejecutarse tras un reload.
   - La creación de API Keys envía únicamente `name` y `rate_limit_rpm = 120` por defecto; no expone selector de `scopes` ni `expires_in_days` aunque [`CreateApiKeyRequest`](../../backend/app/gateway/auth/schemas.py) los soporta.
   - No existe redirección post-login según rol (`user` -> `/chat`, `admin` -> `/admin/system` o `/chat`), ni manejo específico para `403` por `Public registration is disabled in this environment` o `User account disabled`.

3. **Navegación lateral [`SidebarNav.tsx`](../../frontend/src/components/SidebarNav.tsx) (`IMPLEMENTED` estático):**
   - Muestra 2 módulos activos (`System Console` -> `/`, `Auth & API Keys` -> `/auth`, ambos con badge `Phase 1`) y 4 placeholders deshabilitados (`cursor-not-allowed`): `NIRA Chat`, `Model Registry`, `NIRA Prime Agent`, `Multimodal & Docs`.
   - No consulta `/api/v1/auth/me`, no oculta módulos admin para usuarios estándar, no muestra identidad activa, plan, saldo ni botón de cierre de sesión.

4. **Cliente HTTP [`frontend/src/lib/api.ts`](../../frontend/src/lib/api.ts) y Tipos [`frontend/src/types/api.ts`](../../frontend/src/types/api.ts) (`IMPLEMENTED` parcial):**
   - `API_BASE_URL` usa `NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:8000"`.
   - Solo envuelve 11 endpoints (`system/live`, `system/health`, `system/queues`, `auth/register`, `auth/login`, `auth/logout`, `auth/me`, `auth/api-keys` GET/POST/DELETE).
   - **Faltantes en `lib/api.ts`:**
     - Sin refresh automático de token ante `401` (`POST /api/v1/auth/refresh` existe en backend pero no se consume).
     - Sin soporte para `GET/POST/PATCH/DELETE /api/v1/models*`, `GET/POST /api/v1/router*` ni `POST /api/v1/chat/completions` / `/stream` (a pesar de que **ya existen** en backend).
     - Sin lector de Server-Sent Events (`text/event-stream`) con `AbortController` ni parser para `event: start`, chunks delta, `event: error` y `[DONE]`.
     - Sin cabecera `Idempotency-Key` ni `multipart/form-data` para subida de archivos (`POST /api/v1/files` `PENDING`).

### 1.3 Resumen de Brecha: `IMPLEMENTED` vs `PENDING`

| Capacidad Frontend | Estado Actual | Detalle |
|---|---|---|
| Consola infraestructura (`/`, `/api/v1/system/health`, `/queues`) | `IMPLEMENTED` | Operativa para `admin`; debe moverse a `/admin/system`. |
| Login / Register / API Keys básico (`/auth`) | `IMPLEMENTED` | Falta persistencia de sesión/refresh, scopes/expiración y manejo de deshabilitación por plataforma externa. |
| Catálogo y salud de modelos (`/api/v1/models*`) | `PENDING` en Frontend (`IMPLEMENTED` en Backend) | Backend completo con gobernanza `B1`; UI inexistente. |
| Router (`nira-auto`, `/api/v1/router/*`) | `PENDING` en Frontend (`IMPLEMENTED` en Backend) | Backend retorna `RoutingDecision` completo; UI inexistente. |
| Chat + SSE streaming (`/api/v1/chat/*`) | `PENDING` en Frontend (`IMPLEMENTED` en Backend) | Backend listo para texto/visión/tools SSE; UI inexistente. |
| Conversaciones CRUD, Archivos MinIO, Contexto | `PENDING` (Frontend + Backend `B4`) | Tablas base existen en [`models.py`](../../backend/app/storage/models.py); rutas `/conversations` y `/files` aún no existen. |
| Billing Ledger, Tarifas, Planes, Uso (`UsageEvent`) | `PENDING` (Frontend + Backend `B2`–`B3`) | Diseñado en [`IDENTITY_BILLING_DESIGN.md`](../IDENTITY_BILLING_DESIGN.md); sin código aún. |
| Admin Users, AuditLog UI, RoutingLog UI, Motores Async | `PENDING` (Frontend + Backend `B2`/`B6`) | Endpoints admin faltantes en backend. |

---

## 2. Especificación UX y Funcional de las 5 Áreas Clave

### Área A — Chat Multimodal Persistente (`PROPOSED`: `/chat` y `/`)

El espacio principal para usuarios autenticados es el **Workspace de Chat NIRA**, donde la conversación y sus artefactos pertenecen al usuario en servidor (nunca al modelo individual).

1. **Conversaciones Persistentes e Historial (`PROPOSED` / depende de `PENDING` `/api/v1/conversations`):**
   - Rail izquierdo colapsable con búsqueda por título, agrupación temporal (*Hoy*, *Últimos 7 días*, *Anteriores*), botón **Nueva conversación**, renombrado inline (`PATCH`), archivado y borrado lógico (`DELETE`).
   - Cada conversación conserva `default_mode` (`AUTO` | `MANUAL`) y `default_model_id` (persistido en `Conversation` en [`models.py`](../../backend/app/storage/models.py#L149-L165)), pero permite cambiar de modo o modelo en cualquier turno sin perder historial.
   - Mientras no exista `/api/v1/conversations` (`B4`), la UI **no** debe inventar almacenamiento silencioso en `localStorage` haciéndolo pasar por persistencia en la nube; si se habilita modo stateless temporal en desarrollo debe mostrar un aviso explícito: *"Sesión stateless (persistencia de historial pendiente de B4)"*.

2. **Adjuntos de Archivos y Artefactos Generados (`PROPOSED` / depende de `PENDING` `/api/v1/files`):**
   - **Entrada (Upload):** Botón de clip + drag & drop en el composer con pre-validación de MIME y tamaño antes de subir vía `POST /api/v1/files` (`multipart/form-data`, progreso de subida y hash/estado `uploaded | processing | ready | failed`).
   - Chips de adjunto en el composer mostrando: icono por modalidad (`image`, `audio`, `video`, `document`), nombre, tamaño y estado de procesamiento previo (ej. *"Transcrito"* / *"Indexado"*).
   - **Regla de no doble cobro:** Si un archivo ya fue transcrito (ASR) o extraído (OCR/PDF) en un turno anterior, la UI muestra la insignia `"Contexto reutilizable (sin re-cargo ASR/OCR)"` reflejando la regla de [`CONTEXT_MANAGER_DESIGN.md`](../CONTEXT_MANAGER_DESIGN.md).
   - **Renderizado de artefactos generados por el asistente:**
     - **Imágenes:** visor inline con zoom en modal, metadatos (`resolución`, `seed`/`steps` si aplica) y botón de descarga autenticada (`/api/v1/files/{file_id}/content`).
     - **Audio (TTS / ASR):** reproductor HTML5 nativo con duración, descarga y bloque colapsable con la transcripción/texto generado.
     - **Video (Generación / Comprensión):** reproductor HTML5 para salidas MP4 o tarjeta de tarea asíncrona (`nira:queue:tasks:media`) con estado `queued | running | completed | failed` y timestamps analizados.
     - **Documentos generados (`pdf`, `docx`, `xlsx`, `pptx`, `csv`):** tarjeta de descarga con formato, tamaño y enlace autenticado, sin ejecutar nunca contenido HTML/JS no confiable en el DOM principal.

3. **Continuidad Multi-Motor en el Mismo Hilo (`PROPOSED`):**
   - En una misma conversación el usuario puede enviar: Turno 1 audio -> motor `qwen-asr`; Turno 2 pregunta analítica -> `vllm` LLM; Turno 3 imagen -> VLM.
   - Cuando el modelo/runtime cambia entre un turno y el siguiente, la UI inserta un marcador discreto de transición en la línea temporal (ej. `Cambio de motor: qwen3-asr-1.7b → qwen3.6-35b-a3b-fp8 · Contexto NIRA conservado`) dejando claro que el historial unificado reside en `ContextManager`.

4. **Badges de Modelo, Runtime y Telemetría por Turno (`IMPLEMENTED` en backend `NiraCompletionMetadata` + SSE):**
   - Cada mensaje del asistente muestra en su cabecera/pie:
     - **Badge de Modelo:** `nira.model_id` (ej. `nira-general`) y `nira.runtime_model_id` en tooltip.
     - **Badge de Runtime:** `nira.runtime` (`ollama`, `vllm`, `qwen-asr`, `diffusers`, etc.).
     - **Badge de Selección:** `AUTO` (`selection_mode === "auto"`) o `MANUAL` (`selection_mode === "explicit"`).
     - **Métricas del turno (con procedencia):** tokens (`prompt_tokens` / `completion_tokens` / `total_tokens`), `ttft_ms`, `total_latency_ms` provenientes de `nira.metrics` (`IMPLEMENTED`), más costo liquidado en microcréditos (`billed_amount_microcredits`, `PENDING` `B3`). Si `usage.source === "unavailable"` o `"estimated"`, mostrar etiqueta explícita (`ESTIMATED` / `UNAVAILABLE`).

---

### Área B — Modo Manual (`PROPOSED`: Selector Explícito con Guardas de Gobernanza)

El Modo Manual permite al usuario elegir exactamente qué modelo ejecutará su turno, **respetando estrictamente la elegibilidad y gobernanza del backend** ([`ModelRegistryService`](../../backend/app/core/registry/service.py)).

1. **Fuente única de verdad de modelos seleccionables (`IMPLEMENTED` en backend):**
   - El selector consulta `GET /api/v1/models?routable_only=true`.
   - En backend, `routable=true` garantiza: `enabled=True`, `download_status="downloaded"`, `validation_status="validated"`, `availability_status="available"`, `runtime_available=True`, `health_status="healthy"`, `status!="disabled"`, `execution_restricted=False` y configuración válida de `usage_mode`.

2. **Respeto estricto de `usage_mode` (`IMPLEMENTED` en backend [`get_model_usage_mode`](../../backend/app/core/registry/service.py#L57-L80)):**
   - El backend define `inference_config.usage_mode` (`"both" | "auto" | "manual"`), `allow_auto` y `allow_manual`.
   - **Regla UI obligatoria:** En el selector de **Modo Manual**, el frontend **solo habilita para selección** los modelos que cumplan:
     - `model.routable === true`, **y**
     - `resolvedUsageMode === "both" || resolvedUsageMode === "manual"` (es decir, `inference_config.usage_mode !== "auto"` y `inference_config.allow_manual !== false`).
   - Los modelos exclusivos de `AUTO` (`usage_mode === "auto"`) o no enrutables (`routable === false`) **nunca** pueden seleccionarse ni enviarse desde Modo Manual. Opcionalmente pueden mostrarse en una pestaña informativa colapsada (*"Modelos exclusivos de Auto o no disponibles"*) con estado bloqueado y explicación (ej. *"Solo disponible en Modo Auto"* o *"No descargado / No validado"*).
   - El backend mantiene la última palabra mediante `assert_execution_eligible(..., usage_mode="manual")` antes de invocar al adaptador; el frontend jamás intenta saltarse esa validación.

3. **Compatibilidad Dinámica de Modalidad, Capacidades y Límites (`PROPOSED` sobre `ModelPublicResponse`):**
   - Cada entrada en el selector muestra chips de capacidades (`capability_flags`: `vision`, `reasoning`, `tool_calling`, `code`, `json_mode`, `embeddings`) y modalidades (`modalities.input` -> `modalities.output`), además de `context_window` (si no es `null`), `maximum_resolution` y `maximum_video_duration_sec` cuando apliquen.
   - Si el usuario ya adjuntó una imagen/audio/documento o activó `Tools` / `JSON Mode` / `Streaming` en el composer:
     - El selector filtra o marca como **incompatible** cualquier modelo que no soporte dicha modalidad de entrada o capacidad (ej. impide enviar una imagen a un modelo donde `modalities.input` no incluye `"image"`).
     - Si el usuario fija `max_tokens` superior a `model.context_window` (cuando `context_window !== null`), el formulario bloquea el envío y advierte el límite exacto.
   - Parámetros avanzados opcionales en panel lateral del Modo Manual: `temperature` (`0.0..2.0`), `top_p` (`0.0..1.0`), `max_tokens`, `stream` (toggle), `response_format: "json"` (solo habilitado si `capability_flags.json_mode === true`).

---

### Área C — Modo Auto (`nira-auto`) (`PROPOSED` sobre contratos `IMPLEMENTED`)

En Modo Auto, el usuario selecciona `NIRA Auto (Inteligente)` como modelo por defecto (`model: "nira-auto"` en `POST /api/v1/chat/completions` o `/stream`).

1. **Experiencia de Ejecución y Pre-evaluación (`IMPLEMENTED` en backend):**
   - Al enviar el prompt, NIRA ejecuta el pipeline `LayaDecisionAdapter` / `DecisionFallbackEngine` -> `ModelSelector` (y futuro `CapabilityMatcher` en `B5`) antes de llamar al adaptador.
   - Opcionalmente (botón *"Previsualizar ruta"* para usuarios técnicos/power users), la UI puede invocar `POST /api/v1/router/preview` sin ejecutar GPU para mostrar qué modelo se elegiría antes de enviar.
   - Durante SSE streaming, el evento inicial `event: "start"` (`payload.nira.routing` en [`chat.py`](../../backend/app/gateway/routes/chat.py#L177-L190)) entrega inmediatamente el `RoutingDecision` antes del primer token generado, permitiendo pintar en vivo el badge *"Enrutado a `<model_id>` (`<runtime>`)"*.

2. **Tarjeta Explicable de Enrutamiento (`RoutingExplanationDrawer` — `PROPOSED` sobre [`RoutingDecision`](../../backend/app/core/router/schemas.py#L108-L147)):**
   Cada respuesta generada en modo `auto` incluye un pill interactivo `"¿Por qué este modelo?"` que despliega un panel estructurado leyendo exclusivamente campos reales de `RoutingDecision`:
   - **Intención y Complejidad:** `intent` (29 categorías `IntentCategory` traducidas a etiquetas legibles en español), `task_type`, `complexity` (`low | medium | high`), `modality` (`["text"]`, `["text", "image"]`, etc.), `input_language`.
   - **Requisitos Detectados:** `required_capabilities`, `preferred_capabilities`, banderas `requires_tools`, `requires_web`, `requires_reasoning`, `requires_streaming`.
   - **Decisión y Justificación:** `selected_model`, `selected_runtime_model_id`, `runtime`, `selection_reason` (texto explicativo principal), `classification_method` (`laya | laya_hybrid | deterministic | llm_assisted | hybrid_fallback`), `classification_confidence`, `decision_engine`, `decision_latency_ms` + `decision_latency_source`.
   - **Transparencia de Fallback:** si `fallback.occurred === true`, resaltar un aviso informativo: *"Fallback aplicado: `fallback.original_model_id` → `fallback.fallback_model_id` (`fallback.reason`)"*, junto con `verified_capabilities`. Si existió `decision_fallback` (ej. Laya degradó a determinista), mostrarlo en sección técnica colapsable.
   - **Solicitud No Soportada (`execution_supported === false`):** mostrar tarjeta explicativa clara con `unsupported_reason` (y sugerencia de cambiar adjuntos o consultar modelos disponibles) sin reintentos ciegos ni silenciosos.

---

### Área D — Panel de Usuario (`PROPOSED`: `/account`, `/billing`, `/billing/topup`, `/usage`, `/files`)

Diseñado bajo el principio de [`IDENTITY_BILLING_DESIGN.md`](../IDENTITY_BILLING_DESIGN.md): **reutilizar el sistema único `User`/`Session`/`ApiKey`**, cero pasarelas ficticias y visibilidad condicional según configuración de plataforma externa.

1. **Perfil y Seguridad (`/account`):**
   - **Perfil:** Muestra `id`, `email`, `role`, `is_active`, `auth_type` (`GET /api/v1/auth/me` `IMPLEMENTED`) + campos `PROPOSED`/`PENDING` (`display_name`, `account_status`: `active | pending_verification | suspended | deleted`, `timezone`).
   - **Cambio de contraseña:** Formulario `PROPOSED` (`PENDING` endpoint `POST /api/v1/auth/change-password`).
   - **Sesiones activas:** Botón *"Cerrar sesión actual"* (`POST /api/v1/auth/logout` `IMPLEMENTED` una vez persistido `refresh_token`) y tabla de sesiones activas con IP / `user_agent` / expiración / revocar sesión remota (`PENDING` `GET/DELETE /api/v1/auth/sessions` sobre tabla `Session` ya existente).
   - **API Keys (`IMPLEMENTED` backend, renderizado CONDICIONAL):**
     - Consume `GET/POST/DELETE /api/v1/auth/api-keys` (`IMPLEMENTED`).
     - Mejoras `PROPOSED`: selector explícito de `scopes` permitidos (ocultando o bloqueando `_PRIVILEGED_API_KEY_SCOPES` si `role !== "admin"`), `rate_limit_rpm` y `expires_in_days`, más modal de copia única (`shown once`).
     - **Integración condicional con plataforma externa:** controlado por bandera de configuración/contrato (`NEXT_PUBLIC_API_KEYS_SELF_SERVICE_ENABLED` o flag `features.api_keys_enabled` desde perfil/configuración externa). Si la plataforma comercial externa gestiona o deshabilita las API Keys de usuario, la pestaña muestra estado informativo *"Gestión de API Keys administrada/deshabilitada por la plataforma"* o se oculta del menú sin romper el flujo de sesión JWT.

2. **Plan y Límites (`/account` o subsección de `/billing` — `PENDING` `B2`):**
   - Tarjeta de plan actual (`plan_id`: `free | starter | pro | enterprise`) con medidores de cuotas:
     - `rate_limit_rpm`
     - `max_concurrent_requests` y `max_concurrent_media_jobs` (semáforos Redis `nira:conc:user:{id}` y `nira:conc:media:{id}`)
     - `daily_spend_cap_microcredits` / `monthly_spend_cap_microcredits`
     - `allowed_model_tiers`

3. **Saldo, Movimientos y Recarga Honesta (`/billing` y `/billing/topup` — `PENDING` `B3`):**
   - **Contrato adaptable a plataforma externa:** muestra `available_balance_microcredits` (formateado en créditos/moneda configurada), `reserved_balance_microcredits` (saldo retenido temporalmente por ejecuciones en curso), `lifetime_credited`, `lifetime_spent`, o estado de cuota externa si el saldo es delegado.
   - **Ledger Inmutable (`ledger_entries`):** tabla paginada de solo lectura con `entry_type` (`topup | plan_grant | reservation_hold | charge_settlement | reservation_release | refund | admin_adjustment`), deltas (`available`/`reserved`), balance resultante, `reference_id` y `reason`.
   - **Vista `/billing/topup` (Regla Anti-Ficción):** Prohibido renderizar formularios de tarjeta, botones de pago simulados o webhooks falsos. Mientras `PaymentProvider` (`StripeProvider` / `MercadoPagoProvider`) no esté conectado en vivo, muestra los planes/paquetes configurados (sin precios inventados si no existen tarifas activas) y el aviso explícito: *"Integración con pasarela de pagos externa (Stripe / Mercado Pago) pendiente — solicita recarga asistida o gestiona tu saldo desde la plataforma principal"*, junto al historial real de `payment_transactions`.

4. **Consumo e Historial de Operaciones (`/usage` — `PENDING` `B3`):**
   - Resumen por periodo (día/semana/mes), desglose por `model_id` y `operation_type` (`llm_chat`, `vision_analysis`, `asr`, `tts`, `image_generation`, `video_generation`, `embedding`, `rerank`, `tool_execution`).
   - Tabla detallada de operaciones (`UsageEvent`): `created_at`, `request_id`, `execution_id`, `conversation_id` (enlace al hilo si existe), `model_id`, `engine_id`, métricas reales según modalidad (`input_tokens`, `cached_input_tokens`, `output_tokens`, `reasoning_tokens`, `audio_duration_seconds`, `image_count`, etc. con `usage_source`), `rate_card_version_id`, `billed_amount_microcredits`, `settlement_status` (`settled | released_zero_charge | refunded | failed_unsettled | reserved`), `execution_status`.

5. **Conversaciones y Archivos (`/files` — `PENDING` `B4`):**
   - Biblioteca centralizada de archivos subidos y artefactos generados por el usuario (`FileRecord`), con filtro por modalidad/conversación, tamaño total consumido, descarga autenticada y eliminación.

---

### Área E — Panel Administrativo (`PROPOSED`: `/admin/*`, protegido por `role === "admin"`)

Todo el panel administrativo exige `actor.role === "admin"` en cliente (guarda de navegación) y en servidor (`require_admin`). **Regla estricta de honestidad de telemetría:** distinguir siempre qué métricas ya existen hoy en backend vs. cuáles requieren implementación backend `PENDING`.

1. **Infraestructura, GPUs, Runtimes y Colas (`/admin/system` — migrado desde `/` `IMPLEMENTED`):**
   - **Métricas YA EXISTENTES (`IMPLEMENTED`):**
     - `GET /api/v1/system/health` ([`system.py`](../../backend/app/gateway/routes/system.py), [`telemetry.py`](../../backend/app/observability/telemetry.py)): `status`, `health_scope` (`healthy | provider_degraded | infra_degraded | system_unavailable`), `environment`, `active_model_profile`, `app_version`, `required_services`, `optional_services`, `host_resources` (`cpu_cores_logical`, `cpu_utilization_pct`, `ram_total_gb`, `ram_available_gb` — todos `measured`), `gpus[]` (`index`, `name`, `vram_total_mib`, `vram_used_mib`, `vram_free_mib`, `utilization_pct`, `temperature_c`, `driver_version` con `gpu_probe_status` = `measured` o `unavailable` + `gpu_probe_note` si `nvidia-smi` no está disponible), `services` (`postgresql` con `pgvector_enabled`, `redis`, `object_storage`, `ollama`, `ffmpeg`, `vllm_*` con `latency_ms` y `source`), `queue_lanes` (`inference` `nira:queue:inference:*`, `async_task` `tasks:prime|media|documents` con `depth` `measured`/`unavailable`).
     - `GET /api/v1/system/queues`: listado directo de `QueueLaneInfo[]`.
     - `GET /api/v1/models/health` (`IMPLEMENTED` en [`models.py`](../../backend/app/gateway/routes/models.py)): `runtimes[]` (`RuntimeHealthSummary`: `runtime`, `healthy`, `status`, `source`, `latency_ms`, `available_models`, `active_models`, `detail`).
     - `GET /api/v1/router/health?probe=true` (`IMPLEMENTED` en [`router.py`](../../backend/app/gateway/routes/router.py)): `DecisionEngineHealth` (`status`, `decision_engine`, `model_loaded`, `checkpoint`, `revision`, `laya_version`, `device`, `reference_latency_ms`, `init_time_ms`, `fallback_available`, `fallback_order`, `experimental_mode`).
   - **Métricas `PENDING` en backend (NO inventar en UI):**
     - Series históricas de GPU/VRAM/tok/s/latencia P50-P95 (requiere Prometheus/collector o tabla de series temporales, hoy solo existe snapshot instantáneo).
     - Heartbeats y estado por worker asíncrono (`diffusers`, `wan2.2`, `qwen-asr`, `qwen-tts`, `documents`) y GPU leases en Redis (Fase 4 / `B6`).
     - Capacidad de disco / cuota MinIO usada globalmente.

2. **Model Registry, Ciclo de Vida y Cola de Aprobación Onboarding (`/admin/models` — `PROPOSED` sobre API `IMPLEMENTED`):**
   - **Catálogo completo (`GET /api/v1/models` `IMPLEMENTED`):** muestra TODOS los modelos (incluidos `routable=false`, `enabled=false`, `catalogued`, `disabled`).
   - **Ciclo de vida visible por badges separados (según [`registry/schemas.py`](../../backend/app/core/registry/schemas.py)):**
     - `download_status`: `not_downloaded | downloading | downloaded | failed`
     - `validation_status`: `unvalidated | validating | validated | failed`
     - `availability_status`: `catalogued | downloaded | validated | available | unavailable | failed | disabled`
     - Salud operativa: `enabled`, `runtime_available`, `is_active`, `health_status`, `routable` (con tooltip explicando exactamente qué invariante falta si `routable === false`, reflejando [`is_model_governance_routable`](../../backend/app/core/registry/service.py#L82-L101)).
   - **Cola de Aprobación / Onboarding (`PROPOSED` sobre `PATCH /api/v1/models/{model_id}` `IMPLEMENTED`):**
     - Pestaña filtrada `"Pendientes de Onboarding / Validación"` que agrupa modelos en estado `catalogued`, `downloaded` con `validation_status !== "validated"`, `failed`, o `enabled === false`.
     - Flujo guiado de revisión para el admin: verificar metadatos (`source_url`, `license`, `parameter_count`, `precision`, `minimum_vram_gb`, `gpu_assignment`, `supported_profiles`, `maximum_resolution`, `maximum_video_duration_sec`), actualizar `download_status` / `validation_status` / `availability_status`, configurar `inference_config.usage_mode` (`both | auto | manual`) y activar `enabled=true` vía `PATCH /api/v1/models/{model_id}` (auditado en `AuditLog`).
     - *(Nota: la ejecución automatizada de descarga/benchmark de validación desde UI queda marcada `PENDING` hasta existir jobs en backend).*
   - **Registro y edición (`POST /api/v1/models`, `PATCH`, `DELETE ?hard_delete=false|true` `IMPLEMENTED`):** formularios validando en cliente `estimated_vram_gb <= gpu_assignment.max_vram_gb * tensor_parallel_size`, `context_window` nullable para modelos no textuales, y botón *"Probar conectividad y sincronizar salud"* (`GET /api/v1/models/health`).

3. **Capacidades, Motores y Runtimes (`/admin/engines` — `PROPOSED` sobre API mixta):**
   - Vista agrupada por `SupportedRuntime` (`ollama`, `vllm`, `diffusers`, `wan2.2-pytorch`, `qwen-asr`, `qwen-tts`, `tei`, `sentence-transformers`, `future`) usando `GET /api/v1/models/health` (`IMPLEMENTED`) + estado de `Laya` via `GET /api/v1/router/health` (`IMPLEMENTED`).
   - Matriz de capacidades por modelo usando `capabilities[]`, `capability_flags`, `modalities` (`IMPLEMENTED`).
   - Evaluaciones de 3 capas (`benchmark_verified` vs `declared_or_estimated`, `tok/s`, `P50/P95` de `model_capability_assessments`) quedan marcadas `PENDING` (`B5`).

4. **Usuarios, Roles/Permisos y Planes (`/admin/users` — `PENDING` `B2`):**
   - Listado buscable/filtrable de usuarios (`id`, `email`, `display_name`, `role`, `account_status`, `plan_id`, saldo disponible/reservado).
   - Acciones auditadas: cambiar `role` (`user | admin`), suspender/reactivar (`account_status`), asignar `plan_id`, ajustar saldo manualmente con campo **`reason` obligatorio** (genera `AuditLog` + `ledger_entries` `admin_adjustment`).
   - Matriz de permisos visible (lectura de roles, scopes de API Keys restringidos por plan y reglas de `_PRIVILEGED_API_KEY_SCOPES`).
   - CRUD de `plans` (`PENDING` `B2` `/api/v1/admin/plans`).

5. **Tarifas Versionadas (`/admin/rates` — `PENDING` `B3` + `B8`):**
   - Gestión de `rate_card_versions` (`draft | active | retired`), definición de reglas por `model_id` / `engine_id` / `operation_type` después de medir costos reales en 2× H200, activación de nueva versión sin afectar reservas ya emitidas.

6. **Operaciones, Errores, Consumo Global y Auditoría (`/admin/operations`, `/admin/usage`, `/admin/audit` — `PENDING` backend):**
   - **`/admin/usage` (`PENDING` `B3`):** consumo global agregado por usuario/modelo/modalidad, créditos liquidados, tasas de liberación sin cargo (`released_zero_charge`), cancelaciones SSE y exportación CSV.
   - **`/admin/operations` (`PENDING` `B3`/`B4`/`B6`):** monitoreo de `UsageEvent`, `RoutingLog` (ya existe tabla [`RoutingLog`](../../backend/app/storage/models.py#L296-L336), falta endpoint `GET /api/v1/admin/routing-logs`) y tareas asíncronas (`Task` / `AgentRun` — ya existen tablas, faltan rutas).
   - **`/admin/audit` (`PENDING`):** visor filtrable de [`AuditLog`](../../backend/app/storage/models.py#L338-L355) (`action`, `resource_type`, `status`, `user_id`, `ip_address`, `created_at`) — la tabla y `write_audit_log()` ya son `IMPLEMENTED`, falta únicamente el endpoint de lectura `GET /api/v1/admin/audit-logs`.

### 2.1 Tabla Maestra de Métricas Admin: `IMPLEMENTED` vs `PENDING`

| Métrica / Dato en Panel Admin | Fuente Real Backend | Estado | Nota de Rigor |
|---|---|---|---|
| Estado global, `health_scope`, entorno, perfil activo | `GET /api/v1/system/health` | `IMPLEMENTED` | Retorna `healthy \| provider_degraded \| infra_degraded \| system_unavailable`. |
| CPU lógica, % CPU, RAM total/disponible | `GET /api/v1/system/health` (`host_resources`) | `IMPLEMENTED` | `psutil`, siempre `source: "measured"`. |
| GPU index, nombre, VRAM total/usada/libre, % util, temp, driver | `GET /api/v1/system/health` (`gpus[]`) | `IMPLEMENTED` | Vía `nvidia-smi`; si no hay GPU/binario devuelve `[]` y `gpu_probe_status: "unavailable"`. |
| Salud y latencia de PostgreSQL (`pgvector`), Redis, MinIO, Ollama, FFmpeg, vLLM | `GET /api/v1/system/health` (`services`) | `IMPLEMENTED` | Sondeo vivo con `latency_ms` y `required`/`category`. |
| Profundidad de colas Redis (`inference`, `tasks:prime|media|documents`) | `GET /api/v1/system/health` y `/system/queues` | `IMPLEMENTED` | `QueueLaneInfo` con `source: "measured" \| "unavailable"`. |
| Salud de runtimes y modelos cargados en memoria (`active_models`) | `GET /api/v1/models/health` | `IMPLEMENTED` | `RuntimeHealthSummary` por `(runtime, endpoint)`. |
| Estado de `Laya` (cargado, checkpoint, latencia referencia, orden fallback) | `GET /api/v1/router/health` | `IMPLEMENTED` | `DecisionEngineHealth` (`?probe=true` mide latencia real). |
| Listado/CRUD de modelos, `routable`, ciclo de vida (`download/validation/availability`) | `GET/POST/PATCH/DELETE /api/v1/models*` | `IMPLEMENTED` | Gobernanza completa desde `B1`. |
| Usuarios, roles, `account_status`, planes | `GET/PATCH /api/v1/admin/users`, `/admin/plans` | `PENDING` | Bloque `B2`. |
| Consumo global, `UsageEvent`, créditos liquidados, tasa de errores/cancelaciones | `GET /api/v1/admin/usage`, `/admin/operations` | `PENDING` | Bloque `B3`. |
| Tarifas versionadas (`rate_card_versions`) | `GET/POST/PATCH /api/v1/admin/rates` | `PENDING` | Bloque `B3` + carga real en `B8`. |
| Visor de `AuditLog` y `RoutingLog` | `GET /api/v1/admin/audit-logs`, `/admin/routing-logs` | `PENDING` | Tablas ya existen en PostgreSQL; faltan rutas `GET`. |
| Benchmarks `tok/s`, latencia P50/P95, series históricas, heartbeats workers GPU1 | `Prometheus / model_capability_assessments / scheduler` | `PENDING` | Bloques `B5`, `B6`, `B8`. |

---

## 3. Mapa de Rutas / Páginas (Next.js App Router)

| Ruta Next.js | Audiencia | Estado | Propósito Principal | Dependencias Backend |
|---|---|---|---|---|
| `/auth` | Pública | `IMPLEMENTED` (mejorar) | Login, registro (respetando `403` si `public_registration_enabled=false`), gestión de refresh y redirección. | `/api/v1/auth/{login,register,refresh}` (`IMPLEMENTED`) |
| `/` | Autenticada (`user`/`admin`) | `IMPLEMENTED` (hoy admin) → `PROPOSED` | Redirige a `/chat` (o renderiza Workspace de Chat); la consola técnica actual se mueve a `/admin/system`. | `/api/v1/auth/me` (`IMPLEMENTED`) |
| `/chat` y `/chat/[conversationId]` | Usuario | `PROPOSED` | Workspace de chat persistente, selector `nira-auto` / Manual, adjuntos, streaming SSE, `RoutingDecision`, artefactos. | `/api/v1/chat/*`, `/api/v1/models`, `/api/v1/router/*` (`IMPLEMENTED`); `/api/v1/conversations/*`, `/api/v1/files/*` (`PENDING` `B4`) |
| `/account` | Usuario | `PROPOSED` | Perfil, estado de cuenta, plan/límites, cambio de contraseña, sesiones y API Keys (condicional). | `/api/v1/auth/{me,logout,api-keys}` (`IMPLEMENTED`); sesiones/plan (`PENDING` `B2`) |
| `/billing` | Usuario | `PROPOSED` | Saldo disponible/reservado, movimientos inmutables (`ledger_entries`), historial de recargas. | `/api/v1/billing/*` (`PENDING` `B3`) |
| `/billing/topup` | Usuario | `PROPOSED` | Planes y estado honesto de recarga (sin pasarela ficticia hasta conectar Stripe/MercadoPago). | `/api/v1/billing/*` (`PENDING` `B3` / Post-Lanzamiento) |
| `/usage` | Usuario | `PROPOSED` | Gráficas de consumo por día/modelo/modalidad e historial detallado de operaciones (`UsageEvent`). | `/api/v1/usage/*` (`PENDING` `B3`) |
| `/files` | Usuario | `PROPOSED` | Biblioteca de archivos subidos y artefactos generados con descarga segura. | `/api/v1/files/*` (`PENDING` `B4`) |
| `/admin/system` | Admin | `PROPOSED` (mover desde `/`) | Consola GPU/host/servicios/colas Redis/Laya router health. | `/api/v1/system/*`, `/api/v1/router/health`, `/api/v1/models/health` (`IMPLEMENTED`) |
| `/admin/models` | Admin | `PROPOSED` | Model Registry completo, CRUD, salud en vivo y cola de aprobación onboarding. | `/api/v1/models*` (`IMPLEMENTED`) |
| `/admin/engines` | Admin | `PROPOSED` | Runtimes, capacidades, adaptadores y estado de Laya. | `/api/v1/models/health`, `/api/v1/router/health` (`IMPLEMENTED`); assessments (`PENDING` `B5`) |
| `/admin/users` | Admin | `PROPOSED` | Gestión de usuarios, roles, planes y ajustes auditables de saldo. | `/api/v1/admin/{users,plans}` (`PENDING` `B2`) |
| `/admin/rates` | Admin | `PROPOSED` | Editor de `rate_card_versions` y activación de tarifas reales H200. | `/api/v1/admin/rates` (`PENDING` `B3`) |
| `/admin/usage` | Admin | `PROPOSED` | Reportes globales de consumo, liquidaciones, errores y export CSV. | `/api/v1/admin/usage` (`PENDING` `B3`) |
| `/admin/operations` | Admin | `PROPOSED` | Operaciones en curso/históricas, `RoutingLog` y `AuditLog`. | `/api/v1/admin/{operations,routing-logs,audit-logs}` (`PENDING`) |

---

## 4. Arquitectura de Componentes Reutilizables (`PROPOSED`)

Se propone organizar `frontend/src/` en capas desacopladas, preservando TypeScript estricto y Tailwind v4:

```text
frontend/src/
├── app/
│   ├── layout.tsx                   # AppShell + AuthProvider + lang="es"
│   ├── globals.css
│   ├── auth/page.tsx                # Login / Register
│   ├── (workspace)/                 # Layout autenticado con SidebarNav dinámico
│   │   ├── page.tsx                 # Redirect o ChatWorkspace
│   │   ├── chat/page.tsx
│   │   ├── chat/[conversationId]/page.tsx
│   │   ├── account/page.tsx
│   │   ├── billing/page.tsx
│   │   ├── billing/topup/page.tsx
│   │   ├── usage/page.tsx
│   │   └── files/page.tsx
│   └── admin/                       # Layout con AdminGuard (role === "admin")
│       ├── system/page.tsx          # SystemConsolePage actual migrada
│       ├── models/page.tsx          # Registry + Onboarding Queue
│       ├── engines/page.tsx
│       ├── users/page.tsx
│       ├── rates/page.tsx
│       ├── usage/page.tsx
│       └── operations/page.tsx
├── components/
│   ├── layout/
│   │   ├── SidebarNav.tsx           # Navegación por rol + badge saldo/plan + sesión
│   │   ├── AuthGuard.tsx            # Verifica token/refresh y redirige a /auth
│   │   └── AdminGuard.tsx           # Bloquea UI si role !== "admin"
│   ├── common/
│   │   ├── ProvenanceBadge.tsx      # MEASURED | ESTIMATED | UNAVAILABLE
│   │   ├── StatusPill.tsx           # healthy | degraded | unavailable | lifecycle
│   │   ├── MetricCard.tsx
│   │   ├── DataTable.tsx            # Tabla reutilizable con paginación y vacío
│   │   └── ErrorBanner.tsx          # Mapeo legible de códigos HTTP 402/403/404/409/422/429/503/504
│   ├── chat/
│   │   ├── ConversationSidebar.tsx  # Historial persistente + acciones CRUD
│   │   ├── ModelModeSelector.tsx    # Switch AUTO (nira-auto) vs MANUAL (routable && usage_mode)
│   │   ├── MessageTimeline.tsx      # Turnos + separadores cambio de motor + Markdown seguro
│   │   ├── MessageTurnCard.tsx      # Badges modelo/runtime/latencia/tokens/costo
│   │   ├── RoutingExplanationDrawer.tsx # Visualización de RoutingDecision + FallbackRecord
│   │   ├── ArtifactRenderer.tsx     # Imagen, audio, video, documento descargable
│   │   └── ChatComposer.tsx         # Input, adjuntos /files, tools/json/stream, AbortController
│   ├── account/
│   │   ├── ApiKeysManager.tsx       # Condicional según platform flags
│   │   ├── SessionsList.tsx
│   │   └── PlanLimitsCard.tsx
│   └── admin/
│       ├── ModelLifecycleBadges.tsx # download / validation / availability / routable
│       ├── OnboardingApprovalQueue.tsx
│       ├── ModelFormModal.tsx       # Register / Patch con validación VRAM/TP
│       ├── GpuTelemetryGrid.tsx     # Extraído de app/page.tsx actual
│       └── QueueLanesTable.tsx      # Extraído de app/page.tsx actual
├── lib/
│   ├── auth-context.tsx             # Gestión de access_token, refresh_token y silent refresh 401
│   ├── api.ts                       # Cliente tipado + Idempotency-Key + refresh lock
│   ├── sse.ts                       # Lector fetch ReadableStream para /chat/stream
│   ├── model-filters.ts             # Filtros puros: isManualSelectable(), matchesInputModalities()
│   └── feature-flags.ts             # Banderas plataforma externa (apiKeysEnabled, externalBillingMode)
└── types/
    └── api.ts                       # Contratos TypeScript alineados 1:1 con Pydantic backend
```

### Regla Crítica de Sesión en `lib/auth-context.tsx` y `lib/api.ts` (`PROPOSED`)
- Sustituir el acceso disperso a `sessionStorage.getItem("nira_access_token")` por un `AuthProvider` con mutex de refresh:
  1. Al recibir `401` en cualquier petición autenticada (excepto `/auth/login` o `/auth/refresh`), ejecutar **una sola** llamada en vuelo a `POST /api/v1/auth/refresh` (`IMPLEMENTED` en backend con rotación atómica de `refresh_token`), actualizar credenciales y reintentar la petición original.
  2. Si el refresh falla o está revocado, limpiar sesión y redirigir a `/auth?reason=session_expired`.
  3. **Recomendación de seguridad:** almacenar `access_token` en memoria React + `sessionStorage` únicamente si es necesario sobrevivir a F5 en dev, o migrar `refresh_token` a cookie `HttpOnly` SameSite en backend antes de producción pública.

---

## 5. Matriz RBAC y Permisos en UI

| Funcionalidad / Ruta | Invitado (Sin Auth) | `user` (JWT) | `user` (API Key) | `admin` (JWT) | Plataforma Externa (`feature flag`) |
|---|---|---|---|---|---|
| `/auth` (Login / Register) | Permitido | Redirige a `/chat` | N/A | Redirige a `/chat` o `/admin/system` | Si registro público off (`403`), ocultar tab Register o avisar |
| `/chat`, `/chat/[id]` | Redirige a `/auth` | Permitido | N/A (UI usa JWT; API key vía SDK/REST) | Permitido | — |
| Selector Modo Manual (`routable=true` & `usage_mode != auto`) | Bloqueado | Permitido (según `allowed_model_tiers` de plan en `B2`) | Requiere scope `chat:invoke` + `models:read` | Permitido | — |
| Selector Modo Auto (`nira-auto`) | Bloqueado | Permitido | Requiere scope `chat:invoke` | Permitido | — |
| `/account` — Perfil y Sesiones | Redirige a `/auth` | Permitido | N/A | Permitido | — |
| `/account` — API Keys | Redirige a `/auth` | Scopes no privilegiados (`_PRIVILEGED_API_KEY_SCOPES` bloqueados en backend) | Requiere `auth:keys` | Todos los scopes | **Condicional:** si `apiKeysEnabled=false`, ocultar/bloquear creación |
| `/billing`, `/billing/topup`, `/usage`, `/files` | Redirige a `/auth` | Solo sus propios registros (`user_id == actor.user_id`) | Solo sus propios registros | Solo los suyos (globales en `/admin/*`) | Si billing externo delegado, mostrar enlace/saldo sincronizado sin pasarela falsa |
| `/admin/*` (`/system`, `/models`, `/engines`, `/users`, `/rates`, `/usage`, `/operations`) | Redirige a `/auth` | **Denegado** (oculto en `SidebarNav` + `403` en backend `require_admin`) | **Denegado** (`require_admin` exige `role == "admin"` y `auth.py` prohíbe scopes admin en keys de usuario) | Permitido | — |

---

## 6. Mapeo de Contratos API (`IMPLEMENTED` vs `PROPOSED`)

### 6.1 Endpoints Existentes en Backend (`IMPLEMENTED`)

| Método y Ruta | Auth / Scopes | Payload / Query Clave | Respuesta Exacta (Esquema Backend) | Uso en Frontend |
|---|---|---|---|---|
| `GET /api/v1/system/live` | Pública | — | `{ status, environment }` | Verificación de vida cuando `/health` da `401/403`. |
| `GET /api/v1/system/health` | `admin` + `system:read` | — | [`SystemHealthResponse`](../../backend/app/observability/schemas.py) | `/admin/system` (GPUs, host, services, queues). |
| `GET /api/v1/system/queues` | `admin` + `system:read` | — | `QueueLaneInfo[]` | `/admin/system` polling rápido de colas. |
| `POST /api/v1/auth/register` | Pública (si `public_registration_enabled`) | `{ email, password }` | `TokenResponse` (`access_token`, `refresh_token`, `expires_in`, `user_id`, `email`, `role`) | `/auth` registro. |
| `POST /api/v1/auth/login` | Pública | `{ email, password }` | `TokenResponse` | `/auth` inicio de sesión. |
| `POST /api/v1/auth/refresh` | Pública (`refresh_token`) | `{ refresh_token }` | `TokenResponse` (rotado) | `lib/api.ts` interceptor `401`. |
| `POST /api/v1/auth/logout` | Autenticada | `{ refresh_token }` | `204 No Content` | Botón cerrar sesión. |
| `GET /api/v1/auth/me` | Autenticada | — | `UserMeResponse` | `AuthProvider` y `/account`. |
| `GET/POST/DELETE /api/v1/auth/api-keys` | `auth:keys` o `*` | `{ name, scopes, rate_limit_rpm, expires_in_days }` | `ApiKeySummary[]` / `ApiKeyCreated` | `/account` API Keys (condicional). |
| `GET /api/v1/models` | `models:read` | `?enabled_only&routable_only&refresh_health` | [`ModelPublicResponse[]`](../../backend/app/core/registry/schemas.py) | Chat (`routable_only=true`) y `/admin/models` (todos). |
| `GET /api/v1/models/health` | `models:read` | — | [`ModelsHealthResponse`](../../backend/app/core/registry/schemas.py) | `/admin/models` y `/admin/engines`. |
| `GET /api/v1/models/{model_id}` | `models:read` | — | `ModelPublicResponse` | Detalle modelo en `/admin/models`. |
| `POST /api/v1/models` | `admin` + `models:write` | `ModelRegisterRequest` | `ModelPublicResponse` | Registro de nuevo modelo en `/admin/models`. |
| `PATCH /api/v1/models/{model_id}` | `admin` + `models:write` | `ModelUpdateRequest` | `ModelPublicResponse` | Edición, cambio de lifecycle y aprobación onboarding. |
| `DELETE /api/v1/models/{model_id}` | `admin` + `models:write` | `?hard_delete=false\|true` | `{ model_id, action }` | Deshabilitar o eliminar modelo en `/admin/models`. |
| `POST /api/v1/router/classify` | `router:invoke` o `chat:invoke` | `RouterClassifyRequest` | [`TaskAnalysis`](../../backend/app/core/router/schemas.py) | Diagnóstico opcional en herramientas router. |
| `POST /api/v1/router/resolve` | `router:invoke` o `chat:invoke` | `RouterResolveRequest` | [`RoutingDecision`](../../backend/app/core/router/schemas.py) | Resolución avanzada. |
| `POST /api/v1/router/preview` | `router:invoke` o `chat:invoke` | `RouterPreviewRequest` | `RoutingDecision` | Previsualización "qué modelo usaría Auto" antes de enviar. |
| `GET /api/v1/router/health` | `router:read` o `models:read` | `?probe=false\|true` | [`DecisionEngineHealth`](../../backend/app/core/decision/schemas.py) | `/admin/system` y `/admin/engines` (estado Laya). |
| `POST /api/v1/chat/completions` | `chat:invoke` | [`ChatCompletionRequest`](../../backend/app/gateway/routes/chat.py) (`model: "nira-auto"` o `model_id`) | `ChatCompletionResponse` (`choices`, `usage`, `nira`) | Chat no-streaming. |
| `POST /api/v1/chat/stream` | `chat:invoke` | `ChatCompletionRequest` | SSE: `start` (`nira.routing`), chunks delta, `error`, `[DONE]` | Chat principal en streaming con `AbortController`. |

### 6.2 Endpoints Propuestos (`PROPOSED` — `PENDING` Backend en Bloques `B2`–`B4`)

| Grupo API | Rutas Propuestas | Bloque Backend | Uso en Frontend |
|---|---|---|---|
| **Conversaciones y Memoria** | `GET/POST /api/v1/conversations`, `GET/PATCH/DELETE /api/v1/conversations/{id}`, `GET/PUT/DELETE /api/v1/conversations/{id}/memory` | `B4` ([`CONTEXT_MANAGER_DESIGN.md`](../CONTEXT_MANAGER_DESIGN.md)) | Sidebar historial, carga de turnos desde BD, memoria editable. |
| **Archivos y Artefactos** | `POST /api/v1/files`, `GET /api/v1/files`, `GET /api/v1/files/{id}`, `GET /api/v1/files/{id}/content`, `DELETE /api/v1/files/{id}` | `B4` | Subida de adjuntos, previsualización segura, descargas, `/files`. |
| **Sesiones y Contraseña** | `GET /api/v1/auth/sessions`, `DELETE /api/v1/auth/sessions/{id}`, `POST /api/v1/auth/change-password` | `B2` | `/account` seguridad y cierre remoto de sesiones. |
| **Billing y Usage Usuario** | `GET /api/v1/billing/account`, `GET /api/v1/billing/ledger`, `GET /api/v1/billing/transactions`, `GET /api/v1/usage/summary`, `GET /api/v1/usage/events` | `B3` ([`IDENTITY_BILLING_DESIGN.md`](../IDENTITY_BILLING_DESIGN.md)) | `/billing`, `/billing/topup`, `/usage`, badge de saldo en `SidebarNav`. |
| **Admin Identity & Planes** | `GET/PATCH /api/v1/admin/users`, `POST /api/v1/admin/users/{id}/credit-adjustment`, `GET/POST/PATCH /api/v1/admin/plans` | `B2` | `/admin/users`. |
| **Admin Tarifas y Consumo** | `GET/POST/PATCH /api/v1/admin/rates`, `POST /api/v1/admin/rates/{id}/activate`, `GET /api/v1/admin/usage`, `GET /api/v1/admin/usage/export` | `B3` | `/admin/rates`, `/admin/usage`. |
| **Admin Observabilidad Histórica** | `GET /api/v1/admin/audit-logs`, `GET /api/v1/admin/routing-logs`, `GET /api/v1/tasks/{task_id}` | `B4` / `B6` | `/admin/operations`, seguimiento de tareas asíncronas media/prime. |

---

## 7. Estados Críticos de UI y Manejo de Errores

La UI debe traducir con precisión cada código HTTP/evento del gateway sin ocultar fallos reales ni fabricar respuestas:

| Escenario | Señal Backend Exacta | Comportamiento UX Requerido |
|---|---|---|
| **Streaming SSE activo** | `POST /api/v1/chat/stream` -> `event: "start"`, deltas `chat.completion.chunk`, `[DONE]` | Mostrar inmediatamente badge de modelo seleccionado desde el evento `start`, renderizar tokens incrementalmente, habilitar botón **"Detener"** (`AbortController.abort()`). Si se cancela tras recibir tokens parciales, mostrar etiqueta `"Generación detenida por el usuario"` (el backend liquida según tokens reales en `CancelScope(shield=True)`). |
| **Error dentro de stream SSE** | `event: error` con `{ error: { type, message, request_id } }` ([`_sanitize_sse_error`](../../backend/app/gateway/routes/chat.py#L105-L162)) | Cerrar lector limpiamente, conservar texto parcial si hubo alguno marcado como incompleto, mostrar `error.message` + `request_id` copiable para soporte y botón de reintento (con nuevo `Idempotency-Key` si procede). |
| **Proveedor degradado / No disponible** | `health_scope: "provider_degraded" \| "infra_degraded"` o HTTP `503 RuntimeUnavailableError` | En `/chat`, mostrar banner no intrusivo indicando qué motor está caído y sugerir `nira-auto` si existen alternativas saludables. En `/admin/system`, distinguir infraestructura core vs. proveedor de inferencia usando `health_scope`. |
| **Capacidad no soportada / Abstención Laya** | HTTP `422 CapabilityMismatchError` o `RoutingDecision.execution_supported === false` | Bloquear preventivamente en Modo Manual antes de enviar; si ocurre en servidor o en Modo Auto, mostrar `unsupported_reason` o capacidades faltantes (ej. *"Ningún modelo disponible soporta visión + herramientas simultáneamente"*). |
| **Timeout / OOM / Modelo saturado** | HTTP `504 InferenceTimeoutError` o `502` / `503` | Mostrar mensaje claro de tiempo excedido o saturación de runtime, **confirmar al usuario que en fallos sin entrega no hay cobro (`released_zero_charge` en `B3`)**, y ofrecer reintento. |
| **Saldo insuficiente (`B3`)** | HTTP `402 Payment Required` | Bloquear antes de invocar GPU (garantizado por backend); mostrar saldo disponible actual, estimado requerido si se informa y enlace directo a `/billing` / `/billing/topup`. |
| **Límite de RPM o Concurrencia (`B2`)** | HTTP `429 Too Many Requests` o `409 Execution already in progress` | Para `429`, mostrar tiempo de espera o límite de plan (`rate_limit_rpm` / `max_concurrent_requests`). Para `409` por `Idempotency-Key` en vuelo, evitar re-envíos dobles deshabilitando el botón Enviar mientras exista una petición activa. |

---

## 8. Dependencias por Bloques de Implementación

Alineado directamente con [`PRELAUNCH_IMPLEMENTATION_ROADMAP.md`](../PRELAUNCH_IMPLEMENTATION_ROADMAP.md):

| Bloque Backend | Qué Desbloquea en Frontend | Qué puede construirse YA sin esperar |
|---|---|---|
| **B1 (Alembic Gobernanza + Guarda `routable`) — `IMPLEMENTED` en rama actual** | Selector de Modo Manual estricto (`routable=true`, `usage_mode`), `/admin/models` completo con ciclo de vida (`catalogued..available`), cola onboarding vía `PATCH`, `/admin/system` movido desde `/`, `/admin/engines` con `models/health` y `router/health`, `AuthProvider` con refresh automático `401`, **Chat MVP conectado a `/chat/stream` con `nira-auto` y `RoutingExplanationDrawer`**. | Todo esto ya tiene endpoints `IMPLEMENTED` hoy. |
| **B2 (Identity Comercial: Planes, Concurrencia Redis, Admin Users)** | `/admin/users`, `/admin/plans`, estado comercial `account_status`, límites del plan en `/account`, manejo de `429` concurrencia y `ApiKeysManager` condicional por plan/plataforma. | Shell visual y contratos TypeScript tipados. |
| **B3 (Usage Metering + Billing Ledger + Rates)** | `/billing`, `/billing/topup` honesta, `/usage`, `/admin/rates`, `/admin/usage`, costo real por turno en chat y manejo de `402`. | Columnas de costo preparadas como opcionales (`billed_microcredits?: number`). |
| **B4 (Context Manager + `/conversations` + `/files`)** | Persistencia real del historial multi-turno en sidebar, `/chat/[conversationId]`, subida/reutilización de adjuntos en MinIO, `/files` y cambio de motor sin perder contexto. | Composer ya diseñado para adjuntos y `conversation_id`. |
| **B5 (Capability Matcher 3 Capas)** | Mejoras ricas en `RoutingExplanationDrawer` y matriz de benchmarks en `/admin/engines`. | `RoutingDecision` actual ya es suficiente para MVP. |
| **B6 / B8 (Motores H200 ASR/TTS/Imagen/Video + Tarifas Reales)** | Reproductores TTS/ASR, visor de generación de imagen/video async (`GET /api/v1/tasks/{id}`), tarifas reales cargadas en `/admin/rates`. | `ArtifactRenderer` modular listo para enchufar nuevos tipos MIME. |

---

## 9. Criterios de Aceptación Verificables

Para declarar terminado cada incremento de frontend (no basta compilación aislada):

1. **Calidad estática y build limpio:** `npm run lint`, `npx tsc --noEmit` y `npm run build` terminan con código de salida `0` en `frontend/`.
2. **Enrutamiento y control de acceso por rol:**
   - Usuario con `role="user"` que visita `/` o `/chat` accede al workspace de chat sin errores rojos de admin; si intenta abrir `/admin/*`, es bloqueado/redirigido y el backend responde `403`.
   - Administrador (`role="admin"`) accede a `/admin/system`, `/admin/models`, etc. con telemetría real.
3. **Resiliencia de sesión:** Tras iniciar sesión, recargar la página conserva la sesión activa y ante un JWT expirado (`401`) ejecuta exactamente un `POST /api/v1/auth/refresh` transparente; al cerrar sesión invoca `POST /api/v1/auth/logout` con el `refresh_token` almacenado.
4. **Invariantes Modo Manual vs. Auto:**
   - En Modo Manual solo aparecen modelos con `routable === true` y `usage_mode !== "auto"`; al adjuntar una modalidad incompatible (ej. imagen a modelo solo texto), la UI bloquea o advierte antes de enviar y maneja `422` sin crashear.
   - En Modo Auto (`model="nira-auto"`), la tarjeta explicativa muestra `intent`, `required_capabilities`, `selection_reason`, `runtime` y `fallback` leídos directamente de `RoutingDecision`.
5. **Integridad de API Keys y Pagos:**
   - Cuando la bandera externa deshabilita API Keys de usuario, `/account` no permite generar keys.
   - `/billing/topup` jamás renderiza formularios de tarjeta ficticios ni confirma pagos sin integración real.
6. **Honestidad de Telemetría:** Ninguna pantalla admin muestra GPUs o métricas simuladas; cuando `gpu_probe_status === "unavailable"` o un módulo backend es `PENDING`, la UI muestra explícitamente el estado `UNAVAILABLE` o `PENDING`.
7. **Verificación E2E en navegador real:** Recorrido validado con Chrome DevTools (console sin errores no controlados, Network sin 404/500 inesperados) contra el stack Docker (`nira-backend` + `nira-frontend`) tanto con usuario estándar como con administrador.
