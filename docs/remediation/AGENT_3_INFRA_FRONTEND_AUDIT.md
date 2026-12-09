# Agent 3 Remediation Audit — Infrastructure, Docker & Frontend Production Readiness

- **Wave:** NIRA SPACE Wave 1 Remediation (`feature/remediation-wave-1-h200-foundation`)
- **Scope:** Findings `R-04`, `R-05`, `R-20`, `FE-01`..`FE-03`, `FE-05`, `FE-07`, `FE-10`, `H2-01`, `H2-05`..`H2-10`, `H2-12`, `SE-01`, `SE-09`
- **Status:** Implemented & verified locally (static/build/config checks `PASS`; Linux/H200 Docker runtime checks `NOT TESTED` on Windows dev host)

---

## 1. Summary of Changes by Finding

| Finding | Resolution Implemented | Files |
|---|---|---|
| **`FE-01`** | Replaced build-time `http://localhost:8000` bake with dynamic server-rendered `window.__NIRA_CONFIG__ = { apiBaseUrl }` injection in `RootLayout` (`export const dynamic = "force-dynamic"`, reading `NIRA_PUBLIC_API_URL` then `NEXT_PUBLIC_API_BASE_URL` while rejecting production localhost bake fallbacks). Added `getApiBaseUrl()` in `api.ts` (preserving `API_BASE_URL` export for `/admin/system` display). | `frontend/src/app/layout.tsx`, `frontend/src/lib/api.ts`, `frontend/Dockerfile`, `infra/docker-compose.production.yml`, `.env.production.example` |
| **`FE-02`** | Replaced `next/font/google` (`IBM_Plex_Sans`) with `next/font/local` loading bundled `frontend/src/assets/fonts/ibm-plex-sans-latin.woff2` and `ibm-plex-sans-latin-ext.woff2` (`weight: "100 700"`, `variable: "--font-ibm-plex-sans"`, `display: "swap"`). Enables air-gapped Docker builds. | `frontend/src/app/layout.tsx` |
| **`FE-03` / `FE-05` / `FE-10`** | Coordinated `refreshAuthSingleFlight()` across browser tabs via `navigator.locks.request("nira_auth_refresh", ...)` and re-reading `getStoredTokens()` inside the lock to reuse tokens already rotated by another tab. Restricted `clearStoredTokens()` + `"expired"` emission in `performRefreshToken()` and `AuthContext.hydrate()`/`refreshAuth()` strictly to HTTP `401`/`403` (preserving tokens on `429`/`5xx`/network outages). Added `window` `"storage"` listener in `AuthContext` and added `/api/v1/auth/logout` to `NO_REFRESH_PATHS`. | `frontend/src/lib/api.ts`, `frontend/src/context/AuthContext.tsx` |
| **`FE-07`** | Added branded `error.tsx` and `not-found.tsx` App Router pages using official NIRA tokens (`#08090C`, `#17191F`, `#252832`, `#EAB04D`, `#FFD27A`, `#F4F5F7`, `#A8ADB7`) and `nira-isotipo.png`. Hardened `frontend/Dockerfile` runner stage to run as non-root `USER node`, ensure `/app/public` exists before copying, and chown `/app/.next` to `node:node`. | `frontend/src/app/error.tsx`, `frontend/src/app/not-found.tsx`, `frontend/Dockerfile` |
| **Frozen API Contracts** | Updated `GPUAssignment` (`device_ids: number[]`, `tensor_parallel_size`, `nvlink_required`, `max_vram_gb`, optional legacy `preferred_gpu?: number | null`). Added typed Wave 1 interfaces and `niraApi` client methods for `/api/v1/models/discover`, `/api/v1/embeddings`, and `/api/v1/tasks*` (`submitImageTask`, `submitVideoTask`, `submitTranscribeTask`, `submitSpeechTask`, `listTasks`, `getTask`, `cancelTask`). | `frontend/src/types/api.ts`, `frontend/src/lib/api.ts` |
| **`H2-07` / `H2-08` / `H2-10`** | Updated `backend/Dockerfile` to export strictly from `uv.lock` (`uv export --frozen --no-dev ...`), removing `--index-strategy unsafe-best-match` while installing CPU-only `torch` at the locked version when `INSTALL_DECISION_EXTRA=true` and hash-verified core deps when `false`. Created `/app/catalog` mount point (`../config/models:/app/catalog:ro` in production Compose) and configured `--proxy-headers --forwarded-allow-ips=127.0.0.1` (`${FORWARDED_ALLOW_IPS:-127.0.0.1}` in Compose). | `backend/Dockerfile`, `infra/docker-compose.production.yml` |
| **`H2-12`** | Decoupled `backend/alembic/env.py` from full `Settings()` validation during `db-migrate` by reading `DATABASE_URL` from `os.getenv("DATABASE_URL")` first, then lightweight `.env*` file parsing, falling back to `get_settings().database_url` only if unset. | `backend/alembic/env.py` |
| **`H2-01` / `H2-05`..`H2-09` / `R-20` / `SE-01` / `SE-09`** | Fixed `MINIO_SECURE=false` in `.env.production.example` to match internal HTTP MinIO. Pinned `postgres` (`pgvector/pgvector:0.8.0-pg16`), `redis` (`redis:7.4-alpine`), `minio` (`minio/minio:RELEASE.2025-02-18T16-25-55Z`), and updated default `VLLM_IMAGE_TAG=v0.19.0`. Removed `--api-key` CLI argument from `vllm-*` commands (relies on `VLLM_API_KEY` env var). Added `x-logging` (`json-file`, `50m`, `5` files) and `mem_limit` to all services. Added explicit optional profiles (`tei`, `media-workers`, `video-exclusive`, `audio-workers`, `edge-tls`) including `media-worker` (`python -m app.core.tasks.worker`) and `caddy-proxy` (`caddy:2.9.1-alpine`). | `infra/docker-compose.production.yml`, `.env.production.example` |

