# NIRA SPACE — Service & API Contracts

All service boundaries are defined via strict Pydantic v2 schemas and abstract interfaces.

---

## 1. Model Registry Contract (`ModelRecord`)

`NIRA Router` and `NIRA Scheduler` must **never** hardcode model names; they query `ModelRegistryService`.

```json
{
  "id": "nira-general",
  "name": "NIRA General",
  "description": "General-purpose local assistant",
  "provider": "ollama",
  "runtime": "ollama",
  "runtime_model_id": "granite4:7b-a1b-h",
  "endpoint": "http://127.0.0.1:11434",
  "modalities": {
    "input": ["text"],
    "output": ["text"]
  },
  "capabilities": ["text", "streaming", "tool_calling"],
  "estimated_size_gb": 3.94,
  "estimated_vram_gb": 5.4,
  "quantization": "Q4_K_M",
  "gpu_assignment": {
    "device_ids": [0],
    "tensor_parallel_size": 1,
    "nvlink_required": false,
    "max_vram_gb": 8.0
  },
  "residency_policy": "resident_on_demand",
  "status": "available",
  "priority": 50,
  "context_window": 8192,
  "max_concurrency": 1,
  "experimental_local": false,
  "inference_config": {
    "temperature": 0.4,
    "kv_cache_gb_per_seq": 0.55
  }
}
```

### Registry Operations
- `register_model(record)`, `update_model(model_id, patch)`, `delete_model(model_id)`
- `get_model(model_id)`
- `query_models(capabilities, input_modalities, output_modalities, statuses)`
- `check_connectivity(model_id)` / `sync_runtime_availability()`

---

## 2. Inference Adapter Contract (`InferenceAdapter` + `AdapterCapabilities`)

Runtimes declare explicit feature parity instead of assuming identical behavior:

| Capability Flag | `OllamaAdapter` (DEV) | `VLLMAdapter` (PROD H200) |
|---|---|---|
| `supports_streaming` | `true` | `true` |
| `supports_tool_calling` | Per-model registry flag | `true` |
| `supports_vision` | Per-model registry flag | Per-model VLM flag |
| `supports_embeddings` | `true` (`/api/embed`) | `true` (embedding worker) |
| `supports_continuous_batching` | `false` | `true` (native vLLM engine) |
| `supports_tensor_parallelism` | `false` | `true` (NVLink TP) |
| `supports_kv_cache_metrics` | `false` | `true` (Prometheus metrics) |
| `supports_explicit_keep_alive` | `true` | `false` |

Methods:
- `get_capabilities() -> AdapterCapabilities`
- `health_check() -> RuntimeHealth`
- `list_models() -> list[ModelInfo]`
- `get_model_info(model_name: str) -> ModelInfo`
- `generate(request: GenerationRequest) -> GenerationResponse`
- `generate_stream(request: GenerationRequest) -> AsyncIterator[StreamChunk]`
- `chat(request: GenerationRequest) -> GenerationResponse`
- `chat_stream(request: GenerationRequest) -> AsyncIterator[StreamChunk]`
- `close() -> None`

---

## 3. `NIRA Router` & `DecisionEngineAdapter` Contracts

`NIRA Router` separates five responsibilities cleanly: `NiraRouterService` -> `DecisionEngineAdapter` (e.g., `LayaDecisionAdapter` on CPU using `convaiinnovations/laya-multilingual`) -> `DecisionPolicyEngine` (+ `DecisionFallbackEngine`) -> `ModelRegistryService` / `ModelSelector` -> `CoreInferenceService`.

### `DecisionEngineAdapter` (`backend/app/core/decision/base.py`)
- Runtime-agnostic abstract interface (`initialize()`, `is_available()`, `health()`, `evaluate(state, questions)`, `close()`) free of PyTorch/Laya lock-in (allowing future ONNX/HTTP/Rust services).
- Typed primitives (`backend/app/core/decision/schemas.py`):
  - `ChoiceQuestion` (`2 <= len(criteria) < 20` enforced by validator) -> `ChoiceResult` (`choice`, `probabilities`, `confidence`, `top1_prob`, `top2_prob`, `margin`).
  - `ScoreQuestion` (`2..10` ordered levels) -> `ScoreResult` (`score`, `rounded_level`, `level_label`, `legend`, `probabilities`, `confidence`).
  - `NoulQuestion` -> `NoulResult` (`p_true`, `threshold`, `decision_bool`, `confidence`).

### `RouterPreviewRequest` / `RouterClassifyRequest`
- `message: str`, `messages: list[ChatMessage]`, `conversation_id: UUID | None`, `attachments: list[dict]`, `stream: bool`, `tools: list[dict] | None`, `response_format`, `use_llm_classifier: bool`.

