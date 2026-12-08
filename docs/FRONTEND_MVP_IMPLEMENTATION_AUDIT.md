# NIRA SPACE — Auditoría de Implementación Frontend MVP (Wave 2b)

- **Rama:** `feature/post-b1-platform-integration`
- **Alcance:** Implementación completa del Frontend MVP en `frontend/` sobre Next.js `15.2.4`, React `19.0.0`, TypeScript `5` (`strict: true`) y Tailwind CSS v4, con paridad contractual 1:1 frente a los bloques backend B1, B2 y B3 aterrizados en `backend/`.

---

## 1. Arquitectura de Autenticación, Sesión y Navegación

### 1.1 Persistencia de Sesión y Refresh Automático (`401` Single-Flight)
- **[`frontend/src/context/AuthContext.tsx`](../frontend/src/context/AuthContext.tsx):**
  - Reemplaza el uso anterior de `sessionStorage` por persistencia dual en `localStorage` para `nira_access_token` y `nira_refresh_token`, evitando la pérdida del `refresh_token` al recargar la página.
  - Expone `AuthProvider`, `useAuth()` (`user`, `accessToken`, `refreshToken`, `isAuthenticated`, `isAdmin`, `loading`, `login`, `register`, `logout`, `refreshAuth`), además de los guards `<RequireAuth>` y `<RequireAdmin>`.
- **[`frontend/src/lib/api.ts`](../frontend/src/lib/api.ts):**
  - Implementa `refreshAuthSingleFlight()`: ante un `401` en cualquier petición autenticada (incluidas descargas blob de archivos y apertura de streams SSE), ejecuta exactamente una llamada concurrente a `POST /api/v1/auth/refresh`, persiste el nuevo `access_token` y el `refresh_token` rotado, notifica al `AuthProvider` y reintenta la petición original. Si el refresh falla o está revocado, limpia credenciales y emite expiración de sesión.

### 1.2 Navegación y RBAC en UI
- **[`frontend/src/components/SidebarNav.tsx`](../frontend/src/components/SidebarNav.tsx) y [`frontend/src/components/AppShell.tsx`](../frontend/src/components/AppShell.tsx):**
  - Navegación de producto: **Chat** (`/chat` y `/`), **Files & Artifacts** (`/files`), **Technical Usage** (`/usage`) y **Account** (`/account`).
  - La sección **Admin Console** (`/admin/system`, `/admin/models`, `/admin/users`, `/admin/operations`) se renderiza **únicamente** cuando `isAdmin === true` (`user.role === "admin"`).
  - La consola de infraestructura técnica que antes ocupaba `/` fue reubicada en `/admin/system`, dejando `/` y `/chat` como el workspace principal de chat autenticado.

---

## 2. Rutas y Páginas Construidas

