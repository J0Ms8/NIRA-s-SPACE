# NIRA SPACE — Arquitectura de Motores Multimodales (H200)

Este documento define la arquitectura de los **7 motores especializados independientes**, sus contratos uniformes hacia `NIRA Core` / `Orchestrator` y la integración con el Model Registry único, el bus Redis de doble carril (`QueueNamespaces`) y MinIO.

> **Estado de implementación:** Diseño arquitectónico de preparación. **No se implementan todavía nuevos servidores/engines pesados ni un nuevo Scheduler.** Hoy solo están implementados `OllamaAdapter` (dev) y `VLLMAdapter` (prod texto/SSE) sobre `InferenceAdapter` ([base.py](file:///c:/Users/JoshuaO/Desktop/NIRA%20SPACE/backend/app/inference/base.py)).

---

## 1. Compatibilidad Oficial de Motores vs. Familias

| Familia / Servicio | Modelos del Catálogo | Motor Previsto | Estado en Repositorio Actual | Observaciones Verificadas |
|---|---|---|---|---|
| **Language Inference Engine** | `Qwen3.6-35B-A3B-FP8`, `Qwen3.6-35B-A3B` (`BF16`) | `vLLM >= 0.19.0` | `VLLMAdapter` implementado para chat/completions/SSE | Añadir flags `--reasoning-parser qwen3 --tool-call-parser qwen3_coder` en arranque del worker vLLM. |
| **Vision / Video Understanding Engine** | `Qwen3.6-35B-A3B-*` + `FFmpeg` + `Qwen3-ASR-1.7B` | `vLLM` (multimodal) + `FFmpeg` + `qwen-asr` | **Pendiente** *(transporte `image_url`/video y orquestador temporal)* | Ver Sección 3 (separado estrictamente de generación de video). |
| **Image Generation Engine** | `Qwen-Image-2512` | `PyTorch / Diffusers >= 0.36.0.dev0` | **Pendiente** *(worker media aislado + `ImageGenerationAdapter`)* | Checkpoint actual solo T2I; edición de imagen requiere agregar `Qwen-Image-Edit*`. |
| **Video Generation Engine** | `Wan2.2-TI2V-5B`, `Wan2.2-T2V-A14B`, `Wan2.2-I2V-A14B` | Implementación oficial `Wan 2.2` PyTorch *(o `-Diffusers`)* | **Pendiente** *(worker exclusivo con reserva GPU 1)* | Ejecución asíncrona en carril `nira:queue:tasks:media` + tabla `tasks`. |
| **Audio Recognition Engine (ASR)** | `Qwen3-ASR-1.7B` *(+ opt. `Qwen3-ForcedAligner-0.6B`)* | Implementación oficial `qwen-asr` (`vLLM` o `Transformers`) | **Pendiente** *(contrato `AudioRecognitionAdapter`)* | Soporta modo offline/streaming; timestamps solo offline con `ForcedAligner-0.6B`. |
| **Audio Generation Engine (TTS)** | `Qwen3-TTS-12Hz-1.7B-CustomVoice` | Implementación oficial `qwen-tts` (`Transformers + FA2`) | **Pendiente** *(contrato `AudioGenerationAdapter`)* | Streaming Dual-Track (`~97 ms` doc. al primer paquete). Validar naturalidad ES-MX. |
| **Embedding / Reranking Engine (RAG)** | `Qwen3-Embedding-0.6B`, `Qwen3-Reranker-8B` | `TEI` / `Sentence Transformers` *(Embeddings)* y `Sentence Transformers CrossEncoder` *(Reranker)* | **Pendiente** *(Fase 7 RAG; `pgvector Vector(1024)` ya existe en DB)* | `Qwen3-Reranker-8B` no declara soporte nativo TEI en su tarjeta oficial; usar `CrossEncoder` o API score vLLM validada. |

---

## 2. Topología de Comunicación con NIRA Core y Contrato Uniforme

```
                        ┌──────────────────────────────────────────────┐
                        │   NIRA Core / Orchestrator / Laya Router     │
                        │   (FastAPI, RBAC, AuditLog, RoutingLog)      │
                        └───────────────┬──────────────┬───────────────┘
                                        │              │
         Sync / SSE interactivo         │              │ Async Jobs (Redis + PostgreSQL Task)
         (nira:queue:inference:*)       │              │ (nira:queue:tasks:media / prime)
                                        ▼              ▼
                     ┌──────────────────────────────────────────────────┐
                     │          Capability Adapter Layer                │
                     │  InferenceAdapter  │ Media/Audio/RAG Adapters    │
                     └─┬───────┬──────────┴───┬─────────┬───────┬───────┘
                       │       │              │         │       │
                       ▼       ▼              ▼         ▼       ▼
                    [vLLM]  [Vision/Video]  [Diffusers] [Wan2.2] [ASR/TTS/RAG]
                                   │             │          │         │
                                   └─────────────┴──────────┴─────────┘
                                            ▼               ▼
                                      MinIO S3 (Artefactos)  PostgreSQL + pgvector
```

### Principios de Contrato (Extensión limpia de `InferenceAdapter`)

1. **Sin fugas de runtime hacia rutas API o Router:** Todo motor nuevo se expone detrás de interfaces Pydantic estrictas (mismo patrón que [inference/base.py](file:///c:/Users/JoshuaO/Desktop/NIRA%20SPACE/backend/app/inference/base.py) y [inference/schemas.py](file:///c:/Users/JoshuaO/Desktop/NIRA%20SPACE/backend/app/inference/schemas.py)), nunca mediante imports directos de `diffusers`, `wan2.2` o `qwen_tts` dentro del proceso FastAPI web.
2. **Aislamiento de procesos y entornos:** FastAPI corre liviano; los motores pesados corren en contenedores/workers GPU separados (`CUDA_VISIBLE_DEVICES=0` o `1`) exponiendo HTTP interno autenticado + endpoint `/health`. Así se evitan conflictos de versiones de PyTorch/Transformers/vLLM/Diffusers.
3. **Transporte binario por referencia (`MinIOObjectStore`):** Imágenes generadas, videos, audios y frames intermedios nunca viajan embebidos en PostgreSQL ni como payloads gigantes síncronos en JSON. Se registran en `files` (`FileRecord`) con clave en MinIO, `sha256` y expiración controlada para temporales.
4. **Adaptadores uniformes propuestos:**
   - `InferenceAdapter` *(existente)*: `Language Inference Engine` y consultas directas `image-text-to-text`.
   - `MediaGenerationAdapter` *(nuevo contrato futuro)*: `submit_image_job(req)`, `submit_video_job(req)`, `get_job_status(task_id)`, `cancel_job(task_id)`, `health_check()`.
   - `VideoUnderstandingAdapter` *(nuevo contrato futuro)*: `analyze_video(VideoAnalysisRequest) -> VideoUnderstandingResult`.
   - `AudioAdapter` *(nuevo contrato futuro)*: `transcribe(ASRRequest) -> ASRResult` (offline/stream) y `synthesize(TTSRequest) -> AsyncIterator[AudioChunk]`.
   - `RetrievalAdapter` *(nuevo contrato futuro)*: `embed(texts, instruction) -> list[list[float]]` y `rerank(query, docs, instruction) -> list[RerankScore]`.

---

## 3. Diseño Detallado de los 7 Motores

### 3.1 Language Inference Engine
- **Modelos:** `Qwen/Qwen3.6-35B-A3B-FP8` (primario) / `Qwen/Qwen3.6-35B-A3B` (`BF16`).
- **Responsabilidades:** chat interactivo, SSE, razonamiento (`enable_thinking` / `preserve_thinking`), tool calling (`qwen3_coder`), JSON mode y orquestación de agentes (`NIRA Prime`).
- **Contrato con NIRA Core:** `VLLMAdapter` vía OpenAI-compatible HTTP (`/v1/chat/completions`, `/v1/models`, `/health`), propagando `X-Request-ID`, `max_tokens`, timeouts y cancelación de stream SSE.

### 3.2 Vision / Video Understanding Engine *(Separado de Generación de Video)*
- **Propósito:** comprender videos subidos por el usuario (eventos, texto en pantalla, acciones, diálogo hablado y cronología con marcas de tiempo), **nunca generar video**.
- **Tubería técnica en 6 etapas:**
  1. **Ingesta segura:** validación MIME/tamaño vía `FileRecord` + descarga controlada desde MinIO al scratch aislado del worker.
  2. **Extracción con `FFmpeg`:** demux de pista de audio (`PCM 16 kHz mono WAV` para ASR) y extracción de fotogramas clave (`I-frames` o muestreo uniforme adaptativo `1–2 fps` acotado por presupuesto de tokens).
  3. **Procesamiento temporal de fotogramas:** deduplicación de frames casi idénticos (pHash/SSIM ligero), empaquetado por ventanas temporales `[t_start, t_end]` conservando marca exacta de cada frame (`mm:ss.ms`) y límite explícito de resolución/tokens (`video_preprocessor_config` con override hasta `longest_edge` según presupuesto).
  4. **Inferencia visual multimodal:** envío por lotes/ventanas a `Qwen3.6-35B-A3B-*` (motor `vLLM`) con prompt estructurado que exija descripciones visuales ligadas a `[t_start - t_end]`.
  5. **Transcripción de audio:** envío de la pista WAV a **Audio Recognition Engine** (`Qwen3-ASR-1.7B`); si se requieren marcas de tiempo por segmento/frase, encadenar `Qwen3-ForcedAligner-0.6B` en ventanas ≤ 5 minutos.
  6. **Asociación temporal y síntesis en NIRA Core:** alineación de eventos visuales con segmentos transcritos en un `VideoTimeline` JSON (`[{start_s, end_s, visual_events, transcript, ocr_text}]`); finalmente **NIRA Core** sintetiza la respuesta final o la guarda en contexto/RAG.

### 3.3 Image Generation Engine
- **Modelo inicial:** `Qwen/Qwen-Image-2512` (`PyTorch / Diffusers >= 0.36.0.dev0`, `BF16`).
- **Capacidades cubiertas:** `text-to-image` en relaciones `1:1` (`1328×1328`), `16:9` (`1664×928`), `9:16` (`928×1664`), `4:3`, `3:4`, `3:2`, `2:3`.
- **Limitación explícita:** edición de imagen / inpainting condicionada por imagen **no soportada** por `Qwen-Image-2512`; queda reservada a la futura incorporación de `Qwen-Image-Edit*` bajo este mismo motor.
- **Ejecución:** tarea asíncrona en carril `nira:queue:tasks:media`, adquiere lease en GPU 1 y publica PNG/WebP final en MinIO + `files`.

### 3.4 Video Generation Engine
- **Modelos:** `Wan2.2-TI2V-5B` (rápido 5B T2V/I2V 720p), `Wan2.2-T2V-A14B` (T2V MoE 27B/14B act.), `Wan2.2-I2V-A14B` (I2V MoE 27B/14B act.).
- **Responsabilidades:** renderizado asíncrono MP4 (T2V e I2V) mediante implementación oficial `Wan-Video/Wan2.2` (con `FlashAttention3` en Hopper), validación previa de resolución (`480P`/`720P`), duración (`≤ 5 s` base) y archivo imagen semilla en I2V.
- **Restricción crítica:** los trabajos `A14B` exigen **reserva exclusiva completa de GPU 1** (descarga previa de modelos en conflicto como `Qwen-Image-2512`).

### 3.5 Audio Recognition Engine (ASR)
- **Modelo:** `Qwen/Qwen3-ASR-1.7B` (+ opcional `Qwen/Qwen3-ForcedAligner-0.6B`).
- **Responsabilidades:** transcripción multilingüe (español incluido) e identificación automática de idioma en modo síncrono/lote (`vLLM` o `Transformers`) y streaming (`vLLM`). Usado tanto por chat de voz como por el **Video Understanding Engine**.
- **Nota de capacidad:** devolver `timestamps = null` o advertencia explícita si se solicita streaming, dado que las marcas de tiempo no están soportadas en streaming según la ficha oficial.

### 3.6 Audio Generation Engine (TTS)
- **Modelo:** `Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice`.
- **Responsabilidades:** síntesis de voz desde texto con streaming Dual-Track de baja latencia e instrucciones acústicas (`instruct`), exponiendo PCM/WAV/Opus hacia MinIO o chunked audio stream para futuras conversaciones de voz.
- **Pendiente de diseño:** política de selección de timbre (`speaker`) e idioma explícito (`Spanish`) mientras se evalúa si las 9 voces preset satisfacen calidad ES-MX o si se incorpora `VoiceDesign`.

### 3.7 Embedding / Reranking Engine (RAG)
- **Modelos:** `Qwen/Qwen3-Embedding-0.6B` (vectores `1024-d`, MRL) y `Qwen/Qwen3-Reranker-8B` (scoring cross-encoder causal `yes`/`no`).
- **Integración directa con almacenamiento existente:** los embeddings `1024-d` encajan **sin migración dimensional** en `DocumentChunk.embedding` (`Vector(1024)`) de [models.py](file:///c:/Users/JoshuaO/Desktop/NIRA%20SPACE/backend/app/storage/models.py#L24-L202).
- **Contrato de ejecución:** el índice RAG vectoriza con `Qwen3-Embedding-0.6B` (vía `TEI` o `vLLM` embedding) obteniendo Top-K (`50–100`) de `pgvector`, y reordena Top-N (`5–10`) con `Qwen3-Reranker-8B` (vía `Sentence Transformers CrossEncoder`) usando `instruct` adaptado a dominio/idioma.

---

## 4. Integración con NIRA Router (Laya)

- `NIRA Router` sigue consultando exclusivamente el Model Registry (`routable = true`) y las capacidades declaradas (`text`, `vision`, `video_understanding`, `image_generation`, `video_generation`, `asr`, `tts`, `embedding`, `rerank`).
- Laya clasifica intención/modalidad (texto, imagen adjunta, video adjunto, audio adjunto, solicitud de generar imagen/video/voz), pero **nunca** despacha un modelo `catalogued` o `unvalidated` ni envía tareas pesadas de generación al carril interactivo de inferencia.
