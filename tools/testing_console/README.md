# NIRA Testing Console (`pruebas.py`)

Development-only Streamlit console for inspecting and testing **NIRA SPACE** over HTTP.

## Security & Architectural Guarantees

1. **Pure HTTP client:** Communicates strictly with the NIRA SPACE backend (`http://127.0.0.1:8000` by default). Never imports `backend/app`, `legacy/`, Ollama, vLLM, PostgreSQL, or Redis.
2. **Localhost-only:** Bound exclusively to `127.0.0.1:8501` via `.streamlit/config.toml`. Refuses to operate if the connected backend reports `environment == "production"`.
3. **Ephemeral credentials:** JWT tokens and API keys reside solely in Streamlit's in-memory `st.session_state` and are never written to disk or configuration files.
4. **Honest observability:** Displays real `measured`, `estimated`, and `unavailable` tags from the backend. Never simulates Phase 3 router decisions before `/api/v1/router/preview` exists.
5. **VRAM-safe sequential comparison:** Model Comparison executes sequentially by default and warns if two selected models combined exceed the local 7.5 GB usable VRAM budget.

## Sections

- **Model Selector:** Live table from `GET /api/v1/models` + runtime probe (`GET /api/v1/models/health`).
- **Chat de pruebas:** Manual (explicit model) and Auto (Phase 3 ready) chat with streaming SSE and requested-vs-resolved model badges.
- **Router Monitor:** Shows Phase 3 routing metadata when available, or explicit `PENDING (Phase 3)` status.
- **Execution Monitor:** Live and historical per-request monitor (`request_id`, requested vs resolved model, runtime, latency, TTFT, tokens, provenance, errors, events).
- **Runtime Status:** Live GPU (RTX 5050), host RAM/CPU, DB/Redis/MinIO/Ollama/FFmpeg probes, and queue lanes.
- **Model Comparison:** Sequential prompt comparison across two models.

## Running Locally

```powershell
# 1. Start NIRA SPACE infra & backend (in separate terminals)
docker compose -f infra/docker-compose.yml --env-file .env.development up -d --wait postgres redis minio
cd backend
uv run uvicorn app.main:app --host 127.0.0.1 --port 8000

# 2. Install console deps and launch Streamlit (localhost only)
cd ..\tools\testing_console
uv sync --extra dev
uv run streamlit run pruebas.py
```

Open `http://127.0.0.1:8501`.

## Running Console Tests

```powershell
cd tools/testing_console
uv run ruff check .
uv run pytest -v
```
