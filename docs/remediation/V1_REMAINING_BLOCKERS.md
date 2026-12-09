# NIRA SPACE — Bloqueos Pendientes para Despliegue Launch v1 (2× H200)

- **Fecha:** 2026-12-09
- **Rama:** `feature/launch-v1-scope-adjustment`
- **Impacto del ajuste de alcance:** Al aplazar **vídeo (`Wan2.2`)** fuera de Launch v1, se eliminan los bloqueos de capacidad imposible (`431.5 GB > 141 GB` en GPU 1), el requisito de `>= 256 GB` RAM CPU para offload T5 y la dependencia de workers PyTorch exclusivos para `Wan2.2-A14B`.

---

## 1. Bloqueos Técnicos Restantes para Launch v1

| ID | Bloqueo Launch v1 | Severidad | Qué Falta Exactamente | Qué Se Puede Avanzar Antes de H200 |
|---|---|---|---|---|
| **V1-BLK-01** | **Servidor HTTP real para `diffusers-worker` (`Qwen/Qwen-Image-2512`)** | P0 | En `infra/docker-compose.production.yml`, `diffusers-worker` sigue con comando stub `sleep 86400`. `DiffusersAdapter` espera `POST /v1/images/generations` (o `/generate`), `GET /health` y `GET /v1/models`. | Escribir y empaquetar en contenedor dedicado el microservicio FastAPI + `diffusers >= 0.36.0.dev0` compatible con `DiffusersAdapter` (validación GPU real queda para H200). |
| **V1-BLK-02** | **Servidor HTTP real para `tts-worker` (`Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice`)** | P0 | `tts-worker` sigue con comando stub `sleep 86400`. `QwenTTSAdapter` espera endpoint OpenAI-compatible `POST /v1/audio/speech` y `GET /health`. | Empaquetar el servicio HTTP residente `qwen-tts` compatible con `QwenTTSAdapter` (prueba real de audio `es-MX` queda para H200). |
| **V1-BLK-03** | **Validación real de `Qwen3.6-35B-A3B-FP8` en `vllm >= 0.19.0` (`vllm-v1-prime`)** | P0 | Confirmar en Linux/H200 soporte real de arquitectura `Qwen3.6`, parser de tool calling/reasoning, visión multimodal y consumo real de KV cache (`util=0.85`). | Config de servicio `vllm-v1-prime` ya definida en Compose; la prueba física es exclusivamente en H200. |
| **V1-BLK-04** | **Validación real de `asr-worker` (`Qwen3-ASR-1.7B`) y `rerank-worker` (`Qwen3-Reranker-8B`) en `vllm`** | P1 | Confirmar en H200 que `vllm v0.19.0` sirve `/v1/audio/transcriptions` para `Qwen3-ASR-1.7B` y `/rerank` (o `/score`) para `Qwen3-Reranker-8B`, además de evaluar calidad real en **español mexicano (`es-MX`)**. | Ajustar flags exactos del comando vLLM si requieren flags dedicados de runner/task (`--task score` / audio). |
| **V1-BLK-05** | **Medición física de arranque simultáneo y contención en `GPU 1` (`111.50 GB` est.)** | P0 | Aunque la alternativa recomendada **V1-A** cabe matemáticamente con `29.50 GB` de margen físico en GPU 1, cinco procesos CUDA comparten esa tarjeta (`diffusers`, `rerank`, `asr`, `tts`, `tei`). | Fijar fracciones exactas `gpu-memory-utilization` / `set_per_process_memory_fraction` y verificar en H200 con `nvidia-smi` bajo carga simultánea. |
| **V1-BLK-06** | **Alineación de `config/models/` de producción con `Qwen3.6` + `Image` + `ASR` + `TTS` + `RAG`** | P1 | Actualmente el backend usa `h200_catalog.yaml` como catálogo de gobernanza (donde vídeo sigue marcado `routable: false`) y `models.production.yaml` / `PROD_MODEL_PROFILE` debe apuntar a los modelos activos de Launch v1 (`V1-A`). | Definir el perfil `prod-h200-v1-resident` en configuración antes del seeding inicial en producción (manteniendo modelos no validados con `routable: false` hasta health+validación). |
| **V1-BLK-07** | **Interfaz UI de Usuario para tareas de Imagen, Audio (micrófono/ASR/TTS) y cola Async** | P1 | Los tipos TypeScript (`frontend/src/types/api.ts`) y clientes (`frontend/src/lib/api.ts`) ya soportan `/tasks/*` y embeddings, pero las pantallas de React en `frontend/src/app/` aún no exponen controles dedicados de generación de imagen o entrada/reproducción de voz, ni vista de progreso de tareas asíncronas. | Se puede implementar en Frontend antes de recibir las H200 sin introducir UI de vídeo. |
| **V1-BLK-08** | **Prueba E2E de `media-worker` contra Redis + MinIO + PostgreSQL 16 reales y suite `RUN_INFRA_TESTS=1`** | P1 | Los 9 tests de `tests/integration/` (fuera de `test_b1_postgres_governance.py`) y el loop continuo de `media-worker` leyendo de Redis y subiendo a MinIO real requieren probarse en stack Compose completo en Linux/staging. | Ejecutable en CI / staging antes del despliegue H200. |
| **V1-BLK-09** | **Ingesta RAG de PDFs binarios (`pypdf`) e infra Linux/H200 (`nvidia-fabricmanager`, `dcgm-exporter`)** | P2 | `pypdf` no está instalado en `backend/.venv` (PDF devuelve `422` limpio); el servidor Ubuntu 22.04/24.04 requiere validación física de Docker build, driver `R550+/R570` y TLS Caddy. | Añadir `pypdf` a `pyproject.toml` si MVP ingesta PDFs; checklist Linux se ejecuta directamente en el nodo H200. |

---

## 2. Resumen de Desbloqueo Logrado con Launch v1

- **Resuelto en diseño y código v1:** Ya no hace falta comprar un segundo nodo (`4× H200`) ni usar `--t5_cpu` offload para el lanzamiento inicial; **V1-A** aloja Texto (`Qwen3.6`), Visión (`Qwen3.6`), Imagen (`Qwen-Image-2512`), Audio (`Qwen3-ASR` + `Qwen3-TTS`) y RAG (`Qwen3-Embedding` + `Qwen3-Reranker-8B`) **100% residentes** dentro de las dos H200 (`119.85 GB` GPU 0 / `111.50 GB` GPU 1).
- **Pendiente de servidor físico:** Ninguno de los runtimes GPU de producción puede certificarse sin acceso a Linux + 2× NVIDIA H200 y los pesos reales descargados por el equipo en el servidor.
