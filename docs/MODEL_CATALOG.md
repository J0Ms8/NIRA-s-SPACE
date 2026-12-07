# NIRA SPACE — Catálogo Multimodal de Modelos para H200

- **Fecha de verificación:** 2026-12-06 (UTC 2026-12-07)
- **Fuente declarativa:** [h200_catalog.yaml](file:///c:/Users/JoshuaO/Desktop/NIRA%20SPACE/config/models/h200_catalog.yaml)
- **Método de auditoría:** Consulta directa de metadatos vía Hugging Face Hub API (`?blobs=true`), tarjetas oficiales `README.md`, archivos `config.json` / `model_index.json` y API de GitHub. **Cero pesos descargados.**
- **Estado actual de todos los modelos:** `Catalogued` (`download_status = not_downloaded`, `validation_status = unvalidated`, `availability_status = catalogued`, `routable = false`).

---

## 1. Resumen Ejecutivo y Hallazgos Críticos de Verificación

Durante la verificación contra las fichas oficiales se confirmaron los 10 candidatos con **5 matices arquitectónicos importantes** que deben respetarse antes de descargar o habilitar rutas en producción:

1. **Identificador oficial de `Qwen3.6-35B-A3B` BF16:** En Hugging Face **no existe** el repositorio `Qwen/Qwen3.6-35B-A3B-BF16` (devuelve HTTP 401). El checkpoint BF16 oficial sin cuantizar es **`Qwen/Qwen3.6-35B-A3B`** (`66.99 GiB` / `71.93 GB` decimal). Su par cuantizado oficial es **`Qwen/Qwen3.6-35B-A3B-FP8`** (`34.92 GiB` / `37.49 GB` decimal). Ambos comparten la arquitectura híbrida MoE + visión nativa `Qwen3_5MoeForConditionalGeneration` (`35.95B` totales, `~3B` activados por token) y requieren **`vllm >= 0.19.0`** (o `sglang >= 0.5.10`).
2. **`Qwen/Qwen-Image-2512` es únicamente Text-to-Image:** El pipeline publicado (`QwenImagePipeline`, `diffusers >= 0.36.0.dev0`) declara `pipeline_tag: text-to-image`. Aunque el ecosistema Qwen-Image tiene modelos de edición (`Qwen-Image-Edit`, `Qwen-Image-Edit-2509`, `Qwen-Image-Edit-2511`), **este checkpoint no soporta edición condicionada por imagen por sí solo**. Por ello se registra `modalities_input: ["text"]` y la edición de imágenes queda **pendiente** de registrar un checkpoint de edición aparte.
3. **`Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice` en español:** El modelo soporta síntesis multilingüe en 10 idiomas **incluido español** y streaming Dual-Track (`~97 ms` documentados al primer paquete), pero sus **9 timbres preconfigurados** son nativos de chino (5), inglés (2), japonés (1) y coreano (1). No existe timbre nativo en español en este checkpoint; requiere benchmark específico de naturalidad en español mexicano (con `Qwen3-TTS-12Hz-1.7B-VoiceDesign` / `-Base` como alternativa pendiente si la prosodia cross-lingual resulta insuficiente).
4. **`Qwen/Qwen3-ASR-1.7B` y marcas de tiempo:** Soporta 30 idiomas (**incluido español `es`**) y 22 dialectos en modo offline y streaming mediante `qwen-asr` (`transformers` o `vLLM`). Sin embargo, la predicción de **marcas de tiempo por palabra/segmento** requiere el modelo auxiliar `Qwen/Qwen3-ForcedAligner-0.6B` (hasta 5 minutos en 11 idiomas, incluido español) y no está disponible en modo streaming.
5. **Compatibilidad RAG (`Qwen3-Embedding-0.6B` y `Qwen3-Reranker-8B`):**
   - `Qwen3-Embedding-0.6B` produce vectores de **hasta 1024 dimensiones** (MRL `32–1024`), coincidiendo exactamente con la columna existente `DocumentChunk.embedding = Vector(1024)` en [models.py](file:///c:/Users/JoshuaO/Desktop/NIRA%20SPACE/backend/app/storage/models.py#L24-L202). Soporta `TEI`, `Sentence Transformers` y `vLLM`.
   - `Qwen3-Reranker-8B` usa arquitectura `Qwen3ForCausalLM` con scoring por logits `yes`/`no` (`1_LogitScore/`). Su ficha oficial soporta `Sentence Transformers (CrossEncoder)` y `Transformers >= 4.51.0`, **pero no declara soporte nativo de Hugging Face TEI** (`text-embeddings-inference` espera cabezales de clasificación de secuencia estándar). Se asigna `sentence-transformers` como motor objetivo principal y `TEI` queda como **pendiente / no verificado sin conversión**.

---

## 2. Catálogo Verificado de Candidatos (10 Modelos)

> **Convención de tamaños:** `GiB` = gibibytes binarios ($1024^3$ bytes), `GB (dec)` = gigabytes decimales ($1000^3$ bytes). Todos calculados directamente desde los tamaños de blobs publicados por la API de Hugging Face el **2026-12-06**.

| `model_id` | Familia | ID Oficial Hugging Face (`revision`) | Tamaño real descarga (`GiB` / `GB dec`) | Parámetros reales y dtypes | Contexto / Res. / Duración máx. | Motor previsto | Estado candidato |
|---|---|---|---|---|---|---|---|
| `qwen3-6-35b-a3b-fp8` | `language_multimodal` | `Qwen/Qwen3.6-35B-A3B-FP8` (`c653bba46dfa`) | `34.92 GiB` (`37.49 GB`) | `35.95B` (`~3B` act.): `34.45B F8_E4M3` + `1.50B BF16` | `262,144` tokens (hasta `1,010,000` YaRN) | `vLLM >= 0.19.0` | **Candidato primario (NIRA Prime + VLM)** |
| `qwen3-6-35b-a3b-bf16` | `language_multimodal` | `Qwen/Qwen3.6-35B-A3B` (`345d467b117d`) | `66.99 GiB` (`71.93 GB`) | `35.95B` (`~3B` act.): `35.95B BF16` | `262,144` tokens (hasta `1,010,000` YaRN) | `vLLM >= 0.19.0` | **Candidato alternativo alta precisión / TP=2** |
| `qwen-image-2512` | `image_generation` | `Qwen/Qwen-Image-2512` (`25468b98e327`) | `53.74 GiB` (`57.70 GB`) | `20.43B` MMDiT (`BF16`) + `Qwen2.5-VL` (`15.45 GiB`) + VAE (`0.24 GiB`) | `1664×928` (`16:9`), `1328×1328` (`1:1`), `928×1664` (`9:16`) | `PyTorch / Diffusers >= 0.36.0.dev0` | **Candidato T2I** *(edición requiere otro checkpoint)* |
| `wan2-2-ti2v-5b` | `video_generation` | `Wan-AI/Wan2.2-TI2V-5B` (`921dbaf3f167`) | `31.85 GiB` (`34.20 GB`) | `5B` DiT (`18.63 GiB`) + `umT5-XXL` (`10.58 GiB`) + `Wan2.2-VAE` (`2.63 GiB`) | `1280×704` / `704×1280` (`720P@24fps`, `5s` base) | `Wan 2.2 PyTorch` *(o `-Diffusers`)* | **Candidato video rápido T2V+I2V** |
| `wan2-2-t2v-a14b` | `video_generation` | `Wan-AI/Wan2.2-T2V-A14B` (`c8c270b13ee0`) | `117.53 GiB` (`126.20 GB`) | `27B` MoE (`14B` act.: `53.23×2 GiB`) + `umT5-XXL` (`10.58 GiB`) + VAE (`0.47 GiB`) | `1280×720` (`480P` / `720P`, `5s` base) | `Wan 2.2 PyTorch` *(o `-Diffusers`)* | **Candidato T2V alta calidad (GPU exclusiva)** |
| `wan2-2-i2v-a14b` | `video_generation` | `Wan-AI/Wan2.2-I2V-A14B` (`206a9ee1b7bf`) | `117.54 GiB` (`126.21 GB`) | `27B` MoE (`14B` act.: `53.23×2 GiB`) + `umT5-XXL` (`10.58 GiB`) + VAE (`0.47 GiB`) | `1280×720` (`480P` / `720P`, `5s` base) | `Wan 2.2 PyTorch` *(o `-Diffusers`)* | **Candidato I2V alta calidad (GPU exclusiva)** |
| `qwen3-asr-1-7b` | `audio_recognition` | `Qwen/Qwen3-ASR-1.7B` (`7278e1e70fe2`) | `4.38 GiB` (`4.70 GB`) | `2.35B` (`2,349,217,408 BF16`) | N/A *(audio largo soportado; aligner ≤ 5 min)* | `qwen-asr` (`vLLM` o `Transformers`) | **Candidato ASR** *(timestamps requieren `ForcedAligner-0.6B`)* |
| `qwen3-tts-12hz-1-7b-customvoice` | `audio_generation` | `Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice` (`0c0e3051f131`) | `4.21 GiB` (`4.52 GB`) | `1.92B` (`1,916,676,352 BF16`, incl. tokenizer `0.64 GiB`) | N/A *(streaming 12 Hz, ~97 ms lat. 1er paquete)* | `qwen-tts` (`Transformers + FA2`) | **Candidato TTS bajo validación español** |
| `qwen3-embedding-0-6b` | `rag_embedding` | `Qwen/Qwen3-Embedding-0.6B` (`97b0c614be4d`) | `1.12 GiB` (`1.21 GB`) | `0.60B` (`595,776,512 BF16`) | `32,768` tokens, vec `1024-d` (MRL `32–1024`) | `TEI` / `Sentence Transformers` / `vLLM` | **Candidato RAG Embeddings** *(match exacto `Vector(1024)`)* |
| `qwen3-reranker-8b` | `rag_reranking` | `Qwen/Qwen3-Reranker-8B` (`77d193c791ed`) | `15.27 GiB` (`16.39 GB`) | `8.19B` (`8,188,548,096 BF16`) | `32,768` doc. (`40,960` en `config.json`) | `Sentence Transformers (CrossEncoder)` | **Candidato RAG Reranking** *(TEI no verificado)* |

### Modelos / Complementos Pendientes Identificados

1. **`Qwen/Qwen-Image-Edit-2511`** (u otra variante oficial `Qwen-Image-Edit*`): requerido si NIRA ofrecerá **edición condicionada por imagen**, ya que `Qwen-Image-2512` es únicamente `text-to-image`.
2. **`Qwen/Qwen3-ForcedAligner-0.6B`**: requerido si la tubería de **comprensión de video** o transcripción exige marcas de tiempo precisas en `Qwen3-ASR-1.7B`.
3. **`Qwen/Qwen3-TTS-12Hz-1.7B-VoiceDesign` / `-Base`**: evaluar si `CustomVoice` no alcanza naturalidad suficiente en español mexicano con sus 9 voces preset.
4. **Modelo especializado `NIRA Code` en línea Qwen3.6:** la familia `Qwen3.6-35B-A3B` obtuvo `75.0` en `SWE-bench Verified` según su ficha oficial; validar en benchmarks si reemplaza o complementa a `Qwen2.5-Coder-32B-Instruct`. *(Las configs activas `prod-h200-dual` y `prod-h200-bf16-sequential` no se modifican en esta fase).*

---

## 3. Esquema Extendido del Model Registry (Sin Registro Paralelo)

En cumplimiento de la restricción arquitectónica, **no se crea un segundo registro paralelo**. NIRA SPACE ya cuenta con el Model Registry único sobre PostgreSQL en `ModelRecordORM` ([models.py](file:///c:/Users/JoshuaO/Desktop/NIRA%20SPACE/backend/app/storage/models.py#L89-L125)), validado por [schemas.py](file:///c:/Users/JoshuaO/Desktop/NIRA%20SPACE/backend/app/core/registry/schemas.py) y expuesto vía `ModelRegistryService` ([service.py](file:///c:/Users/JoshuaO/Desktop/NIRA%20SPACE/backend/app/core/registry/service.py)).

Para incorporar la capa formal de catálogo H200 manteniendo compatibilidad retroactiva con Fase 1–3, el manifiesto [h200_catalog.yaml](file:///c:/Users/JoshuaO/Desktop/NIRA%20SPACE/config/models/h200_catalog.yaml) define los 26 campos requeridos y documenta su mapeo directo hacia una futura migración Alembic sobre `models`:

| Campo requerido del Catálogo | Columna actual en `ModelRecordORM` / Acción futura | Tipo / Restricción |
|---|---|---|
| `model_id` | `models.id` *(ya existe)* | `String(128)` PK |
| `model_name` | `models.runtime_model_id` / `models.name` *(ya existen; añadir `catalog_name` o distinguir slug vs HF ID)* | `String(255)` |
| `model_family` | *Añadir en migración futura* (`models.model_family`, o en `inference_config` temporalmente) | `String(64)` |
| `provider` | `models.provider` *(ya existe)* | `String(64)` |
| `revision` | *Añadir `models.revision`* (commit SHA verificado de HF para reproducibilidad) | `String(64)` |
| `source_url` | *Añadir `models.source_url`* (nunca exponer `endpoint` interno en API pública; `source_url` sí es metadato público) | `String(512)` |
| `license` | *Añadir `models.license`* | `String(128)` |
| `modalities_input`, `modalities_output` | `models.modalities["input"]` / `["output"]` *(ya existe)* | JSONB `{"input":[], "output":[]}` |
| `parameter_count` | *Añadir `models.parameter_count`* | `String(128)` |
| `precision` | *Añadir `models.precision`* | `String(64)` |
| `quantization` | `models.quantization` *(ya existe)* | `String(64)` |
| `artifact_size` | `models.estimated_size_gb` *(ya existe; añadir bandera `artifact_size_source`)* | `Float` (GiB) |
| `inference_engine` | `models.runtime` *(extender enum más allá de `ollama`/`vllm`/`future` hacia `diffusers`, `wan2.2-pytorch`, `qwen-asr`, `qwen-tts`, `tei`, `sentence-transformers`)* | `String(64)` |
| `engine_version` | *Añadir `models.engine_version`* | `String(128)` |
| `minimum_vram` | *Añadir `models.minimum_vram_gb` (nullable; `None` si pendiente)* | `Float \| None` |
| `recommended_vram` | `models.estimated_vram_gb` *(ya existe)* | `Float` (GB) |
| `recommended_gpu` | `models.gpu_assignment["device_ids"]` *(ya existe)* | JSONB `GPUAssignment` |
| `supported_profiles` | *Añadir `models.supported_profiles`* | JSONB `list[str]` |
| `maximum_context` | `models.context_window` *(ya existe; permitir `nullable=True` para modelos de imagen/video/audio sin ventana de tokens)* | `Integer \| None` |
| `maximum_resolution` | *Añadir `models.maximum_resolution`* | `String(128) \| None` |
| `maximum_video_duration` | *Añadir `models.maximum_video_duration_sec`* | `Float \| None` |
| `concurrency_limit` | `models.max_concurrency` *(ya existe)* | `Integer` |
| `download_status` | *Añadir `models.download_status`* (`not_downloaded \| downloading \| downloaded \| failed`) | `String(32)` |
| `validation_status` | *Añadir `models.validation_status`* (`unvalidated \| validating \| validated \| failed`) | `String(32)` |
| `availability_status` | Evolución formal de `models.status` (`catalogued \| downloaded \| validated \| available \| disabled`) + booleano derivado `routable` | `String(32)` |

---

## 4. Ciclo de Vida Estricto de 5 Estados

Un modelo catalogado **nunca** es enrutable ni invocable hasta superar descarga y validación reproducible:

```
[Catalogued] ──(Descarga + verificación SHA)──> [Downloaded] ──(Suite Benchmark + VRAM OK)──> [Validated] ──(Admin Enable + Runtime Healthy)──> [Available]
      │                                               │                                            │                                                   │
      └───────────────────────────────────────────────┴────────────────────────────────────────────┴───────────────(Admin Disable / Error)───────> [Disabled]
```

| Estado de ciclo de vida | `download_status` | `validation_status` | `enabled` | `runtime_available` | `health_status` | `routable` |
|---|---|---|---|---|---|---|
| **Catalogued** | `not_downloaded` | `unvalidated` | `false` | `false` | `unknown` | **`false`** |
| **Downloaded** | `downloaded` | `unvalidated` | `false` | `false` / `true` | `unknown` | **`false`** |
| **Validated** | `downloaded` | `validated` | `false` | `true` / `false` | `unknown` / `healthy` | **`false`** |
| **Available** | `downloaded` | `validated` | `true` | `true` | `healthy` | **`true`** |
| **Disabled** | *(cualquiera)* | *(cualquiera)* | `false` | *(cualquiera)* | *(cualquiera)* | **`false`** |

> **Regla inviolable:** Ningún `Catalogued`, `Downloaded` o `Validated` puede ser seleccionado por `NIRA Router` (`ModelSelector` exige `routable = true`) ni por `MANUAL` mode.
