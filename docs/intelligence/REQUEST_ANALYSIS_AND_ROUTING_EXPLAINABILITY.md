# NIRA SPACE — Análisis de Solicitud y Explicabilidad de Enrutamiento

- **Rama:** `feature/local-intelligence-governance-upgrade`
- **Componentes:**
  - `backend/app/core/router/schemas.py` (`RequestAnalysisDetail`, `SelectionRationale`, `RejectedCandidateSummary`, `RoutingDecision`)
  - `backend/app/core/router/selector.py` (`ModelSelector.select`, `_build_request_analysis`, `_build_selection_rationale`)
  - `frontend/src/components/chat/RoutingDecisionPanel.tsx`

---

## 1. Principio de Separación Estricto

En el panel **Why this model?** (`RoutingDecisionPanel`), NIRA SPACE distingue explícitamente entre tres capas para evitar presentar requisitos estimados de la petición como si fueran capacidades demostradas de un modelo:

1. **A1 · `RequestAnalysisDetail` (`provenance: "estimated_from_request"`):**
   - Capacidades estimadas con pesos normalizados (`0.0..1.0`) derivados de `TaskAnalysis`, modalidades, flags (`requires_tools`, `requires_web`, `requires_reasoning`) y probabilidades reales de Laya cuando están presentes.
   - Modalidades `input_modalities` → `output_modalities`.
   - Motores requeridos (`required_engines`, p. ej. `language`, `vision`, `audio`, `code_or_tools`, `web_research`).
   - Complejidad (`low | medium | high`), herramientas necesarias (`required_tools`), motor de decisión (`decision_engine`) y su identificador de versión (`decision_engine_version`).

2. **A2 · `SelectionRationale` (Evidencia Verificada):**
   - Motivo concreto (`summary`) de selección o rechazo sin inventar explicaciones si falta evidencia.
   - `matched_verified_capabilities`: únicamente capacidades presentes en el modelo seleccionado en el Model Registry.
   - `rejected_candidates`: lista real de modelos descartados y su causa exacta (`eligibility_reasons`).
   - `runtime_status`: salud y disponibilidad del runtime elegido.
   - `hardware_constraints_applied`: perfil activo (`dev-minimal`, `dev-standard`, `dev-rtx5080`, o perfil `production` H200 con límite residente por GPU) y tope de VRAM.
   - `fallback_occurred` y `fallback_reason`.

3. **Compatibilidad:** `request_analysis` y `selection_rationale` se añaden como campos opcionales en `RoutingDecision`, conservando compatibilidad total con respuestas previas de `/api/v1/chat/completions` y `/api/v1/router/preview`.
