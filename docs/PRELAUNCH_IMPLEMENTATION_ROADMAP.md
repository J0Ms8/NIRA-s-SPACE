# NIRA SPACE — Roadmap de Implementación Pre-Lanzamiento (Objetivo 7 Días)

Este roadmap organiza el trabajo faltante identificado en [PRELAUNCH_ARCHITECTURE_AUDIT.md](PRELAUNCH_ARCHITECTURE_AUDIT.md) en **bloques pequeños, verificables e independientes**, respetando la arquitectura existente y optimizando la viabilidad real de un primer lanzamiento comercial en **7 días**.

---

## 1. Mapa de Dependencias entre Bloques

```mermaid
flowchart TD
    B0["B0: Bloqueantes H200 Hardware y Catalogo (P0-3, P1-1)"]
    B1["B1: Migracion Alembic Base (Modelos + Contexto + Identity + Billing)"]
    B2["B2: Identity Comercial (Plans, Concurrencia Redis, Admin Users)"]
    B3["B3: Usage Metering + Ledger Inmutable + Idempotencia (P0-1)"]
    B4["B4: Context Manager + API Conversaciones y Archivos MinIO (P0-2)"]
    B5["B5: Capability Registry + Laya Requirements + Matcher en Shadow Mode"]
    B6["B6: Orquestacion Global + Motores H200 Prioritarios (vLLM, ASR, TTS, RAG)"]
    B7["B7: Frontend Comercial MVP + Panel Admin (P0-4)"]
    B8["B8: Despliegue Live H200 + Medicion Costos -> Tarifas -> Gate E2E Real"]
    P2M["Post-Lanzamiento Dia 8+: Scheduler GPU Leases Wan2.2 + Webhooks Stripe/MercadoPago"]

    B0 --> B1
    B1 --> B2
    B1 --> B3
    B1 --> B4
    B1 --> B5
    B2 --> B3
    B2 --> B4
    B3 --> B6
    B4 --> B6
    B5 --> B6
    B2 --> B7
    B3 --> B7
    B4 --> B7
    B6 --> B8
    B7 --> B8
    B8 --> P2M
```

---

## 2. Diagrama de Secuencia: Solicitud Multimodal Multi-Motor con Conservación de Contexto

Escenario ilustrativo dentro de una **misma conversación**: en el turno `T`, el usuario sube un archivo de audio (nota de voz en español) y pregunta *"¿Qué pide el cliente en este audio y qué me sugieres responder según nuestra política previa?"*, donde ya existía contexto textual previo.

```mermaid
sequenceDiagram
    autonumber
    participant U as Usuario / Next.js
    participant GW as API Gateway + RateLimit
    participant ID as Identity + Concurrency Redis
    participant CM as Context Manager (PG + MinIO)
    participant LY as Laya Decision Engine
    participant MT as Capability Matcher + Router
    participant BL as Usage Metering + Billing Ledger
    participant ASR as Audio Engine (Qwen3-ASR)
    participant LLM as Language Engine (vLLM Qwen3.6)

    U->>GW: POST /api/v1/chat/stream (Idempotency-Key, conversation_id, artifact_id)
    GW->>ID: Valida JWT/API Key, user.account_status, Plan RPM y acquire Redis concurrency lock
    ID-->>GW: AuthActor + PlanLimits OK
    GW->>CM: build_context_package(user_id, conversation_id, artifact_id)
    CM->>CM: Verifica ownership SQL (404 si ajeno), carga summary + memory + turnos + metadata FileRecord
    CM-->>GW: ContextPackage (incluye ref audio + historial previo)

    GW->>LY: Evaluar peticion + ContextSummary (fallback determinista si timeout)
    LY-->>GW: RequestRequirements (paso 1 ASR + paso 2 Reasoning/Spanish LLM)
    GW->>MT: Filtrar downloaded+validated+available+VRAM y puntuar candidatos
    MT-->>GW: MatchResult (ASR: qwen3-asr-1-7b, LLM: qwen3-6-35b-a3b-fp8) + RoutingLog

    GW->>BL: reserve_credits(execution_id_asr + execution_id_llm, est_microcredits, active_rate_card)
    alt Saldo insuficiente
        BL-->>U: HTTP 402 Payment Required (0 ejecuciones GPU)
    else Reserva confirmada en PG
        BL-->>GW: Reservation Hold OK

        GW->>ASR: Transcribir artifact_id (lee audio desde MinIO users/user_id/...)
        ASR-->>GW: Transcripcion verificada + metricas reales (audio_seconds)
        GW->>CM: Guardar transcript en FileRecord + message_artifacts (no se vuelve a cobrar en turnos futuros)
        GW->>BL: settle(execution_id_asr, UsageEvent audio_seconds)

        GW->>CM: Proyectar ContextPackage enriquecido con transcripcion ASR para LLM
        CM-->>GW: Prompt token-budgeted + estimated_input_tokens
        GW->>LLM: chat_stream(ContextPackage, include_usage=True)
        loop SSE Deltas
            LLM-->>U: SSE chunk delta
        end
        LLM-->>GW: Usage final real (prompt/completion/cached/reasoning tokens)

        Note over GW,BL: Post-ejecucion bajo CancelScope(shield=True)
        GW->>CM: Persistir turno usuario + respuesta assistant (model_id, engine_id, execution_id_llm)
        GW->>BL: settle(execution_id_llm, UsageEvent LLM tokens) + release sobrante de reserva
        GW->>ID: Release Redis concurrency lock + AuditLog
        GW-->>U: data: [DONE]
    end
```

