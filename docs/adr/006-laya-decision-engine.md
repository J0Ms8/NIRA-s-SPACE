# ADR 006: NIRA Decision Engine with Laya (`convaiinnovations/laya-multilingual`)

- **Status:** Accepted (`experimental_mode=True` pending domain fine-tuning/calibration)
- **Date:** 2026-12-04
- **Supersedes:** Earlier draft `006-hybrid-router-and-capability-selection.md`

## Context
Phase 3 requires NIRA SPACE to evaluate incoming user requests automatically across 29 extensible intent categories (`general_chat`, reasoning, coding, web research, multimodal, agent/planning, system), select compatible models via `ModelRegistryService`, enforce security/capability policies, and execute end-to-end `model="nira-auto"` flows without coupling NIRA Core to autoregressive chat inference for routing or exhausting the local RTX 5050 Laptop GPU's 8 GB VRAM budget.

## Decision

### 1. Strict 5-Layer Architecture
`NIRA Router` separates five responsibilities cleanly:
1. **NIRA Router (`app/core/router/`):** Prepares sanitized state, loads conversation context (follow-ups vs topic shifts), and orchestrates routing + `RoutingLog` persistence.
2. **Laya Decision Adapter (`app/core/decision/laya_adapter.py`):** Runtime-agnostic `DecisionEngineAdapter` implementation wrapping `laya.load(..., vegaml=False)` on CPU and returning strictly validated `choice`, `score`, and `noul` primitive outputs.
3. **Decision Policy Engine & Fallback Engine (`policy_engine.py`, `fallback.py`):** Applies configurable confidence/margin/ambiguity gates, guards security/modality/agent-reservation invariants, and enforces an ordered fallback chain (`laya -> deterministic -> llm_assisted -> clarification_or_error`) so Laya is never a single point of failure.
4. **Model Registry & Selector (`ModelRegistryService`, `ModelSelector`):** Validates `enabled`, `runtime_available`, `health_status == "healthy"`, capabilities, modalities, context window, and VRAM constraints. Rejects incompatible recommendations without silent incompatible fallback.
5. **Inference Engine (`CoreInferenceService`):** Executes selected runtime (`OllamaAdapter` in dev, `VLLMAdapter` in prod).

### 2. Model, Version, License, and Optional Dependencies
- **Model Selected:** `convaiinnovations/laya-multilingual` (~322M parameters, mmBERT-base encoder, 100+ languages). Chosen over English-only `convaiinnovations/laya` (421M) and `vegaml` default 0.8B reader to prioritize Spanish multilingual routing and CPU efficiency.
- **Resolved Hugging Face Revision SHA:** `e4e9ddf21a7b1903b7acffd8814ad4307bf63a67`
- **Package Version:** `laya==0.5.12` (with `transformers==5.26.0`, `huggingface-hub==2.6.0`, `torch==2.15.0+cpu`, `cuda_built=False`)
- **Declared License:** Apache 2.0
- **Optional Installation:** Declared strictly under `[project.optional-dependencies].decision` in `backend/pyproject.toml` and lazy-imported inside `LayaDecisionAdapter.initialize()` so core backend/test environments run even without `laya` or `torch` installed. Zero PyTorch dependencies leak into the abstract `DecisionEngineAdapter` interface, enabling future replacement by an HTTP/ONNX/Rust service.

### 3. Execution Device & Resource Budget (RTX 5050 <= 8 GB VRAM)
- Configured on **`device="cpu"`** (`LAYA_DEVICE=cpu`), loading ONLY `convaiinnovations/laya-multilingual` (`vegaml=False`) as a reusable singleton instance.
- **Measured Host Consumption (`backend/tests/benchmarks/router/results_latest.json`):**
  - Checkpoint load / init time: **`10,230.88 ms`**
  - Process RSS RAM delta: `95.56 MB -> 1,663.79 MB` (**`+1,568.23 MB`**)
  - RTX 5050 GPU VRAM (`nvidia-smi`): `676 MiB before -> 676 MiB after` (**`0 MiB` GPU VRAM used by Laya**)
  - Concurrent throughput (8 simultaneous CPU evaluations, 32 logical threads): **`4.90 s` total (`1.63 req/s`)**

