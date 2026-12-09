# NIRA SPACE — Shadow Model Evaluation

- **Rama:** `feature/local-intelligence-governance-upgrade`
- **Módulos:**
  - `backend/app/core/router/shadow.py`
  - `backend/app/gateway/routes/shadow.py`

---

## 1. Propósito y Modo Estricto Shadow

El módulo permite a administradores comparar modelos candidatos instalados contra la línea base actual de **Laya** en español (`SPANISH_SHADOW_BENCHMARK`) **sin afectar el tráfico real ni habilitar modelos en producción**.

- **Candidatos por defecto evaluables (si están instalados en runtime):** `gpt-oss:20b`, `qwen3:14b`, `qwen3.6:35b` y modelos registrados en NIRA.
- **Comportamiento seguro ante ausencia de pesos:** `GET /api/v1/admin/shadow/candidates` y `POST /api/v1/admin/shadow/evaluate` **nunca descargan modelos**. Si un candidato no está instalado, queda reportado como `skipped_not_installed` en `candidates_skipped`.

---

## 2. Métricas Capturadas

Para cada par *(caso de prueba, modelo candidato instalado)* se registra:

- `status` (`executed | skipped_not_installed | error`).
- `latency_ms` medida del adaptador.
- `json_valid` y `parsed_output` (validación estricta de JSON estructurado).
- `classified_intent`, `detected_capabilities`, `required_engines`.
- `matches_laya_intent`: coincidencia contra `NiraRouterService.classify()` (Laya / determinístico base).
- Banderas explícitas `shadow_mode_only=true` y `production_routing_modified=false`.
- Pendiente post-MVP: interfaz gráfica específica para visualizar tablas comparativas de Shadow Mode en `/admin/operations` (actualmente expuesto vía API admin `/api/v1/admin/shadow/*`).