### `RoutingDecision` (`backend/app/core/router/schemas.py`)
- Core fields: `intent` (29 `IntentCategory` values), `task_type`, `modality`, `complexity`, `required_capabilities`, `preferred_capabilities`, `selected_model`, `selected_runtime_model_id`, `runtime`, `selection_reason`, `fallback`, `execution_supported`.
- Decision observability fields: `input_language`, `decision_engine`, `laya_decisions` (checkpoint, revision, device, `choices`, `scores`, `nouls`, `decision_latency_ms`), `policy_outcome`, `candidate_models`, `selected_route`, `decision_fallback`, `decision_latency_ms`, `decision_latency_source`.

### Invariants
1. Laya NEVER generates user-facing replies, accesses Ollama/vLLM, runs tools, modifies permissions, or forces incompatible models.
2. Never select or fallback to a model lacking any `required_capabilities` or `required_input_modalities`.
3. In `MANUAL` mode, validate availability and capability compatibility; reject incompatible manual selections explicitly (never silently send an image to a text-only model).
4. Laya is strictly optional: if disabled, unavailable, invalid, or low-confidence, `DecisionFallbackEngine` falls back in order (`laya` -> `deterministic` -> `llm_assisted` -> `clarification_or_error`) without blindly invoking `nira-prime`.

---

## 4. `NIRA Scheduler` & Dual-Lane Queue Contract

- **VRAM Budget Formula (per GPU device):**
  $$\text{VRAM}_{\text{estimated}} = \text{Weights}_{\text{GB}} + (\text{active\_seqs} \times \text{KV\_cache\_per\_seq}) + \text{Overhead}_{\text{GB}}$$
- **Residency Policies:** `ALWAYS_RESIDENT`, `RESIDENT_ON_DEMAND`, `CPU_FALLBACK`.
- **Non-Eviction Rule:** `ALWAYS_RESIDENT` primary models are never auto-evicted to make room for bursts; excess requests enter prioritized queues.
- **Queue Separation:**
  - Interactive inference: `nira:queue:inference:{model_id}`
  - Long-running async tasks: `nira:queue:tasks:prime`, `nira:queue:tasks:media`, `nira:queue:tasks:documents`

---

## 5. `NIRA Prime`, `Web Engine`, `Document Factory`, `Code Sandbox`

- **`NIRA Prime` (`AgentRunConfig`):** `max_iterations=8`, `max_tool_calls=12`, `timeout_seconds=120`, `experimental_local=True` in dev. Tools require explicit `permission_scope`.
- **`NIRA Web Engine`:** `web_search(query)`, `web_open(url)`, `web_extract(url)`, `web_research(query)`, `web_sources()`. Enforces SSRF IP/DNS blocking and marks all extracted text as `untrusted_web_content`.
- **`Document Factory` (`DocumentSpec`):** Strict Pydantic payload (sections, tables, chart series, math expressions, template, format `pdf|docx|xlsx|pptx|csv`). LLM never writes arbitrary file-writing Python on the host.
- **`Code Execution Engine`:** Ephemeral Docker container (`--network=none`, `--read-only`, `--cap-drop=ALL`, bounded CPU/RAM/PIDs/timeout).

---

## 6. Observability Telemetry Contract (`MetricValue`)

```json
{
  "value": 8151,
  "unit": "MiB",
  "source": "measured",
  "observed_at": "2026-12-04T19:45:00Z",
  "note": "nvidia-smi live query"
}
```
Allowed `source` values: `"measured" | "estimated" | "unavailable"`.

---

## 7. REST API Endpoints (`/api/v1`)

| Phase | Endpoints |
|---|---|
| **Phase 1 (Implemented)** | `POST /api/v1/auth/register`, `POST /api/v1/auth/login`, `POST /api/v1/auth/refresh`, `POST /api/v1/auth/logout`, `GET /api/v1/auth/me`, `POST/GET/DELETE /api/v1/auth/api-keys`, `GET /api/v1/system/health`, `GET /api/v1/system/queues` |
| **Phase 2 (Implemented)** | `GET/POST /api/v1/models`, `GET /api/v1/models/health`, `GET/PATCH/DELETE /api/v1/models/{model_id}`, `POST /api/v1/chat/completions`, `POST /api/v1/chat/stream` |
| **Phase 3 (Implemented)** | `POST /api/v1/router/classify`, `POST /api/v1/router/resolve`, `POST /api/v1/router/preview`, `GET /api/v1/router/health`, plus `model="nira-auto"` integration in `/api/v1/chat/completions` & `/api/v1/chat/stream` |
| **Phase 4** | `GET /api/v1/tasks/{task_id}` (Scheduler & Queue Orchestration) |
| **Phase 5–8** | `POST /api/v1/files/upload`, `GET /api/v1/files/{file_id}`, `POST /api/v1/audio/transcriptions`, `POST /api/v1/audio/speech`, `POST /api/v1/video/analyze`, `POST /api/v1/documents/analyze`, `POST /api/v1/documents/generate` |
