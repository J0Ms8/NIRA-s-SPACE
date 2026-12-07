# NIRA SPACE — Diseño de Identity, Usage Metering, Billing Ledger y Frontend MVP

- **Estado actual:**
  - **Identity:** Existe base sólida (`User`, `Session`, `ApiKey`, `AuthActor`, `RateLimiter`, `AuditLog`). Faltan planes, límites de concurrencia por usuario y gestión administrativa por API.
  - **Usage Metering & Billing:** **Inexistente en código** (solo `VLLMAdapter` incluye `stream_options.include_usage` y `TokenUsage` básico en texto).
  - **Frontend Comercial:** **Inexistente** (`frontend/src/` solo tiene consola técnica admin `/` y login/keys `/auth`).
- **Principios innegociables:**
  1. Reutilizar el sistema `User`/`Session`/`ApiKey` existente; **cero segundo sistema de identidad**.
  2. Ledger **inmutable append-only** + **idempotencia estricta** + separación total entre saldo interno y confirmación de pagos externos.
  3. **Cero precios inventados:** las tarifas son entidades versionadas configurables por el administrador **después** de medir costos reales en el servidor H200.
  4. **Cero UI de pagos ficticia:** no simular formularios o webhooks conectados a Stripe/Mercado Pago antes de su integración real.

---

## 1. Extensión de Identity y Gestión de Usuarios (Sobre `User` / `ApiKey` Existente)

### Qué se reutiliza vs. qué se agrega
- **Se reutiliza sin duplicar:** `User`, `Session`, `ApiKey`, `Argon2id`, `decode_token`, `get_current_actor`, `require_scopes`, `require_admin` ([dependencies.py](../backend/app/gateway/auth/dependencies.py)) y `AuditLog`.
- **Extensiones propuestas en BD:**
  1. En `users`: añadir `display_name`, `account_status` (`active | pending_verification | suspended | deleted`, sincronizado con `is_active`), `plan_id` (FK -> `plans.id`), `billing_currency` (`MXN | USD` o unidad interna `CREDITS`), `timezone`.
  2. Nueva tabla `plans`:
     - `id` (`free`, `starter`, `pro`, `enterprise`), `name`, `is_active`, `rate_limit_rpm`, `max_concurrent_requests`, `max_concurrent_media_jobs`, `daily_spend_cap_microcredits`, `monthly_spend_cap_microcredits`, `allowed_model_tiers` (`list[str]`), `initial_bonus_microcredits`, `features` JSONB.
  3. **Semáforo de concurrencia por usuario/plan en Redis:** clave `nira:conc:user:{user_id}` y `nira:conc:media:{user_id}` con TTL de seguridad y liberación garantizada en `finally`, devolviendo `429 Too Many Requests` / `409` si excede el límite del plan.
  4. **Corrección Scope JWT vs API Keys:** mantener `require_scopes` pero evaluar en API keys un listado permitido restringido por plan (ej. impedir que un usuario estándar con API key `["*"]` acceda a rutas admin — hoy `require_admin` ya valida `actor.role == "admin"`, lo cual debe preservarse).
  5. **Endpoints Administrativos nuevos (`/api/v1/admin/*`, `require_admin`):**
     - `GET/PATCH /api/v1/admin/users` (buscar, filtrar, suspender/reactivar, cambiar `plan_id` o `role`, todo con `AuditLog`).
     - `GET/POST/PATCH /api/v1/admin/plans` (gestionar límites de planes).

---

## 2. Usage Metering Independiente (`UsageEvent`)

Cada ejecución real contra un motor (LLM, imagen, audio, video, embedding, rerank o tool) genera un registro en **`usage_events`**, **independiente de `conversation_id`** (`conversation_id` es nullable para llamadas stateless API, RAG batch o resúmenes del sistema).

### Esquema `usage_events`
- **Identificadores y trazabilidad:**
  - `id` (`UUID` PK)
  - `user_id` (`UUID NOT NULL`, indexado)
  - `api_key_id` (`UUID | None`)
  - `conversation_id` (`UUID | None` FK -> `conversations.id`, `SET NULL`)
  - `request_id` (`String(64)` del middleware actual)
  - `execution_id` (`UUID NOT NULL`, único por ejecución real de motor)
  - `idempotency_key` (`String(128)` cliente/interno, índice único `(user_id, idempotency_key)` para prevenir duplicados)
  - `model_id` (`String(128)`), `engine_id` (`String(64)`), `operation_type` (`llm_chat | llm_completion | vision_analysis | video_understanding | image_generation | video_generation | asr | tts | embedding | rerank | tool_execution`)
