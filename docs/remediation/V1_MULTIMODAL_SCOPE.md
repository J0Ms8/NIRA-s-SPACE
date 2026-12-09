# NIRA SPACE — Alcance Multimodal Definitivo: Launch v1

- **Fecha:** 2026-12-09
- **Rama:** `feature/launch-v1-scope-adjustment` (derivada de `feature/remediation-wave-1-h200-foundation` @ `69ca0d5`; `main` intacto en `566966a`)
- **Decisión arquitectónica preservada:**
  - `GPU management = RESIDENT`
  - `Media generation = ASYNC`
  - `Vision = QWEN`
  - `Deployment = HYBRID`

---

## 1. Modalidades Incluidas en Launch v1

La primera versión comercial/operativa de NIRA SPACE se concentra exclusivamente en **tres modalidades estables**:

| Modalidad v1 | Motores / Candidatos Incluidos | Capacidades Operativas Esperadas | Estado de Implementación en Repo |
|---|---|---|---|
| **1. Texto** | `Qwen/Qwen3.6-35B-A3B-FP8` (`vllm >= 0.19.0`), `Laya` (CPU System 1), `Qwen/Qwen3-Embedding-0.6B` (`tei`), `Qwen/Qwen3-Reranker-8B` / `bge-reranker` | Chat síncrono y streaming SSE, razonamiento, programación, tool calling, Context Manager persistente, Laya + Router + Selector, Embeddings `1024-d`, RAG (`pgvector` HNSW) y Reranking. | Backend implementado (`core/router`, `core/decision`, `core/context`, `core/rag`, `VLLMAdapter`, `TEIAdapter`, `RerankAdapter`); pruebas H200 con `Qwen3.6` reales **Pendientes**. |
| **2. Imagen** | **Comprensión:** `Qwen/Qwen3.6-35B-A3B-FP8` (Qwen Vision)<br>**Generación:** `Qwen/Qwen-Image-2512` (`diffusers`) | Carga real de bytes desde `ArtifactManager` hacia VLM (`data:<mime>;base64,...`), análisis visual en chat, generación asíncrona vía `AsyncTaskService` (`POST /api/v1/tasks/media/image`, `202`), persistencia en MinIO/local (`output_artifact_ids`) y continuidad entre texto e imagen en una misma conversación. | Pipeline Visión probado con Ollama `llava:7b` real en local (`:8015`) y mocks VLLM; `AsyncTaskService` + `DiffusersAdapter` probados con mocks y `:8015` DB real; worker `diffusers` HTTP real en H200 **Pendiente**. |
| **3. Audio** | **ASR:** `Qwen/Qwen3-ASR-1.7B` (`qwen-asr`)<br>**TTS:** `Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice` (`qwen-tts`) | Transcripción (`/api/v1/tasks/audio/transcribe`), síntesis de voz (`/api/v1/tasks/audio/speech`), conversación por voz apoyada en Context Manager, medición técnica de duración/consumo y batería de pruebas en **español mexicano (`es-MX`)**. | `QwenASRAdapter`, `QwenTTSAdapter`, `AsyncTaskService`, rutas `/api/v1/tasks/audio/*` y `OperationMeteringService` implementados y probados con mocks; contenedores reales y evaluación `es-MX` **Pendientes** en H200. |

---

## 2. Componentes Explícitamente Aplazados (Fuera de Launch v1)

Quedan **aplazados** para una fase posterior (Launch v2+), sin asignación de VRAM ni despliegue de workers en v1:

- Modelos del catálogo: `wan2-2-ti2v-5b` (`Wan-AI/Wan2.2-TI2V-5B`), `wan2-2-t2v-a14b` (`Wan-AI/Wan2.2-T2V-A14B`) y `wan2-2-i2v-a14b` (`Wan-AI/Wan2.2-I2V-A14B`).
- Workers/runtimes de generación de vídeo (`wan-worker`, perfil `--profile video-deferred` / `--profile video-exclusive`).
- Pipeline de comprensión de vídeo, extracción de fotogramas FFmpeg para análisis de vídeo y orquestación específica de vídeo.
- Reserva de VRAM para checkpoints/activaciones de vídeo en `GPU 0` o `GPU 1`.

### Política de Protección en Runtime v1
- `Settings.video_modality_enabled` (`VIDEO_MODALITY_ENABLED`, default `False` en `backend/app/config/settings.py` y `.env.production.example`).
- `POST /api/v1/tasks/media/video` (`backend/app/gateway/routes/tasks.py`) devuelve **HTTP `503 Service Unavailable`** (`"Video modality is deferred in Launch v1"`) mientras `VIDEO_MODALITY_ENABLED=false`.
- En `config/models/h200_catalog.yaml`, las entradas de vídeo permanecen **catalogadas, deshabilitadas y no enrutables (`routable: false`)**.

---

## 3. Código, Esquemas y Contratos Conservados (Extensibilidad v2)

Para evitar reconstrucciones o migraciones destructivas cuando se reactive vídeo en el futuro, se conservan íntegramente:

1. **ORM y Migración Alembic `0008`:** `Task`, `FileRecord.size_bytes` (`BigInteger`), `maximum_video_duration_sec` en `ModelRecordORM` y los índices existentes se preservan sin alteraciones ni eliminaciones.
2. **Adaptadores e Interfaces Backend:** `WanVideoAdapter` (`backend/app/inference/media/wan_adapter.py`), registro en `AdapterManager` (`"wan2.2-pytorch"`), `VideoTaskRequest` (`backend/app/core/tasks/schemas.py`), `AsyncTaskService.submit_video_task` (`backend/app/core/tasks/service.py`) y contratos en `OperationUsageRecord` (`video_seconds_generated`).
3. **Catálogo y Contratos Frontend:** Entradas `wan2-2-*` con `routable: false` en `config/models/h200_catalog.yaml`, así como `TaskVideoCreateRequest` y `maximum_video_duration_sec` en `frontend/src/types/api.ts` (y `niraApi.submitVideoTask` en `frontend/src/lib/api.ts` sin botones o controles de vídeo expuestos en la UI).

---

## 4. Alcance del Frontend en Launch v1

La interfaz de usuario (`frontend/src/`) **no** contiene ni expondrá controles de generación o análisis de vídeo para Launch v1. Los flujos activos en v1 cubren únicamente:

- Chat de texto (Auto y Manual sobre modelos elegibles).
- Adjuntar y analizar imágenes (Qwen Vision / Ollama local).
- Generar imágenes (vía contratos `/api/v1/tasks/media/image`).
- Entrada de audio, transcripción (`/api/v1/tasks/audio/transcribe`) y generación de voz (`/api/v1/tasks/audio/speech`).
- Seguimiento de tareas asíncronas (`GET /api/v1/tasks`, `GET /api/v1/tasks/{task_id}`, `POST /api/v1/tasks/{task_id}/cancel`).
