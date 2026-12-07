# ADR 005: Provider-Agnostic Inference Adapters, 5-State Registry, and Legacy Boundary

- **Status:** Accepted
- **Date:** 2026-12-04

## Context
Phase 2 connects NIRA Core to real local inference (`Ollama`) while preparing the HTTP contract for production (`vLLM` on `2 × NVIDIA H200` + NVLink) and future runtimes (including potential Rust inference/concurrency workers). In addition, `legacy/main.py` (Tomibot) exists in the workspace for historical reference.

## Decision
1. **Provider-Agnostic `InferenceAdapter` + `AdapterManager`:**
   - All inference callers depend solely on `InferenceAdapter` and Pydantic contracts (`ChatMessage`, `GenerationRequest`, `GenerationResponse`, `StreamChunk`, `ModelCapabilities`, `ModelInfo`, `RuntimeHealth`).
   - `OllamaAdapter` uses reusable `httpx.AsyncClient` connections, inspects `/api/show` capabilities (`completion`, `tools`, `vision`, `embedding`, `thinking`), handles `keep_alive` and options, and never auto-pulls weights.
   - `VLLMAdapter` implements the OpenAI-compatible HTTP contract (`/health`, `/v1/models`, `/v1/chat/completions`, `/v1/completions` + SSE `[DONE]`) ready for H200 workers without assuming unified VRAM or untested live cluster access.
2. **Five-State Model Registry (`models` table):**
   - `status` (`configured`), `enabled` (admin toggle), `runtime_available` (observed in runtime), `is_active` (loaded in memory), and `health_status` (`healthy`/`degraded`/`unavailable`) are stored separately. Configured never implies available or routable.
   - Public API responses (`ModelPublicResponse`) strip raw internal `endpoint` URLs so frontend/clients never see internal Ollama/vLLM addresses.
3. **Python-Now / Rust-Ready Contracts:**
   - Phase 2 stays 100% Python (`asyncio` + `httpx`), while keeping adapter contracts pure JSON/HTTP/Pydantic schemas so future high-throughput Rust workers can sit behind the same boundary.
4. **Legacy Isolation (`legacy/main.py`):**
   - `legacy/` is read-only reference only. Studied patterns for future phases (Phase 3 intent classification & query contextualization, Phase 7 embeddings & cross-encoder reranking) are noted without importing or modifying `legacy/`.

## Consequences
- Zero runtime-specific leakage into API routes or NIRA Core.
- Incompatible requests (e.g., vision or unsupported token limits) fail fast with HTTP 422 before hitting the runtime.
