# NIRA SPACE — Final MVP & Intelligence Upgrade Handoff Package

- **Fecha:** 2026-12-09
- **Rama consolidada:** `feature/local-intelligence-governance-upgrade` (derivada de `feature/launch-v1-scope-adjustment` @ `2dc41be` y Wave 1 @ `69ca0d5`; `main` intacto en `566966a`)
- **Alcance de lanzamiento:** **Launch v1 (Texto + Imagen + Audio; Vídeo aplazado)** + capacidades de explicabilidad, feedback gobernado, descubrimiento de runtimes, perfil RTX 5080 y evaluación Shadow.

---

## 1. Arquitectura Consolidada

- **GPU Policy (`H200`):** **`RESIDENT`** estricto en dos tarjetas independientes (`GPU 0 = 141.0 GB HBM3e`, `GPU 1 = 141.0 GB HBM3e`; nunca `282 GB` unificados). Topes operativos `0.90` (`126.90 GB/GPU`).
- **Async Media:** Toda generación de imágenes y tareas largas de audio usan `AsyncTaskService` (`tasks` ORM + cola Redis `nira:queue:tasks:media`) y `media-worker` HTTP-only (`DiffusersAdapter`, `QwenASRAdapter`, `QwenTTSAdapter`). Vídeo (`VIDEO_MODALITY_ENABLED=false`) permanece bloqueado con `503` preservando sus contratos.
- **Visión:** Qwen Vision con lectura real de bytes desde `ArtifactManager` (probado localmente con `llava:7b`; `Qwen3.6-35B-A3B-FP8` pendiente en H200).
- **Despliegue:** **`HYBRID`** (`--profile v1-launch` en `infra/docker-compose.production.yml`).
- **Identidad e Historial:** NIRA conserva la propiedad canónica de usuarios, roles, sesiones `sid`, conversaciones, mensajes, artefactos y `routing_feedback`.

---

## 2. Inventario de Modelos v1 e Identificadores Hugging Face (Producción H200 — Perfil Candidato `V1-A`)

| Rol v1 | Contenedor (`--profile v1-launch`) | GPU | Identificador Hugging Face (`h200_catalog.yaml`) | Precisión / Pesos `[Measured]` | VRAM Est. (`[Pendiente H200]`) | Estado Real |
|---|---|---|---|---|---|---|
| Texto + Visión + Tool Calling | `vllm-v1-prime` (`vllm >= 0.19.0`) | GPU 0 (`TP=1`) | `Qwen/Qwen3.6-35B-A3B-FP8` (`c653bba46dfa`) | `FP8` (`37.49 GB`) | `119.85 GB` (`util=0.85`) | `Implementado` / `Pendiente H200` |
| Generación Imagen (Async) | `diffusers-worker` | GPU 1 | `Qwen/Qwen-Image-2512` (`25468b98e327`) | `BF16` (`57.70 GB`) | `68.00 GB` (`conc=1`) | Stub `sleep 86400` / `Pendiente H200` |
| RAG Reranking | `rerank-worker` (`vllm >= 0.19.0`) | GPU 1 | `Qwen/Qwen3-Reranker-8B` (`77d193c791ed`) | `BF16` (`16.39 GB`) | `22.00 GB` (`util=0.16`) | `Pendiente H200` |
| Audio ASR (`es-MX`) | `asr-worker` (`vllm >= 0.19.0`) | GPU 1 | `Qwen/Qwen3-ASR-1.7B` (`7278e1e70fe2`) | `BF16` (`4.70 GB`) | `10.00 GB` (`util=0.08`) | `Pendiente H200` |
| Audio TTS (`es-MX`) | `tts-worker` | GPU 1 | `Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice` (`0c0e3051f131`) | `BF16` (`4.52 GB`) | `8.00 GB` | Stub `sleep 86400` / `Pendiente H200` |
| RAG Embeddings (`1024-d`) | `tei-embed` (`tei:1.7.2`) | GPU 1 | `Qwen/Qwen3-Embedding-0.6B` (`97b0c614be4d`) | `BF16` (`1.21 GB`) | `3.50 GB` | `Pendiente H200` |
| Vídeo (Aplazado) | `wan-worker` (excluido de `v1-launch`) | — | `Wan-AI/Wan2.2-*` | — | `0 GB` | Aplazado (`routable: false`) |

---

## 3. Modelos Locales Descubiertos vs Pendientes de Validación (Entorno Dev Observado)

- **Descubiertos en Ollama real (`http://127.0.0.1:11434`):** **22 modelos** en el host Windows (`qwen2.5:0.5b`, `granite4:350m`, `mxbai-embed-large:latest`, `llava:7b`, `bge-m3:latest`, `gemma4:12b`, `deepseek-r1:8b`, `llama3.1:8b`, entre otros).
- **Registrados actualmente en la BD viva `nira_space`:** `nira-general` (`qwen2.5:0.5b`), `nira-prime` (`granite4:350m`), `nira-embed` (`mxbai-embed-large:latest`).
- **Candidatos RTX 5080 / Shadow (`gpt-oss:20b`, `qwen3:14b`, `qwen3.6:35b`):** Actualmente **no están instalados** en este host dev; en el perfil `dev-rtx5080` (`backend/config/models.rtx5080.yaml`) y en Shadow Mode quedan marcados como no habilitados / `skipped_not_installed` hasta su descarga local o despliegue en H200.

---

## 4. Requisitos Hardware / Software y Dependencias Reproducibles

