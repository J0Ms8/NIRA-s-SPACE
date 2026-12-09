# NIRA SPACE — Matriz de Capacidad Residente H200: Launch v1

- **Fecha:** 2026-12-09
- **Regla física obligatoria:** Dos NVIDIA H200 SXM independientes de **`141.0 GB` HBM3e cada una**. **Nunca** se suman como `282 GB` compartidos.
- **Política GPU:** **RESIDENT** puro (sin carga/descarga dinámica ni leases de expulsión).
- **Tope operativo recomendado por GPU (`0.90`):** **`126.90 GB`** (`14.10 GB` de colchón físico anti-OOM por fragmentación PyTorch/CUDA/NCCL y activaciones pico).
- **Procedencia de cifras:**
  - `[Measured]` = pesos exactos medidos en blobs HF Hub registrados en `config/models/h200_catalog.yaml` / `AGENT_6_H200_CAPACITY_AUDIT.md`.
  - `[Estimated]` = memoria KV cache, activaciones, workspace CUDA y memoria RAM/proceso de worker.
  - `[Pendiente H200]` = cifra aún no medida con `nvidia-smi` en el servidor físico H200.

---

## 1. Inventario Exclusivo de Modelos Launch v1 (Cero Vídeo)

| Capacidad v1 | Modelo Candidato | Precisión | Pesos en VRAM `[Measured]` | KV / Activaciones `[Estimated]` | Overhead Runtime `[Estimated]` | Memoria Worker RAM `[Estimated]` | Total Residente Est. `[Pendiente H200]` | Concurrencia Objetivo |
|---|---|---|---|---|---|---|---|---|
| **Texto + Visión (Principal)** | `Qwen/Qwen3.6-35B-A3B-FP8` (`vllm >= 0.19.0`) | `FP8` (`E4M3` + `BF16` MoE) | `37.49 GB` | `77.86 GB` (`util=0.85`, `max_len=262k`) | `4.50 GB` | `~18–28 GB` | **`119.85 GB`** (GPU dedicada) | `16` seqs (`TP=1`) |
| **Texto + Visión (Modo Compartido)** | `Qwen/Qwen3.6-35B-A3B-FP8` (`vllm >= 0.19.0`) | `FP8` | `37.49 GB` | `35.56 GB` (`util=0.55`, `max_len=262k`) | `4.50 GB` | `~16–24 GB` | **`77.55 GB`** | `12` seqs (`TP=1`) |
| **Texto + Visión (Fallback `BF16`)** | `Qwen/Qwen3.6-35B-A3B` (`vllm >= 0.19.0`) | `BF16` MoE | `71.93 GB` | `34.07 GB` (`util=0.79`, `max_len=131k`) | `6.00 GB` | `~20–30 GB` | **`112.00 GB`** | `8–12` seqs (`TP=1`) |
| **Generación de Imagen (Async)** | `Qwen/Qwen-Image-2512` (`diffusers`) | `BF16` | `57.70 GB` | `8.30 GB` (`1664×928`, picos UNet/VAE) | `2.00 GB` | `~12–16 GB` | **`68.00 GB`** | **`1`** |
| **RAG Reranking** | `Qwen/Qwen3-Reranker-8B` (`vllm` / `sentence-transformers`) | `BF16` | `16.39 GB` | `3.61 GB` (`32k`, batch controlado) | `2.00 GB` | `~6–10 GB` | **`22.00 GB`** | `8–16` |
| **Audio ASR (`es-MX`)** | `Qwen/Qwen3-ASR-1.7B` (`vllm` / `qwen-asr`) | `BF16` | `4.70 GB` | `3.80 GB` (incl. buffers audio/KV) | `1.50 GB` | `~4–6 GB` | **`10.00 GB`** | `8–12` |
| **Audio TTS (`es-MX`)** | `Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice` (`qwen-tts`) | `BF16` | `4.52 GB` | `2.28 GB` (codec + batch voz) | `1.20 GB` | `~4–6 GB` | **`8.00 GB`** | `4–8` |
| **RAG Embeddings (`1024-d`)** | `Qwen/Qwen3-Embedding-0.6B` (`tei 1.7.2`) | `BF16` | `1.21 GB` | `1.49 GB` (`32k`, batching) | `0.80 GB` | `~2–4 GB` | **`3.50 GB`** | `32` |

> **Suma total Launch v1:** `37.49 + 57.70 + 16.39 + 4.70 + 4.52 + 1.21` = **`122.01 GB` en pesos** (`231.35 GB` con KV/activaciones/overhead) repartidos entre **282 GB totales en 2 tarjetas separadas (`141 GB` + `141 GB`)**. Al retirar vídeo (`34.2–126.2 GB` solo en pesos), **todos los motores v1 caben simultáneamente con cero offload y cero descarga dinámica**.

---

## 2. Alternativas de Distribución Residente (Comparativa Cuantificada)

### Alternativa V1-A (RECOMENDADA) — GPU 0 Dedicada al LLM/VLM + GPU 1 Para Especialistas v1 (Zero-Offload)

