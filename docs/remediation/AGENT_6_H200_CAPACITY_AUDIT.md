# Auditoría de Capacidad Residente H200 y Operación — NIRA SPACE (Agent 6)

- **Fecha:** 2026-12-08
- **Rama auditada:** `feature/remediation-wave-1-h200-foundation`
- **Decisiones arquitectónicas obligatorias aplicadas:**
  - **GPU: RESIDENT** — Los modelos asignados permanecen cargados en VRAM durante la operación normal. Se descarta carga/descarga dinámica (`resident_on_demand` / leases GPU de expulsión) como estrategia operativa.
  - **Memoria NO unificada:** `GPU 0 = 141.0 GB HBM3e`, `GPU 1 = 141.0 GB HBM3e` (tope operativo `0.90 = 126.9 GB/GPU`, margen de seguridad `14.1 GB/GPU`). Nunca asumir `282 GB` compartidos.
  - **Despliegue: HYBRID** — Servicios agrupados por runtime y dependencias compatibles; aislamiento donde existan conflictos de librería o carga pesada.
- **Proveniencia de cifras:** `[Measured]` (tamaños en disco/blobs HF Hub medidos en `h200_catalog.yaml` o especificaciones NVIDIA H200), `[Documented]` (documentación upstream / YAML activos), `[Estimated]` (estimaciones de KV cache, activaciones y overhead CUDA/NCCL), `[Pendiente H200]` (requiere medición real con `nvidia-smi`/NVML en las H200 físicas).

---

## 1. Inventario Completo de Modelos Candidatos y Baseline

| # | Capacidad | ID / Perfil | Checkpoint HF (`revision`) | Precisión / Quant | Pesos `[Measured]` | Runtime Mínimo | Estado Actual |
|---|---|---|---|---|---|---|---|
| 1 | Lenguaje + Visión + Video Understanding | `qwen3-6-35b-a3b-fp8` | `Qwen/Qwen3.6-35B-A3B-FP8` (`c653bba46dfa`) | `FP8_E4M3` + `BF16` MoE | `34.92 GiB` (`37.49 GB`) | `vllm >= 0.19.0` | Catálogo (`routable: false`) |
| 2 | Lenguaje + Visión (Alt BF16) | `qwen3-6-35b-a3b-bf16` | `Qwen/Qwen3.6-35B-A3B` (`345d467b117d`) | `BF16` MoE | `66.99 GiB` (`71.93 GB`) | `vllm >= 0.19.0` | Catálogo (`routable: false`) |
| 3 | Generación de Imagen (T2I) | `qwen-image-2512` | `Qwen/Qwen-Image-2512` (`25468b98e327`) | `BF16` | `53.74 GiB` (`57.70 GB`) | `diffusers >= 0.36.0.dev0` | Catálogo (`routable: false`) |
| 4 | Generación de Vídeo (Rápido T2V+I2V) | `wan2-2-ti2v-5b` | `Wan-AI/Wan2.2-TI2V-5B` (`921dbaf3f167`) | `BF16` | `31.85 GiB` (`34.20 GB`) | `wan2.2-pytorch` + `FA3` | Catálogo (`routable: false`) |
| 5 | Generación de Vídeo (HQ T2V MoE) | `wan2-2-t2v-a14b` | `Wan-AI/Wan2.2-T2V-A14B` (`c8c270b13ee0`) | `BF16` | `117.53 GiB` (`126.20 GB`) | `wan2.2-pytorch` + `FA3` | Catálogo (`routable: false`) |
| 6 | Generación de Vídeo (HQ I2V MoE) | `wan2-2-i2v-a14b` | `Wan-AI/Wan2.2-I2V-A14B` (`206a9ee1b7bf`) | `BF16` | `117.54 GiB` (`126.21 GB`) | `wan2.2-pytorch` + `FA3` | Catálogo (`routable: false`) |
| 7 | ASR (Audio → Texto) | `qwen3-asr-1-7b` | `Qwen/Qwen3-ASR-1.7B` (`7278e1e70fe2`) | `BF16` | `4.38 GiB` (`4.70 GB`) | `qwen-asr` | Catálogo (`routable: false`) |
| 8 | TTS (Texto → Audio) | `qwen3-tts-12hz-1-7b-customvoice` | `Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice` (`0c0e3051f131`) | `BF16` | `4.21 GiB` (`4.52 GB`) | `qwen-tts` | Catálogo (`routable: false`) |
| 9 | Embeddings RAG (`1024-d` MRL) | `qwen3-embedding-0-6b` | `Qwen/Qwen3-Embedding-0.6B` (`97b0c614be4d`) | `BF16` | `1.12 GiB` (`1.21 GB`) | `tei >= 1.7.2` / `vllm` | Catálogo (`routable: false`) |
| 10 | Reranking RAG | `qwen3-reranker-8b` | `Qwen/Qwen3-Reranker-8B` (`77d193c791ed`) | `BF16` | `15.27 GiB` (`16.39 GB`) | `sentence-transformers` | Catálogo (`routable: false`) |
| B1–B3 | Baseline Config Prod (`prod-h200-dual`) | `Qwen2.5-72B-Instruct` (`TP=2`), `Coder-32B`, `VL-32B` | `Qwen/Qwen2.5-*` | `FP8` | `73.5 + 33.5 + 35.0 GB` `[Estimated/Config]` | `vllm:v0.8.4` | Config activa (Pendiente H200) |