---

## 3. Plan Operativo de 7 Días (Bloques Pequeños y Verificables)

### Día 1 — Cimientos de Esquema y Bloqueantes P1 del Catálogo
- **Bloque 1A (P0-3 / P1-1):** Migración Alembic `0005` unificada añadiendo:
  - Columnas de gobernanza y métricas en `models` (`context_window` nullable, 14 campos de catálogo, `model_capability_assessments`).
  - Tablas de contexto (`projects`, `conversation_summaries`, `memory_items`, `message_artifacts`, extensión `messages`/`conversations`/`files`).
  - Tablas de Identity/Billing (`plans`, columnas `users`, `billing_accounts`, `rate_card_versions`, `credit_reservations`, `ledger_entries`, `usage_events`, `payment_transactions`).
- **Bloque 1B (Guarda crítica `routable`):** Endurecer `orm_to_public`, `list_models(routable_only=True)`, `ModelSelector` y `seed_from_active_profile` para que ningún modelo `catalogued` o `unvalidated` sea enrutable jamás.

### Día 2 — Identity Comercial, Billing Ledger e Idempotencia
- **Bloque 2A:** Servicio `IdentityPlanService` + semáforo de concurrencia Redis por usuario + endpoints admin `/api/v1/admin/users` y `/api/v1/admin/plans`.
- **Bloque 2B:** `BillingLedgerService` (reservas atómicas, ledger append-only, `Idempotency-Key`, liberación ante error/timeout, reembolso/ajuste admin auditado) + `UsageMeteringService` (eventos independientes por ejecución) + interfaz abstracta `PaymentProvider`.

### Día 3 — Context Manager Persistente + Endpoints `/conversations` y `/files`
- **Bloque 3A:** Endpoints CRUD `/api/v1/conversations/*` y `/api/v1/files/*` con aislamiento estricto por `user_id` (`404` anti-enumeración) y almacenamiento MinIO bajo `users/{user_id}/...`.
- **Bloque 3B:** `ContextManagerService` + `ContextPackage` integrado en `CoreInferenceService` (cargando historial/resúmenes/artefactos del servidor y persistiendo `user`/`assistant`/`tool` con `model_used_id`, `engine_id`, `execution_id`, sin re-facturar artefactos ya procesados).

### Día 4 — Capability Registry + Matcher (Shadow Mode → Active) y Enlace Transaccional
- **Bloque 4A:** Implementar `CapabilityMatcher` (`backend/app/core/router/matcher.py`), ampliar salida estructurada de Laya (`RequestRequirements` con 17 categorías + `importance`/`required_level` + fallback determinista) y validarlo primero en `shadow` sobre la batería de regresión.
- **Bloque 4B:** Conectar reserva pre-ejecución y liquidación/liberación blindada (`CancelScope(shield=True)`) en `CoreInferenceService` para `/chat/completions` y `/chat/stream` (incluyendo manejo exacto de cancelación TCP SSE).

