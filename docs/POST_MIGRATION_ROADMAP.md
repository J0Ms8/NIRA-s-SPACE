# NIRA SPACE — Roadmap Post-Migración en Servidor 2× NVIDIA H200

Plan ordenado tras completar la migración inicial y validar el funcionamiento estable de la arquitectura base sobre las **2× NVIDIA H200 (282 GB HBM3e totales + NVLink)**.

---

## Etapa 1 — Estabilización e Integración de Modelos Grandes en vLLM (Semanas 1–2)

1. **Evaluación comparativa de modelos en H200 (FP8 vs BF16):**
   - Medir calidad en español, código y razonamiento frente a costo de VRAM/latencia entre candidatos `70B–72B` (ej. `Qwen2.5-72B-Instruct-FP8`, variantes Llama/DeepSeek-R1 destiladas o MoE) y `32B` especializados (`Coder`, `VL`).
   - Definir perfiles productivos versionados (`prod-h200-fp8-multi`, `prod-h200-bf16-flagship`) sincronizados automáticamente por `ModelRegistryService`.
2. **Optimización de vLLM y distribución entre las 2× H200:**
   - Habilitar `--enable-prefix-caching`, ajuste fino de `--max-num-seqs`, `--max-model-len` real, chunked prefill y FP8 KV cache donde mejore concurrencia sin degradar precisión.
   - Integrar el scraping real de `/metrics` de vLLM en `VLLMAdapter` / `telemetry.py` (`vllm:gpu_cache_usage_perc`, `num_requests_running`, `num_requests_waiting`, TTFT/TPOT).
   - Evaluar `NIRA Prime` como modelo flagship (`nira-prime`) bajo cargas reales antes de darle responsabilidades de planificación multi-paso.

---

## Etapa 2 — Phase 4: NIRA Scheduler y Control Real de Concurrencia (Semanas 2–3)

1. Implementar **NIRA Scheduler** sobre Redis dual-lane (`interactive` vs `background` aprovechando `QueueNamespaces` ya definidos en `redis_client.py`):
   - Semáforos de concurrencia por worker (`max_concurrency` real en lugar de campo informativo).
   - Presupuesto dinámico de KV cache / backpressure usando métricas vivas de vLLM para encolar o derivar automáticamente al `fallback_model_id` sin provocar timeouts HTTP ni OOM.
2. Tests de estrés multiusuario y degradación controlada cuando un worker vLLM entra en saturación o reinicio.

---

## Etapa 3 — Calibración y Fine-Tuning de Laya + Router (Semanas 3–4)

1. **Recolección de trazas reales en producción (`routing_logs`):**
   - Explotar prompts reales en español/bilingüe capturados en PostgreSQL junto con la etiqueta humana/resultado final.
2. **Superar limitaciones actuales de `laya-multilingual` (ADR 006):**
   - Hoy en español zero-shot Laya registró `43.81%` precisión de ruta y `ECE = 0.3614` (`87.14%` y `ECE = 0.1395` en modo híbrido, motivo de `laya_experimental_mode=True`).
   - Aplicar calibración de temperatura / ajuste de umbrales en `DecisionPolicyEngine` y, si los datos reales lo justifican, fine-tuning/LoRA supervisado sobre taxonomía NIRA para llevar `ECE < 0.05` y precisión `> 92%` en español antes de desactivar `laya_experimental_mode`.
   - Medir si mantener Laya en CPU (~1.5 GB RAM) sigue dando mejor balance o moverlo a un micro-slice GPU dedicado si el volumen de tráfico supera ~50 req/s de enrutamiento.

---

## Etapa 4 — Phase 9: Completar Frontend Next.js Productivo (Semanas 3–5)

1. Construir interfaz completa en `frontend/` sobre Next.js 15:
   - Chat conversacional con streaming SSE en vivo, historial persistente desde PostgreSQL y cancelación de streams.
   - Selector de modo (`Auto / NIRA Router` vs modelo manual) con panel explicable de decisión (por qué se eligió el modelo + alternativa fallback).
   - Carga multimodal de archivos conectada a MinIO + panel administrativo de salud H200, métricas vLLM y API Keys.

---

## Etapa 5 — Phases 5 y 6: NIRA Prime Agéntico, Sandbox y Web Engine (Semanas 5–8)

1. **Phase 5 — NIRA Prime & Code Sandbox:**
   - Orquestador multi-paso acotado (`max_steps`, presupuesto de tokens, trazas en `TaskRun`) ejecutando herramientas declaradas.
   - Sandbox Python aislado en contenedores efímeros sin red (`--network=none`, cgroups RAM/CPU estrictos, timeout duro).
2. **Phase 6 — NIRA Web Engine:**
   - Pipeline de búsqueda, scraping y extracción aislado contra SSRF (bloqueo de IPs privadas/metadata cloud, DNS pinning) y sanitizado contra prompt injection en contenido web.

---

## Etapa 6 — Phases 7 y 8: Motores Multimodales, RAG Real y Document Factory (Semanas 8–12)

1. **Vision, Audio y Video (Phase 7):**
   - Conectar `Qwen2.5-VL-32B` (vLLM multimodal) con pipeline seguro de imágenes en MinIO.
   - Desplegar servicios reales de **Audio** (STT tipo Whisper GPU/faster-whisper + TTS) y **Video** (extracción de frames/audio vía `ffmpeg` + workers background Redis).
   - Activar motor **RAG con `pgvector`** ya provisionado en PostgreSQL: ingesta Docling/PDF, chunking semántico, embeddings dedicados (`Qwen3-Embedding` / `bge-m3` / `mxbai-embed-large`) y búsqueda híbrida BM25 + vectorial.
2. **Document Factory (Phase 8):**
   - Generación autenticada de PDF (ReportLab), DOCX, XLSX, PPTX y CSV almacenados en MinIO con expiración y control de acceso por propietario.

---

## Etapa 7 — Suite de Benchmarks en 2× H200 (Transversal desde Semana 1)

| Categoría de benchmark | Métricas objetivo a medir en H200 |
|---|---|
| **Latencia interactiva (`nira-prime` / `nira-code`)** | TTFT (`p50`, `p95`, `p99`), ITL / tokens-por-segundo por tamaño de contexto (`4k`, `16k`, `64k`) |
| **Concurrencia y saturación KV** | Throughput agregado (`tok/s` y `req/s`) con `10`, `25`, `50` y `100` usuarios concurrentes |
| **Comunicación NVLink TP=2** | Comparativa `TP=2` (72B) vs `TP=1` (32B) y perfilado `vllm:gpu_cache_usage_perc` sin bloqueos NCCL |
| **NIRA Router + Laya** | Latencia `p50`/`p95` del enrutamiento (`<= 50 ms` híbrido / `< 150 ms` Laya), precisión held-out y `ECE` en español/inglés |
| **Resiliencia y streaming SSE** | Tasa de error bajo caídas simuladas de un worker (failover al `fallback_model_id`) y consistencia `messages` + `audit_logs` |
