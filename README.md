# NIRA SPACE

**Multimodal Multi-Model AI Hub & Intelligent Inference Platform**

NIRA SPACE is a modular, production-oriented AI orchestration platform built to route, schedule, and execute requests across heterogeneous local and cluster-scale models, specialized multimodal engines, controlled tools, and structured document generators.

---

## Core Architectural Principles

1. **Inference-Independent Hybrid Routing:** `NIRA Router` separates deterministic intent/modality/capability classification from model execution, allowing exhaustive automated testing without loading large weights.
2. **Dual-Lane Queue Separation:** Interactive inference queues (`nira:queue:inference:{model_id}`) are strictly isolated from long-running async task queues (`nira:queue:tasks:prime`, `media`, `documents`).
3. **Hardware-Honest Environments:**
   - **Development (Laptop):** NVIDIA RTX 5050 Laptop GPU (`8,151 MiB` VRAM, ~7.5 GB usable), Ollama runtime, `dev-minimal` and `dev-standard` profiles enforcing `<= 8.0 GB` VRAM and max 1 medium model on GPU at a time. Local 7B/8B `NIRA Prime` runs are explicitly tagged **experimental**.
   - **Production (`2x NVIDIA H200` + NVLink):** `vLLM` adapters with explicit per-GPU placement (`device_ids: [0]`, `[1]`, or `[0, 1]` with `tensor_parallel_size: 2` over NVLink). Never assumes unified 282 GB memory.
4. **Zero-Trust Tooling & Internal Infra Networks:** PostgreSQL, Redis, and MinIO live on Docker `nira-internal` (`internal: true`); dev host ports bind exclusively to `127.0.0.1`.
5. **Strict Telemetry Provenance:** Every reported metric carries `source: "measured" | "estimated" | "unavailable"`. Production H200 metrics are never fabricated in development.

---

## Repository Structure

```text
NIRA SPACE/
├── backend/       # Modular FastAPI core, registry, router, scheduler, adapters, engines
├── frontend/      # Next.js + React + TypeScript + Tailwind (Dark Mode)
├── infra/         # Docker Compose (dev internal/edge isolation + prod H200 blueprint)
├── services/      # Isolated sandbox-python, searxng, and vLLM service definitions
└── docs/          # Architecture, service contracts, DB schema, ADRs, phase tracker
```

## Documentation Index

- [Architecture Overview](docs/architecture.md)
- [Service & API Contracts](docs/contracts.md)
- [Database & Redis Schema](docs/database-schema.md)
- [Phase Tracker & Feature Matrix](docs/phase-tracker.md)
- Architectural Decision Records:
  - [ADR 001 — Runtime Abstraction (Ollama vs vLLM)](docs/adr/001-runtime-abstraction-ollama-vllm.md)
  - [ADR 002 — Storage (`pgvector` + MinIO)](docs/adr/002-storage-pgvector-and-minio.md)
  - [ADR 003 — Queue Separation & VRAM Residency](docs/adr/003-queue-separation-and-vram-residency.md)
  - [ADR 004 — Observability Provenance & Infra Security](docs/adr/004-observability-provenance-and-security.md)

## Quick Start (Phase 1 Infrastructure — Development)

```powershell
# 1. Copy environment template
Copy-Item .env.development.example .env.development

# 2. Validate Docker Compose & start isolated PostgreSQL, Redis, and MinIO
docker compose -f infra/docker-compose.yml --env-file .env.development config
docker compose -f infra/docker-compose.yml --env-file .env.development up -d postgres redis minio

# 3. Run migrations & backend tests (inside backend/)
cd backend
uv sync --extra dev
uv run alembic upgrade head
uv run pytest -v
```
