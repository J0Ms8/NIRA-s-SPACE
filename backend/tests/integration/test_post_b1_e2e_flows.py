import json
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import func, select

from app.config.settings import Settings
from app.gateway.auth.dependencies import default_scopes_for_role
from app.inference.ollama_adapter import OllamaAdapter
from app.inference.vllm_adapter import VLLMAdapter
from app.main import create_app
from app.storage.db import Base
from app.storage.models import (
    AuditLog,
    Conversation,
    ExecutionMeteringOutbox,
    Message,
    MessageArtifact,
    ModelRecordORM,
    OperationUsageRecord,
)

BOOTSTRAP_TOKEN = "e2e-post-b1-bootstrap-token-min-32-chars"
JWT_SECRET = "e2e-post-b1-jwt-secret-key-minimum-length-64-characters-long-001"


@dataclass
class MockRuntimeState:
    ollama_requests: list[dict[str, Any]] = field(default_factory=list)
    vllm_requests: list[dict[str, Any]] = field(default_factory=list)
    fail_ollama_chat: bool = False
    fail_vllm_chat: bool = False


@asynccontextmanager
async def _e2e_harness(
    tmp_path: Path,
    *,
    extra_models: list[ModelRecordORM] | None = None,
) -> AsyncIterator[tuple[Any, httpx.AsyncClient, MockRuntimeState]]:
    db_file = tmp_path / "post_b1_e2e.db"
    settings = Settings(
        environment="test",
        dev_model_profile="dev-minimal",
        database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}",
        redis_url="redis://:invalid@127.0.0.1:63999/0",
        rate_limit_backend="memory",
        rate_limit_default_rpm=500,
        auth_rate_limit_rpm=500,
        object_store_backend="local",
        local_storage_path=str(tmp_path / "object_store"),
        ollama_base_url="http://127.0.0.1:11434",
        vllm_prime_endpoint="http://127.0.0.1:8001",
        vllm_code_endpoint="http://127.0.0.1:8002",
        vllm_vision_endpoint="http://127.0.0.1:8003",
        jwt_secret_key=JWT_SECRET,
        admin_bootstrap_token=BOOTSTRAP_TOKEN,
        laya_enabled=False,
    )
    app = create_app(settings)
    state = MockRuntimeState()

    def ollama_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            return httpx.Response(
                200,
                json={
                    "models": [
                        {"name": "qwen2.5:0.5b", "details": {}},
                        {"name": "qwen2.5-slogan:3b", "details": {}},
                        {"name": "qwen2.5-manual:3b", "details": {}},
                        {"name": "qwen2.5-auto:3b", "details": {}},
                    ]
                },
            )
        if request.url.path == "/api/ps":
            return httpx.Response(200, json={"models": [{"name": "qwen2.5:0.5b"}]})
        if request.url.path == "/api/show":
            return httpx.Response(
                200,
                json={
                    "capabilities": ["completion"],
                    "details": {"quantization_level": "Q4_K_M"},
                    "model_info": {"qwen2.context_length": 8192},
                },
            )
        if request.url.path == "/api/chat":
            body = json.loads(request.content.decode("utf-8"))
            state.ollama_requests.append(body)
            if state.fail_ollama_chat:
                return httpx.Response(503, json={"error": "forced ollama failure"})
            model_name = str(body.get("model", ""))
            if body.get("stream"):
                ndjson = (
                    json.dumps({"message": {"content": "Hello "}, "done": False})
                    + "\n"
                    + json.dumps(
                        {
                            "message": {"content": "from NIRA SSE!"},
                            "done": True,
                            "done_reason": "stop",
                            "prompt_eval_count": 14,
                            "eval_count": 6,
                        }
                    )
                    + "\n"
                )
                return httpx.Response(200, text=ndjson)
            reply = f"Ollama reply ({model_name})"
            if "slogan" in json.dumps(body).lower():
                reply = "NovaTech: Engineered Precision in Navy & Gold."
            return httpx.Response(
                200,
                json={
                    "message": {"role": "assistant", "content": reply},
                    "done": True,
                    "done_reason": "stop",
                    "prompt_eval_count": 16,
                    "eval_count": 9,
                },
            )
        return httpx.Response(404)

    def vllm_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health":
            return httpx.Response(200, json={"status": "ok"})
        if request.url.path == "/v1/models":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"id": "Qwen/Qwen-VL-Mock", "max_model_len": 16384},
                    ]
                },
            )
        if request.url.path == "/v1/chat/completions":
            body = json.loads(request.content.decode("utf-8"))
            state.vllm_requests.append(body)
            if state.fail_vllm_chat:
                return httpx.Response(503, json={"error": "forced vllm failure"})
            return httpx.Response(
                200,
                json={
                    "id": "cmpl-vllm-mock-1",
                    "object": "chat.completion",
                    "choices": [
                        {
                            "index": 0,
                            "message": {
                                "role": "assistant",
                                "content": "Generated NovaTech geometric lion logo.",
                            },
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {
                        "prompt_tokens": 22,
                        "completion_tokens": 11,
                        "total_tokens": 33,
                    },
                },
            )
        return httpx.Response(404)

    app.state.adapter_manager.register(
        "ollama",
        lambda ep: OllamaAdapter(
            ep,
            client=httpx.AsyncClient(base_url=ep, transport=httpx.MockTransport(ollama_handler)),
        ),
    )
    app.state.adapter_manager.register(
        "vllm",
        lambda ep: VLLMAdapter(
            ep,
            client=httpx.AsyncClient(base_url=ep, transport=httpx.MockTransport(vllm_handler)),
        ),
    )

    async with app.state.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    async with app.state.session_factory() as db:
        await app.state.model_registry.seed_from_active_profile(db)
        if extra_models:
            for m in extra_models:
                db.add(m)
            await db.flush()
        await app.state.model_registry.check_health(db)
        await db.commit()

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        try:
            yield app, client, state
        finally:
            await app.state.nira_router.close()
            await app.state.adapter_manager.close_all()
            await app.state.redis_wrapper.close()
            await app.state.engine.dispose()


def _make_model(
    *,
    model_id: str,
    runtime: str = "ollama",
    runtime_model_id: str = "qwen2.5:0.5b",
    endpoint: str = "http://127.0.0.1:11434",
    modalities: dict[str, list[str]] | None = None,
    capabilities: list[str] | None = None,
    priority: int = 50,
    enabled: bool = True,
    download_status: str = "downloaded",
    validation_status: str = "validated",
    availability_status: str = "available",
    usage_mode: str = "both",
    context_window: int | None = 8192,
) -> ModelRecordORM:
    return ModelRecordORM(
        id=model_id,
        name=model_id,
        description=f"Test model {model_id}",
        provider=runtime,
        runtime=runtime,
        runtime_model_id=runtime_model_id,
        endpoint=endpoint,
        modalities=modalities or {"input": ["text"], "output": ["text"]},
        capabilities=capabilities or ["text", "chat", "streaming"],
        estimated_size_gb=1.5,
        estimated_vram_gb=2.0,
        quantization="Q4_K_M",
        gpu_assignment={
            "device_ids": [0],
            "tensor_parallel_size": 1,
            "nvlink_required": False,
            "max_vram_gb": 8.0,
        },
        residency_policy="resident_on_demand",
        status="available" if enabled else "disabled",
        enabled=enabled,
        runtime_available=enabled and availability_status == "available",
        is_active=False,
        health_status="healthy" if enabled and availability_status == "available" else "unknown",
        priority=priority,
        context_window=context_window,
        inference_config={"usage_mode": usage_mode},
        download_status=download_status,
        validation_status=validation_status,
        availability_status=availability_status,
    )


def _parse_sse_frames(raw_text: str) -> list[dict[str, Any]]:
    frames: list[dict[str, Any]] = []
    for block in raw_text.replace("\r\n", "\n").split("\n\n"):
        lines = [ln for ln in block.split("\n") if ln.strip() and not ln.startswith(":")]
        if not lines:
            continue
        event_name = "message"
        data_parts: list[str] = []
        for ln in lines:
            if ln.startswith("event:"):
                event_name = ln.split(":", 1)[1].strip()
            elif ln.startswith("data:"):
                data_parts.append(ln.split(":", 1)[1].strip())
        if not data_parts:
            continue
        raw_data = "\n".join(data_parts)
        if raw_data == "[DONE]":
            frames.append({"event": event_name, "done_sentinel": True, "raw": raw_data})
        else:
            frames.append(
                {"event": event_name, "done_sentinel": False, "data": json.loads(raw_data)}
            )
    return frames


async def test_flow1_auth_jwt_role_scopes_refresh_reuse_logout_and_admin_rbacs(
    tmp_path: Path,
) -> None:
    async with _e2e_harness(tmp_path) as (app, client, _state):
        # Bootstrap admin and register regular user
        admin_res = await client.post(
            "/api/v1/auth/bootstrap-admin",
            headers={"X-Bootstrap-Token": BOOTSTRAP_TOKEN},
            json={"email": "admin-e2e@example.com", "password": "StrongPassword123!"},
        )
        assert admin_res.status_code == 201, admin_res.text
        admin_tokens = admin_res.json()
        admin_headers = {"Authorization": f"Bearer {admin_tokens['access_token']}"}

        reg_res = await client.post(
            "/api/v1/auth/register",
            json={"email": "user-e2e@example.com", "password": "StrongPassword123!"},
        )
        assert reg_res.status_code == 201, reg_res.text
        assert reg_res.json()["role"] == "user"

        login_res = await client.post(
            "/api/v1/auth/login",
            json={"email": "user-e2e@example.com", "password": "StrongPassword123!"},
        )
        assert login_res.status_code == 200, login_res.text
        login_tokens = login_res.json()
        user_headers = {"Authorization": f"Bearer {login_tokens['access_token']}"}

        # Verify /auth/me scopes for user vs admin
        me_user = await client.get("/api/v1/auth/me", headers=user_headers)
        assert me_user.status_code == 200
        assert "*" not in me_user.json()["scopes"]
        assert me_user.json()["scopes"] == default_scopes_for_role("user")

        me_admin = await client.get("/api/v1/auth/me", headers=admin_headers)
        assert me_admin.status_code == 200
        assert me_admin.json()["scopes"] == ["*"]

        # RBAC: regular user blocked (403) on admin/system routes; admin succeeds (200)
        for admin_path in (
            "/api/v1/system/health",
            "/api/v1/admin/users",
            "/api/v1/admin/operations",
            "/api/v1/admin/retention-policies",
        ):
            user_resp = await client.get(admin_path, headers=user_headers)
            assert user_resp.status_code == 403, (
                f"Expected 403 on {admin_path}, got {user_resp.status_code}"
            )
            admin_resp = await client.get(admin_path, headers=admin_headers)
            assert admin_resp.status_code == 200, (
                f"Expected 200 on {admin_path}, got {admin_resp.text}"
            )

        # Refresh rotation: new token works, old refresh token rejected + reuse revokes all sessions
        rot_res = await client.post(
            "/api/v1/auth/refresh",
            json={"refresh_token": login_tokens["refresh_token"]},
        )
        assert rot_res.status_code == 200, rot_res.text
        rotated = rot_res.json()
        assert rotated["refresh_token"] != login_tokens["refresh_token"]

        me_after_rotate = await client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {rotated['access_token']}"},
        )
        assert me_after_rotate.status_code == 200

        # Replay old refresh token -> 401 AND revokes all active sessions for user
        reuse_res = await client.post(
            "/api/v1/auth/refresh",
            json={"refresh_token": login_tokens["refresh_token"]},
        )
        assert reuse_res.status_code == 401

        # Even the rotated refresh token must now be revoked due to reuse detection
        revoked_rot_res = await client.post(
            "/api/v1/auth/refresh",
            json={"refresh_token": rotated["refresh_token"]},
        )
        assert revoked_rot_res.status_code == 401

        async with app.state.session_factory() as db:
            reuse_audit = await db.scalar(
                select(AuditLog).where(
                    AuditLog.user_id == uuid.UUID(login_tokens["user_id"]),
                    AuditLog.action == "auth.refresh.reuse_detected",
                    AuditLog.status == "denied",
                )
            )
            assert reuse_audit is not None

        # Re-login and verify logout revokes refresh token
        login2 = (
            await client.post(
                "/api/v1/auth/login",
                json={"email": "user-e2e@example.com", "password": "StrongPassword123!"},
            )
        ).json()
        logout_res = await client.post(
            "/api/v1/auth/logout",
            headers={"Authorization": f"Bearer {login2['access_token']}"},
            json={"refresh_token": login2["refresh_token"]},
        )
        assert logout_res.status_code == 204
        after_logout = await client.post(
            "/api/v1/auth/refresh",
            json={"refresh_token": login2["refresh_token"]},
        )
        assert after_logout.status_code == 401


async def test_flow2_conversation_sse_streaming_and_message_metering_persistence(
    tmp_path: Path,
) -> None:
    async with _e2e_harness(tmp_path) as (app, client, _state):
        reg = (
            await client.post(
                "/api/v1/auth/register",
                json={"email": "stream-e2e@example.com", "password": "StrongPassword123!"},
            )
        ).json()
        headers = {"Authorization": f"Bearer {reg['access_token']}"}

        conv_res = await client.post(
            "/api/v1/conversations",
            headers=headers,
            json={"title": "SSE E2E Conv", "default_mode": "AUTO"},
        )
        assert conv_res.status_code == 201, conv_res.text
        conv_id = conv_res.json()["id"]

        async with client.stream(
            "POST",
            "/api/v1/chat/completions",
            headers=headers,
            json={
                "model": "nira-general",
                "conversation_id": conv_id,
                "stream": True,
                "messages": [{"role": "user", "content": "Say hello over SSE"}],
            },
        ) as sse_resp:
            assert sse_resp.status_code == 200
            raw_sse = (await sse_resp.aread()).decode("utf-8")

        frames = _parse_sse_frames(raw_sse)
        assert len(frames) >= 4
        start_frame = frames[0]
        assert start_frame["done_sentinel"] is False
        assert start_frame["data"]["event"] == "start"
        start_nira = start_frame["data"]["nira"]
        exec_id = start_nira["execution_id"]
        req_id = start_nira["request_id"]
        assert exec_id is not None
        assert req_id is not None

        content_parts: list[str] = []
        final_chunk: dict[str, Any] | None = None
        for fr in frames[1:]:
            if fr["done_sentinel"]:
                continue
            payload = fr["data"]
            delta_txt = payload["choices"][0]["delta"].get("content")
            if delta_txt:
                content_parts.append(delta_txt)
            if payload.get("nira", {}).get("done") is True:
                final_chunk = payload

        assert "".join(content_parts) == "Hello from NIRA SSE!"
        assert final_chunk is not None
        assert final_chunk["nira"]["execution_id"] == exec_id
        assert final_chunk["nira"]["request_id"] == req_id
        assert final_chunk["nira"]["metrics"]["usage"]["total_tokens"] == 20
        persisted_msg_id = final_chunk["nira"]["message_id"]
        assert persisted_msg_id is not None
        assert frames[-1]["done_sentinel"] is True

        # Verify persisted messages and OperationUsageRecord.message_id linkage
        msgs_res = await client.get(f"/api/v1/conversations/{conv_id}/messages", headers=headers)
        assert msgs_res.status_code == 200
        msgs = msgs_res.json()
        assert [m["role"] for m in msgs] == ["user", "assistant"]
        assert msgs[1]["id"] == persisted_msg_id
        assert msgs[1]["execution_id"] == exec_id
        assert msgs[1]["content"] == "Hello from NIRA SSE!"

        async with app.state.session_factory() as db:
            usage = await db.scalar(
                select(OperationUsageRecord).where(
                    OperationUsageRecord.execution_id == uuid.UUID(exec_id)
                )
            )
            assert usage is not None
            assert str(usage.message_id) == persisted_msg_id
            assert usage.status == "completed"


async def test_flow3_manual_mode_governance_and_usage_mode_enforcement(
    tmp_path: Path,
) -> None:
    extra = [
        _make_model(
            model_id="manual-only-ok",
            runtime_model_id="qwen2.5-manual:3b",
            usage_mode="manual",
        ),
        _make_model(
            model_id="auto-only-model",
            runtime_model_id="qwen2.5-auto:3b",
            usage_mode="auto",
        ),
        _make_model(
            model_id="disabled-unvalidated",
            runtime_model_id="qwen2.5:0.5b",
            enabled=False,
            download_status="downloaded",
            validation_status="unvalidated",
            availability_status="downloaded",
        ),
        _make_model(
            model_id="catalogued-not-downloaded",
            runtime_model_id="qwen2.5:0.5b",
            enabled=True,
            download_status="not_downloaded",
            validation_status="unvalidated",
            availability_status="catalogued",
        ),
    ]
    async with _e2e_harness(tmp_path, extra_models=extra) as (_app, client, _state):
        reg = (
            await client.post(
                "/api/v1/auth/register",
                json={"email": "manual-gov@example.com", "password": "StrongPassword123!"},
            )
        ).json()
        headers = {"Authorization": f"Bearer {reg['access_token']}"}

        # Routable list excludes disabled/unvalidated and catalogued models
        routable_res = await client.get("/api/v1/models?routable_only=true", headers=headers)
        assert routable_res.status_code == 200
        routable_ids = {m["model_id"] for m in routable_res.json()}
        assert "manual-only-ok" in routable_ids
        assert "auto-only-model" in routable_ids
        assert "disabled-unvalidated" not in routable_ids
        assert "catalogued-not-downloaded" not in routable_ids

        # Eligible manual & both models succeed on explicit manual selection
        for ok_model in ("manual-only-ok", "nira-general"):
            res = await client.post(
                "/api/v1/chat/completions",
                headers=headers,
                json={
                    "model": ok_model,
                    "messages": [{"role": "user", "content": "Test manual eligibility"}],
                },
            )
            assert res.status_code == 200, res.text
            assert res.json()["nira"]["model_id"] == ok_model
            assert res.json()["nira"]["selection_mode"] == "explicit"

        # Auto-only model rejected on explicit manual selection
        auto_rej = await client.post(
            "/api/v1/chat/completions",
            headers=headers,
            json={
                "model": "auto-only-model",
                "messages": [{"role": "user", "content": "Force auto-only model"}],
            },
        )
        assert auto_rej.status_code in (403, 422, 503)
        assert "auto" in auto_rej.json()["detail"].lower()

        # Disabled/unvalidated model rejected (403)
        dis_rej = await client.post(
            "/api/v1/chat/completions",
            headers=headers,
            json={
                "model": "disabled-unvalidated",
                "messages": [{"role": "user", "content": "Force disabled model"}],
            },
        )
        assert dis_rej.status_code == 403

        # Catalogued (not downloaded / unvalidated) model rejected (503)
        cat_rej = await client.post(
            "/api/v1/chat/completions",
            headers=headers,
            json={
                "model": "catalogued-not-downloaded",
                "messages": [{"role": "user", "content": "Force catalogued model"}],
            },
        )
        assert cat_rej.status_code == 503


async def test_flow4_auto_mode_routing_decision_respects_usage_mode_and_governance(
    tmp_path: Path,
) -> None:
    extra = [
        # High priority manual-only model MUST NEVER be picked by nira-auto
        _make_model(
            model_id="manual-high-priority",
            runtime_model_id="qwen2.5-manual:3b",
            priority=999,
            usage_mode="manual",
        ),
        # High priority non-routable catalogued model MUST NEVER be picked by nira-auto
        _make_model(
            model_id="catalogued-high-priority",
            runtime_model_id="qwen2.5:0.5b",
            priority=998,
            enabled=True,
            download_status="not_downloaded",
            validation_status="unvalidated",
            availability_status="catalogued",
            usage_mode="auto",
        ),
        # Eligible auto-only model with higher priority than nira-general
        _make_model(
            model_id="auto-eligible-model",
            runtime_model_id="qwen2.5-auto:3b",
            priority=200,
            usage_mode="auto",
        ),
    ]
    async with _e2e_harness(tmp_path, extra_models=extra) as (_app, client, _state):
        reg = (
            await client.post(
                "/api/v1/auth/register",
                json={"email": "auto-e2e@example.com", "password": "StrongPassword123!"},
            )
        ).json()
        headers = {"Authorization": f"Bearer {reg['access_token']}"}

        resp = await client.post(
            "/api/v1/chat/completions",
            headers=headers,
            json={
                "model": "nira-auto",
                "messages": [{"role": "user", "content": "Explain quantum tunneling briefly"}],
            },
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        nira = body["nira"]
        assert nira["selection_mode"] == "auto"
        assert nira["model_id"] in {"auto-eligible-model", "nira-general"}
        assert nira["model_id"] not in {"manual-high-priority", "catalogued-high-priority"}

        routing = nira["routing"]
        assert routing is not None
        assert routing["execution_supported"] is True
        assert routing["routing_mode"] == "auto"
        assert routing["selected_model"] == nira["model_id"]
        assert routing["selection_reason"]
        assert routing["decision_engine"]
        assert "fallback" in routing
        assert "endpoint" not in json.dumps(routing)


async def test_flow5_cross_engine_multimodal_continuity_logo_to_slogan_no_rebilling(
    tmp_path: Path,
) -> None:
    extra = [
        _make_model(
            model_id="vlm-logo-designer",
            runtime="vllm",
            runtime_model_id="Qwen/Qwen-VL-Mock",
            endpoint="http://127.0.0.1:8003",
            modalities={"input": ["text", "image"], "output": ["text"]},
            capabilities=["text", "chat", "streaming", "vision"],
            priority=80,
            usage_mode="both",
        ),
        _make_model(
            model_id="ollama-slogan-writer",
            runtime="ollama",
            runtime_model_id="qwen2.5-slogan:3b",
            endpoint="http://127.0.0.1:11434",
            modalities={"input": ["text"], "output": ["text"]},
            capabilities=["text", "chat", "streaming"],
            priority=70,
            usage_mode="both",
        ),
    ]
    async with _e2e_harness(tmp_path, extra_models=extra) as (app, client, state):
        reg = (
            await client.post(
                "/api/v1/auth/register",
                json={"email": "continuity-e2e@example.com", "password": "StrongPassword123!"},
            )
        ).json()
        headers = {"Authorization": f"Bearer {reg['access_token']}"}
        user_id = uuid.UUID(reg["user_id"])

        conv_id = uuid.UUID(
            (
                await client.post(
                    "/api/v1/conversations",
                    headers=headers,
                    json={"title": "Logo to Slogan Cross-Engine"},
                )
            ).json()["id"]
        )

        # Turn 1 on vLLM model A (engine_id = "vlm_vllm")
        t1_res = await client.post(
            "/api/v1/chat/completions",
            headers=headers,
            json={
                "model": "vlm-logo-designer",
                "conversation_id": str(conv_id),
                "messages": [
                    {
                        "role": "user",
                        "content": "Design a navy and gold geometric lion logo for NovaTech",
                    }
                ],
            },
        )
        assert t1_res.status_code == 200, t1_res.text
        t1_nira = t1_res.json()["nira"]
        t1_exec_id = uuid.UUID(t1_nira["execution_id"])
        t1_msg_id = uuid.UUID(t1_nira["message_id"])

        # Attach Turn-1 generated_image artifact (logo.png) linked to Turn-1 execution & message
        async with app.state.session_factory() as db:
            logo_file = await app.state.artifact_manager.register_generated_artifact(
                db,
                user_id=user_id,
                filename="logo.png",
                mime_type="image/png",
                data=b"\x89PNG\r\n\x1a\nnovatech-logo-bytes",
                source_execution_id=t1_exec_id,
                source_model_id="vlm-logo-designer",
                conversation_id=conv_id,
                artifact_type="generated_image",
                summary="Navy and gold geometric lion logo for NovaTech",
            )
            db.add(
                MessageArtifact(
                    message_id=t1_msg_id,
                    file_id=logo_file.id,
                    role="output",
                )
            )
            msg_row = await db.get(Message, t1_msg_id)
            assert msg_row is not None
            msg_row.artifact_ids = [str(logo_file.id)]
            conv_row = await db.get(Conversation, conv_id)
            assert conv_row is not None
            await app.state.message_service.refresh_summary_and_memory(db, conv_row)
            await db.commit()
            logo_id = logo_file.id

        # Turn 2 on DIFFERENT Ollama text model B (engine_id = "ollama_dev" != "vlm_vllm")
        t2_res = await client.post(
            "/api/v1/chat/completions",
            headers=headers,
            json={
                "model": "ollama-slogan-writer",
                "conversation_id": str(conv_id),
                "use_server_context": True,
                "messages": [
                    {"role": "user", "content": "Generate a short slogan matching the logo"}
                ],
            },
        )
        assert t2_res.status_code == 200, t2_res.text
        t2_nira = t2_res.json()["nira"]
        assert t2_nira["artifact_ids"] == []
        assert t2_nira["context_meta"]["use_server_context"] is True
        assert t2_nira["context_meta"]["inherited_artifact_ids"] == [str(logo_id)]

        # Verify model B adapter prompt actually received Turn-1 logo continuity metadata
        assert len(state.vllm_requests) == 1
        assert len(state.ollama_requests) == 1
        sent_to_b = json.dumps(state.ollama_requests[0]["messages"])
        assert "logo.png" in sent_to_b
        assert str(logo_id) in sent_to_b
        assert "generated_image" in sent_to_b
        assert "vlm-logo-designer" in sent_to_b
        assert "Navy and gold geometric lion logo for NovaTech" in sent_to_b

        # Verify Turn 1 vs Turn 2 engine_id differs & Turn 2 does NOT re-bill Turn-1 artifact
        async with app.state.session_factory() as db:
            u1 = await db.scalar(
                select(OperationUsageRecord).where(
                    OperationUsageRecord.execution_id == t1_exec_id
                )
            )
            u2 = await db.scalar(
                select(OperationUsageRecord).where(
                    OperationUsageRecord.execution_id == uuid.UUID(t2_nira["execution_id"])
                )
            )
            assert u1 is not None and u2 is not None
            assert u1.engine_id == "vlm_vllm"
            assert u2.engine_id == "ollama_dev"
            assert u1.engine_id != u2.engine_id
            assert u2.artifact_ids == []
            assert u2.media_usage.get("images_processed_count", 0) == 0
            assert u2.media_usage.get("images_generated_count", 0) == 0

        # Also verify use_server_context=False on non-streaming chat skips server context
        t3_res = await client.post(
            "/api/v1/chat/completions",
            headers=headers,
            json={
                "model": "ollama-slogan-writer",
                "conversation_id": str(conv_id),
                "use_server_context": False,
                "messages": [{"role": "user", "content": "Fresh prompt without context"}],
            },
        )
        assert t3_res.status_code == 200, t3_res.text
        assert t3_res.json()["nira"]["context_meta"]["use_server_context"] is False
        assert "logo.png" not in json.dumps(state.ollama_requests[1]["messages"])


async def test_flow6_metering_idempotency_sandbox_outbox_and_shielded_sync_error(
    tmp_path: Path,
) -> None:
    async with _e2e_harness(tmp_path) as (app, client, state):
        reg = (
            await client.post(
                "/api/v1/auth/register",
                json={"email": "metering-e2e@example.com", "password": "StrongPassword123!"},
            )
        ).json()
        headers = {"Authorization": f"Bearer {reg['access_token']}"}
        user_id = uuid.UUID(reg["user_id"])

        # Part A: Idempotency replay without double-metering
        conv_id = (
            await client.post(
                "/api/v1/conversations",
                headers=headers,
                json={"title": "Idempotency E2E Conv"},
            )
        ).json()["id"]
        idem_key = f"idem-e2e-{uuid.uuid4().hex[:8]}"
        req_payload = {
            "model": "nira-general",
            "conversation_id": conv_id,
            "messages": [{"role": "user", "content": "Idempotent greeting"}],
        }
        r1 = await client.post(
            "/api/v1/chat/completions",
            headers={**headers, "Idempotency-Key": idem_key},
            json=req_payload,
        )
        assert r1.status_code == 200, r1.text
        r2 = await client.post(
            "/api/v1/chat/completions",
            headers={**headers, "Idempotency-Key": idem_key},
            json=req_payload,
        )
        assert r2.status_code == 200, r2.text

        b1, b2 = r1.json(), r2.json()
        exec_id = b1["nira"]["execution_id"]
        assert b2["nira"]["execution_id"] == exec_id
        assert b1["nira"]["external_operation_id"] == f"sandbox_{exec_id}"
        assert b2["nira"]["external_operation_id"] == f"sandbox_{exec_id}"
        assert b2["choices"][0]["message"]["content"] == b1["choices"][0]["message"]["content"]
        assert len(state.ollama_requests) == 1

        async with app.state.session_factory() as db:
            usage_cnt = await db.scalar(
                select(func.count())
                .select_from(OperationUsageRecord)
                .where(
                    OperationUsageRecord.user_id == user_id,
                    OperationUsageRecord.idempotency_key == idem_key,
                )
            )
            outbox_cnt = await db.scalar(
                select(func.count())
                .select_from(ExecutionMeteringOutbox)
                .where(ExecutionMeteringOutbox.execution_id == uuid.UUID(exec_id))
            )
            outbox_row = await db.scalar(
                select(ExecutionMeteringOutbox).where(
                    ExecutionMeteringOutbox.execution_id == uuid.UUID(exec_id)
                )
            )
            assert usage_cnt == 1
            assert outbox_cnt == 1
            assert outbox_row is not None
            assert outbox_row.status == "delivered"
            assert outbox_row.external_operation_id == f"sandbox_{exec_id}"

        # Part B: Forced runtime error on sync chat_completion -> HTTP 503 + persisted records
        state.fail_ollama_chat = True
        err_idem = f"idem-err-{uuid.uuid4().hex[:8]}"
        err_resp = await client.post(
            "/api/v1/chat/completions",
            headers={**headers, "Idempotency-Key": err_idem},
            json={
                "model": "nira-general",
                "messages": [{"role": "user", "content": "Trigger runtime failure"}],
            },
        )
        assert err_resp.status_code in (502, 503)

        async with app.state.session_factory() as db:
            err_audit = await db.scalar(
                select(AuditLog).where(
                    AuditLog.user_id == user_id,
                    AuditLog.action == "inference.chat",
                    AuditLog.status == "error",
                )
            )
            err_usage = await db.scalar(
                select(OperationUsageRecord).where(
                    OperationUsageRecord.user_id == user_id,
                    OperationUsageRecord.idempotency_key == err_idem,
                    OperationUsageRecord.status == "failed",
                )
            )
            assert err_audit is not None
            assert err_usage is not None
            assert err_usage.error_type == "RuntimeUnavailableError"


async def test_flow7_multi_user_isolation_anti_enumeration_404_and_usage_isolation(
    tmp_path: Path,
) -> None:
    async with _e2e_harness(tmp_path) as (_app, client, _state):
        ua = (
            await client.post(
                "/api/v1/auth/register",
                json={"email": "owner-a@example.com", "password": "StrongPassword123!"},
            )
        ).json()
        ub = (
            await client.post(
                "/api/v1/auth/register",
                json={"email": "attacker-b@example.com", "password": "StrongPassword123!"},
            )
        ).json()
        ha = {"Authorization": f"Bearer {ua['access_token']}"}
        hb = {"Authorization": f"Bearer {ub['access_token']}"}

        # User A creates conversation, uploads file, creates API key, runs chat (generating usage)
        conv_a_id = (
            await client.post(
                "/api/v1/conversations",
                headers=ha,
                json={"title": "A Confidential"},
            )
        ).json()["id"]
        file_a_id = (
            await client.post(
                "/api/v1/files",
                headers=ha,
                data={"conversation_id": conv_a_id},
                files={"file": ("secret_a.txt", b"confidential-a-bytes", "text/plain")},
            )
        ).json()["id"]
        chat_a = await client.post(
            "/api/v1/chat/completions",
            headers=ha,
            json={
                "model": "nira-general",
                "conversation_id": conv_a_id,
                "artifact_ids": [file_a_id],
                "messages": [{"role": "user", "content": "Summarize A's file"}],
            },
        )
        assert chat_a.status_code == 200, chat_a.text

        sessions_a = (await client.get("/api/v1/auth/sessions", headers=ha)).json()
        session_a_id = sessions_a[0]["id"]

        key_a = (
            await client.post(
                "/api/v1/auth/api-keys",
                headers=ha,
                json={"name": "key-a", "scopes": ["models:read"]},
            )
        ).json()
        key_a_id = key_a["id"]

        # User B receives 404 on every cross-user resource access/mutation
        assert (
            await client.get(f"/api/v1/conversations/{conv_a_id}", headers=hb)
        ).status_code == 404
        assert (
            await client.patch(
                f"/api/v1/conversations/{conv_a_id}",
                headers=hb,
                json={"title": "Hijacked"},
            )
        ).status_code == 404
        assert (
            await client.delete(f"/api/v1/conversations/{conv_a_id}", headers=hb)
        ).status_code == 404
        assert (
            await client.get(f"/api/v1/conversations/{conv_a_id}/messages", headers=hb)
        ).status_code == 404

        assert (await client.get(f"/api/v1/files/{file_a_id}", headers=hb)).status_code == 404
        assert (
            await client.get(f"/api/v1/files/{file_a_id}/download", headers=hb)
        ).status_code == 404
        assert (await client.delete(f"/api/v1/files/{file_a_id}", headers=hb)).status_code == 404
        assert (
            await client.post(f"/api/v1/files/{file_a_id}/restore", headers=hb)
        ).status_code == 404

        assert (
            await client.post(
                "/api/v1/chat/completions",
                headers=hb,
                json={
                    "model": "nira-general",
                    "artifact_ids": [file_a_id],
                    "messages": [{"role": "user", "content": "Steal artifact"}],
                },
            )
        ).status_code == 404
        assert (
            await client.post(
                "/api/v1/chat/completions",
                headers=hb,
                json={
                    "model": "nira-general",
                    "conversation_id": conv_a_id,
                    "messages": [{"role": "user", "content": "Inject into A's conversation"}],
                },
            )
        ).status_code == 404

        assert (
            await client.delete(f"/api/v1/auth/sessions/{session_a_id}", headers=hb)
        ).status_code == 404
        assert (
            await client.delete(f"/api/v1/auth/api-keys/{key_a_id}", headers=hb)
        ).status_code == 404

        # User B's usage summary and operations contain zero records from User A
        b_summary = await client.get("/api/v1/usage/summary", headers=hb)
        assert b_summary.status_code == 200
        assert b_summary.json()["total_operations"] == 0
        assert b_summary.json()["total_tokens"] == 0

        b_ops = await client.get("/api/v1/usage/operations", headers=hb)
        assert b_ops.status_code == 200
        assert b_ops.json()["total"] == 0
        assert b_ops.json()["items"] == []
