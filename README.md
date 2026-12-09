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

---

## Instalación y Arranque desde Cero (`git clone` hasta `python prueba.py`)

Esta guía permite levantar todo el entorno local de **NIRA SPACE** en una máquina nueva hasta ejecutar `python prueba.py` sin errores.

### Requisitos previos

1. **Git** instalado.
2. **Docker Desktop** instalado y en ejecución (con soporte para `docker compose`).
3. **Python 3.10+** (recomendado **3.12+**) disponible en el `PATH` (`python --version`). `prueba.py` usa únicamente la biblioteca estándar de Python, por lo que no requiere crear un virtualenv ni instalar paquetes externos para levantar el stack en Docker.
4. **Ollama** instalado nativamente en el host (`http://127.0.0.1:11434`) con al menos un modelo descargado para inferencia local (por ejemplo `ollama pull llama3.1:8b` o `ollama pull gemma3:1b`).

### Paso 1 — Clonar el repositorio

```powershell
git clone https://github.com/J0Ms8/NIRA-s-SPACE.git
cd NIRA-s-SPACE
```

### Paso 2 — Crear `.env.development`

Copia la plantilla de desarrollo en la raíz del proyecto:

```powershell
# Windows (PowerShell)
Copy-Item .env.development.example .env.development
```

```bash
# Linux / macOS
cp .env.development.example .env.development
```

La plantilla ya incluye valores listos para desarrollo local (`ENVIRONMENT=development`, `JWT_SECRET_KEY`, PostgreSQL, Redis, MinIO y `NEXT_PUBLIC_API_BASE_URL=http://localhost:8000`).

> **Nota opcional (laptops con 16 GB VRAM / RTX 5080):** si deseas usar el perfil `dev-rtx5080`, ajusta en `.env.development`:
> ```env
> DEV_MODEL_PROFILE=dev-rtx5080
> LOCAL_GPU_MAX_VRAM_GB=16.0
> ```

### Paso 3 — Verificar Docker Desktop y Ollama

Asegúrate de que Docker Desktop esté encendido y que Ollama esté corriendo con modelos disponibles:

```powershell
docker info
ollama list
```

*(Si no tienes modelos aún en Ollama, descarga uno antes de probar inferencia, por ejemplo `ollama pull gemma3:1b`.)*

### Paso 4 — Validar prerequisitos con `prueba.py --check`

Ejecuta la verificación previa sin iniciar contenedores:

```powershell
python prueba.py --check
```

Este comando comprueba la versión de Python, el demonio de Docker, Docker Compose, la existencia y variables obligatorias de `.env.development`, el archivo `infra/docker-compose.yml` y el estado actual de los servicios.

### Paso 5 — Levantar todo el stack con `python prueba.py`

```powershell
python prueba.py
```

`prueba.py` realiza automáticamente:
1. Validación de prerequisitos y configuración.
2. Construcción e inicio de `postgres`, `redis` y `minio` (esperando a que estén `healthy`).
3. Ejecución de migraciones de Alembic (`alembic upgrade head`).
4. Construcción e inicio de `backend` y `frontend` con espera de healthchecks.
5. Impresión de los endpoints activos al finalizar.

Comandos útiles adicionales:

```powershell
# Iniciar reutilizando imágenes Docker ya construidas (más rápido)
python prueba.py --no-build

# Detener únicamente los servicios iniciados por el lanzador (sin borrar volúmenes)
python prueba.py --stop
```

### URLs locales disponibles

- **Frontend:** `http://localhost:3000`
- **Backend API:** `http://localhost:8000`
- **Documentación OpenAPI:** `http://localhost:8000/docs`
- **MinIO Console:** `http://localhost:9001`