- **Servidor Producción Objetivo:** Ubuntu `22.04 LTS` o `24.04 LTS x86_64`, Driver NVIDIA Data Center `R550+` (`R570` rec.) + `nvidia-fabricmanager` emparejado, CUDA `12.8+`, `NVIDIA Container Toolkit >= 1.16`, Docker Engine `>= 24.0` y Compose `>= 2.24`.
- **Laptop Dev:** Windows 11 con Ollama nativo (`http://127.0.0.1:11434`, accesible desde Docker como `http://host.docker.internal:11434`), perfiles `dev-minimal` (`8 GB` RTX 5050) y `dev-rtx5080` (`16 GB` RTX 5080).
- **Dependencias Backend:** Gestionadas en `backend/pyproject.toml` + `backend/uv.lock`, con exportaciones reproducibles `backend/requirements.txt` y `backend/requirements-dev.txt` (sin versiones duplicadas ni contradictorias).

---

## 5. Variables de Entorno Clave (Placeholders — Sin Secretos Reales)

Ver `.env.example` (desarrollo/RTX 5080) y `.env.production.example` (producción H200):

- Seguridad y Auth: `JWT_SECRET_KEY=<CHANGE_ME>`, `ADMIN_BOOTSTRAP_TOKEN=<CHANGE_ME>`, `TRUSTED_PROXY_CIDRS=<CIDR>`, `ALLOWED_ORIGINS=https://<TU_DOMINIO>`.
- Datos y Almacenamiento: `DATABASE_URL=postgresql+asyncpg://<USER>:<PASS>@postgres:5432/nira_space`, `REDIS_URL=redis://:<PASS>@redis:6379/0`, `MINIO_ENDPOINT=minio:9000`, `MINIO_SECURE=false`.
- Runtimes H200 v1: `VIDEO_MODALITY_ENABLED=false`, `VLLM_IMAGE_TAG=v0.19.0`, `VLLM_API_KEY=<CHANGE_ME>`, `VLLM_V1_PRIME_MODEL=Qwen/Qwen3.6-35B-A3B-FP8`, `VLLM_V1_PRIME_GPU_UTIL=0.85`, `WAN_ENDPOINT=`.
- Frontend Runtime: `NIRA_PUBLIC_API_URL=https://<TU_DOMINIO_API>` (vacío para same-origin con Caddy), `NEXT_PUBLIC_API_BASE_URL=`.

---

## 6. Orden de Instalación, Migraciones y Verificación en H200

1. Configurar `.env.production` desde `.env.production.example` con secretos generados.
2. Iniciar stateful services y correr migraciones Alembic `0001` → **`0009_routing_feedback`**:
   ```bash
   docker compose -f infra/docker-compose.production.yml --env-file .env.production up -d --wait postgres redis minio
   docker compose -f infra/docker-compose.production.yml --env-file .env.production --profile migrate run --rm db-migrate
   ```
3. Desplegar el stack residente v1 (reemplazando antes los stubs de `diffusers-worker` y `tts-worker`):
   ```bash
   docker compose -f infra/docker-compose.production.yml --env-file .env.production --profile v1-launch --profile edge-tls up -d --build
   ```
4. Verificar salud de API, descubrimiento vLLM/Ollama sin auto-habilitación, aprobación en `/admin/models` y pruebas de aceptación físicas (`Qwen3.6`, Visión, `Qwen-Image-2512`, `Qwen3-ASR/TTS es-MX`, `pgvector` HNSW, carga VRAM `nvidia-smi < 126.9 GB/GPU`).

### Rollback Seguro
- **Código:** `git checkout feature/launch-v1-scope-adjustment` (o `69ca0d5`).
- **Base de datos (sin pérdida de datos previos):**
  ```bash
  alembic downgrade 0008_wave1_async_tasks_rag
  ```
- **Servicios:** Detener perfiles GPU con `docker compose ... stop` sin `-v` (preserva volúmenes PG/MinIO/Redis/HF).

---

## 7. Resumen de Verificación Observada (Estado Final)

- **Backend (`Probado con mocks`):** `ruff check .` = `0`, `pytest -q` = **`118 passed, 9 skipped, 4 warnings`** (`67.32s`).
- **Frontend (`Probado en integración local`):** `npm run lint`, `npx tsc --noEmit`, `npm run build` = **todos `RC=0`**.
- **PostgreSQL 16 (`nira_upgrade_tmp`, eliminada después; `Probado en integración local`):** Ciclo reversible `0001 -> 0009_routing_feedback -> 0008 -> 0009` = `UP1=0 DOWN=0 UP2=0`; `RUN_INFRA_TESTS=1 test_b1_postgres_governance.py` = `1 passed`; Compose dev & prod = `0`.
- **Runtime Ollama Real (`Probado con runtime real` sobre `nira_upgrade_tmp`):** Request Analysis (`estimated_from_request`) + Selection Rationale, Discovery (`22` detectados, `register_new=False` + `/discover/onboard` no-enrutable), Feedback `pending` + idempotencia + `404` cruzado + export, y Shadow Evaluation (`qwen2.5:0.5b` ejecutado vivo, `qwen3:14b`/`gpt-oss:20b` omitidos limpiamente).
- **Hardware H200 / `Qwen3.6` / `Diffusers` / `Qwen3-ASR` / `Qwen3-TTS`:** **`Pendiente de validación física en servidor H200`** (solo stubs HTTP en Compose para `diffusers-worker` y `tts-worker`).
