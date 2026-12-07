# NIRA SPACE — System Architecture

## 1. High-Level Modular Topology

NIRA SPACE separates request admission, model routing, GPU resource scheduling, runtime adapters, specialized media/document engines, agent execution, and persistent infrastructure into strictly decoupled modules.

```mermaid
flowchart TB
    subgraph ClientLayer["Client & Edge Layer"]
        UI["Frontend (Next.js Dark Mode)"]
        EXT["External API Clients (REST / OpenAI-compatible)"]
    end

    subgraph Gateway["API Gateway (FastAPI)"]
        AUTH["Auth & RBAC (JWT / API Keys / Sessions)"]
        RL["Sliding Rate Limiter (Redis)"]
        FILES["File Access & Ownership Guard"]
    end

    subgraph Core["NIRA CORE"]
        ORCH["NIRA Orchestrator"]
        RTR["NIRA Router (DecisionService + Deterministic/Hybrid Fallback)"]
        DEC["Laya Decision Adapter (CPU: convaiinnovations/laya-multilingual)"]
        POL["Decision Policy Engine + Fallback Engine"]
        REG["Model Registry (Dynamic PG + YAML Profiles)"]
        SCH["NIRA Scheduler (VRAM + KV-Cache + Dual-Lane Queues)"]
        TASK["Task Manager (Async Long-Running Jobs)"]
        CTX["Context Manager"]
    end

    subgraph ExecutionLanes["Separated Execution Lanes"]
        QLANE1["Inference Lane: nira:queue:inference:{model_id}"]
        QLANE2["Async Task Lanes: nira:queue:tasks:{prime|media|documents}"]
    end

    subgraph AgentsAndEngines["Specialized Engines & NIRA Prime"]
        PRIME["NIRA Prime (Bounded Agent Runtime)"]
        WEB["Web Engine (SearXNG + SSRF Guard)"]
        CODE["Code Execution Sandbox (Docker --network=none)"]
        DOCF["Document Factory (PDF/DOCX/XLSX/PPTX/CSV)"]
        VIS["Vision Engine"]
        AUD["Audio Engine (STT / TTS)"]
        VID["Video Engine (FFmpeg Frames + Audio)"]
        DOC["Document Engine (Docling + Chunks)"]
        EMB["Embedding Engine"]
    end

    subgraph Inference["Inference Abstraction Layer"]
        OLL["OllamaAdapter (DEV: RTX 5050 <= 8 GB)"]
        VLLM["VLLMAdapter (PROD: 2x H200 + NVLink)"]
    end

    subgraph Infra["Isolated Infrastructure (nira-internal)"]
        PG["PostgreSQL 16 + pgvector"]
        RED["Redis 7"]
        MIN["MinIO Object Storage"]
        OBS["Observability & Telemetry (measured|estimated|unavailable)"]
    end

    UI --> Gateway
    EXT --> Gateway
    Gateway --> Core
    ORCH --> RTR
    RTR --> DEC
    DEC --> POL
    POL --> REG
    ORCH --> SCH
    SCH --> QLANE1
    TASK --> QLANE2
    QLANE1 --> Inference
    QLANE2 --> PRIME
    QLANE2 --> AgentsAndEngines
    PRIME --> WEB
    PRIME --> CODE
    PRIME --> DOCF
    PRIME --> ORCH
    Core --> Infra
    Gateway --> Infra
    OBS --> Infra
```

---

## 2. Environment Separation: Development vs Production

### Development (`ENVIRONMENT=development`)
- **Measured Local Host Hardware:**
  - CPU: AMD Ryzen 9 8940HX (16C / 32T), 31.21 GB system RAM.
  - GPU: NVIDIA GeForce RTX 5050 Laptop GPU (`8,151 MiB` total VRAM, ~7.5 GB usable under Windows WDDM).
- **Inference Runtime:** Native Windows `Ollama` accessed via `127.0.0.1:11434` (host) or `host.docker.internal:11434` (Docker backend), avoiding container GPU passthrough overhead and reusing cached models.
- **Model Profiles:**
  - `dev-minimal`: tiny quantized models (`qwen2.5:0.5b`, `granite4:350m`, `mxbai-embed-large:latest`) for fast CI, router, scheduler, and concurrency tests.
  - `dev-standard`: max **1 medium model** (~4–4.8 GB weights + KV cache ≤ 7.5 GB) active on GPU at a time (`granite4:7b-a1b-h` / `llama3.1:8b`, `deepseek-r1:7b`, `llava:7b`). `gemma4:12b` (7.04 GB weights) is explicitly excluded from resident dev profiles.
  - **Experimental Local NIRA Prime:** Any agent/tool-calling validation running on 7B/8B local models is tagged `experimental_local: true` and only validates orchestration mechanics, not production reasoning quality.

### Production (`ENVIRONMENT=production`)
- **Target Hardware:** `2 × NVIDIA H200` (`141 GB HBM3e` per GPU, interconnected via **NVLink**).
- **Explicit Non-Unified Memory Model:**
  - GPUs are **never** treated as a single flat 282 GB pool.
  - Each `ModelRecord` specifies `gpu_assignment`:
    - Independent placement: `device_ids: [0]` or `device_ids: [1]`, `tensor_parallel_size: 1`, `nvlink_required: false`.
    - Distributed placement: `device_ids: [0, 1]`, `tensor_parallel_size: 2`, `nvlink_required: true`.
- **Inference Runtime:** `VLLMAdapter` connecting to dedicated `vLLM` OpenAI-compatible workers with native Continuous Batching and per-GPU `gpu_memory_utilization` budgets.

---

## 3. Dual-Lane Queue Separation

Interactive LLM chat/completion latency must never be starved by multi-minute agent runs, video transcoding, or document generation:
1. **Inference Lane (`nira:queue:inference:{model_id}`):** Short-lived LLM/VLM/embedding dispatches gated by per-GPU VRAM + KV-cache budgets and per-model concurrency slots.
2. **Async Task Lanes (`nira:queue:tasks:{lane}`):**
   - `prime`: Bounded multi-step `NIRA Prime` agent runs.
   - `media`: FFmpeg video segmentation, Whisper audio transcription, image batch analysis.
   - `documents`: Docling ingestion, chunk embedding, and `Document Factory` file compilation.

---

## 4. Network & Security Isolation

- **`nira-internal` (`internal: true` Docker bridge):** Hosts `postgres`, `redis`, and `minio` with zero outbound internet route.
- **`nira-edge` (Docker bridge):** Exposes only `frontend` and `backend` (`api-gateway`).
- **Loopback-only dev host bindings:** All dev ports (`5432`, `6379`, `9000`, `9001`, `8000`, `3000`) bind strictly to `127.0.0.1`, never `0.0.0.0`.
- **Untrusted Execution Boundaries:** `Code Execution Sandbox` runs in ephemeral `--network=none --read-only` containers; `Web Engine` blocks private/loopback/link-local IPs (SSRF) and isolates scraped text as untrusted data.

---

## 5. Observability Provenance Standard

Every telemetry field exposed via `/api/v1/system/health` or the Admin Dashboard includes an explicit provenance tag:
- `measured`: Directly queried from live hardware/process (`nvidia-smi`, `psutil`, PostgreSQL `SELECT 1`, Redis `PING`, MinIO probe, Ollama `/api/tags`).
- `estimated`: Derived analytically (e.g., VRAM + KV-cache footprint calculated from model config).
- `unavailable`: Probe failed, binary missing, or service stopped (never substituted with zeros or fabricated H200 figures).