### 4. Spanish Validation Benchmark & Calibration (`210` Held-Out + `56` Dev Examples)
- **Dev A/B Test (56 examples, EN vs ES criteria labels):**
  - English Stage-1 criteria: `42.86%` route accuracy, `ECE 0.4334`, `p50 = 971.3 ms`
  - Spanish Stage-1 criteria: `35.71%` route accuracy, `ECE 0.5355`, `p50 = 998.8 ms`
  - Selected `laya_criteria_lang = "en"` empirically (`+7.15 pts` route accuracy).
- **210 Held-Out Spanish Benchmark Comparison (`dataset_eval.jsonl`, 14 categories × 15):**

| System | Route Acc | Intent Acc | Macro F1 | ECE | p50 Latency | p95 Latency | Abstention | Fallback | Compat % |
|---|---|---|---|---|---|---|---|---|---|
| **A. Deterministic Rules** | `87.62%` | `77.62%` | `0.8639` | N/A | `0.080 ms` | `0.146 ms` | `17.14%` | `0.00%` | `98.1%` |
| **B. Laya Multilingual (CPU zero-shot)** | `43.81%` | `33.33%` | `0.3331` | `0.3614` | `1,039.4 ms` | `1,416.9 ms` | `52.86%` | `0.00%` | `100.0%` |
| **C. `qwen2.5:0.5b` (Ollama JSON)** | `6.19%` | `14.29%` | `0.0024` | N/A | `66.65 ms` | `81.65 ms` | N/A | N/A | N/A |
| **D. Full Hybrid (Laya + Policy + Rules)** | **`87.14%`** | **`78.10%`** | `0.7337` | **`0.1395`** | `0.100 ms` | `831.36 ms` | `10.95%` | `15.24%` | `98.1%` |

- **Register Breakdown (Eval):** System B scored `50.41%` on technical Spanish vs `34.83%` on conversational Spanish (strong on `coding` `17/18 = 94.4%` and `reasoning` `21/32 = 65.6%`, weak zero-shot separation on conversational `general_chat` `13/71` and `nira_prime` `1/16`, exhibiting uncalibrated `0.95+` confidence on misrouted trivia/chitchat). System D maintained `86.52%` conversational / `87.60%` technical route accuracy while cutting ECE from `0.3614 -> 0.1395`.
- **Calibrated Policy Thresholds:** `laya_choice_min_confidence = 0.65`, `laya_choice_min_margin = 0.20`, `laya_noul_default_threshold = 0.55`, `laya_ambiguity_abstain_threshold = 1.6`, `laya_experimental_mode = True`.

### 5. Limitations & Production Deployment Options (`2 × NVIDIA H200`)
- **Current Limitation (`experimental_mode=True`):** Untuned zero-shot `laya-multilingual` lacks sufficient accuracy/calibration on NIRA-specific Spanish domain labels to act unguarded as sole classifier; it operates strictly in experimental hybrid mode guarded by `DecisionPolicyEngine` and deterministic/LLM fallback.
- **Production (`2 × NVIDIA H200` + vLLM):**
  1. **Recommended:** Dedicated CPU microservice (or ONNX Runtime export) in an independent horizontally scaled container so H200 HBM3e stays 100% dedicated to `vLLM` continuous batching & KV caches.
  2. **Future Low-Latency Option (<40 ms):** Co-locate Laya on a lightweight GPU slice or dedicated inference pod only after fitting/calibrating on domain-labeled Spanish telemetry (`agent.calibrate` / temperature scaling) and verifying `ECE < 0.05`.
