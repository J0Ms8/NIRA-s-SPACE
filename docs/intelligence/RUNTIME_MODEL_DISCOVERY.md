# NIRA SPACE — Descubrimiento de Modelos en Runtime y Gobernanza

- **Rama:** `feature/local-intelligence-governance-upgrade`
- **Módulos:**
  - `backend/app/core/registry/discovery.py`
  - `backend/app/core/registry/schemas.py`
  - `backend/app/core/registry/service.py`
  - `backend/app/gateway/routes/models.py`
  - `frontend/src/app/admin/models/page.tsx`

---

## 1. Descubrimiento Sin Auto-Habilitación

- **Ollama:** Consulta `GET /api/tags`, `GET /api/ps` y enriquecimiento best-effort `POST /api/show` sobre `OLLAMA_BASE_URL` (desde Docker hacia Windows mediante `http://host.docker.internal:11434`).
- **vLLM:** Consulta `GET /v1/models` sobre los endpoints configurados (`vllm_prime_endpoint`, `vllm_code_endpoint`, `vllm_vision_endpoint`) cuando `include_vllm=true`.
- **Modos de operación:**
  - `POST /api/v1/models/discover` con `register_new=false` escanea runtimes y devuelve estado por runtime (`RuntimeDiscoveryStatus`), metadatos (`size_bytes`, `family`, `parameter_size`, `quantization`), estado de registro y procedencia de capacidades (`declared`, `inferred`, `verified`), sin insertar filas automáticamente.
  - `POST /api/v1/models/discover/onboard` incorpora **un** modelo detectado específico en PostgreSQL sin duplicados por `(runtime, runtime_model_id)` o slug.

---

## 2. Ciclo de Vida Obligatorio

`discovered` → `registered` → `validated` → `approved` → `enabled` → `routable`

- Un modelo recién incorporado entra siempre con:
  - `enabled=False`, `routable=False`
  - `download_status="downloaded"`
  - `validation_status="unvalidated"`
  - `availability_status="catalogued"`
- Ninguna inferencia en modo Auto ni Manual puede utilizar modelos que no hayan superado validación y aprobación administrativa explícita.
- Las capacidades inferidas por nombre o etiqueta se separan explícitamente de las `verified` en `capability_provenance`.
- La interfaz (`/admin/models`) **no descarga pesos**: solo descubre modelos ya instalados en los runtimes conectados.
