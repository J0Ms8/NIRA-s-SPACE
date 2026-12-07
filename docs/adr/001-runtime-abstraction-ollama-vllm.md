# ADR 001: Inference Runtime Abstraction (`OllamaAdapter` vs `VLLMAdapter`)

- **Status:** Accepted
- **Date:** 2026-12-04

## Context
Local development runs on a Windows laptop with an NVIDIA GeForce RTX 5050 Laptop GPU (`8,151 MiB` VRAM), whereas production targets a dedicated server with `2 × NVIDIA H200` (`141 GB HBM3e` each) interconnected via NVLink running `vLLM`. Ollama and vLLM differ substantially in continuous batching, tensor parallelism, KV-cache telemetry, and keep-alive semantics.

## Decision
1. Define an abstract `InferenceAdapter` contract paired with explicit `AdapterCapabilities` flags.
2. Implement `OllamaAdapter` for local development (connecting to native host Ollama so CUDA is used directly without duplicating ~21 cached models inside WSL2/Docker).
3. Implement `VLLMAdapter` behind the same interface for production H200 workers, exposing native continuous batching and tensor parallelism without pretending Ollama provides them.
4. Keep `NIRA Router` completely decoupled from runtime names; routing reads capabilities and availability from `ModelRegistry`.

## Consequences
- Migrating from laptop to `2 × H200` requires switching `.env` and `models.production.h200.yaml`, not rewriting router or orchestrator business logic.
- In dev, `supports_continuous_batching` and `supports_tensor_parallelism` accurately report `false`.