| Ruta | Guard | Archivo | Capacidades Implementadas |
|---|---|---|---|
| `/auth` | Pública (redirige a `/` si autenticado) | [`frontend/src/app/auth/page.tsx`](../frontend/src/app/auth/page.tsx) | Login (`POST /api/v1/auth/login`) y Register (`POST /api/v1/auth/register`) integrados con `AuthProvider`, manejo explícito de errores `401`/`403`/`409`/`429`. |
| `/` y `/chat` | `<RequireAuth>` | [`frontend/src/app/page.tsx`](../frontend/src/app/page.tsx), [`frontend/src/app/chat/page.tsx`](../frontend/src/app/chat/page.tsx), [`frontend/src/components/chat/ChatWorkspace.tsx`](../frontend/src/components/chat/ChatWorkspace.tsx) | Sidebar izquierdo de conversaciones (`POST/GET/PATCH/DELETE /api/v1/conversations`), carga de mensajes (`GET /api/v1/conversations/{id}/messages`) + visor de `summary_text` y `structured_memory`, toggle Auto (`nira-auto`) / Manual, previsualización de ruta (`POST /api/v1/router/preview`), subida y adjunto de archivos del vault (`POST/GET /api/v1/files`), streaming SSE con `AbortController` e `Idempotency-Key`, badges de artefactos multimodales con descarga autenticada y pie de métricas/correlación por turno. |
| `/account` | `<RequireAuth>` | [`frontend/src/app/account/page.tsx`](../frontend/src/app/account/page.tsx) | Perfil (`email`, `role`, `external_user_id`, `scopes`, `is_active`, `created_at` desde `GET /api/v1/auth/me`), tabla de sesiones activas (`GET /api/v1/auth/sessions`) con revocación remota (`DELETE /api/v1/auth/sessions/{id}`) y cierre de sesión actual (`POST /api/v1/auth/logout`), y gestión de API Keys (`GET/POST/DELETE /api/v1/auth/api-keys`) con selector de scopes no privilegiados para usuarios estándar y visualización única (`shown once`) del secreto plano. |
| `/files` | `<RequireAuth>` | [`frontend/src/app/files/page.tsx`](../frontend/src/app/files/page.tsx) | Bóveda de archivos y artefactos (`GET /api/v1/files?include_deleted=...`), formulario de subida multipart (`POST /api/v1/files` con `conversation_id` y `artifact_type`), descarga autenticada mediante fetch de `Blob` (`GET /api/v1/files/{id}/download`) sin exponer tokens en URL, badges de `artifact_type`, `retention_policy`, `retention_source`, `expires_at`, estado `soft-deleted`, y acciones **Soft Delete** (`DELETE /api/v1/files/{id}`) y **Restore** (`POST /api/v1/files/{id}/restore`). |
| `/usage` | `<RequireAuth>` | [`frontend/src/app/usage/page.tsx`](../frontend/src/app/usage/page.tsx) | Resumen técnico (`GET /api/v1/usage/summary`) con `total_operations`, `completed_operations`, `failed_operations`, `cancelled_operations`, `prompt_tokens`, `completion_tokens`, `total_tokens`, `cached_tokens`, `reasoning_tokens`, `media_totals`, `by_measurement_quality` y tabla `by_model`, más historial paginado (`GET /api/v1/usage/operations`) con `token_usage`, `media_usage`, `artifact_ids`, `measurement_quality`, `execution_id` y `external_operation_id`. |
| `/admin/system` | `<RequireAdmin>` | [`frontend/src/app/admin/system/page.tsx`](../frontend/src/app/admin/system/page.tsx) | Telemetría en vivo de infraestructura (`GET /api/v1/system/health`), GPUs (`nvidia-smi` / `gpu_probe_status`), servicios auxiliares, colas Redis y estado de salud de `Laya` (`GET /api/v1/router/health`) y runtimes (`GET /api/v1/models/health`). |
| `/admin/models` | `<RequireAdmin>` | [`frontend/src/app/admin/models/page.tsx`](../frontend/src/app/admin/models/page.tsx) | Matriz de gobernanza completa sobre `GET /api/v1/models`: `routable`, explicación de motivos de bloqueo cuando `routable === false`, `usage_mode`, `download_status`, `validation_status`, `availability_status`, `health_status`, botón de health check de runtimes (`?refresh_health=true` + `/api/v1/models/health`), toggle `enabled` y editor de ciclo de vida/modo vía `PATCH /api/v1/models/{model_id}`. |
| `/admin/users` | `<RequireAdmin>` | [`frontend/src/app/admin/users/page.tsx`](../frontend/src/app/admin/users/page.tsx) | Listado de usuarios (`GET /api/v1/admin/users`) y controles auditados (`PATCH /api/v1/admin/users/{user_id}`) para `role` (`"user" | "admin"`), `is_active` y mapeo de `external_user_id`. |
| `/admin/operations` | `<RequireAdmin>` | [`frontend/src/app/admin/operations/page.tsx`](../frontend/src/app/admin/operations/page.tsx) | Monitor global de operaciones y outbox (`GET /api/v1/admin/operations`), tarjetas de `outbox_counts` (`pending`, `delivered`, `failed`, `dead_letter`) y `gateway_health`, botón **Flush Outbox** (`POST /api/v1/admin/operations/outbox/flush`), cola `outbox_items`, y editor/creación de políticas de retención (`GET/PUT /api/v1/admin/retention-policies`). |

