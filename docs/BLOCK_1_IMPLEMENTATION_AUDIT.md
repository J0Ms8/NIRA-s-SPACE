# NIRA SPACE — Block 1 Implementation Audit (`B1`: Catalog Governance & Hardened `routable` Predicate)

**Branch:** `feature/prelaunch-block-1-governance` (created from `main` at `566966a`, pre-launch design docs commit `8f0147e`)  
**Status:** Block 1 (`B1`) implemented and verified cleanly; `main` untouched at `566966a`.

---

## 1. Scope Implemented

Block 1 closes the two foundational governance prerequisites required before any catalog ingestion, capability matching, billing, or multimodal execution:

1. **Alembic Governance Migration (`0005_model_catalog_governance`) + ORM Alignment:**
   - Updated [`ModelRecordORM`](../backend/app/storage/models.py) and added reversible Alembic migration [`0005_model_catalog_governance.py`](../backend/alembic/versions/0005_model_catalog_governance.py) (`down_revision = "0004_decision_engine_trace"`).
   - Added all **14 governance columns** to `models`:
     - `model_family` (`String(64)`, nullable)
     - `revision` (`String(64)`, nullable)
     - `source_url` (`String(512)`, nullable)
     - `license` (`String(128)`, nullable)
     - `parameter_count` (`String(128)`, nullable)
     - `precision` (`String(64)`, nullable)
     - `engine_version` (`String(128)`, nullable)
     - `minimum_vram_gb` (`Float`, nullable)
     - `supported_profiles` (`JSONB`, not null, server default `'[]'::jsonb`)
     - `maximum_resolution` (`String(128)`, nullable)
     - `maximum_video_duration_sec` (`Float`, nullable)
     - `download_status` (`String(32)`, not null, server default `'not_downloaded'`)
     - `validation_status` (`String(32)`, not null, server default `'unvalidated'`)
     - `availability_status` (`String(32)`, not null, server default `'catalogued'`)
   - Altered `models.context_window` to `nullable=True` (supporting non-text media entries without synthetic token windows).
   - Changed ORM default for `ModelRecordORM.enabled` to `False` (DB-level `server_default` kept compatible with existing rows; new catalog/registered entries default to disabled unless explicitly enabled).
   - Added composite index `ix_models_governance_routable` on `["enabled", "download_status", "validation_status", "availability_status"]`.
   - **`downgrade()` reversibility:** Drops `ix_models_governance_routable`, backfills `NULL` `context_window` values to `4096`, restores `context_window` to `nullable=False`, and drops all 14 added columns.
   - Confirmed **zero automatic ingestion** of `h200_catalog.yaml`.

2. **Hardened `routable` Predicate, Pre-Execution Guard, and Compatibility Fixes:**
   - [`registry/schemas.py`](../backend/app/core/registry/schemas.py): Added `SupportedRuntime`, `DownloadStatus`, `ValidationStatus`, `AvailabilityStatus`, all 14 governance fields, nullable `context_window`, `enabled: bool = False`, and optional `endpoint: str = ""` on `ModelRegisterRequest`, `ModelUpdateRequest`, and `ModelPublicResponse`.
   - [`inference/factory.py`](../backend/app/inference/factory.py): Added `AdapterManager.supports_runtime(runtime)` so runtime support is checked explicitly without duplicating adapter registration logic.
   - [`registry/service.py`](../backend/app/core/registry/service.py):
     - Added `is_model_governance_routable`, `evaluate_eligibility`, and `assert_execution_eligible`.
     - Hardened `orm_to_public`, `list_models(routable_only=True)`, `seed_from_active_profile` (dev `available` -> `downloaded`/`validated`/`available`; production `unavailable` -> `not_downloaded`/`unvalidated`/`catalogued`/`enabled=False`), `register_model`, `update_model`, `disable_or_delete_model`, `check_health` (never auto-promotes governance; guards nullable `context_window`), and `resolve_model`.
     - Enforced strict check ordering in `assert_execution_eligible` (using fresh `await db.get(ModelRecordORM, model_id, populate_existing=True)` on the request session to avoid SQLite lock contention):
       1. Model existence (`ModelNotFoundError`)
       2. Explicit enabled / not-disabled status (`ModelDisabledError`)
       3. Base governance lifecycle, runtime availability, and resource constraints via `evaluate_eligibility(..., required_capabilities=None, ...)` (`RuntimeUnavailableError`)
       4. Input modalities & capabilities via `validate_capabilities` (with explicit fallback for domain/engine capability tags outside the 9 `ModelCapabilities` keys) (`CapabilityMismatchError`)
       5. Nullable-safe `max_tokens > context_window` (`InvalidInferenceRequestError`)
       6. Required output modalities check (`CapabilityMismatchError`)
       7. Final combined `evaluate_eligibility` guard (`RuntimeUnavailableError`)
   - [`router/selector.py`](../backend/app/core/router/selector.py): Hardened `_is_compatible` to delegate to `evaluate_eligibility`, added `_matches_spec_only`, trace fields, governance-aware health probing, and deterministic fallback across eligible routable candidates.
   - [`core/inference_service.py`](../backend/app/core/inference_service.py): Added `_reverify_pre_execution()` calling `assert_execution_eligible()` on `db` immediately prior to `adapter.chat()` and `adapter.chat_stream()`, and guarded nullable `context_window`.

