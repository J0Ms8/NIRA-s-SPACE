# NIRA SPACE — Guía de Entorno Local GPU (RTX 5050 / RTX 5080 Laptop 16 GB VRAM)

- **Rama:** `feature/local-intelligence-governance-upgrade`
- **Perfiles locales:**
  - `dev-minimal` / `dev-standard` en `backend/config/models.development.yaml` (`8.0 GB` VRAM, RTX 5050 Laptop).
  - `dev-rtx5080` en `backend/config/models.rtx5080.yaml` (`16.0 GB` VRAM / `~14.5 GB` utilizables bajo Windows WDDM, RTX 5080 Laptop).

---

## 1. Arquitectura Local Windows + Docker

- **Ollama nativo en Windows:** Se ejecuta directamente en el host Windows (`http://127.0.0.1:11434`) para aprovechar la GPU NVIDIA Laptop sin pasar CUDA completo al contenedor backend ni duplicar pesos.
- **Backend en Docker (`infra/docker-compose.yml`):** Se conecta a Ollama del host mediante `OLLAMA_BASE_URL=http://host.docker.internal:11434` (`extra_hosts: host.docker.internal:host-gateway`).
- **Frontend en Docker (`infra/docker-compose.yml`):** Inyecta `NIRA_PUBLIC_API_URL=http://localhost:8000` en runtime para evitar fallback `404` cuando Next.js standalone corre con `NODE_ENV=production`.
- **Aislamiento de producción:** Los perfiles H200 (`models.production.h200.yaml`, `h200_catalog.yaml`, `docker-compose.production.yml`) no son alterados por los perfiles locales.

---

## 2. Activación del Perfil `dev-rtx5080`

En `.env.development` (copiado desde `.env.example`):

```dotenv
ENVIRONMENT=development
DEV_MODEL_PROFILE=dev-rtx5080
LOCAL_GPU_MAX_VRAM_GB=16.0
OLLAMA_BASE_URL=http://host.docker.internal:11434
NIRA_PUBLIC_API_URL=http://localhost:8000
VIDEO_MODALITY_ENABLED=false
```

### Verificación Local Paso a Paso
1. Verificar GPU y VRAM en Windows:
   ```powershell
   nvidia-smi
   ```
2. Verificar Ollama nativo y modelos instalados sin descargar nada adicional:
   ```powershell
   Invoke-RestMethod http://127.0.0.1:11434/api/tags
   ```
3. Levantar servicios Docker dev:
   ```powershell
   docker compose -f infra/docker-compose.yml up -d --build
   docker exec nira-backend alembic upgrade head
   ```
4. Verificar conectividad contenedor -> host Ollama:
   ```powershell
   docker exec nira-backend python -c "import urllib.request; print(urllib.request.urlopen('http://host.docker.internal:11434/api/tags', timeout=3).status)"
   ```
5. Los candidatos experimentales de `dev-rtx5080` (`qwen3:14b`, `llava:7b`) arrancan como no habilitados (`status: unavailable`, `experimental_local: true`) hasta que existan en Ollama y sean descubiertos, validados y aprobados en `/admin/models`.
