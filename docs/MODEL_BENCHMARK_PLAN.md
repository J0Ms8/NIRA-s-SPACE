# NIRA SPACE — Plan de Benchmarking y Validación Reproducible

Este documento define el protocolo estándar de evaluación para promover modelos desde **`Catalogued`** / **`Downloaded`** hasta **`Validated`** y **`Available`**.

> **Regla estricta:** Ningún modelo puede marcarse como `Validated` sin un reporte reproducible en JSON archivado junto a su `revision` exacta de Hugging Face, versión de motor, cuantización y hardware medido.

---

## 1. Separación Estricta: Qué se Valida en Laptop vs. Obligatorio en H200

| Tipo de Prueba | Entorno | Qué se valida realmente |
|---|---|---|
| **Laptop (RTX 5050 8 GB + Docker Desktop)** | Pre-migración local | - Validación de esquema YAML ([h200_catalog.yaml](file:///c:/Users/JoshuaO/Desktop/NIRA%20SPACE/config/models/h200_catalog.yaml)) e invariantes `Catalogued`/`routable=false`.<br>- Contratos HTTP, RBAC, colas Redis, persistencia PostgreSQL/`pgvector`, streams SSE y manejo de cancelación.<br>- Suite unitaria y contratos de `NIRA Router` / Laya.<br>- Validación funcional básica de `FFmpeg` (demux/extracción de frames) con muestras locales cuando se implemente el módulo.<br>- *Opcional si se desea prueba mínima RAG:* `Qwen3-Embedding-0.6B` (`1.12 GiB`) podría probarse funcionalmente en CPU/8 GB en una fase dedicada de RAG, pero no el catálogo completo H200. |
| **Servidor 2× NVIDIA H200 (141 GB)** | Post-despliegue / Pre-producción | - Descarga verificada por SHA de todos los checkpoints H200.<br>- **Todos** los benchmarks de calidad, latencia, throughput, concurrencia, VRAM real medida (`NVML`/`nvidia-smi`), tiempos reales de carga/descarga y estabilidad bajo carga sostenida (`20B+`, `35B`, `117 GiB` Wan A14B, `8B` Reranker). |

---

## 2. Suite de Evaluación por Dimensión (15 Dimensiones Requeridas)

### A. Lenguaje, Razonamiento, Herramientas y Español (`Qwen3.6-35B-A3B` FP8 vs. BF16)
1. **Calidad de respuestas en español (incl. español mexicano):** conjunto fijo de prompts multi-dominio (técnico, redacción formal, modismos cotidianos ES-MX, instrucciones estrictas de formato) evaluado por rúbrica (precisión, coherencia, ausencia de anglicismos/mezcla chino-inglés, seguimiento de formato). Comparar **FP8 vs. BF16** en idénticas semillas/parámetros.
2. **Calidad de razonamiento:** problemas matemáticos y lógicos multi-paso (modo `enable_thinking=true` vs. `false`, `preserve_thinking=true` multi-turno). Medir exactitud final y tokens de pensamiento consumidos.
3. **Uso de herramientas (`tool_calling`):** 20+ escenarios multi-turno con esquemas Pydantic estrictos (llamadas paralelas, parámetros faltantes, recuperación ante error de herramienta, JSON estricto con `--tool-call-parser qwen3_coder`).

### B. Visión y Comprensión de Video (`Qwen3.6-35B-A3B-*` + `FFmpeg` + `Qwen3-ASR-1.7B`)
4. **Análisis de imágenes:** OCR de documentos escaneados/facturas/tablas en español, lectura de gráficas técnicas, UI screenshots e imágenes ambiguas (resolución nativa y compresión). Medir tasa de alucinación OCR y exactitud estructural JSON.
5. **Comprensión de video:** clips cortos (15 s–2 min) y medianos (5–10 min) con cambios de escena + voz en español + texto en pantalla. Verificar:
   - Exactitud de extracción temporal de frames (`FFmpeg`) y marcas de tiempo `[t_start - t_end]`.
   - Coherencia entre pista visual y transcripción ASR en el resumen sintetizado por NIRA Core.

### C. Audio: ASR y TTS en Español Mexicano (`Qwen3-ASR-1.7B`, `Qwen3-TTS-12Hz-1.7B-CustomVoice`)
6. **Transcripción en español mexicano (ASR):** corpus controlado con audio limpio, ruido de fondo moderado, vocabulario técnico bilingüe (spanglish técnico TI) y números/fechas. Métricas: **WER**, **CER**, detección de idioma (`Spanish`), latencia TTFB en streaming y precisión de timestamps (si se añade `ForcedAligner-0.6B`).
7. **Naturalidad de voz (TTS):** pruebas MOS (Mean Opinion Score 1–5 por evaluadores humanos) y auditoría de acento en español mexicano probando las voces preset de `CustomVoice` con `language="Spanish"` e `instruct` prosódico. Medir latencia a primer chunk de audio (contrastar contra `~97 ms` documentados) y RTF (Real-Time Factor). *Criterio de salida:* si el acento extranjero de las voces preset no supera umbral aceptable en ES-MX, abrir tarea para evaluar `VoiceDesign`/`Base`.

### D. Generación Multimedia (`Qwen-Image-2512`, `Wan2.2-TI2V-5B`, `Wan2.2-T2V-A14B`, `Wan2.2-I2V-A14B`)
8. **Calidad de generación de imágenes:** batería de 15 prompts en español e inglés (retrato humano realista, detalle natural, renderizado de texto incrustado en español, composición arquitectónica) en `1328×1328` y `1664×928` (`50 steps`, `true_cfg_scale=4.0`). Evaluar fidelidad al prompt, artefactos anatómicos, legibilidad textual y tiempo por imagen.
9. **Calidad de generación de video:** batería comparativa `Wan2.2-TI2V-5B` vs. `T2V-A14B` vs. `I2V-A14B` en `480P` y `720P` (`5 s`, `24 fps`). Evaluar consistencia temporal, deformación en movimiento complejo, respeto a la imagen origen en I2V y tiempo total de render con y sin `--offload_model` / `--t5_cpu`.

### E. RAG (`Qwen3-Embedding-0.6B` + `Qwen3-Reranker-8B`)
- Validar sobre corpus documental real en español + código del repositorio (`pgvector Vector(1024)`): Recall@10 (embeddings solos) vs. NDCG@5 / MRR (tras `Qwen3-Reranker-8B` con `CrossEncoder` + `instruct`), además de verificar uso de memoria y compatibilidad de puntuación (`logit -> sigmoid [0..1]`).

### F. Rendimiento, Recursos y Estabilidad Operativa (H200)
10. **Latencia:** TTFT (Time to First Token) y TPOT (Time Per Output Token) en vLLM a contextos `4k`, `32k`, `128k` y `262k`; TTFB en TTS/ASR; tiempo end-to-end por imagen/clip.
11. **Throughput:** tokens/segundo totales agregados y solicitudes/minuto bajo tráfico mixto.
12. **Concurrencia:** pruebas escalonadas `1, 4, 8, 16` streams simultáneos en `Qwen3.6-35B-A3B-FP8` en GPU 0 **mientras** GPU 1 ejecuta: (a) ASR+TTS+RAG, (b) `Qwen-Image-2512`, y (c) `Wan2.2-A14B` exclusivo, midiendo impacto cruzado sobre GPU 0.
13. **VRAM:** muestreo continuo a `1 Hz` vía NVML/`nvidia-smi` registrando VRAM base tras carga, pico durante inferencia/generación y residual tras descarga (`assert residual == baseline` para detectar memory leaks).
14. **Estabilidad:** prueba soak de 4 horas con requests mixtos, cancelaciones abortivas SSE/HTTP y al menos 20 ciclos alternos entre `Qwen-Image-2512` ↔ `Wan2.2-A14B` en GPU 1 sin OOM ni locks colgados.
15. **Tiempo de carga y descarga:** medir `cold_load_seconds` (disco NVMe → GPU lista para `/health` `200`) y `unload_seconds` (liberación efectiva de VRAM) para cada modelo on-demand.

---

## 3. Formato Estándar de Reporte de Benchmark y Criterio de Promoción

Cada ejecución en H200 debe producir un archivo JSON inmutable antes de promover cualquier modelo de `Downloaded` → `Validated`:

```json
{
  "model_id": "qwen3-6-35b-a3b-fp8",
  "hf_repo": "Qwen/Qwen3.6-35B-A3B-FP8",
  "revision": "c653bba46dfa",
  "engine": "vllm",
  "engine_version": "0.19.x",
  "hardware": {"gpu": "NVIDIA H200", "device_ids": [0], "tp": 1},
  "timestamp_utc": "2026-12-XXT00:00:00Z",
  "vram_measured_gb": {"baseline": 0.0, "peak": 0.0, "post_unload": 0.0},
  "load_time_s": 0.0,
  "unload_time_s": 0.0,
  "latency": {"ttft_p50_ms": 0.0, "ttft_p95_ms": 0.0, "tok_per_s": 0.0},
  "quality_scores": {"es_mx_rubric": 0.0, "tool_call_pass_rate": 0.0},
  "verdict": "passed | failed"
}
```

**Criterios obligatorios de promoción:**
- Cero errores OOM ni fugas de memoria (`post_unload` dentro de `±0.5 GB` del estado previo).
- Latencia P95 y pico VRAM dentro del margen `<= 126.9 GB` por GPU.
- Revisión humana aprobada en calidad en español (chat, TTS ES-MX, OCR/video).
- Registro en `AuditLog` del administrador que promueve el modelo de `Validated` → `Available`.