3. **Minimal Out-of-Module Coherence Edits (Explicitly Documented):**
   - [`core/decision/schemas.py`](../backend/app/core/decision/schemas.py): Updated `CandidateModelInfo.context_window` to `int | None = 4096` for nullable DB compatibility.
   - [`core/decision/service.py`](../backend/app/core/decision/service.py): Updated `_to_candidate_info` to compute `routable=is_model_governance_routable(row)` instead of treating `enabled` alone as `routable`. Zero Laya classification/choice/scoring logic changed.

---

## 2. Verification & Evidence

### 2.1 Real PostgreSQL Migration Roundtrip & Governance Integration (`nira_b1_migration_test`)
Tested against an isolated PostgreSQL 16 database (`nira_b1_migration_test` on container `nira-postgres`, port `5433`, dropped cleanly afterward; dev DB `nira_space` untouched):

1. Upgraded from clean DB to `0004_decision_engine_trace` (`UP04=0`), inserted legacy row `pre-0005-existing` (`context_window=32768`, `INS1=0`), and ran `uv run alembic upgrade head` (`UP05=0`).
   - Observed `pre-0005-existing` after upgrade: `enabled=t`, `download_status='not_downloaded'`, `validation_status='unvalidated'`, `availability_status='catalogued'`, `supported_profiles='[]'`, `context_window=32768`, `is_nullable='YES'`, and index `ix_models_governance_routable` created.
2. Executed `RUN_INFRA_TESTS=1 uv run pytest tests/integration/test_b1_postgres_governance.py -v` (`PG_TEST=0`):
   - `test_live_postgres_b1_migration_columns_and_governance_isolation PASSED` (`1 passed in 0.57s`).
   - Verified on real PostgreSQL that catalogued/unvalidated models (including media models with `context_window=NULL`) fail `assert_execution_eligible` with `RuntimeUnavailableError`, are excluded from `routable` listings and router selection, and never execute inference.
3. Inserted `downgrade-null-ctx` with `context_window=NULL` (`INS2=0`) and ran `uv run alembic downgrade 0004_decision_engine_trace` (`DOWN04=0`):
   - Observed `downgrade-null-ctx` backfilled to `context_window=4096`, `context_window` restored to `is_nullable='NO'`, index `ix_models_governance_routable` removed (`0 rows`), and all 14 governance columns dropped (`CHK=0`).
4. Re-upgraded cleanly to `0005_model_catalog_governance` (`UP_RE=0`) and dropped `nira_b1_migration_test`.

### 2.2 Unit, Race-Condition, Router & Lint Verification
- **Ruff (`backend/`):** `uv run ruff check .` -> `All checks passed!` (exit `0`).
- **Targeted B1 + Registry + Router tests (`backend/`):**
  `uv run pytest tests/unit/test_model_registry.py tests/unit/test_b1_governance_routing.py tests/router/ -v` -> **`28 passed, 1 warning in 5.54s`** (exit `0`).
  - Covers [`test_b1_governance_routing.py`](../backend/tests/unit/test_b1_governance_routing.py) (`test_governance_lifecycle_states_enforce_non_routable_invariants`, `test_modality_resource_restriction_and_deterministic_fallback`, `test_post_selection_state_change_race_blocks_execution`), verifying `0` adapter calls when a model becomes disabled/unvalidated/not_downloaded between route selection and execution in both `chat_completion` and `chat_stream`.
  - Updated test fixture helpers in [`test_model_registry.py`](../backend/tests/unit/test_model_registry.py), [`test_llm_classifier_and_fallback.py`](../backend/tests/router/test_llm_classifier_and_fallback.py), and [`test_policy_and_fallback.py`](../backend/tests/router/test_policy_and_fallback.py) so mock Ollama chat models explicitly declare `enabled=True`, `download_status="downloaded"`, `validation_status="validated"`, `availability_status="available"`.