---

## 2. Desglose Residente por Modelo (Pesos, KV/Activaciones, Overhead)

| Modelo | Dtype | Pesos (`GB`) | KV Cache / Activaciones | Overhead CUDA/NCCL | Total Residente Est. | Límite Concurrencia |
|---|---|---|---|---|---|---|
| `Qwen3.6-35B-A3B-FP8` (Opción A1) | `FP8` + `BF16` | `37.49 GB` `[Measured]` | `35.56 GB` (`max_len=262k`, `seqs=12`) `[Est.]` | `4.50 GB` `[Est.]` | **`77.55 GB`** (`util=0.55`) `[Pendiente H200]` | `12` (`max_num_seqs`) |
| `Qwen3.6-35B-A3B-FP8` (GPU 0 ded.) | `FP8` + `BF16` | `37.49 GB` `[Measured]` | `77.86 GB` (`max_len=262k`, `seqs=16`) `[Est.]` | `4.50 GB` `[Est.]` | **`119.85 GB`** (`util=0.85`) `[Pendiente H200]` | `16` |
| `Qwen3.6-35B-A3B` (`BF16`) | `BF16` | `71.93 GB` `[Measured]` | `34.07 GB` (`seqs=8–12`) `[Est.]` | `6.00 GB` `[Est.]` | **`112.00 GB`** (`util=0.79`) `[Pendiente H200]` | `8–12` |
| `Qwen-Image-2512` | `BF16` | `57.70 GB` `[Measured]` | `8.30 GB` (`1664×928`, `conc=1`) `[Est.]` | `2.00 GB` `[Est.]` | **`68.00 GB`** `[Pendiente H200]` | **`1`** |
| `Wan2.2-TI2V-5B` (sin offload) | `BF16` | `34.20 GB` `[Measured]` | `43.30 GB` (`720p@24fps`, `5s`) `[Doc/Est.]` | `2.50 GB` `[Est.]` | **`80.00 GB`** `[Documented]` | **`1`** |
| `Wan2.2-TI2V-5B` (`--t5_cpu` fijo) | `BF16` | `22.83 GB` VRAM + `11.36 GB` RAM `[Measured]` | `24.00 GB` (`1280×704`, `5s`) `[Est.]` | `2.47 GB` `[Est.]` | **`49.30 GB`** `[Est./Pendiente H200]` | **`1`** |
| `Wan2.2-T2V/I2V-A14B` (full GPU) | `BF16` | `126.20 GB` `[Measured]` | `12–20 GB` `[Est.]` | `3.00 GB` `[Est.]` | **`141.2–149.2 GB` (OOM)** | Inviable sin offload |
| `Wan2.2-T2V/I2V-A14B` (`--offload_model True`) | `BF16` | `~68–106 GB` activos en VRAM `[Est.]` | `10–16 GB` (`conc=1`) `[Est.]` | `3.00 GB` `[Est.]` | **`80.0–120.0 GB`** `[Documented]` | **`1`** (exige `>=256 GB` RAM host) |
| `Qwen3-Reranker-8B` | `BF16` | `16.39 GB` `[Measured]` | `3.61 GB` (`32k`, `conc=8–16`) `[Est.]` | `2.00 GB` `[Est.]` | **`22.00 GB`** `[Pendiente H200]` | `8–16` |
| `Qwen3-ASR-1.7B` | `BF16` | `4.70 GB` `[Measured]` | `2.30 GB` `[Est.]` | `1.50 GB` `[Est.]` | **`8.50–10.00 GB`** `[Pendiente H200]` | `8–16` |
| `Qwen3-TTS-12Hz-1.7B` | `BF16` | `4.52 GB` `[Measured]` | `1.78 GB` `[Est.]` | `1.20 GB` `[Est.]` | **`7.50–8.00 GB`** `[Pendiente H200]` | `4–8` |
| `Qwen3-Embedding-0.6B` | `BF16` | `1.21 GB` `[Measured]` | `1.49 GB` (`32k`, `conc=32`) `[Est.]` | `0.80 GB` `[Est.]` | **`3.50 GB`** `[Pendiente H200]` | `32` |
| `prod-h200-dual` (`Qwen2.5-72B TP=2` + `Coder-32B` + `VL-32B`) | `FP8` | `36.75 + 33.50` (G0) / `36.75 + 35.00` (G1) `[Est.]` | `40.51` (G0) / `37.51` (G1) `[Est.]` | `10.50` (G0) / `12.00` (G1) `[Est.]` | **`121.26 GB/GPU`** (`util=0.86`) `[Config]` | `16 / 12 / 8` |

