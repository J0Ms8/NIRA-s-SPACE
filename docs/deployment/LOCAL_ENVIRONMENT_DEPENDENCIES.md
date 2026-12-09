# NIRA SPACE — Dependencias Reproducibles del Entorno Local y Producción

- **Rama:** `feature/local-intelligence-governance-upgrade`
- **Gestor canónico backend:** **`uv`** (`backend/pyproject.toml` + `backend/uv.lock` versionado)

---

## 1. Cadena Única de Verdad (Sin Duplicados Contradictorios)

1. **`backend/pyproject.toml`:** Declara las dependencias mínimas y extras (`dev`, `decision` con `laya>=0.5.12`).
2. **`backend/uv.lock`:** Lockfile determinista versionado.
3. **`backend/requirements.txt`:** Exportado directamente desde `uv.lock` sin hashes de plataforma para portabilidad CLI (`uv export --frozen --no-dev --no-hashes --no-emit-project -o requirements.txt`).
4. **`backend/requirements-dev.txt`:** Exportado directamente desde `uv.lock` incluyendo `pytest`, `pytest-asyncio`, `ruff` y `aiosqlite` (`uv export --frozen --extra dev --no-hashes --no-emit-project -o requirements-dev.txt`).
5. **`backend/Dockerfile`:** Utiliza directamente `uv export --frozen --no-dev` desde `pyproject.toml` + `uv.lock` (y `torch` CPU explícito cuando `INSTALL_DECISION_EXTRA=true`).

---

## 2. Regeneración Reproducible tras Cambios en `pyproject.toml`

```powershell
cd backend
uv lock
uv export --frozen --no-dev --no-hashes --no-emit-project -o requirements.txt
uv export --frozen --extra dev --no-hashes --no-emit-project -o requirements-dev.txt
```

Para instalar sin `uv` en un entorno limpio con Python 3.12:

```powershell
python -m pip install -r backend/requirements.txt
# Opcional desarrollo/pruebas:
python -m pip install -r backend/requirements-dev.txt
```