- **Full `pytest` suite (`backend/` without `RUN_INFRA_TESTS`):**
  `uv run pytest -v` -> **`62 passed, 9 skipped, 1 warning in 21.84s`** (exit `0`; the 9 skipped tests are opt-in live infrastructure/Ollama/vLLM integration tests gated on environment variables).

### 2.3 Infrastructure & Scope Boundary Verification
- **Docker Compose config validation:**
  - `docker compose -f infra/docker-compose.yml --env-file .env.development config --quiet` -> exit `0`
  - `docker compose -f infra/docker-compose.production.yml --env-file .env.production.example config --quiet` -> exit `0`
- **Dev container stack (`docker compose -f infra/docker-compose.yml --env-file .env.development ps`):**
  - All 5 containers (`nira-backend`, `nira-frontend`, `nira-minio`, `nira-postgres`, `nira-redis`) observed `Up (healthy)`.
- **Out-of-scope boundary check (`git diff main -- legacy/ backend/config/models.production.h200.yaml infra/docker-compose.production.yml frontend/`):**
  - Empty diff (exit `0`).

---

## 3. Findings & Remaining Pre-Launch Risks

| Severity | Item | Detail & Operational Note |
| :--- | :--- | :--- |
| **Resolved (`P0`)** | Hardened `routable` invariant & post-selection race | A model cannot be listed as `routable`, selected by the router, or executed in `chat_completion` / `chat_stream` unless `enabled=True`, `download_status="downloaded"`, `validation_status="validated"`, `availability_status="available"`, healthy/runtime_available, and spec/resource compatible. Fresh DB re-verification runs right before adapter execution. |
| **Resolved (`P1`)** | Nullable `context_window` across schema, health, decision & execution | Media/non-text catalog models (`context_window=NULL`) are supported end-to-end without integer comparison `TypeError`s and cleanly downgrade with `4096` backfill. |
| **Open (`P1` — operational)** | Dev container image / DB state parity | The running `nira-backend` dev container image and `nira_space` dev database retain their pre-B1 image/schema state until rebuilt/migrated when authorized (intentional during branch verification; isolated testing used ephemeral DB `nira_b1_migration_test`). |
| **Open (`P2` — future blocks)** | Downstream B2+ subsystems not yet built | Capability Matcher enrichment, Context Manager budget enforcement, Identity/Billing/UsageEvent ledger, dedicated async worker executors (`diffusers`/video/audio), and H200 catalog ingestion remain intentionally deferred to subsequent authorized blocks. |

---

## 4. Files Changed in Block 1

- **Modified (11 files):**
  - [`backend/app/storage/models.py`](../backend/app/storage/models.py)
  - [`backend/app/core/registry/schemas.py`](../backend/app/core/registry/schemas.py)
  - [`backend/app/core/registry/service.py`](../backend/app/core/registry/service.py)
  - [`backend/app/core/router/selector.py`](../backend/app/core/router/selector.py)
  - [`backend/app/core/inference_service.py`](../backend/app/core/inference_service.py)
  - [`backend/app/core/decision/schemas.py`](../backend/app/core/decision/schemas.py)
  - [`backend/app/core/decision/service.py`](../backend/app/core/decision/service.py)
  - [`backend/app/inference/factory.py`](../backend/app/inference/factory.py)
  - [`backend/tests/unit/test_model_registry.py`](../backend/tests/unit/test_model_registry.py)
  - [`backend/tests/router/test_llm_classifier_and_fallback.py`](../backend/tests/router/test_llm_classifier_and_fallback.py)
  - [`backend/tests/router/test_policy_and_fallback.py`](../backend/tests/router/test_policy_and_fallback.py)
- **Added (4 files):**
  - [`backend/alembic/versions/0005_model_catalog_governance.py`](../backend/alembic/versions/0005_model_catalog_governance.py)
  - [`backend/tests/unit/test_b1_governance_routing.py`](../backend/tests/unit/test_b1_governance_routing.py)
  - [`backend/tests/integration/test_b1_postgres_governance.py`](../backend/tests/integration/test_b1_postgres_governance.py)
  - `docs/BLOCK_1_IMPLEMENTATION_AUDIT.md` (this report)