### Día 5 — Frontend Comercial MVP (Parte 1: Auth, Chat/Conversaciones y Consumo Usuario)
- **Bloque 5A:** Actualizar flujo de sesión en `lib/api.ts` (refresh automático de JWT) y mover la consola actual de `/` a `/admin/system`.
- **Bloque 5B:** Construir `/chat` (y `/`): panel de conversaciones persistentes, subida de archivos `/api/v1/files`, selector `AUTO`/modelos disponibles, streaming SSE con metadatos de modelo/consumo.
- **Bloque 5C:** Construir `/account`, `/billing`, `/billing/topup` (honesta, sin formulario ficticio de tarjeta) y `/usage` (consumo + historial de operaciones).

### Día 6 — Frontend Admin + Despliegue Base en Servidor 2× H200
- **Bloque 6A:** Construir `/admin/users`, `/admin/rates` y `/admin/usage` en Next.js conectados a las rutas `require_admin`.
- **Bloque 6B:** Desplegar stack productivo en el servidor 2× H200, verificar `nvidia-smi topo -m` (NVLink), descargar por SHA fijo los modelos prioritarios del Día 1 productivo (ej. `Qwen3.6-35B-A3B-FP8`, `Qwen3-Embedding-0.6B`, `Qwen3-ASR-1.7B`, `Qwen3-TTS-12Hz-1.7B-CustomVoice` según prioridades comerciales), y correr `test_vllm_live.py` + benchmarks de calidad en español y VRAM real.

### Día 7 — Tarifas Reales, Pruebas E2E en H200 y Gate Comercial
- **Bloque 7A:** Cargar en `rate_card_versions` las tarifas reales calculadas sobre los costos/tiempos medidos en los H200 y activar `CAPABILITY_MATCHER_MODE=active`.
- **Bloque 7B:** Ejecutar pruebas E2E integradas (registro → recarga admin → chat multi-turno y cambio de modelo → desconexión SSE sin fuga de saldo → verificación contable exacta del ledger → aislamiento entre dos cuentas reales → recorrido Chrome DevTools de UI usuario y admin).

### Post-Lanzamiento (Día 8+ — Fuera de la Ruta Crítica Inicial de 7 Días salvo Aceleración)
- Implementación completa de Fase 4: `NIRA Scheduler` con leases exclusivos GPU 1 en Redis para `Qwen-Image-2512` y `Wan2.2-T2V/I2V-A14B` (`--offload_model True`).
- Implementación de conectores `MercadoPagoProvider` / `StripeProvider` sobre `PaymentProvider` con webhooks firmados reales y revisión legal final de `LICENSE` en `QwenLM/Qwen3-Embedding`.

---

## 4. Cierre de Auditoría

### 4.1 Estado Arquitectónico Actual
- **Listo y sólido como base:** FastAPI modular, PostgreSQL + `pgvector` + Alembic (`0004`), Redis + `QueueNamespaces`, MinIO (`object_store.py`), Auth (`User`/`Session`/`ApiKey`/`AuditLog`), `ModelRegistryService` base, `LayaDecisionAdapter` + `DecisionFallbackEngine`, `OllamaAdapter` + `VLLMAdapter`, `CoreInferenceService` con cancelación SSE blindada y catálogo H200 validado en YAML (`main` `566966a`).
- **Pendiente crítico (P0):** Usage Metering + Billing Ledger, Context Manager + APIs de conversaciones/archivos, guardas de ciclo de vida en `routable` y Frontend comercial completo.

### 4.2 Decisiones que Requieren Autorización Explícita Antes de Programar
1. **Alcance de modalidades del Día 1 de lanzamiento:** confirmar si el lanzamiento de Día 7 abre con **Lenguaje + Visión + Documentos/RAG (+ ASR/TTS)** dejando generación pesada (`Qwen-Image-2512` / `Wan2.2-A14B`) para Día 8+ (cuando exista Scheduler GPU 1), o si se requiere generación de imagen desde el Día 7.
2. **Política de registro y saldo inicial:** confirmar si `allow_public_registration` estará activo en producción y si las cuentas nuevas arrancan con `0` créditos o con un bono inicial de prueba asignado por el `Plan` (`plan_grant`).
3. **Política de cobro en cancelación SSE:** confirmar la regla propuesta: `0` cargo si no se entregó ningún token; cobro proporcional solo por los tokens ya entregados si el cliente corta el stream a mitad.
4. **Política de registro de `rate_card_versions`:** confirmar que el servidor arranca con tarifas de prueba/internas (`0` o sandbox) hasta completar las mediciones del Día 6 en H200 y cargar las tarifas comerciales reales vía `/admin/rates`.
5. **Autorización de inicio del Bloque 1A / 1B** en una nueva rama de desarrollo dedicada (p. ej. `feature/prelaunch-core`).

