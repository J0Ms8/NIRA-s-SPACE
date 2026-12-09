# Agent 1 — Model Registry, Discovery & Routing Audit (Wave 1 Remediation)

- **Fecha:** 2026-12-09
- **Alcance exclusivo:**
  - `backend/app/core/registry/service.py`
  - `backend/app/core/registry/schemas.py`
  - `backend/app/core/registry/discovery.py`
  - `backend/app/gateway/routes/models.py`
  - `backend/app/core/router/selector.py`
  - `backend/tests/unit/test_wave1_registry_discovery.py`
  - `docs/remediation/AGENT_1_REGISTRY_AUDIT.md`
- **Hallazgos cubiertos:** R-01, R-02 / MD-01, MD-02, MD-03, RT-11.

---

## 1. Implementado

1. **Reconciliación segura en `ModelRegistryService.seed_from_active_profile()` (`backend/app/core/registry/service.py`):**
   - **Protección de producción:** En `environment == "production"`, nunca auto-promueve `download_status`, `validation_status`, `availability_status`, `enabled` ni `status` en filas nuevas ni existentes.
   - **Reconciliación en `development` y `test`:** Cuando `existing is not None`:
     - Si `entry.status == "available"`, reconcilia `download_status="downloaded"`, `validation_status="validated"`, `availability_status="available"`, `enabled=True` y asigna `status="available"` únicamente si `existing.runtime_available and existing.health_status == "healthy"` (en caso contrario `"configured"`).
     - Si `entry.status != "available"`, preserva estado no enrutable (`enabled=False`, `availability_status` en `"catalogued"` / `"unavailable"`, `status != "available"`).
   - **Conteo limpio e idempotente:** Devuelve `inserted + reconciled` contabilizando únicamente filas recién insertadas o filas cuya gobernanza/estado requirió reconciliación (`0` al re-ejecutar cuando ya está alineado).

2. **Descubrimiento explícito de runtimes (`backend/app/core/registry/discovery.py`, `schemas.py`, `service.py`, `routes/models.py`):**
   - Implementado `RuntimeModelDiscoveryProvider(ModelDiscoveryProvider)` reutilizando los contratos de `backend/app/core/registry/onboarding.py` (`detect_installed_models`, `read_manifest`, `DetectedModelArtifact`, `ModelManifestSpec`).
   - Implementado `ModelRegistryService.discover_from_runtimes(db, include_vllm=False)`:
     - Consulta `OllamaAdapter` (`list_models()` + enriquecimiento opcional best-effort vía `get_model_info()` `/api/show`) y opcionalmente `VLLMAdapter` solo sobre endpoints configurados no vacíos (`vllm_prime_endpoint`, `vllm_code_endpoint`, `vllm_vision_endpoint`) cuando `include_vllm=True`.
     - Captura fallos de conectividad sin abortar el flujo y sin exponer URLs internas ni credenciales en `errors`.
     - Verifica duplicados por `(runtime, runtime_model_id)` y por slug normalizado `id` (`normalize_model_slug()`).
     - Registra modelos no catalogados con valores estrictamente no enrutables: `enabled=False`, `status="configured"`, `download_status="downloaded"`, `validation_status="unvalidated"`, `availability_status="catalogued"`, `runtime_available=True`, `health_status="healthy"`, `routable=False`.
     - Infiere `modalities` y `capabilities` (`embedding` -> `output=["embedding"], capabilities=["embedding"]`; `vision` -> `input=["text","image"], capabilities=["text","chat","streaming","vision",...]`; resto -> `text/chat/streaming` + `tool_calling`/`reasoning`/`code` cuando aplica).
   - Expuesto `POST /api/v1/models/discover` en `backend/app/gateway/routes/models.py` con `require_admin`, `require_scopes("models:write")`, `enforce_rate_limit`, respuesta tipada `ModelDiscoveryResponse` y auditoría `write_audit_log(action="models.discover", ...)`.

3. **Corrección de estado engañoso en `ModelRegistryService.check_health()` (`backend/app/core/registry/service.py`):**
   - `row.status = "available"` se asigna exclusivamente cuando `in_runtime` y se cumplen los tres requisitos de gobernanza (`download_status == "downloaded"`, `validation_status == "validated"`, `availability_status == "available"`).
   - Si `in_runtime` y `row.enabled` pero la gobernanza aún no está aprobada, mantiene `row.status = "configured"`.
   - Adaptadores no registrados o no-chat (p. ej. `diffusers`) quedan resguardados por comprobación `supports_runtime()` + captura de excepciones sin provocar fallos en el health check.

