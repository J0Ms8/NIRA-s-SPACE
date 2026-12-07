# ADR 004: Observability Provenance and Infrastructure Network Security

- **Status:** Accepted
- **Date:** 2026-12-04

## Context
During development on a laptop, production GPU hardware (2× H200) does not exist, and services like Ollama or Docker may be offline. Reporting fabricated or zeroed metrics as live telemetry creates dangerous operational illusions. Meanwhile, PostgreSQL, Redis, and MinIO should not be exposed to external networks.

## Decision
1. Every metric returned by `/api/v1/system/health` and displayed in the Admin Dashboard must carry a provenance tag: `source: "measured" | "estimated" | "unavailable"`.
2. In development, GPU probes query `nvidia-smi` directly and report only real detected hardware (RTX 5050 Laptop GPU) or `"unavailable"` — never simulated H200 metrics.
3. Place `postgres`, `redis`, and `minio` inside a Docker `nira-internal` network with `internal: true` for inter-container communication. In development only, attach `nira-dev-loopback` so Docker publishes ports exclusively on `127.0.0.1` (`5433` for `nira-postgres` to avoid colliding with existing host port `5432`, `6379` for `nira-redis`, `9000–9001` for `nira-minio`). Production omits `nira-dev-loopback`.
4. Password hashing uses `Argon2` (`pwdlib`), API keys store only `SHA-256` digests, and security-sensitive actions emit rows to `audit_logs`.

## Consequences
- Zero ambiguity between real measurements, analytic estimates, and offline services.
- Reduced local and production attack surface.
