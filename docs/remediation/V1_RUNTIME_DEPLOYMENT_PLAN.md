# NIRA SPACE — Plan de Despliegue Híbrido: Launch v1

- **Fecha:** 2026-12-09
- **Compose base:** `infra/docker-compose.production.yml`
- **Plantilla de entorno:** `.env.production.example`

---

## 1. Topología Híbrida `--profile v1-launch`

En `infra/docker-compose.production.yml` se introdujo el perfil explícito **`v1-launch`**, manteniendo las decisiones `RESIDENT` + `ASYNC` + `QWEN Vision` + `HYBRID` y **excluyendo por completo a `wan-worker`**.

### Mapa Servicio → Tarjeta GPU → Red

| Servicio Compose | Contenedor | GPU H200 | Puerto Interno (`nira-internal`) | Rol Launch v1 | Estado Imagen / Entrypoint |
|---|---|---|---|---|---|
| `postgres` | `nira-prod-postgres` | CPU | `5432` | PostgreSQL 16 + `pgvector:0.8.0` (`nira_space`) | Imagen pinneada lista |
| `redis` | `nira-prod-redis` | CPU | `6379` | Cola `nira:queue:tasks:media`, outbox/locks/rate-limit | Imagen `redis:7.4-alpine` lista |
| `minio` | `nira-prod-minio` | CPU | `9000` / `9001` | Artefactos subidos, imágenes generadas y audios (`MINIO_SECURE=false` interno) | Imagen pinneada lista |
| `backend` | `nira-prod-backend` | CPU (+Laya) | `8000` | FastAPI Core, Auth, Registry, Router, Context Manager, RAG, Tasks API (`VIDEO_MODALITY_ENABLED=false`) | Dockerfile `uv export --frozen` listo |
| `frontend` | `nira-prod-frontend` | CPU | `3000` | Next.js 15 (`window.__NIRA_CONFIG__`, fuentes locales, `USER node`) | Dockerfile non-root listo |
| `media-worker` | `nira-prod-media-worker` | CPU (orquestador) | — | Consume Redis `nira:queue:tasks:media` (`python -m app.core.tasks.worker`) con `WAN_ENDPOINT=` vacío | Dockerfile `backend` listo |
| `vllm-v1-prime` | `nira-vllm-v1-prime` | **GPU 0** | `8000` (alias `vllm-prime`) | `Qwen/Qwen3.6-35B-A3B-FP8` (`TP=1`, `util=0.85`, `max_len=262144`) — Lenguaje + Tool Calling + **Qwen Vision** | `vllm/vllm-openai:v0.19.0` (requiere test real `Qwen3.6`) |
| `diffusers-worker` | `nira-diffusers-worker` | **GPU 1** | `8090` | Worker HTTP para `Qwen/Qwen-Image-2512` (generación de imagen asíncrona) | **Stub** (`sleep 86400`; requiere servidor HTTP real en Fase H200) |
| `rerank-worker` | `nira-rerank-worker` | **GPU 1** | `8081` | `Qwen/Qwen3-Reranker-8B` (`util=0.16`) | `vllm/vllm-openai:v0.19.0` (requiere validar contrato `/rerank`) |
| `asr-worker` | `nira-asr-worker` | **GPU 1** | `8092` | `Qwen/Qwen3-ASR-1.7B` (`util=0.08`, OpenAI `/v1/audio/transcriptions`) | `vllm/vllm-openai:v0.19.0` (requiere prueba real `es-MX` en H200) |
| `tts-worker` | `nira-tts-worker` | **GPU 1** | `8093` | `Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice` (`/v1/audio/speech`) | **Stub** (`sleep 86400`; requiere servidor HTTP `qwen-tts` real en H200) |
| `tei-embed` | `nira-tei-embed` | **GPU 1** | `8080` | `Qwen/Qwen3-Embedding-0.6B` (`1024-d`) | `ghcr.io/huggingface/text-embeddings-inference:1.7.2` |
| `wan-worker` | `nira-wan-worker` | **NO SE DESPLIEGA** | `8091` | Perfil `["video-deferred", "video-exclusive"]`. Excluido de `v1-launch` y `media-workers`. | Aplazado post-v1 |

---

## 2. Flujo Operativo de Servicios en Launch v1

1. **Infraestructura base + migración explícita:**
   ```bash
   docker compose -f infra/docker-compose.production.yml --env-file .env.production up -d --wait postgres redis minio
   docker compose -f infra/docker-compose.production.yml --env-file .env.production --profile migrate run --rm db-migrate
   ```
2. **Arranque residente Launch v1 (sin vídeo):**
   ```bash
   docker compose -f infra/docker-compose.production.yml --env-file .env.production --profile v1-launch --profile edge-tls up -d
   ```
   - `vllm-v1-prime` ocupa **GPU 0** exclusivamente y responde en `http://vllm-prime:8000/v1` (mediante alias DNS en `nira-internal`).
   - Los 5 especialistas (`diffusers-worker`, `rerank-worker`, `asr-worker`, `tts-worker`, `tei-embed`) cargan sus pesos **una sola vez al iniciar** en **GPU 1** (`~111.50 GB` est.) y permanecen residentes.
   - `backend` ejecuta en `ENVIRONMENT=production` con `VIDEO_MODALITY_ENABLED=false`, por lo que rechaza `POST /api/v1/tasks/media/video` con HTTP `503`.
   - `media-worker` atiende la cola `nira:queue:tasks:media` para trabajos asíncronos de imagen (`image_generation`), transcripción (`audio_transcription`) y voz (`audio_synthesis`), guardando cada salida en `minio` mediante `ArtifactManager` y registrando el uso real en `OperationUsageRecord`.

---

## 3. Reglas Críticas de Operación en H200 para v1

- **Validación previa antes de habilitar `routable=True`:** En producción, `seed_from_active_profile()` y `/api/v1/models/discover` nunca auto-promueven modelos; cada modelo v1 pasa por chequeo `/health` -> validación técnica -> aprobación administrativa en PostgreSQL.
- **Límites por proceso CUDA en GPU 1:** Configurar fracciones máximas por contenedor (`--gpu-memory-utilization` en vLLM y `PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True` en Diffusers/TTS) y mantener **concurrencia `1`** en `diffusers-worker`.
- **Observabilidad GPU:** Ejecutar `nvidia-smi --query-gpu=index,memory.used,memory.free,utilization.gpu,temperature.gpu --format=csv -l 5` (y `dcgm-exporter`) durante el arranque simultáneo de `GPU 0` + `GPU 1` para medir el consumo real residente antes de abrir tráfico.
- **Extensibilidad preservada:** Activar vídeo en v2 solo requerirá reemplazar `wan-worker`, habilitar `--profile video-exclusive` (o un nodo adicional conforme a la capacidad H200) y fijar `VIDEO_MODALITY_ENABLED=true`.