---

## 3. Alineaciones de Contrato B2/B3 Verificadas y Corregidas

Durante la inspección 1:1 contra los archivos aterrizados en `backend/app/gateway/routes/*.py`, `backend/app/gateway/auth/schemas.py` y `backend/app/inference/schemas.py`, se corrigieron los siguientes desajustes en `frontend/src/`:

1. **`GET /api/v1/usage/summary` (`usage.py`):**
   - Alineado el contrato en [`types/api.ts`](../frontend/src/types/api.ts) y [`usage/page.tsx`](../frontend/src/app/usage/page.tsx) a los campos reales `total_operations`, `completed_operations`, `failed_operations`, `cancelled_operations`, `prompt_tokens`, `completion_tokens`, `total_tokens`, `cached_tokens`, `reasoning_tokens`, `media_totals`, `by_model` (diccionario indexado por `model_id`) y `by_measurement_quality`.
2. **`GET /api/v1/usage/operations` (`usage.py`):**
   - Corregido el tipo de retorno de `niraApi.getUsageOperations()` de arreglo plano a `OperationUsageListResponse` (`{ items, total, limit, offset }`), usando `token_usage`, `media_usage`, `artifact_ids`, `latency_ms`, `measurement_quality`, `execution_id` y `external_operation_id`.
3. **`GET /api/v1/admin/operations` y `POST /api/v1/admin/operations/outbox/flush` (`usage.py`):**
   - Alineado `AdminOperationsResponse` a `{ operations, outbox_items, outbox_counts, gateway_health }` y `OutboxFlushResponse` a `{ processed, delivered, failed, dead_letter, gateway_health }`, mostrando la tabla de `outbox_items` y el estado del gateway externo en `/admin/operations`.
4. **`GET/PUT /api/v1/admin/retention-policies` (`files.py`):**
   - Alineado al esquema real `RetentionPolicyResponse` / `RetentionPolicyUpsertItem` (`scope_type`, `scope_value`, `policy_name`, `ttl_days`, `soft_delete_grace_days`, `auto_purge`, `is_active`, `artifact_type`, `retention_days`).
   - En `/admin/operations`, al editar los días de retención se sincronizan tanto `ttl_days` como `retention_days` porque `_normalize_policy_item` en backend prioriza `ttl_days` cuando está presente en el payload. Se añadió también formulario de alta/upsert por `scope_type` y `scope_value`.
5. **Conversaciones, Mensajes y SSE (`conversations.py`, `chat.py`, `inference/schemas.py`):**
   - Normalización case-insensitive de `Conversation.default_mode` (`"AUTO"` / `"auto"` / `"MANUAL"` / `"manual"`).
   - Alineación de `SseStartEvent` y `SseChunkPayload` con `artifact_ids`, `message_id`, `measurement_quality`, `external_operation_id`, `context_meta` y `metrics` (incluyendo `cached_tokens` y `reasoning_tokens`).
   - Alineación de `ConversationMessageResponse` (`model_used_id`, `routing_decision`, `token_usage`, `latency_ms`, `execution_id`, `artifact_ids`, `artifacts`, `context_meta`).
6. **Scopes y Sesiones en `/account` (`auth.py`, `dependencies.py`):**
   - Actualizado el selector de scopes estándar en `/account` con los scopes reales del usuario (`chat:invoke`, `models:read`, `conversations:read`, `conversations:write`, `files:read`, `files:write`, `usage:read`, `account:read`, `account:write`, `auth:keys`) y removido el campo ficticio `is_current` que no emite `SessionSummaryResponse`.
7. **Tipado estricto en `/admin/users` (`admin_users.py`):**
   - Alineado `AdminUserUpdateRequest.role` al literal `"user" | "admin"` tanto en `types/api.ts` como en `admin/users/page.tsx`.