---

## 2. Verification Results

| Check | Command | Outcome | Notes |
|---|---|---|---|
| **Frontend Lint** | `cd frontend && npm run lint` | **PASS (`RC=0`)** | ESLint clean across all App Router pages, `layout.tsx`, `error.tsx`, `not-found.tsx`, `api.ts`, `AuthContext.tsx`. |
| **Frontend TypeScript** | `cd frontend && npx tsc --noEmit` | **PASS (`RC=0`)** | `frontend/tsconfig.tsbuildinfo` restored via `git checkout` afterward. |
| **Frontend Production Build** | `cd frontend && npm run build` | **PASS (`RC=0`)** | Next.js `15.2.4` compiled all 11 routes as dynamic (`ƒ`), bundled local `IBM Plex Sans` `.woff2` fonts with zero `next/font/google` network fetches. |
| **Compose Config (Base)** | `docker compose -f infra/docker-compose.production.yml --env-file .env.production.example config -q` | **PASS (`RC=0`)** | Validated with Docker Compose `v2.38.1`. |
| **Compose Config (All Profiles)** | `docker compose -f infra/docker-compose.production.yml --env-file .env.production.example --profile gpu --profile tei --profile media-workers --profile audio-workers --profile migrate --profile edge-tls config -q` | **PASS (`RC=0`)** | All optional hybrid profiles, anchors, networks, and volumes validated. |
| **Backend Ruff (`alembic/env.py`)** | `cd backend && uv run ruff check alembic/env.py` | **PASS (`RC=0`)** | Zero lint errors. |
| **Alembic Offline SQL (Prod Mode)** | `cd backend && ENVIRONMENT=production DATABASE_URL=postgresql+asyncpg://u:p@postgres:5432/db uv run alembic upgrade head --sql` | **PASS (`RC=0`)** | Migrated `0001` through `0008_wave1_async_tasks_rag` without requiring `VLLM_API_KEY`, `JWT_SECRET_KEY`, or other API-only secrets. |
| **Docker Image Builds & H200 Runtime** | `docker compose build` / GPU container startup | **NOT TESTED** | Pending execution on target Linux 2× H200 host (`diffusers-worker`, `wan-worker`, and `tts-worker` use placeholder stub commands until dedicated inference container images are built). |

---

## 3. Operational Notes for Deployment

1. **Runtime Frontend API URL:** Set `NIRA_PUBLIC_API_URL` in `.env.production` (or leave empty when routing `/api/*` and `/*` through the same-origin `caddy-proxy` / Nginx TLS proxy). Keep `NEXT_PUBLIC_API_BASE_URL=` empty so built images remain portable.
2. **BF16 Sequential Mode (`H2-06`):** Do not pass `--profile gpu` when `PROD_MODEL_PROFILE=prod-h200-bf16-sequential`; run `--profile prime` and `--profile specialists` mutually exclusively.
3. **Hybrid Stubs:** `diffusers-worker`, `wan-worker`, and `tts-worker` in `infra/docker-compose.production.yml` are profile-gated (`media-workers`, `video-exclusive`, `audio-workers`) with stub entrypoints (`sleep 86400`) and must be wired to dedicated HTTP worker images/entrypoints before enabling those profiles in production.
