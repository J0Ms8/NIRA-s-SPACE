# NIRA SPACE — Plan de Despliegue y Memoria en 2× NVIDIA H200 (141 GB)

- **Hardware objetivo:** 2× NVIDIA H200 (`141.0 GB` HBM3e por GPU, conectadas por NVLink, **memoria NO unificada**).
- **Alcance de este documento:** Planificación de capacidad VRAM, estrategia de residencia, auditoría del estado actual del Scheduler y especificación para la futura Fase 4.
- **Restricción respetada:** Las configuraciones activas en [models.production.h200.yaml](file:///c:/Users/JoshuaO/Desktop/NIRA%20SPACE/backend/config/models.production.h200.yaml) (`prod-h200-dual` y `prod-h200-bf16-sequential`) y [docker-compose.production.yml](file:///c:/Users/JoshuaO/Desktop/NIRA%20SPACE/infra/docker-compose.production.yml) **permanecen intactas**. Ninguna cifra marcada como `ESTIMADO` corresponde a mediciones tomadas aún en H200.

---

## 1. Modelo Real de Memoria en 2× NVIDIA H200

La VRAM nominal de **141.0 GB por GPU** **no** está 100 % disponible para pesos ni debe sumarse como un bloque plano de 282 GB:

- **Tope seguro por GPU (90 %):** `~126.9 GB` máximos utilizables por tarjeta.
- **Margen de seguridad reservado (`~14.0 GB` por GPU):** necesario para contexto CUDA (`~1.0–2.5 GB`), segmentación del allocator de PyTorch (`expandable_segments`), buffers `NCCL` (cuando hay TP=2 / FSDP), tensores de activación pico y evitar OOM por fragmentación al cargar/descargar modelos on-demand.
- **Fórmula de presupuesto por dispositivo (`ADR 003`):**
  $$\text{VRAM}_{\text{GPU}} = \text{Pesos}_{\text{shard}} + \text{KV Cache / Latentes} + \text{Activaciones pico} + \text{Overhead CUDA/NCCL} \le 126.9\text{ GB}$$

---

## 2. Tabla Completa de Pesos, VRAM Documentada vs. Estimada y Estrategia

> **Leyenda estricta:**
> - **Tamaño real:** suma verificada de blobs vía Hugging Face Hub API el `2026-12-06`.
> - **VRAM mín. doc.:** cifra citada explícitamente en el `README.md` oficial del modelo (o `Pendiente` si el autor no publicó cifra mínima oficial).
> - **VRAM rec. (`ESTIMADO`):** estimación de ingeniería para residencia estable en H200 con margen de activaciones/KV/CUDA; requiere medición real en servidor.

| Modelo | Tamaño real descarga | VRAM mín. documentada | VRAM recomendada / operativa | Margen típico (en H200 141 GB) | Estrategia recomendada | Compatibilidad co-residente |
|---|---|---|---|---|---|---|
| `Qwen/Qwen3.6-35B-A3B-FP8` | `34.92 GiB` (`37.49 GB`) | *Pendiente* (no publicada en tarjeta; pesos = `34.92 GiB`) | **`75.0 GB` (`ESTIMADO`)** *(ej. `--gpu-memory-utilization 0.55–0.60` en GPU 0)* | `~66 GB` libres si corre sola en GPU 0 (`~18–25 GB` libres para activaciones dentro del slice CUDA si se comparte) | **Residente permanente (`always_resident`) en GPU 0**, `TP=1`, `FP8` nativo Hopper + KV FP8/BF16 para `262k` | Compatible con `Qwen3-Embedding-0.6B` o bursts ligeros si `gpu_memory_utilization` se acota; ideal dejar GPU 0 dedicada al flujo interactivo. |
| `Qwen/Qwen3.6-35B-A3B` (`BF16`) | `66.99 GiB` (`71.93 GB`) | *Pendiente* (pesos = `66.99 GiB`) | **`112.0 GB` (`ESTIMADO`)** en GPU 0 (`TP=1`) o **`~60 GB/GPU` (`ESTIMADO`)** con `TP=2` NVLink | En `TP=1`: `~29 GB` totales sobre 141 GB (`~15 GB` sobre tope `126.9 GB`). En `TP=2`: amplísimo KV cache | **Alternativa BF16** (`TP=1` en GPU 0 si GPU 1 queda libre para media; o `TP=2` solo en ventana de texto/calidad sin media pesada) | `TP=1` convive con GPU 1 media/audio/RAG; `TP=2` compite directamente por memoria con GPU 1. |
| `Qwen/Qwen-Image-2512` | `53.74 GiB` (`57.70 GB`) | *Pendiente* (no publicada en tarjeta; pesos `BF16` = `53.74 GiB`) | **`68.0 GB` (`ESTIMADO`)** sin offload (`53.74 GiB` pesos + latentes/activaciones `1664×928`) | `~73 GB` libres respecto a 141 GB si corre solo en GPU 1 | **`resident_on_demand` en GPU 1** (`BF16`, sin CPU offload para máxima velocidad; opcional `text_encoder` offload si se requiriera) | Convive en GPU 1 con `Qwen3-Embedding-0.6B` / `Qwen3-ASR` / `Qwen3-TTS` si se acota memoria; **INCOMPATIBLE con `Wan2.2-*-A14B`**. |
| `Wan-AI/Wan2.2-TI2V-5B` | `31.85 GiB` (`34.20 GB`) | **`24.0 GB` (documentada)** con `--offload_model True --convert_model_dtype --t5_cpu` | **`80.0 GB` (mín. doc. sin offload)** / **`~48–60 GB` (`ESTIMADO` con `--t5_cpu`)** | `~61 GB` libres en GPU 1 sin offload | **`resident_on_demand` en GPU 1**, `BF16` con FlashAttention3 Hopper (sin offload si GPU 1 dedicada al trabajo) | Puede alternarse por lease con `Qwen-Image-2512` o coexistir solo con servicios muy ligeros; preferible lease único media por predictibilidad. |
| `Wan-AI/Wan2.2-T2V-A14B` | `117.53 GiB` (`126.20 GB`) | **`80.0 GB` (documentada)** en 1 GPU con `--offload_model True --convert_model_dtype` | **`115–125 GB` (`ESTIMADO`)** con offload de experto inactivo / `T5 CPU`; **>127 GB si todo residente sin offload** | Muy ajustado (`~16–26 GB` bajo 141 GB) si se mantienen partes residentes; holgado con offload entre experto `high_noise` y `low_noise` | **`resident_on_demand` con LEASE EXCLUSIVO de GPU 1** (`--offload_model True --convert_model_dtype`, opcional `--t5_cpu`); alternativa futura `TP/FSDP+Ulysses` 2 GPUs solo en modo batch | **ESTRICTAMENTE INCOMPATIBLE** con `Qwen-Image-2512`, `Reranker-8B` o cualquier otro servicio residente en GPU 1. |
| `Wan-AI/Wan2.2-I2V-A14B` | `117.54 GiB` (`126.21 GB`) | **`80.0 GB` (documentada)** en 1 GPU con `--offload_model True --convert_model_dtype` | **`115–125 GB` (`ESTIMADO`)** con `--offload_model True` | Mismo margen ajustado que `T2V-A14B` (`~16–26 GB`) | **`resident_on_demand` con LEASE EXCLUSIVO de GPU 1** | **ESTRICTAMENTE INCOMPATIBLE** con cualquier modelo concurrente en GPU 1. |
| `Qwen/Qwen3-ASR-1.7B` | `4.38 GiB` (`4.70 GB`) | *Pendiente* | **`8–10 GB` (`ESTIMADO`)** (`BF16`, +`~2 GB` `ESTIMADO` si acompaña `ForcedAligner-0.6B`) | `>130 GB` | Residente compartible en GPU 1 (pausable/evictable al entrar `Wan A14B`) | Convive con TTS, Embedding, Reranker y `Qwen-Image-2512` (si no excede cap); se descarga antes de `Wan A14B`. |
| `Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice` | `4.21 GiB` (`4.52 GB`) | *Pendiente* | **`7–8 GB` (`ESTIMADO`)** (`BF16` + buffers streaming 12 Hz) | `>132 GB` | Residente compartible en GPU 1 (evictable ante `Wan A14B`) | Convive con ASR, Embedding, Reranker y `Qwen-Image-2512`; se descarga antes de `Wan A14B`. |
| `Qwen/Qwen3-Embedding-0.6B` | `1.12 GiB` (`1.21 GB`) | *Pendiente* | **`2.5–3.5 GB` (`ESTIMADO`)** (`BF16/FP16`, batches `32k`) | `>137 GB` | Residente ligero (`GPU 1` por defecto o `GPU 0` si GPU 1 entra en lease exclusivo de video) | Puede mantenerse residente casi sin costo; incluso puede replicarse o tener fallback CPU temporal durante `Wan A14B`. |
| `Qwen/Qwen3-Reranker-8B` | `15.27 GiB` (`16.39 GB`) | *Pendiente* | **`20–24 GB` (`ESTIMADO`)** (`BF16/FP16` + batches `CrossEncoder`) | `>117 GB` | `resident_on_demand` / semi-residente en GPU 1; descargar antes de `Qwen-Image-2512` o `Wan A14B` si hay presión de VRAM | Convive con ASR (`10 GB`) + TTS (`8 GB`) + Embedding (`3.5 GB`) sumando `~43.5 GB` `ESTIMADO` (holgado en 141 GB). |

---

## 3. Distribución Conceptual Inicial (No Definitiva) para 2× H200

### Perfil Operativo Principal Propuesto (Modo Mixto Interactivo + Media On-Demand)

- **GPU 0 — Carril Interactivo de Alta Prioridad (Aislado de picos multimedia):**
  - `Qwen3.6-35B-A3B-FP8` (`always_resident`, `TP=1`):
    - Pesos reales: `34.92 GiB`.
    - Reserva recomendada inicial `ESTIMADO`: `--gpu-memory-utilization 0.65` (`~91.6 GB`) o hasta `0.85` (`~119.8 GB`) si GPU 0 queda dedicada 100 % a lenguaje/visión, dejando `56–84 GB` para KV cache (`262k` tokens y alta concurrencia).
    - **Ventaja clave frente a BF16:** al usar **FP8 nativo Hopper en GPU 0 (`TP=1`)**, GPU 0 **no sufre cross-GPU NVLink sync ni contención con trabajos de generación**, protegiendo la latencia P95 de chat, agentes y análisis visual/video.
    - *Nota sobre arquitectura Qwen3.6:* su diseño híbrido `3 × Gated DeltaNet + 1 × Gated Attention` (atención lineal en 75 % de capas) reduce el crecimiento de KV cache frente a Transformers puros de igual contexto (`ESTIMADO`; medir en benchmark H200).
  - Opcional en GPU 0 si GPU 1 está ocupada por `Wan A14B`: `Qwen3-Embedding-0.6B` (`~3.5 GB` `ESTIMADO`) dejando `gpu_memory_utilization <= 0.80` en vLLM.

- **GPU 1 — Piscina Especializada Gestionada por Leases (`141.0 GB`):**
  Opera en **3 sub-estados mutuamente excluyentes** controlados por el futuro Scheduler:
  1. **Sub-estado A — Servicios Interactivos Ligeros + RAG + Audio (`~43.5 GB ESTIMADO` de `126.9 GB`):**
     - `Qwen3-Embedding-0.6B` (`~3.5 GB` `ESTIMADO`) + `Qwen3-Reranker-8B` (`~22.0 GB` `ESTIMADO`) + `Qwen3-ASR-1.7B` (`~10.0 GB` `ESTIMADO`) + `Qwen3-TTS-12Hz-1.7B-CustomVoice` (`~8.0 GB` `ESTIMADO`).
     - Quedan **`~83 GB` de holgura `ESTIMADO`** en GPU 1 para concurrencia y futuras pruebas sin evicciones frecuentes.
  2. **Sub-estado B — Generación de Imágenes / Video 5B:**
     - `Qwen-Image-2512` (`~68.0 GB` `ESTIMADO`) **o** `Wan2.2-TI2V-5B` (`~48–80 GB` según offload).
     - Al entrar `Qwen-Image-2512` (`68 GB`), pueden permanecer `ASR` + `TTS` + `Embedding` (`~21.5 GB`, total `~89.5 GB` `ESTIMADO` ≤ `126.9 GB`), pero se recomienda descargar `Qwen3-Reranker-8B` (`~22 GB`) si se observan picos de activación mayores en resoluciones `1664×928`.
  3. **Sub-estado C — Generación de Video Pesada (`Wan2.2-T2V-A14B` / `Wan2.2-I2V-A14B`, LEASE EXCLUSIVO):**
     - Tamaño del checkpoint completo: `~117.54 GiB` (`high_noise 53.23 GiB + low_noise 53.23 GiB + umT5-XXL 10.58 GiB + VAE 0.47 GiB`).
     - **Regla estricta:** **Nunca compartir GPU 1 con `Qwen-Image-2512` ni con otros modelos residentes pesados.** Al iniciar un job `Wan A14B`, el Scheduler drena y descarga todos los demás modelos de GPU 1 (`free CUDA cache`), adquiere lease exclusivo sobre GPU 1 y ejecuta con `--offload_model True --convert_model_dtype` (y `--t5_cpu` si el perfil de VRAM medida supera ~`120 GB`).

---

## 4. Evaluación Técnica de Despliegue (FP8, BF16, TP, NVLink, Offloading, Carga)

- **FP8 vs. BF16:** `Qwen3.6-35B-A3B-FP8` (`34.92 GiB`) reduce el peso en memoria a la mitad respecto a `BF16` (`66.99 GiB`), permitiendo que `Qwen3.6` quepa cómodamente en una sola H200 (`TP=1`) con enorme KV cache. Usar `BF16` solo cuando benchmarks comparativos en español/código demuestren degradación medible en `FP8` (Qwen reporta paridad casi idéntica para bloque-128 FP8).
- **Tensor Parallelism (`TP=2`) & NVLink/NCCL:** Solo justificado para `Qwen3.6-35B-A3B` (`BF16`) bajo concurrencia extrema de contexto `262k` **o** si en el futuro se despliega un modelo `70B+`. `TP=2` acopla ambas GPUs vía `NCCL` sobre NVLink, bloqueando el uso independiente de GPU 1 para generación multimedia; por ello `TP=1` en GPU 0 es la arquitectura base superior para el catálogo multimodal.
- **Offloading (`--offload_model True`, `--t5_cpu`):** En `Wan2.2-A14B` (`117.54 GiB` totales con dos expertos MoE de `53.23 GiB` cada uno que actúan secuencialmente en pasos tempranos vs. tardíos de denoising), hacer offload del experto inactivo y/o del encoder `umT5-XXL` (`10.58 GiB`) a RAM del host evita OOM manteniendo alto throughput Hopper (`FlashAttention 3`), a cambio de latencia de transferencia PCIe.
- **Tiempos de carga y descarga (`ESTIMADO`, dependientes de NVMe y page cache Linux):**
  - Modelos ligeros (`1–15 GiB`: Embedding, ASR, TTS, Reranker): `~2–8 s` desde NVMe cálido (`ESTIMADO`).
  - Modelos medianos (`32–54 GiB`: Wan TI2V-5B, Qwen-Image-2512): `~8–25 s` (`ESTIMADO`).
  - `Wan2.2-A14B` (`117.5 GiB`): `~20–60 s` en frío desde NVMe (`ESTIMADO`); requiere RAM host suficiente (`>= 256 GB` recomendados en servidor H200) para page cache y `--offload_model`.

---

## 5. Auditoría Actual del Scheduler y Diseño para Futura Fase 4

### Lo que EXISTE hoy en el código (verificado):
1. **Separación de colas en Redis (`QueueNamespaces`)** ([redis_client.py](file:///c:/Users/JoshuaO/Desktop/NIRA%20SPACE/backend/app/storage/redis_client.py#L10-L34)): `nira:queue:inference:{model_id}` vs. `nira:queue:tasks:{prime|media|documents}` y endpoint `/api/v1/system/queues`.
2. **Esquema ORM `Task`** ([models.py](file:///c:/Users/JoshuaO/Desktop/NIRA%20SPACE/backend/app/storage/models.py#L206-L229)): columnas `task_type`, `queue_lane`, `status`, `priority`, `assigned_model_id`, `input_payload`, `result_payload`, `started_at`, `completed_at`.
3. **Configuración declarativa por GPU** ([model_profiles.py](file:///c:/Users/JoshuaO/Desktop/NIRA%20SPACE/backend/app/config/model_profiles.py)): `device_ids`, `tensor_parallel_size`, `nvlink_required`, `residency_policy`, `max_concurrency`.
4. **Brechas actuales (por qué NO hay Scheduler todavía):**
   - No existen productores/consumidores activos leyendo `nira:queue:tasks:media`.
   - No existen locks distribuidos por GPU (`gpu_lease:{gpu_id}`) en Redis.
   - No existe gestor dinámico de carga/descarga de workers (`load`/`unload` HTTP o señales a systemd/Docker) ni detección automática de OOM con liberación y reintento controlado.

### Política y Mecanismos Requeridos para Fase 4 (NIRA Scheduler)

| Regla / Mecanismo | Especificación |
|---|---|
| **Prioridad de colas** | **Alta:** Chat / razonamiento interactivo (`GPU 0`). **Normal:** Visión, comprensión de video (etapa VLM/ASR), ASR y TTS. **Cola multimedia (`tasks:media`):** Generación de imágenes (`Qwen-Image-2512`) y video (`Wan 2.2`), ordenadas por prioridad y antigüedad anti-inanición. |
| **Reserva y exclusividad de GPU** | Lock en Redis `nira:gpu:lease:{gpu_id}` con TTL + heartbeat del worker (`10 s`). Los jobs de `Wan2.2-T2V-A14B` / `I2V-A14B` solicitan `lease_mode="exclusive"` sobre GPU 1; `Qwen-Image-2512` jamás coexiste con `Wan2.2-A14B`. |
| **Carga / descarga dinámica y liberación** | Antes de adquirir un lease incompatible en GPU 1, el Scheduler solicita `POST /internal/unload` al worker anterior, espera confirmación de `torch.cuda.empty_cache()` y comprueba VRAM libre real (`nvidia-smi` / NVML) antes de autorizar el nuevo job. |
| **Detección OOM y recuperación** | Captura `torch.cuda.OutOfMemoryError` / exit code `137` o fallback CUDA → limpia caché del proceso o reinicia el worker de forma segura, libera el lease en `finally`, marca `Task.status = "failed"` con diagnóstico sanitizado y registra `AuditLog`. Nunca deja GPU 1 bloqueada tras un fallo. |
| **Cancelación de trabajos** | Señal de cancelación cooperativa en Redis (`nira:task:cancel:{task_id}`) verificada entre pasos de denoising (`Diffusers` / `Wan2.2` callbacks) o interrupción de subproceso media con limpieza inmediata de artefactos temporales y VRAM. |
| **Límites de concurrencia** | Enforzados por `concurrency_limit` del Model Registry + semáforos Redis por `model_id` (`concurrency_limit=1` estricto para generación de imagen/video en GPU 1; mayor concurrencia batch en `vLLM`, `ASR`, `Embedding`). |