---

## 3. Demostración Matemática y Opciones Viables Puramente Residentes

### 3.1 Por qué los 10 modelos del catálogo NO caben juntos
- La suma recomendada en GPU 1 (`Image + TI2V-5B + T2V-A14B + I2V-A14B + ASR + TTS + Embed + Rerank`) es **`431.5 GB`** (`3.40×` del tope seguro `126.9 GB`), y solo los pesos en disco de esos 8 modelos suman **`371.13 GB`** (`2.63×` de `141.0 GB`).
- Incluso eligiendo 1 LLM (`Qwen3.6-FP8`, `75.0 GB`), las combinaciones en una GPU de `Qwen3.6` + `Image` (`143.0 GB`) o `Image` + `TI2V-5B sin offload` (`148.0 GB`) exceden `126.9 GB`.

### 3.2 Opción A1 — Arquitectura Híbrida Residente de 8 Capacidades Simultáneas (Recomendada si se exigen todas las capacidades en 1 nodo 2× H200)

- **GPU 0 (`119.05 GB / 126.9 GB` tope — Margen operativo `7.85 GB`, físico `21.95 GB`):**
  1. `vllm-prime` (`vllm >= 0.19.0`, `TP=1`): `Qwen3.6-35B-A3B-FP8` → **`77.55 GB`** (`util=0.55`, `max_num_seqs=12`). Cubre **Lenguaje + Visión + Video Understanding**.
  2. `rag-reranker` (`sentence-transformers`): `Qwen3-Reranker-8B` → **`22.00 GB`** (`conc=8`).
  3. `audio-suite` (contenedor **HYBRID** compartido `transformers + flash-attn`): `Qwen3-ASR-1.7B` (`8.50 GB`, `conc=8`) + `Qwen3-TTS-12Hz-1.7B` (`7.50 GB`, `conc=4`) → **`16.00 GB`**.
  4. `rag-embed` (`tei >= 1.7.2`): `Qwen3-Embedding-0.6B` → **`3.50 GB`** (`conc=32`).
- **GPU 1 (`117.30 GB / 126.9 GB` tope — Margen operativo `9.60 GB`, físico `23.70 GB`):**
  1. `media-image` (`diffusers >= 0.36.0`): `Qwen-Image-2512` (`BF16`, `conc=1`) → **`68.00 GB`**.
  2. `media-video` (`wan2.2-pytorch` + `FA3`): `Wan2.2-TI2V-5B` (`BF16`, `--t5_cpu` estático en `11.36 GB` RAM host, `conc=1`) → **`49.30 GB`**.
  - *Protección GPU 1:* `PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True`, fracción por proceso (`0.52` Imagen / `0.40` Vídeo) y serialización opcional de cómputo (ambos permanecen 100% residentes en VRAM, sin descarga).
- **Tradeoffs cuantificados:** `Qwen3.6` opera a `0.55` util (`~35.5 GB` KV) compartiendo GPU 0; `Wan2.2` usa variante `5B` (`720p@5s`) con codificador T5 fijado en RAM host (requiere `>=256 GB` RAM host); exige validar contención en H200 reales.

### 3.3 Opción A2 — Residente Zero-Offload de 7 Capacidades (Sin Vídeo / Máximo Aislamiento LLM)
- **GPU 0 (`119.85 GB / 126.9 GB`):** `Qwen3.6-35B-A3B-FP8` dedicado (`util=0.85`, `max_len=262k`, `seqs=16`).
- **GPU 1 (`111.50 GB / 126.9 GB`):** `Qwen-Image-2512` (`68.0 GB`) + `Reranker-8B` (`22.0 GB`) + `ASR` (`10.0 GB`) + `TTS` (`8.0 GB`) + `Embedding` (`3.5 GB`).
- **Tradeoff:** Excluye generación de vídeo (`Wan2.2`) en este nodo hasta añadir una segunda máquina o GPU.

