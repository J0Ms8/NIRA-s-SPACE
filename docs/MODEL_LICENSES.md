# NIRA SPACE — Auditoría de Fuentes y Licencias de Modelos (H200)

- **Fecha de verificación:** 2026-12-06 (UTC 2026-12-07)
- **Fuentes consultadas:**
  - Hugging Face Hub REST API (`https://huggingface.co/api/models/<repo>?blobs=true`)
  - Tarjetas oficiales `README.md`, `LICENSE` y archivos de configuración en `huggingface.co/<owner>/<repo>/raw/main/...`
  - GitHub REST API (`https://api.github.com/repos/<org>/<repo>`) para repositorios oficiales de código
- **Alcance:** Auditoría documental previa a descarga. No se aceptaron términos gated ni se descargaron pesos.

---

## 1. Matriz Verificada de Licencias, Repositorios y Restricciones

| Modelo | ID Oficial Hugging Face | Organización | Repositorio Oficial de Código | Licencia Declarada (HF / GitHub) | Archivo `LICENSE` en raíz HF | ¿Gated? | Condiciones Adicionales y Restricciones Conocidas |
|---|---|---|---|---|---|---|---|
| `Qwen3.6-35B-A3B-FP8` | `Qwen/Qwen3.6-35B-A3B-FP8` | Qwen (Alibaba Cloud) | [QwenLM/Qwen3.5](https://github.com/QwenLM/Qwen3.5) *(redirige a `Qwen3.8`)* | `apache-2.0` (HF + GitHub `Apache-2.0`) | Sí (`LICENSE`) | No | Sin restricciones comerciales adicionales detectadas bajo Apache 2.0. Requiere conservar atribución/licencia Apache 2.0 en redistribución. |
| `Qwen3.6-35B-A3B-BF16` *(oficial sin sufijo)* | `Qwen/Qwen3.6-35B-A3B` *(el sufijo `-BF16` no existe en HF, retorna `401`)* | Qwen (Alibaba Cloud) | [QwenLM/Qwen3.5](https://github.com/QwenLM/Qwen3.5) *(redirige a `Qwen3.8`)* | `apache-2.0` (HF + GitHub `Apache-2.0`) | Sí (`LICENSE`) | No | Misma licencia y condiciones que la variante FP8; verificar que el script de descarga apunte a `Qwen/Qwen3.6-35B-A3B`. |
| `Qwen-Image-2512` | `Qwen/Qwen-Image-2512` | Qwen (Alibaba Cloud) | [QwenLM/Qwen-Image](https://github.com/QwenLM/Qwen-Image) | `apache-2.0` (frontmatter HF + GitHub `Apache-2.0`) | **No** *(sí existe en GitHub)* | No | Capacidad estricta `text-to-image`; la edición condicionada por imagen reside en repositorios separados (`Qwen-Image-Edit*`). |
| `Wan2.2-TI2V-5B` | `Wan-AI/Wan2.2-TI2V-5B` | Wan-AI (Alibaba Wan Team) | [Wan-Video/Wan2.2](https://github.com/Wan-Video/Wan2.2) | `apache-2.0` (HF + GitHub `Apache-2.0` vía `LICENSE.txt`) | **No** *(sí existe `LICENSE.txt` en GitHub)* | No | **Cláusula de uso responsable en README:** sin reclamo de derechos sobre contenidos generados; el operador es responsable de no generar contenido ilegal, dañino, de desinformación, difusión de PII dañina ni contra poblaciones vulnerables. |
| `Wan2.2-T2V-A14B` | `Wan-AI/Wan2.2-T2V-A14B` | Wan-AI (Alibaba Wan Team) | [Wan-Video/Wan2.2](https://github.com/Wan-Video/Wan2.2) | `apache-2.0` (HF + GitHub `Apache-2.0` vía `LICENSE.txt`) | **No** *(sí existe `LICENSE.txt` en GitHub)* | No | Misma **cláusula de uso responsable** de Wan 2.2. |
| `Wan2.2-I2V-A14B` | `Wan-AI/Wan2.2-I2V-A14B` | Wan-AI (Alibaba Wan Team) | [Wan-Video/Wan2.2](https://github.com/Wan-Video/Wan2.2) | `apache-2.0` (HF + GitHub `Apache-2.0` vía `LICENSE.txt`) | **No** *(sí existe `LICENSE.txt` en GitHub)* | No | Misma **cláusula de uso responsable** de Wan 2.2. |
| `Qwen3-ASR-1.7B` | `Qwen/Qwen3-ASR-1.7B` | Qwen (Alibaba Cloud) | [QwenLM/Qwen3-ASR](https://github.com/QwenLM/Qwen3-ASR) | `apache-2.0` (frontmatter HF + GitHub `Apache-2.0`) | **No** *(sí existe en GitHub)* | No | Si se añade `Qwen/Qwen3-ForcedAligner-0.6B` para timestamps, debe auditarse su ficha antes de descargarlo (también familia Qwen3-ASR). |
| `Qwen3-TTS-12Hz-1.7B-CustomVoice` | `Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice` | Qwen (Alibaba Cloud) | [QwenLM/Qwen3-TTS](https://github.com/QwenLM/Qwen3-TTS) | `apache-2.0` (frontmatter HF + GitHub `Apache-2.0`) | **No** *(sí existe en GitHub)* | No | Incluye `speech_tokenizer/` dentro del mismo repo (`4.21 GiB` totales). Cumplir avisos legales de clonación/uso de voz en entornos productivos si se evalúan variantes `-Base`. |
| `Qwen3-Embedding-0.6B` | `Qwen/Qwen3-Embedding-0.6B` | Qwen (Alibaba Cloud) | [QwenLM/Qwen3-Embedding](https://github.com/QwenLM/Qwen3-Embedding) | `apache-2.0` *(solo en frontmatter YAML de HF)* | **No** *(tampoco detectado archivo SPDX `LICENSE` en raíz de GitHub)* | No | **Pendiente legal menor:** archivar captura de tarjeta HF + solicitar/verificar archivo `LICENSE` explícito del código en `QwenLM/Qwen3-Embedding` antes de auditoría externa. |
| `Qwen3-Reranker-8B` | `Qwen/Qwen3-Reranker-8B` | Qwen (Alibaba Cloud) | [QwenLM/Qwen3-Embedding](https://github.com/QwenLM/Qwen3-Embedding) | `apache-2.0` *(solo en frontmatter YAML de HF)* | **No** *(tampoco detectado archivo SPDX `LICENSE` en raíz de GitHub)* | No | Mismo **pendiente legal menor** de ausencia de archivo `LICENSE` en raíz del repo GitHub/HF. |

---

## 2. Reglas de Formatos, Cuantización y Compatibilidad (No Intercambiables)

No todos los artefactos publicados ni los formatos cuantizados son intercambiables entre motores:

1. **FP8 bloque 128 (`Qwen3.6-35B-A3B-FP8`) vs. BF16 (`Qwen3.6-35B-A3B`):**
   - El checkpoint FP8 oficial utiliza cuantización **fine-grained `fp8` (`F8_E4M3`) con `weight_block_size: [128, 128]`** y activaciones dinámicas, manteniendo en `BF16` los bloques visuales (`model.visual.*`), `mtp.*`, `gate`, `linear_attn` y `norm`.
   - Requiere GPU con soporte nativo FP8 Hopper (`SM90`, NVIDIA H200 cumple) y **`vLLM >= 0.19.0`** (o `SGLang >= 0.5.10`). No es equivalente a FP8 per-tensor genérico ni a GGUF/AWQ/GPTQ.
2. **Checkpoints nativos Wan 2.2 (`.safetensors` + `.pth`) vs. `-Diffusers`:**
   - Los repositorios primarios `Wan-AI/Wan2.2-*` combinan pesos DiT en `.safetensors` con **`models_t5_umt5-xxl-enc-bf16.pth`** y **`Wan2.2_VAE.pth` / `Wan2.1_VAE.pth`** en formato `.pth` oficial para `Wan-Video/Wan2.2/generate.py`.
   - Existen repositorios espejo oficiales separados para Diffusers (`Wan-AI/Wan2.2-TI2V-5B-Diffusers`, etc.); **no se debe asumir que los archivos `.pth` se cargan directamente con `DiffusionPipeline.from_pretrained` sin usar la variante `-Diffusers` o el cargador oficial.**
3. **Qwen-Image-2512 Diffusers vs. Comfy/GGUF comunitarios:**
   - `Qwen/Qwen-Image-2512` usa estructura multi-carpeta `Diffusers 0.36.0.dev0+` (`text_encoder` + `transformer` + `vae` en BF16 = `53.74 GiB`). Los pesos FP8/GGUF comunitarios (ej. `Comfy-Org/Qwen-Image`) son artefactos de terceros con revisión, licencia y calidad diferenciadas y **no forman parte del catálogo oficial aprobado** sin una entrada y verificación propias.
4. **Qwen3-Reranker-8B (`1_LogitScore/`):**
   - No es un `SequenceClassification` tradicional: calcula probabilidad comparando los tokens `"yes"` y `"no"` sobre `AutoModelForCausalLM`. Por ello `Sentence Transformers CrossEncoder` y `Transformers >= 4.51.0` lo soportan nativamente, mientras que **TEI queda marcado como no verificado / incompatible sin conversión explícita**.

---

## 3. Checklist Obligatorio Pre-Descarga en H200

- [ ] Fijar los `revision` SHA exactos en el script de descarga (no usar `main` mutable en producción).
- [ ] Almacenar una copia de la licencia y NOTICE (`LICENSE`, fecha y SHA) junto al almacenamiento local en el servidor H200.
- [ ] Aplicar políticas de moderación y auditoría (`AuditLog`) acordes a la cláusula de uso responsable de Wan 2.2 antes de habilitar generación de video para usuarios finales.
- [ ] Resolver el pendiente legal de archivo `LICENSE` en `QwenLM/Qwen3-Embedding` / HF para `Qwen3-Embedding-0.6B` y `Qwen3-Reranker-8B`.