---

## 4. Filtrado Estricto de Modelos (Manual vs. Auto)

- **Modo Manual ([`frontend/src/lib/model-utils.ts`](../frontend/src/lib/model-utils.ts)):**
  - `isManualSelectableModel(model)` aplica el filtro estricto:
    - `model.routable === true`, **y**
    - `getResolvedUsageMode(model) === "both" || getResolvedUsageMode(model) === "manual"` (evaluando `model.usage_mode` y `model.inference_config.usage_mode` / `allow_auto` / `allow_manual` de forma idéntica a `get_model_usage_mode()` en backend).
  - Ningún modelo no enrutable (`routable === false`) o exclusivo de Auto (`usage_mode === "auto"`) aparece en el selector manual del workspace de chat.
- **Modo Auto (`nira-auto`) ([`frontend/src/components/chat/RoutingDecisionPanel.tsx`](../frontend/src/components/chat/RoutingDecisionPanel.tsx)):**
  - Envía `model: "nira-auto"`, soporta previsualización (`POST /api/v1/router/preview`) y renderiza el badge + panel explicativo leyendo directamente `RoutingDecision` (`selected_model`, `runtime`, `intent`, `complexity`, `selection_reason`, `required_capabilities`, `classification_method`, `decision_engine`, `decision_latency_ms`, `decision_latency_source` y `fallback`).

---

## 5. Política Anti-Ficción y Ausencia de Billing Comercial

Se confirma explícitamente que en toda la implementación de `frontend/src/`:
- **No existen** saldos de créditos, balances, tarifas comerciales, precios por token/imagen/segundo, planes de pago, recargas (`topup`) ni métricas inventadas o simuladas.
- Todas las vistas de consumo (`/usage`, pie de mensaje en `/chat` y consola `/admin/operations`) muestran **exclusivamente** unidades técnicas reales emitidas por el backend (`operations`, `prompt_tokens`, `completion_tokens`, `total_tokens`, `cached_tokens`, `reasoning_tokens`, `media_usage`/`media_totals`, `measurement_quality`, `execution_id` y `external_operation_id`).

---

## 6. Verificación Estática y Build (`frontend/`)

Comandos ejecutados después de la última edición en `frontend/src/`:

```text
=== LINT ===

> nira-space-frontend@0.1.0 lint
> eslint .

=== TSC ===
=== BUILD ===

> nira-space-frontend@0.1.0 build
> next build

   ▲ Next.js 15.2.4

   Creating an optimized production build ...
 ✓ Compiled successfully
   Linting and checking validity of types ...
   Collecting page data ...
   Generating static pages (0/13) ...
   Generating static pages (3/13) 
   Generating static pages (6/13) 
   Generating static pages (9/13) 
 ✓ Generating static pages (13/13)
   Finalizing page optimization ...
   Collecting build traces ...

Route (app)                                 Size  First Load JS
┌ ○ /                                      279 B         116 kB
├ ○ /_not-found                            977 B         102 kB
├ ○ /account                             3.33 kB         112 kB
├ ○ /admin/models                        3.01 kB         111 kB
├ ○ /admin/operations                    3.58 kB         112 kB
├ ○ /admin/system                        2.64 kB         111 kB
├ ○ /admin/users                         1.96 kB         110 kB
├ ○ /auth                                 1.5 kB         110 kB
├ ○ /chat                                  279 B         116 kB
├ ○ /files                               2.73 kB         111 kB
└ ○ /usage                               2.55 kB         111 kB
+ First Load JS shared by all             101 kB
  ├ chunks/4bd1b696-68c34f2871d0bc5d.js  53.2 kB
  ├ chunks/684-d6173668495c9663.js       45.3 kB
  └ other shared chunks (total)          1.98 kB


○  (Static)  prerendered as static content

=== EXIT_CODES: lint=0 tsc=0 build=0 ===
```