| Tarjeta | Servicios Residentes | Suma Pesos `[Measured]` | Total VRAM Asignada `[Estimated]` | Tope Operativo (`0.90`) | Margen Bajo Tope `126.9 GB` | Margen Físico Total (`141 GB`) |
|---|---|---|---|---|---|---|
| **GPU 0** | `vllm-v1-prime`: `Qwen3.6-35B-A3B-FP8` (`util=0.85`, `TP=1`, `seqs=16`, `max_len=262k`) | `37.49 GB` | **`119.85 GB`** | `126.90 GB` | **`7.05 GB`** | **`21.15 GB`** |
| **GPU 1** | `diffusers-worker` (`Qwen-Image-2512`, `68.00 GB`) + `rerank-worker` (`22.00 GB`) + `asr-worker` (`10.00 GB`) + `tts-worker` (`8.00 GB`) + `tei-embed` (`3.50 GB`) | `84.52 GB` | **`111.50 GB`** | `126.90 GB` | **`15.40 GB`** | **`29.50 GB`** |

**Por qué se recomienda V1-A:**
1. **Aislamiento total de latencia para chat y visión:** `Qwen3.6-35B-A3B-FP8` dispone de la GPU 0 completa (`~77.86 GB` libres para KV cache compartida con prefix caching para `16` secuencias simultáneas hasta `262k` de contexto).
2. **Margen muy holgado en GPU 1 (`29.50 GB` físicos libres):** La generación pesada de imagen (`Qwen-Image-2512`, cola asíncrona con concurrencia `1`) convive con `Reranker`, `ASR`, `TTS` y `Embedding` manteniendo `29.50 GB` de resguardo ante picos de activaciones del VAE/UNet.
3. **Cero offload a RAM CPU:** Ningún encoder ni capa del modelo se expulsa a memoria del sistema, maximizando determinismo y rendimiento.
4. **Regla estricta en GPU 1:** Como comparten `GPU 1` cinco procesos CUDA, **cada runtime DEBE fijar tope explícito de memoria CUDA** (p. ej. `PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True`, `CUDA_MPS` o límites por proceso `gpu-memory-utilization`: `Rerank=0.16`, `ASR=0.08`, y `torch.cuda.set_per_process_memory_fraction` para `diffusers` `~0.50` / `tts` `~0.07`).

---

### Alternativa V1-B — Máximo Colchón para Generación de Imágenes (GPU 1 Dedicada a Imagen)

| Tarjeta | Servicios Residentes | Suma Pesos `[Measured]` | Total VRAM Asignada `[Estimated]` | Margen Bajo Tope `126.9 GB` | Margen Físico (`141 GB`) |
|---|---|---|---|---|---|
| **GPU 0** | `Qwen3.6-35B-A3B-FP8` (`util=0.55`, `77.55 GB`, `seqs=12`) + `Reranker-8B` (`22.00 GB`) + `ASR` (`8.50 GB`) + `TTS` (`7.50 GB`) + `Embedding` (`3.50 GB`) | `64.31 GB` | **`119.05 GB`** | **`7.85 GB`** | **`21.95 GB`** |
| **GPU 1** | `diffusers-worker`: `Qwen-Image-2512` dedicada (`conc=1–2`) | `57.70 GB` | **`68.00 GB`** | **`58.90 GB`** | **`73.00 GB`** |

**Tradeoff frente a V1-A:** Protege completamente los picos de memoria del pipeline Diffusers si se quisiera generar imágenes a mayor resolución o batch `>1`, pero recorta el KV cache de `Qwen3.6` a la mitad (`35.56 GB` vs `77.86 GB`) y obliga a compartir GPU 0 entre vLLM y otros 4 procesos PyTorch/TEI.

---

### Alternativa V1-C — Fallback sin Quantización FP8 (`Qwen3.6 BF16`)

| Tarjeta | Servicios Residentes | Total VRAM Asignada `[Estimated]` | Tradeoff |
|---|---|---|---|
| **GPU 0** | `Qwen3.6-35B-A3B` (**BF16**, `71.93 GB` pesos) con `util=0.79`, `seqs=8–12` | **`112.00 GB`** | Evita cualquier bug potencial de kernels `FP8` en `vLLM v0.19.0` reduciendo a cambio la concurrencia máxima y KV cache frente a `V1-A`. |
| **GPU 1** | Idéntica a **V1-A** (`Image` + `Rerank` + `ASR` + `TTS` + `Embed`) | **`111.50 GB`** | Mismo perfil GPU 1 (`29.50 GB` de margen físico). |

---

## 3. Veredicto sobre Residencia Real vs Estimada

- **Modelos cuya capacidad matemática cabe bajo `126.90 GB/GPU` (`[Estimated]`):** Todos los de **V1-A**, **V1-B** y **V1-C**.
- **Modelos cuya residencia estable en producción SIGUE SIN DEMOSTRARSE físicamente (`Pendiente H200`):** Todos los pesos listados en la Sección 1 (`Qwen3.6-FP8/BF16`, `Qwen-Image-2512`, `Qwen3-Reranker-8B`, `Qwen3-ASR-1.7B`, `Qwen3-TTS-12Hz-1.7B`, `Qwen3-Embedding-0.6B`) requieren prueba de arranque simultáneo real y medición con `nvidia-smi` / `dcgm-exporter` en las 2× H200 para confirmar ausencia de OOM o contención entre procesos CUDA sobre `GPU 1`.