- **Métricas reales por modalidad (`metrics_payload` JSONB tipado + columnas resumidas):**
  - **LLM / VLM:** `input_tokens` *(incluye todo el `ContextPackage` enviado)*, `cached_input_tokens`, `output_tokens`, `reasoning_tokens`, `total_tokens`, `ttft_ms`, `duration_ms`, `usage_source` (`measured | estimated`).
  - **Imagen:** `image_count`, `width`, `height`, `steps`, `execution_seconds`, `seed_image_used`.
  - **Audio (ASR / TTS):** `audio_duration_seconds`, `input_characters` (TTS), `output_characters` (ASR), `streaming_mode`.
  - **Video (Generación / Comprensión):** `duration_seconds`, `width`, `height`, `fps`, `frames_processed`, `generation_steps`, `engine_preset`.
  - **Embeddings / Reranking:** `input_tokens`, `chunks_count` (embeddings), `documents_ranked` + `query_count` (reranking).
  - **Herramientas (Web/Docs/Sandbox):** `tool_name`, `invocations_count`, `cpu_seconds`, `output_bytes`.
- **Facturación vinculada:**
  - `rate_card_version_id` (`UUID | None` FK -> `rate_card_versions.id`)
  - `estimated_amount_microcredits` (`BigInteger`)
  - `billed_amount_microcredits` (`BigInteger`) — uso de enteros `1 credit = 1,000,000 microcredits` (evita errores de punto flotante `float`).
  - `settlement_status` (`reserved | settled | released_zero_charge | refunded | failed_unsettled`)
  - `execution_status` (`success | partial_client_cancelled | timeout | internal_error`)
  - `created_at`, `settled_at`.

### Regla Explícita sobre Contexto vs. Resultados Previos
- **Contexto enviado:** si `ContextPackage` inyecta 3,000 tokens de historial + resumen + fragmentos RAG al LLM, esos 3,000 tokens consumen cómputo GPU real en el prefill del LLM y **sí se miden en `input_tokens`** del nuevo `UsageEvent`.
- **Resultados previos referenciados:** si la conversación ya contiene una transcripción ASR o un OCR previo, el Context Manager entrega el texto guardado sin re-ejecutar el motor ASR/OCR, por lo que **no se crea un nuevo `UsageEvent` ASR/OCR ni se recobra la operación pasada**.

---

## 3. Billing Ledger Inmutable, Tarifas Versionadas y Flujo Financiero de 6 Pasos

### 3.1 Tablas Financieras
1. **`billing_accounts`:** `user_id` PK/FK, `available_balance_microcredits` (`BigInteger >= 0`), `reserved_balance_microcredits` (`BigInteger >= 0`), `lifetime_credited`, `lifetime_spent`, `updated_at` (protegida con `SELECT ... FOR UPDATE` o incremento atómico SQL `WHERE available_balance >= :amount`).
2. **`rate_card_versions`:**
   - `id` UUID PK, `version_tag` (`String(64)` único), `status` (`draft | active | retired`), `effective_from`, `effective_until`, `rules` JSONB (reglas unitarias por `model_id` / `engine_id` / `operation_type` / métrica: ej. por 1M `input_tokens`, `cached_input_tokens`, `output_tokens`, por imagen según resolución, por segundo de audio/video).
   - **Nota:** se crean las columnas y el editor administrativo **sin valores comerciales fijos inventados**; los precios reales se cargan tras medir costos GPU/energía/latencia en los H200.
   - Toda operación queda congelada contra el `rate_card_version_id` vigente al momento de la reserva (si cambia la tarifa mientras corre una tarea larga, la ejecución usa la versión con la que reservó).
3. **`credit_reservations`:** `id` (`reservation_id`), `user_id`, `execution_id` (único), `idempotency_key`, `rate_card_version_id`, `reserved_amount_microcredits`, `settled_amount_microcredits`, `status` (`active | settled | released | expired`), `expires_at`, `created_at`, `closed_at`.
4. **`ledger_entries` (INMUTABLE — solo `INSERT`, nunca `UPDATE` ni `DELETE`):**
   - `id` UUID PK, `user_id`, `account_id`, `entry_type` (`topup | plan_grant | reservation_hold | charge_settlement | reservation_release | refund | admin_adjustment`), `delta_available_microcredits` (`BigInteger`), `delta_reserved_microcredits` (`BigInteger`), `balance_after_available`, `balance_after_reserved`, `reference_type` (`usage_event | payment_transaction | admin_action`), `reference_id`, `idempotency_key` (`UNIQUE` por `(account_id, entry_type, idempotency_key)`), `actor_admin_id`, `reason`, `created_at`.
   - Correcciones y reembolsos se registran siempre como nuevos asientos compensatorios (`refund` / `admin_adjustment`), nunca editando filas históricas.
