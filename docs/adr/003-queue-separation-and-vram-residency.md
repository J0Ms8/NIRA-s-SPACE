# ADR 003: Dual-Lane Queue Separation and Strict VRAM Residency

- **Status:** Accepted
- **Date:** 2026-12-04

## Context
Hardware audit confirmed `8,151 MiB` total VRAM on the RTX 5050 Laptop GPU (~7.5 GB usable under WDDM). Loading multiple 4–5 GB models concurrently or loading `gemma4:12b` (7.04 GB weights) triggers RAM swapping or OOM. Additionally, long-running jobs (`NIRA Prime`, video processing, document generation) would block interactive chat if queued together.

## Decision
1. Enforce strict **dual-lane queue separation** in Redis:
   - `nira:queue:inference:{model_id}` for interactive model inference.
   - `nira:queue:tasks:{prime|media|documents}` for long-running async jobs.
2. Enforce dev model profiles (`dev-minimal` and `dev-standard`) in `models.development.yaml` with `max_vram_gb: 8.0` and `max_concurrent_medium_models_on_gpu: 1`, explicitly excluding `gemma4:12b` from dev residency.
3. Preserve explicit non-unified GPU placement in `models.production.h200.yaml` (`device_ids: [0]`, `[1]`, or `[0, 1]` with `tensor_parallel_size: 2` + `nvlink_required: true`).

## Consequences
- Interactive chat remains responsive even while media or agent background tasks run.
- Both dev (8 GB RTX 5050) and prod (`2 × 141 GB H200`) enforce explicit per-device memory accounting.
