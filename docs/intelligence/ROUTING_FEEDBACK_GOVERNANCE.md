# NIRA SPACE — Gobernanza de Feedback de Enrutamiento

- **Rama:** `feature/local-intelligence-governance-upgrade`
- **Migración:** `backend/alembic/versions/0009_routing_feedback.py` (`routing_feedback`, reversible)
- **Módulos:**
  - `backend/app/storage/models.py` (`RoutingFeedback`)
  - `backend/app/core/router/feedback.py`
  - `backend/app/gateway/routes/feedback.py`
  - `frontend/src/components/chat/RoutingDecisionPanel.tsx` (`"¿Cometimos un error?"`)

---

## 1. Modelo de Datos e Idempotencia

Cada reporte persistido en `routing_feedback` almacena:

- `id` (`feedback_id`), `user_id`, `conversation_id`, `message_id`, `request_id`, `execution_id`, `idempotency_key` (`UniqueConstraint("user_id", "idempotency_key")`).
- `model_id`, `engine_id`, `decision_engine_version`.
- `original_request_analysis` (snapshot JSON de la petición y análisis).
- `feedback_category`: `incorrect_task_classification`, `incorrect_capability_requirements`, `wrong_engine`, `wrong_model`, `missing_tool`, `other`.
- `suggested_correction` (`suggested_category`, `suggested_engine`, `suggested_model_id`) y `user_comment`.
- `status`: `pending` (inicial obligatorio), `reviewed`, `accepted`, `rejected`, `incorporated_in_evaluation`.
- `reviewed_by`, `reviewed_at`, `created_at`.

---

## 2. Reglas de Seguridad y Aislamiento

1. **Propiedad verificada (anti-enumeración `404`):** `POST /api/v1/router/feedback` valida que `conversation_id` y `message_id` pertenezcan al `actor.user_id` autenticado.
2. **Aislamiento de lectura:** `GET /api/v1/router/feedback` devuelve exclusivamente reportes del usuario autenticado.
3. **Gobernanza administrativa:** Solo administradores (`require_admin`) pueden listar globalmente (`GET /api/v1/admin/routing-feedback`), cambiar estado (`PATCH /api/v1/admin/routing-feedback/{feedback_id}`) y exportar dataset (`GET /api/v1/admin/routing-feedback/export`).
4. **Cero auto-mutación:** Ningún reporte modifica automáticamente pesos de Laya, reglas del selector ni capacidades del Model Registry.