### 4.3 Riesgos de Lanzamiento
1. **Alcance demasiado ancho para 7 días:** intentar construir Scheduler multi-GPU completo (`Wan2.2-A14B` con offload dinámico) + Billing + Context Manager + Frontend comercial entero + benchmarks H200 en 7 días eleva fuertemente el riesgo de fallos en producción. **Mitigación:** desacoplar GPU 1 video pesado a Día 8+ y lanzar Día 7 con H200 estable en texto/VLM/RAG/audio.
2. **Doble cobro o fugas de saldo en streams/reintentos:** resuelto únicamente mediante reserva atómica previa, `Idempotency-Key` único en BD y liquidación en `CancelScope(shield=True)`.
3. **Alucinación o latencia al validar Laya en nuevos requisitos:** mitigado activando primero `CapabilityMatcher` en `shadow mode` con pruebas de regresión sobre todos los casos de `tests/router/`.
4. **Sin métricas medidas aún en H200 reales:** no definir tarifas comerciales hasta ejecutar el Bloque 6B.

### 4.4 Orden Recomendado de Implementación
1. **Bloque 1A + 1B:** Migración Alembic + guarda estricta `routable`.
2. **Bloque 2A + 2B:** Identity comercial + Billing Ledger inmutable + Usage Metering + Idempotencia.
3. **Bloque 3A + 3B:** Context Manager + endpoints `/conversations` y `/files`.
4. **Bloque 4A + 4B:** Capability Registry/Matcher (shadow → active) + flujo transaccional completo en `CoreInferenceService`.
5. **Bloque 5 + 6A:** Frontend comercial usuario y administrador en Next.js.
6. **Bloque 6B + 7:** Despliegue real H200, medición de costos/VRAM/benchmarks, carga de tarifas y Gate E2E comercial.

### 4.5 Criterios Verificables para Declarar Cada Bloque Terminado

| Bloque | Criterio Mínimo Verificable (No basta solo unit test) |
|---|---|
| **B1 (Alembic + Guarda)** | `alembic upgrade head` limpio en PostgreSQL vacío y existente; test de integración confirma que ningún modelo `catalogued`/`unvalidated` aparece en `/api/v1/models` como `routable=true` ni es seleccionable. |
| **B2 (Identity + Ledger)** | Prueba de concurrencia real en PostgreSQL demuestra que dos requests simultáneos con saldo justo solo permiten 1 ejecución (`402` en la segunda), `Idempotency-Key` duplicado no genera doble cargo y fallo simulado del adaptador devuelve `100 %` de la reserva. |
| **B3 (Context Manager)** | Test E2E sobre PostgreSQL + MinIO demuestra continuidad Turno 1 (`archivo` / `modelo A`) → Turno 2 (`modelo B` sin reenviar historial), aislamiento `404` entre Usuario A y B, y `0` re-cobros de ASR/OCR al referenciar resultados previos. |
| **B4 (Matcher + Core)** | Suite de regresión `tests/router/` + comparación `shadow` sin regresiones + test real de cancelación TCP SSE liquidando exactamente según política y liberando reserva/lock Redis. |
| **B5–B6A (Frontend)** | `npm run lint`, `npx tsc --noEmit`, `npm run build` en `0` + recorrido completo verificado en navegador real (`Chrome DevTools`) autenticado como usuario y como admin contra Docker backend real. |
| **B6B–B7 (H200 Live Gate)** | `test_vllm_live.py` `PASSED` en las 2× H200, reportes JSON reproducibles en español/VRAM/latencia/concurrencia sin OOM, tarifas cargadas en `rate_card_versions` y cuadre exacto del ledger E2E en staging productivo. |
