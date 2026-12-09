import asyncio
import json
import uuid
from pathlib import Path
from typing import Any

import httpx
from fastapi.testclient import TestClient

from app.config.model_profiles import load_model_profiles
from app.config.settings import Settings
from app.inference.ollama_adapter import OllamaAdapter
from app.inference.vllm_adapter import VLLMAdapter
from app.main import create_app
from app.storage.models import Base, Conversation, Message, ModelRecordORM


def _build_test_app(
    tmp_path: Path,
    *,
    dev_profile: str = "dev-minimal",
    local_gpu_max_vram_gb: float = 8.0,
    ollama_handler: Any | None = None,
    vllm_handler: Any | None = None,
    vllm_endpoint: str = "",
) -> Any:
    tmp_path.mkdir(parents=True, exist_ok=True)
    db_file = tmp_path / "local_intel_upgrade.db"
    settings = Settings(
        environment="test",
        dev_model_profile=dev_profile,  # type: ignore[arg-type]
        local_gpu_max_vram_gb=local_gpu_max_vram_gb,
        database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}",
        redis_url="redis://:invalid@127.0.0.1:63999/0",
        rate_limit_backend="memory",
        rate_limit_default_rpm=300,
        object_store_backend="local",
        local_storage_path=str(tmp_path / "objects"),
        jwt_secret_key="unit-test-secret-key-minimum-length-64-characters-long-upgrade-01",
        admin_bootstrap_token="unit-test-bootstrap-token-minimum-32-chars",
        laya_enabled=False,
        ollama_base_url="http://mock-ollama:11434",
        vllm_enabled=bool(vllm_endpoint),
        vllm_prime_endpoint=vllm_endpoint,
    )
    app = create_app(settings)

    async def _default_ollama(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            return httpx.Response(
                200,
                json={
                    "models": [
                        {
                            "name": "granite4:350m",
                            "size": 700_000_000,
                            "details": {"family": "granite", "parameter_size": "350M"},
                        },
                        {
                            "name": "qwen2.5:0.5b",
                            "size": 397_000_000,
                            "details": {"family": "qwen2", "parameter_size": "0.5B"},
                        },
                        {
                            "name": "qwen3:14b",
                            "size": 9_300_000_000,
                            "details": {
                                "family": "qwen3",
                                "parameter_size": "14B",
                                "quantization_level": "Q4_K_M",
                            },
                        },
                    ]
                },
            )
        if request.url.path == "/api/ps":
            return httpx.Response(200, json={"models": []})
        if request.url.path == "/api/show":
            body = json.loads(request.content.decode("utf-8"))
            return httpx.Response(
                200,
                json={
                    "details": {
                        "family": "qwen3" if "qwen3" in body.get("model", "") else "qwen2",
                        "parameter_size": "14B" if "qwen3" in body.get("model", "") else "0.5B",
                        "quantization_level": "Q4_K_M",
                    },
                    "model_info": {"qwen3.context_length": 16384},
                },
            )
        if request.url.path == "/api/chat":
            return httpx.Response(
                200,
                json={
                    "model": "qwen3:14b",
                    "message": {
                        "role": "assistant",
                        "content": json.dumps(
                            {
                                "intent": "code_generation",
                                "capabilities": ["code", "reasoning"],
                                "required_engines": ["language", "code_or_tools"],
                                "complexity": "medium",
                            }
                        ),
                    },
                    "prompt_eval_count": 24,
                    "eval_count": 18,
                },
            )
        return httpx.Response(404, json={"error": "not found"})

    app.state.adapter_manager.register(
        "ollama",
        lambda ep: OllamaAdapter(
            endpoint=ep,
            client=httpx.AsyncClient(
                base_url=ep,
                transport=httpx.MockTransport(ollama_handler or _default_ollama),
            ),
        ),
    )

    if vllm_handler is not None and vllm_endpoint:
        app.state.adapter_manager.register(
            "vllm",
            lambda ep: VLLMAdapter(
                endpoint=ep,
                client=httpx.AsyncClient(
                    base_url=ep,
                    transport=httpx.MockTransport(vllm_handler),
                ),
            ),
        )

    async def _create_schema() -> None:
        async with app.state.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    asyncio.run(_create_schema())
    return app


def test_feature_a_request_analysis_and_selection_rationale(tmp_path: Path) -> None:
    app = _build_test_app(tmp_path)
    try:
        with TestClient(app) as client:
            reg = client.post(
                "/api/v1/auth/register",
                json={"email": "feat-a@example.com", "password": "StrongPassword123!"},
            ).json()
            headers = {"Authorization": f"Bearer {reg['access_token']}"}

            preview = client.post(
                "/api/v1/router/preview",
                headers=headers,
                json={
                    "message": "Demuestra la derivada paso a paso y escribe una función en Python",
                    "use_llm_classifier": False,
                },
            )
            assert preview.status_code == 200, preview.text
            data = preview.json()
            assert data["selected_model"] is not None
            ra = data["request_analysis"]
            assert ra["provenance"] == "estimated_from_request"
            assert ra["capabilities"]
            assert "language" in ra["required_engines"]
            assert ra["input_modalities"] == ["text"]
            assert ra["decision_engine_version"]

            sr = data["selection_rationale"]
            assert sr["summary"] == data["selection_reason"]
            assert isinstance(sr["matched_verified_capabilities"], list)
            assert "profile=dev-minimal" in sr["hardware_constraints_applied"]
            assert "ollama:" in sr["runtime_status"]
    finally:
        asyncio.run(app.state.adapter_manager.close_all())
        asyncio.run(app.state.engine.dispose())


def test_feature_b_routing_feedback_ownership_isolation_idempotency_and_export(
    tmp_path: Path,
) -> None:
    app = _build_test_app(tmp_path)
    try:
        with TestClient(app) as client:
            adm = client.post(
                "/api/v1/auth/bootstrap-admin",
                headers={"X-Bootstrap-Token": "unit-test-bootstrap-token-minimum-32-chars"},
                json={"email": "fb-adm@example.com", "password": "StrongPassword123!"},
            ).json()
            adm_h = {"Authorization": f"Bearer {adm['access_token']}"}
            u1 = client.post(
                "/api/v1/auth/register",
                json={"email": "fb-u1@example.com", "password": "StrongPassword123!"},
            ).json()
            u1_h = {"Authorization": f"Bearer {u1['access_token']}"}
            u2 = client.post(
                "/api/v1/auth/register",
                json={"email": "fb-u2@example.com", "password": "StrongPassword123!"},
            ).json()
            u2_h = {"Authorization": f"Bearer {u2['access_token']}"}

            conv_u1 = uuid.uuid4()
            msg_u1 = uuid.uuid4()
            conv_u2 = uuid.uuid4()

            async def _seed_msgs() -> None:
                async with app.state.session_factory() as db:
                    db.add(
                        Conversation(
                            id=conv_u1, user_id=uuid.UUID(u1["user_id"]), title="U1 Conv"
                        )
                    )
                    db.add(
                        Conversation(
                            id=conv_u2, user_id=uuid.UUID(u2["user_id"]), title="U2 Conv"
                        )
                    )
                    await db.flush()
                    db.add(
                        Message(
                            id=msg_u1,
                            conversation_id=conv_u1,
                            role="assistant",
                            content="Answer",
                            model_used_id="nira-general",
                        )
                    )
                    await db.commit()

            asyncio.run(_seed_msgs())

            # 1. Cross-user ownership rejected with 404 anti-enumeration
            bad = client.post(
                "/api/v1/router/feedback",
                headers=u2_h,
                json={
                    "conversation_id": str(conv_u1),
                    "message_id": str(msg_u1),
                    "feedback_category": "wrong_model",
                },
            )
            assert bad.status_code == 404

            # 2. Valid feedback stays pending & idempotent without modifying Laya/routing
            payload = {
                "conversation_id": str(conv_u1),
                "message_id": str(msg_u1),
                "request_id": "req-fb-001",
                "model_id": "nira-general",
                "engine_id": "ollama",
                "decision_engine_version": "deterministic-rules-v1",
                "original_request_analysis": {"intent": "general_chat"},
                "feedback_category": "incorrect_task_classification",
                "suggested_correction": {
                    "suggested_category": "code_debugging",
                    "suggested_engine": "code_or_tools",
                },
                "user_comment": "Era una consulta de debugging",
                "idempotency_key": "fb-key-001",
            }
            r1 = client.post("/api/v1/router/feedback", headers=u1_h, json=payload)
            assert r1.status_code == 201, r1.text
            fb_data = r1.json()
            assert fb_data["status"] == "pending"

            r1_dup = client.post("/api/v1/router/feedback", headers=u1_h, json=payload)
            assert r1_dup.status_code == 201
            assert r1_dup.json()["feedback_id"] == fb_data["feedback_id"]

            # 3. User isolation on GET /router/feedback & admin-only governance endpoints
            assert client.get("/api/v1/router/feedback", headers=u2_h).json()["total"] == 0
            assert client.get("/api/v1/router/feedback", headers=u1_h).json()["total"] == 1
            assert client.get("/api/v1/admin/routing-feedback", headers=u1_h).status_code == 403

            # 4. Admin review -> incorporated_in_evaluation + dataset export
            rev = client.patch(
                f"/api/v1/admin/routing-feedback/{fb_data['feedback_id']}",
                headers=adm_h,
                json={"status": "incorporated_in_evaluation"},
            )
            assert rev.status_code == 200
            assert rev.json()["status"] == "incorporated_in_evaluation"

            exp = client.get("/api/v1/admin/routing-feedback/export", headers=adm_h)
            assert exp.status_code == 200
            exported = exp.json()
            assert len(exported) == 1
            assert exported[0]["feedback_id"] == fb_data["feedback_id"]
    finally:
        asyncio.run(app.state.adapter_manager.close_all())
        asyncio.run(app.state.engine.dispose())


def test_feature_c_discovery_provenance_preview_and_selective_onboard(
    tmp_path: Path,
) -> None:
    async def _vllm(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/models":
            return httpx.Response(
                200,
                json={"data": [{"id": "Qwen/Qwen3.6-35B-A3B-FP8", "max_model_len": 262144}]},
            )
        return httpx.Response(200, json={"status": "ok"})

    app = _build_test_app(
        tmp_path,
        vllm_handler=_vllm,
        vllm_endpoint="http://mock-vllm:8000",
    )
    try:
        with TestClient(app) as client:
            adm = client.post(
                "/api/v1/auth/bootstrap-admin",
                headers={"X-Bootstrap-Token": "unit-test-bootstrap-token-minimum-32-chars"},
                json={"email": "disc-adm@example.com", "password": "StrongPassword123!"},
            ).json()
            adm_h = {"Authorization": f"Bearer {adm['access_token']}"}

            # Preview discovery with register_new=False does not insert into DB
            scan = client.post(
                "/api/v1/models/discover",
                headers=adm_h,
                json={"include_vllm": True, "register_new": False},
            )
            assert scan.status_code == 200, scan.text
            body = scan.json()
            assert body["checked_at"] is not None
            assert body["discovered_count"] == 4
            assert body["registered_new_count"] == 0
            assert len(body["runtimes"]) == 2
            qwen3 = next(i for i in body["items"] if i["runtime_model_id"] == "qwen3:14b")
            assert qwen3["registration_status"] == "discovered_unregistered"
            assert qwen3["routable"] is False
            assert qwen3["capability_provenance"]["verified"] == []

            # Selective onboard registers non-routably and deduplicates repeats
            onb = client.post(
                "/api/v1/models/discover/onboard",
                headers=adm_h,
                json={"runtime": "ollama", "runtime_model_id": "qwen3:14b"},
            )
            assert onb.status_code == 200, onb.text
            item = onb.json()
            assert item["registration_status"] == "registered"
            assert item["enabled"] is False
            assert item["routable"] is False
            assert item["validation_status"] == "unvalidated"

            onb_dup = client.post(
                "/api/v1/models/discover/onboard",
                headers=adm_h,
                json={"runtime": "ollama", "runtime_model_id": "qwen3:14b"},
            )
            assert onb_dup.status_code == 200
            assert onb_dup.json()["registration_status"] == "already_registered"
    finally:
        asyncio.run(app.state.adapter_manager.close_all())
        asyncio.run(app.state.engine.dispose())


def test_feature_d_and_e_rtx5080_profile_requirements_and_shadow_eval(
    tmp_path: Path,
) -> None:
    profiles = load_model_profiles(
        Path(__file__).resolve().parents[2] / "config" / "models.rtx5080.yaml"
    )
    assert "dev-rtx5080" in profiles.profiles
    rtx_models = profiles.profiles["dev-rtx5080"].models
    q14 = next(m for m in rtx_models if m.runtime_model_id == "qwen3:14b")
    assert q14.status == "unavailable"
    assert q14.experimental_local is True
    assert q14.gpu_assignment.max_vram_gb == 16.0

    backend_root = Path(__file__).resolve().parents[2]
    assert (backend_root / "requirements.txt").exists()
    assert (backend_root / "requirements-dev.txt").exists()

    app = _build_test_app(tmp_path, dev_profile="dev-rtx5080", local_gpu_max_vram_gb=16.0)
    try:
        with TestClient(app) as client:
            adm = client.post(
                "/api/v1/auth/bootstrap-admin",
                headers={"X-Bootstrap-Token": "unit-test-bootstrap-token-minimum-32-chars"},
                json={"email": "shdw-adm@example.com", "password": "StrongPassword123!"},
            ).json()
            adm_h = {"Authorization": f"Bearer {adm['access_token']}"}
            usr = client.post(
                "/api/v1/auth/register",
                json={"email": "shdw-usr@example.com", "password": "StrongPassword123!"},
            ).json()
            usr_h = {"Authorization": f"Bearer {usr['access_token']}"}

            # Standard user blocked from admin shadow evaluation
            assert client.get("/api/v1/admin/shadow/candidates", headers=usr_h).status_code == 403

            cands = client.get("/api/v1/admin/shadow/candidates", headers=adm_h)
            assert cands.status_code == 200
            cand_map = {c["runtime_model_id"]: c for c in cands.json()}
            assert cand_map["qwen3:14b"]["installed"] is True
            assert cand_map["gpt-oss:20b"]["installed"] is False

            ev = client.post(
                "/api/v1/admin/shadow/evaluate",
                headers=adm_h,
                json={
                    "candidate_models": ["qwen3:14b", "gpt-oss:20b"],
                    "prompts": [
                        {
                            "case_id": "es-py-jwt",
                            "prompt": "Escribe una función en Python para validar tokens JWT",
                        }
                    ],
                },
            )
            assert ev.status_code == 200, ev.text
            rep = ev.json()
            assert rep["shadow_mode_only"] is True
            assert rep["production_routing_modified"] is False
            assert rep["candidates_installed"] == ["qwen3:14b"]
            assert rep["candidates_skipped"] == ["gpt-oss:20b"]
            exec_row = next(r for r in rep["results"] if r["candidate_model"] == "qwen3:14b")
            assert exec_row["status"] == "executed"
            assert exec_row["json_valid"] is True
            assert exec_row["matches_laya_intent"] is True

            # Verify production routing row for qwen3:14b was NOT auto-enabled
            async def _check_qwen3_unchanged() -> None:
                async with app.state.session_factory() as db:
                    row = await db.get(ModelRecordORM, "nira-rtx5080-qwen3-14b")
                    assert row is not None
                    assert row.enabled is False

            asyncio.run(_check_qwen3_unchanged())
    finally:
        asyncio.run(app.state.adapter_manager.close_all())
        asyncio.run(app.state.engine.dispose())
