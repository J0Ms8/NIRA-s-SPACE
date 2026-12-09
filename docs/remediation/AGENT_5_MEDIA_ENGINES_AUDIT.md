# Auditoría de Tareas Asíncronas de Media y Adaptadores HTTP — NIRA SPACE (Agent 5)

- **Fecha:** 2026-12-09
- **Rama:** `feature/remediation-wave-1-h200-foundation`
- **Rol:** Agent 5 (`Async Media Tasks & Engines Engineer`)
- **Alcance exclusivo:**
  - [backend/app/inference/media/__init__.py](file:///C:/Users/JoshuaO/Desktop/NIRA%20SPACE/backend/app/inference/media/__init__.py)
  - [backend/app/inference/media/diffusers_adapter.py](file:///C:/Users/JoshuaO/Desktop/NIRA%20SPACE/backend/app/inference/media/diffusers_adapter.py)
  - [backend/app/inference/media/wan_adapter.py](file:///C:/Users/JoshuaO/Desktop/NIRA%20SPACE/backend/app/inference/media/wan_adapter.py)
  - [backend/app/inference/media/audio_adapter.py](file:///C:/Users/JoshuaO/Desktop/NIRA%20SPACE/backend/app/inference/media/audio_adapter.py)
  - [backend/app/core/tasks/__init__.py](file:///C:/Users/JoshuaO/Desktop/NIRA%20SPACE/backend/app/core/tasks/__init__.py)
  - [backend/app/core/tasks/schemas.py](file:///C:/Users/JoshuaO/Desktop/NIRA%20SPACE/backend/app/core/tasks/schemas.py)
  - [backend/app/core/tasks/service.py](file:///C:/Users/JoshuaO/Desktop/NIRA%20SPACE/backend/app/core/tasks/service.py)
  - [backend/app/core/tasks/worker.py](file:///C:/Users/JoshuaO/Desktop/NIRA%20SPACE/backend/app/core/tasks/worker.py)
  - [backend/app/gateway/routes/tasks.py](file:///C:/Users/JoshuaO/Desktop/NIRA%20SPACE/backend/app/gateway/routes/tasks.py)
  - [backend/tests/unit/test_wave1_media_tasks.py](file:///C:/Users/JoshuaO/Desktop/NIRA%20SPACE/backend/tests/unit/test_wave1_media_tasks.py)

> [!IMPORTANT]
> **Alcance de la verificación:** Todas las pruebas unitarias de HTTP y ejecución de tareas se validaron mediante `httpx.MockTransport`, SQLite (`aiosqlite`), `LocalFilesystemObjectStore` y un Redis falso en memoria (`_FakeRedisWrapper`). **Los mocks NO certifican pesos reales de modelos, consumo de VRAM en H200 ni contenedores reales de Diffusers / Wan2.2 / Qwen3-ASR / Qwen3-TTS.**

---

## 1. Matriz de Estado y Cumplimiento (`MR-03` .. `MR-06`)

| Capacidad / Requisito | Estado | Evidencia / Notas |
|---|---|---|
| Cero imports de `torch`, `diffusers`, `wan`, `cuda` o `flash_attn` en backend/worker | **Implementado / Probado** | Verificado por AST en `test_no_forbidden_gpu_imports_in_owned_modules`. Comunicación estrictamente vía `httpx.AsyncClient`. |
| Arquitectura residente GPU sin carga/descarga dinámica | **Implementado** | Sin lógica de eviction o leases dinámicos; los adaptadores asumen contenedores HTTP residentes en H200 (`diffusers-worker`, `wan-worker`, `asr-worker`, `tts-worker`). |
| `DiffusersAdapter` (`runtime="diffusers"`) | **Implementado / Probado con mocks** | `POST /v1/images/generations` (con fallback a `POST /generate`), `GET /health`, `GET /v1/models`, decodificación binaria y `b64_json`. |
| `WanVideoAdapter` (`runtime="wan2.2-pytorch"`) | **Implementado / Probado con mocks** | Respuesta directa o submit asíncrono (`POST /v1/videos/generations`), polling (`GET /v1/jobs/{job_id}`), descarga (`/result`), cancelación (`POST /v1/jobs/{job_id}/cancel`) e imagen semilla TI2V (`source_image_base64`). |
| `QwenASRAdapter` (`runtime="qwen-asr"`) | **Implementado / Probado con mocks** | `POST /v1/audio/transcriptions` multipart OpenAI-compatible, `language`, `timestamps` (`verbose_json`), `segments`/`words` y `duration_sec`. |
| `QwenTTSAdapter` (`runtime="qwen-tts"`) | **Implementado / Probado con mocks** | `POST /v1/audio/speech` OpenAI-compatible (respuesta binaria `audio/*` o JSON `audio_base64`/`b64_json`). |
| Compatibilidad uniforme con `InferenceAdapter` | **Implementado / Probado con mocks** | `BaseHTTPMediaAdapter` implementa `get_capabilities`, `health_check`, `list_models`, `get_model_info`, `close` y `NotImplementedError` en `chat`/`generate` de texto. |
| Servicio `AsyncTaskService` + ORM `Task` + cola `nira:queue:tasks:media` | **Implementado / Probado con mocks** | Reutiliza `Task` (`execution_id`, `request_id`, `engine_id`, `idempotency_key`, `progress_pct`, `attempt_count`, `max_retries`, `timeout_seconds`, `output_artifact_ids`, `cancel_requested_at`) y `QueueNamespaces.task_queue("media")`. |
| Idempotencia `(user_id, idempotency_key)` | **Implementado / Probado con mocks** | Envío duplicado retorna la tarea existente sin duplicar fila en DB ni encolar en Redis. |
| Aislamiento estricto por usuario (`404` anti-enumeración) | **Implementado / Probado con mocks** | Validado en `get_task`, `list_tasks`, `cancel_task`, `conversation_id`, `file_id` y `source_file_id`. |
| Gobernanza y enrutabilidad de modelos | **Implementado / Probado con mocks** | Usa `ModelRegistryService.assert_execution_eligible` / `evaluate_eligibility`; bloquea modelos no descargados/no validados/deshabilitados; devuelve `422` ante mismatch de runtime y `503` si no hay motor enrutable. |
| `AsyncMediaWorker` (`process_task`, `run_once`, `run_forever`, CLI `__main__`) | **Implementado / Probado con mocks** | Transiciones `queued -> running -> succeeded/failed/cancelled`, reintento con **nuevo `execution_id` por intento**, `asyncio.wait_for(..., timeout=task.timeout_seconds)`, liberación de transacción DB antes del HTTP remoto. |
| Persistencia de artefactos y contabilidad (`ArtifactManager` + `OperationMeteringService`) | **Implementado / Probado con mocks** | Guarda `generated_image`, `generated_video`, `audio_transcript`, `generated_audio` con `source_execution_id` y `source_model_id`; emite `OperationUsageRecord` + `ExecutionMeteringOutbox` idempotentes por ejecución. |
| Router REST `/api/v1/tasks/*` | **Implementado / Probado con mocks** | Los 7 endpoints de `SHARED_API_CONTRACTS.md` con scopes (`chat:invoke` / `media:write` / `files:read`) y `enforce_rate_limit`. |
| Contenedores reales `diffusers-worker`, `wan-worker`, `asr-worker`, `tts-worker` en H200 | **Pendiente (H200)** | En `infra/docker-compose.production.yml`, `diffusers-worker`, `wan-worker` y `tts-worker` continúan con comandos stub; requiere despliegue con pesos reales en las H200. |
| Cableado Stage D en `factory.py` y `main.py` | **Pendiente (Coordinator Stage D)** | Fuera de propiedad exclusiva de Agent 5; ver sección 3. |

---

## 2. Verificación Ejecutada

Comandos ejecutados tras la edición final:

1. **Lint (`ruff`):**
   ```powershell
   backend/.venv/Scripts/ruff.exe check backend/app/core/tasks/__init__.py backend/app/core/tasks/schemas.py backend/app/core/tasks/service.py backend/app/core/tasks/worker.py backend/app/inference/media/__init__.py backend/app/inference/media/diffusers_adapter.py backend/app/inference/media/wan_adapter.py backend/app/inference/media/audio_adapter.py backend/app/gateway/routes/tasks.py backend/tests/unit/test_wave1_media_tasks.py
   ```
   Resultado: `All checks passed!` (código `0`).

2. **Pruebas unitarias (`pytest`):**
   ```powershell
   backend/.venv/Scripts/pytest.exe -v backend/tests/unit/test_wave1_media_tasks.py
   ```
   Resultado: `6 passed, 1 warning in 5.64s` (código `0`):
   - `test_no_forbidden_gpu_imports_in_owned_modules` — `PASSED`
   - `test_media_adapters_http_contracts` — `PASSED`
   - `test_task_submission_idempotency_isolation_and_governance` — `PASSED`
   - `test_worker_executes_all_4_modalities_artifacts_and_metering` — `PASSED`
   - `test_worker_retries_with_fresh_execution_id_and_handles_timeout` — `PASSED`
   - `test_task_cancellation_queued_and_running` — `PASSED`

3. **Verificación de importación de módulo CLI (`worker.py`) y router (`tasks.py`):**
   ```powershell
   python -c "import app.core.tasks.worker as w; import app.gateway.routes.tasks as r; print('OK', hasattr(w, 'AsyncMediaWorker'), hasattr(r, 'router'))"
   ```
   Resultado: `OK True True`.

---

## 3. Notas de Integración para Stage D (`factory.py` y `main.py`)

Agent 5 respetó la matriz de propiedad exclusiva y **no modificó** `backend/app/inference/factory.py` ni `backend/app/main.py`. Para completar la integración en Stage D:

### A. `backend/app/inference/factory.py`
Registrar los 4 adaptadores multimedia/audio en `AdapterManager.__init__` (aceptando `media_timeout_seconds: float = 300.0`):

```python
from app.inference.media import (
    DiffusersAdapter,
    QwenASRAdapter,
    QwenTTSAdapter,
    WanVideoAdapter,
)

# Dentro de AdapterManager.__init__(..., media_timeout_seconds: float = 300.0):
self._media_timeout_seconds = media_timeout_seconds
self._factories.update(
    {
        "diffusers": lambda endpoint: DiffusersAdapter(
            endpoint=endpoint,
            default_timeout=self._media_timeout_seconds,
        ),
        "wan2.2-pytorch": lambda endpoint: WanVideoAdapter(
            endpoint=endpoint,
            default_timeout=self._media_timeout_seconds,
        ),
        "qwen-asr": lambda endpoint: QwenASRAdapter(
            endpoint=endpoint,
            api_key=self._vllm_api_key,
            default_timeout=self._media_timeout_seconds,
        ),
        "qwen-tts": lambda endpoint: QwenTTSAdapter(
            endpoint=endpoint,
            default_timeout=self._media_timeout_seconds,
        ),
    }
)
```

*(Nota: `app.core.tasks.worker.ensure_media_adapters_registered` también registra estos runtimes de forma idempotente si el proceso `media-worker` arranca antes o de forma independiente).*

### B. `backend/app/main.py`
1. Pasar `media_timeout_seconds=cfg.media_timeout_seconds` a `AdapterManager(...)`.
2. Instanciar `AsyncTaskService` y exponerlo en `app.state.async_task_service`:
   ```python
   from app.core.tasks.service import AsyncTaskService
   from app.gateway.routes.tasks import router as tasks_router

   async_task_service = AsyncTaskService(
       registry=model_registry,
       adapter_manager=adapter_manager,
       artifact_manager=artifact_manager,
       redis_wrapper=redis_wrapper,
       settings=cfg,
   )
   app.state.async_task_service = async_task_service
   ```
3. Montar el router:
   ```python
   app.include_router(tasks_router)
   ```