### 3.4 Opción B — Baseline Actual (`prod-h200-dual`, Solo Lenguaje + Código + Visión)
- **GPU 0 (`121.26 GB`):** `Qwen2.5-72B-FP8` (`TP=2`, `67.68 GB`) + `Qwen2.5-Coder-32B-FP8` (`53.58 GB`).
- **GPU 1 (`121.26 GB`):** `Qwen2.5-72B-FP8` (`TP=2`, `67.68 GB`) + `Qwen2.5-VL-32B-FP8` (`53.58 GB`).
- **Margen:** Solo `5.64 GB/GPU` bajo `126.9 GB`; cabe únicamente `Qwen3-Embedding-0.6B` (`3.5 GB`). No caben Imagen, Vídeo, ASR, TTS ni Reranker-8B.

### 3.5 Opción C — Si se exige `Wan2.2-T2V/I2V-A14B` (`126.20 GB` BF16)
- **C1 (1 nodo 2× H200):** **GPU 1 exclusiva (`80–120 GB`)** para UN solo `Wan2.2-A14B` (`--offload_model True --convert_model_dtype --t5_cpu`, `conc=1`, `>=256–512 GB` RAM host); **GPU 0 (`116.23 GB`)** con `Qwen3.6-FP8` (`util=0.53 = 74.73 GB`) + `Reranker-8B` + `ASR` + `TTS` + `Embedding`. **Excluye `Qwen-Image-2512`** y el segundo checkpoint `A14B`.
- **C2 (2 nodos / 4× H200):** Nodo 1 corre Opción A2 (`119.85 GB` + `111.50 GB`); Nodo 2 dedica GPU 0 a `T2V-A14B` (`~120 GB`) y GPU 1 a `I2V-A14B` (`~120 GB`).

---

## 4. Requisitos Linux, Driver, CUDA, NVLink, Fabric Manager y Observabilidad

- **SO:** Ubuntu `22.04 LTS` (mín.) / `24.04 LTS x86_64` (rec.), Kernel `>= 5.15` / `>= 6.8`.
- **Driver NVIDIA & Fabric Manager:** Driver Data Center `R550+` (mín.) / `R570 LTS` (rec.), con **`nvidia-fabricmanager` emparejado 1:1 en versión** activo vía systemd en nodos SXM/NVSwitch (indispensable para `TP=2` NVLink).
- **CUDA & Toolkit:** CUDA `12.8+` (`sm_90a` Hopper FP8) dentro de contenedores GPU; `NVIDIA Container Toolkit >= 1.16` (`>= 1.17.4` rec.); `Docker Engine >= 24.0` + `Compose >= v2.24.0`.
- **Observabilidad GPU sin meter CUDA en FastAPI:** Desplegar sidecar **`nvidia/dcgm-exporter`** en `nira-internal:9400` conectado a `telemetry.py` (`DCGM_FI_DEV_FB_USED`, `FB_FREE`, `GPU_UTIL`, `GPU_TEMP`, `XID_ERRORS`, `ECC_DBE_VOL_TOTAL`), con alertas Warning `> 90%` VRAM (`> 126.9 GB`) / `> 83°C` y Critical `> 95%` / `XID > 0`.

---

## 5. Runbook Resumido de Arranque, Paro y Diagnóstico

1. **Pre-vuelo host:** `nvidia-smi`, `nvidia-smi topo -m`, `systemctl is-active nvidia-fabricmanager`, `docker run --rm --gpus all ... nvidia-smi`, verificar pesos pre-descargados en `nira_prod_hf_cache` y `nira_prod_laya_cache`.
2. **Arranque escalonado (crítico en VRAM):** levantar `postgres`, `redis`, `minio` (`--wait`) -> `db-migrate` -> `dcgm-exporter` -> iniciar workers GPU **uno a uno** comprobando `nvidia-smi` (≤ `126.9 GB/GPU`) tras cada contenedor -> iniciar `backend` + `frontend` -> ejecutar `python -m app.cli.bootstrap_admin` -> validar/aprobar modelos en `/admin/models`.
3. **Paro ordenado:** drenar proxy -> `stop -t 30 frontend backend` -> `stop -t 60` workers GPU comprobando `nvidia-smi --query-compute-apps=pid` vacío -> `stop` capa de datos.
4. **Recuperación ante OOM/cuelgue:** inspeccionar `dmesg -T | grep -i -E "nvrm|xid|oom"`, reiniciar únicamente el worker afectado, limpiar procesos GPU zombis si hubo deadlock NCCL `TP=2`, reducir `--max-num-seqs` o `gpu-memory-utilization` y asegurar `concurrency=1` en Imagen/Vídeo.