5. **`payment_transactions` (Separada del Ledger Interno):**
   - Registra el ciclo externo (`provider`, `external_payment_id`, `checkout_session_id`, `status`: `initiated | pending | webhook_verified | failed | refunded`, `currency`, `amount_fiat_minor_units`, `credited_microcredits`, `raw_webhook_verified_at`).
   - Solo cuando el pago externo alcanza confirmación verificada e idempotente (`webhook_verified`), un servicio transaccional inserta **una sola vez** el asiento `topup` en `ledger_entries`.

### 3.2 Flujo Financiero de 6 Pasos y Manejo de Fallos

```
[1. Estimación] ──> [2. Reserva de Saldo] ──> [3. Ejecución Motor] ──> [4. Medición Real] ──> [5. Liquidación] ──> [6. Liberación Sobrante]
```

1. **Estimación:** Con base en `ContextPackage.estimated_input_tokens`, `max_tokens` (o tope por defecto), resolución/duración solicitada y `rate_card_version` activa, se calcula `estimated_amount`. *(Si la tarifa aún está en modo "costo 0 / pruebas internas", `estimated_amount = 0` pero igual registra trazabilidad completa).*
2. **Reserva (`Hold`):** En transacción PostgreSQL atómica (`BEGIN` + `UPDATE billing_accounts SET available = available - est, reserved = reserved + est WHERE user_id = :u AND available >= :est`), crea `credit_reservations(status="active")` y asiento `reservation_hold` en `ledger_entries`. Si saldo insuficiente → **`HTTP 402 Payment Required`** (o `403` según contrato API) **antes de invocar ningún motor GPU**.
3. **Ejecución:** Se despacha al motor con `execution_id`.
4. **Medición Real:** Al finalizar, el adaptador retorna métricas reales (`TokenUsage` con `prompt/completion/cached/reasoning` o duración/resolución/unidades reales). Si un stream no reporta `usage` por limitación del runtime, usar conteo aproximado etiquetado `usage_source="estimated"` con regla explícita en tarifa.
5. **Liquidación:**
   - **Éxito normal:** calcula `actual_amount = min(costo_real, reserved_amount)` (o sobrecosto controlado si aplica regla de plan; recomendado acotar `max_tokens` al saldo reservado). Inserta `UsageEvent(settled)`, inserta asiento `charge_settlement` (`-actual` de `reserved`).
   - **Cancelación voluntaria del cliente en SSE tras recibir tokens parciales:** política configurable explícita; si entregó tokens útiles antes de cortar, liquidar solo tokens efectivamente generados (`partial_client_cancelled`); si se canceló antes del primer token (`0` output entregado), **cargo 0**.
   - **Error interno, modelo caído, OOM o timeout antes de entregar resultado facturable:** **`actual_amount = 0`**, `settlement_status = "released_zero_charge"`, liberación del 100 % de la reserva sin cargo indebido.
6. **Liberación del sobrante:** En el mismo `COMMIT` de liquidación, `unused = reserved_amount - actual_amount` vuelve de `reserved_balance` a `available_balance` con asiento `reservation_release` y `credit_reservations.status = "settled"`. Un job periódico libera reservas huérfanas con `expires_at < now()` si un worker muriera abruptamente.

### 3.3 Interfaz Independiente `PaymentProvider` (Sin Integración Live Todavía)
```python
class PaymentProvider(ABC):
    @abstractmethod
    def provider_name(self) -> str: ...
    @abstractmethod
    async def create_checkout(self, req: CheckoutRequest) -> CheckoutSession: ...
    @abstractmethod
    async def verify_webhook(self, headers: Mapping[str, str], raw_body: bytes) -> VerifiedPaymentEvent: ...
    @abstractmethod
    async def fetch_payment_status(self, external_payment_id: str) -> PaymentStatusResult: ...
```
- Permitirá enchufar `StripeProvider` y `MercadoPagoProvider` sin tocar `BillingLedgerService` ni `UsageMeteringService`.

---

## 4. Flujo Global de Integración (Punto Exacto de Reserva, Ejecución y Liquidación)

```
API Gateway (request_id + Idempotency-Key)
  └─> Identity (JWT/API Key + User + Plan + RateLimit RPM + Concurrency Lock Redis)
        └─> Context Manager (cargar conversación/resumen/memoria/artefactos -> ContextPackage)
              └─> Laya / DecisionService (emitir RequestRequirements + fallback determinista)
                    └─> Capability Matcher (filtrar downloaded+validated+available+VRAM -> candidatos)
                          └─> Model Router (selección final + RoutingLog)
                                └─> [COMMIT PRE-EJECUCIÓN: RoutingLog + CreditReservation Hold]
                                      └─> Engine(s) (1..K pasos: ej. ASR -> VLM -> LLM)
                                            └─> [SHIELDED POST-EJECUCIÓN: Context Persist + UsageEvent(s) + Billing Ledger Settle/Release + AuditLog + Release Redis Concurrency]
                                                  └─> Respuesta / SSE [DONE]
```