4. **Diagnóstico claro de bloqueo de gobernanza en `ModelSelector.select()` (`backend/app/core/router/selector.py`):**
   - Cuando `routable_models` está vacío pero existen modelos alcanzables en runtime (`runtime_available=True, health_status="healthy"`) o habilitados con estado `unknown` bloqueados por ciclo de gobernanza (`download_status != "downloaded"` / `validation_status != "validated"` / `availability_status != "available"`), emite:
     `"Registered models are reachable in runtime but blocked by governance lifecycle (catalogued/unvalidated/not_downloaded); run onboarding validation/approval or check /admin/models"`.
   - Cuando el runtime está realmente caído o los modelos gobernados están deshabilitados/offline, preserva exactamente `"No enabled models are currently healthy/available in runtime"`.

---

## 2. Probado con mocks

Ejecución tras el último cambio con `backend/.venv/Scripts/ruff.exe` y `backend/.venv/Scripts/pytest.exe`:
- `ruff check` sobre los 6 archivos Python modificados/creados: **All checks passed**.
- `pytest` (`41 passed` en `13.30 s`):
  - `backend/tests/unit/test_wave1_registry_discovery.py` (**6 passed**, con SQLite async + `httpx.MockTransport` para Ollama/vLLM + `TestClient`):
    - Reconciliación de filas heredadas `0005` en `development` (incluyendo `nira-code` no disponible) vs no auto-promoción en `production` (nuevas y re-sembradas).
    - `check_health()` manteniendo `status="configured"` en modelos habilitados sin aprobación y tolerando adaptador `diffusers` no registrado.
    - `discover_from_runtimes()` detectando `qwen2.5:0.5b` (ya registrado como `nira-general`), registrando `llava:7b` (`vision`), `bge-m3:latest` (`embedding`) y `llama3.1:8b` (`text/chat/tool_calling`) como `downloaded / unvalidated / catalogued / enabled=False / routable=False`, idempotencia en segunda ejecución y bloqueo total en Auto y Manual hasta promoción explícita.
    - `ModelSelector.select()` emitiendo mensaje de gobernanza cuando runtime está sano vs mensaje exacto de runtime offline cuando Ollama está apagado.
    - `POST /api/v1/models/discover`: rechazo `401` sin auth y `403` para usuario estándar, `200` para admin con auditoría `models.discover` en `audit_logs`, y manejo graceful con `runtime_reachable=False` y sin fuga de puertos/URLs cuando Ollama no responde.
    - `discover_from_runtimes(include_vllm=True)` consultando únicamente endpoints vLLM configurados.
  - `backend/tests/unit/test_b1_governance_routing.py` (**5 passed**).
  - `backend/tests/unit/test_model_registry.py` (**1 passed**).
  - `backend/tests/unit/test_chat_and_models_api.py` (**1 passed**).
  - `backend/tests/unit/test_vllm_adapter.py` (**4 passed**).
  - `backend/tests/router/` (**24 passed**).

---

## 3. Probado en integración local

- **No ejecutado en esta sesión** contra PostgreSQL/Docker en vivo (por restricción explícita de no tocar la BD viva `nira_space` ni ejecutar infraestructura fuera del alcance unitario de Agent 1).
- Las pruebas con `TestClient(create_app(...))` ejercitaron el stack completo FastAPI + RBAC JWT + `enforce_rate_limit` (backend memoria) + `write_audit_log` sobre SQLite async aislado.

---

## 4. Probado con runtime real

- **No ejecutado en esta sesión** contra `ollama serve` real ni vLLM real; todas las respuestas `/api/tags`, `/api/ps`, `/api/show` y `/v1/models` en esta entrega fueron validadas con `httpx.MockTransport`.

---

## 5. Pendiente

- Validación de integración final por el Coordinador contra PostgreSQL (`nira_space` tras migración `0008`) y Ollama local real (`POST /api/v1/models/discover` y arranque en dev verificando reconciliación de los 3 modelos `dev-minimal`).
- Flujo completo de validación/aprobación automática en UI (`/admin/models`) y runners de validación/smoke test (fuera de alcance de Wave 1 Agent 1).