**Puntos críticos transaccionales:**
- **Si `Idempotency-Key` ya fue procesado:**
  - Si terminó exitosamente: devolver resultado/estado cacheado o error de conflicto sin re-ejecutar GPU ni duplicar reserva.
  - Si sigue en curso: responder `409 Conflict` (`Execution already in progress`).
- **Reserva SIEMPRE después de elegir modelo/parámetros y ANTES de llamar al motor:** así el costo estimado corresponde exactamente al modelo elegido (evitando reservar con tarifa de un modelo barato y ejecutar un modelo caro) y bloquea ejecución si falta saldo.
- **Liquidación y Context Persist en `CancelScope(shield=True)`** (reutilizando exactamente el patrón blindado que ya probamos en [inference_service.py](../backend/app/core/inference_service.py)): una desconexión TCP del cliente nunca debe dejar una reserva colgada para siempre ni perder el `UsageEvent` o `AuditLog`.

---

## 5. Especificación del Frontend Comercial MVP (Next.js)

### Navegación y Pantallas Requeridas

| Ruta Next.js | Audiencia | Estado Actual | Alcance Requerido para MVP Comercial |
|---|---|---|---|
| `/auth` | Pública | Existe (básico) | Mejorar con almacenamiento seguro de `refresh_token`, auto-refresh de JWT al recibir `401`, mensajes claros por `account_status`. |
| `/` y `/chat` | Usuario | `/` es solo Admin | Mover consola técnica a `/admin/system`; convertir `/` o `/chat` en **Panel Principal de Conversaciones** (lista historial, nueva conversación, selector `AUTO` / modelos `routable=true`, upload de archivos `/api/v1/files`, streaming SSE, badge de modelo usado y costo/tokens del turno). |
| `/account` | Usuario | No existe | Perfil (`email`, `display_name`, `account_status`), plan actual y sus límites (RPM, concurrencia, tope diario/mensual), cambio de contraseña y gestión de API Keys movida/enlazada limpiamente. |
| `/billing` | Usuario | No existe | Saldo disponible, saldo actualmente reservado, historial inmutable de movimientos de crédito (`ledger_entries`), historial de recargas. |
| `/billing/topup` | Usuario | No existe | **Vista honesta sin pasarela ficticia:** muestra planes disponibles, saldo actual e instrucciones de recarga administrativa / estado `"Integración con Mercado Pago y Stripe pendiente — solicitar recarga asistida"`. **Prohibido renderizar formularios de tarjeta falsos.** |
| `/usage` | Usuario | No existe | Historial de consumo (`usage_events` agregados por día/modelo/modalidad) e **Historial de Operaciones** (`request_id`, `execution_id`, modelo, motor, métricas reales, tarifa aplicada, importe, estado `settled/released`). |
| `/admin/system` | Admin | Existe en `/` | Mover aquí la telemetría actual GPU/servicios/colas (`SystemConsolePage`). |
| `/admin/users` | Admin | No existe | Listado de usuarios, cambio de rol/estado/plan, ajuste auditable de saldo o recarga manual (`reason` obligatorio -> `AuditLog` + `ledger_entries`). |
| `/admin/rates` | Admin | No existe | Gestión de `rate_card_versions` (crear borrador, definir métricas por modelo/modalidad tras medir H200, activar versión). |
| `/admin/usage` | Admin | No existe | Reportes globales de consumo, ingresos/créditos liquidados por modelo, tasa de errores/cancelaciones sin cobro y exportación CSV. |

---

## 6. Pruebas de Aceptación Obligatorias del Subsistema

1. **Sin saldo suficiente:** solicitud recibe `402` y el motor de inferencia **no recibe ninguna llamada** (`0` tokens consumidos).
2. **Idempotencia:** dos `POST /chat/completions` concurrentes o repetidos con el mismo `Idempotency-Key` producen **a lo sumo 1** reserva y **1** cargo en `ledger_entries`.
3. **Fallo / Timeout del motor:** la reserva regresa al 100 % a `available_balance` (`delta = 0` neto) y `usage_events.settlement_status == "released_zero_charge"`.
4. **Cancelación SSE antes del primer token vs. mitad de stream:** sin tokens útiles entregados → cargo `0`; con tokens entregados → liquida solo tokens reales emitidos y libera el resto de la reserva.
5. **Conversación multi-motor en secuencia:** una petición que encadene p.ej. ASR + LLM crea dos `UsageEvent` distintos ligados al mismo `request_id` pero con su `execution_id`, `model_id`, `engine_id` y métricas propias.
6. **Contabilidad exacta:** para cualquier cuenta de prueba, `available_balance + reserved_balance == SUM(ledger_entries.delta_available + delta_reserved)` tras decenas de operaciones concurrentes sobre PostgreSQL real.
