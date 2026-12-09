import asyncio
import json
import uuid
from pathlib import Path
from typing import Any

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.config.settings import Settings
from app.core.metering.schemas import (
    CorrelationContext,
    OperationMeteringEvent,
    TokenUsageDetail,
)
from app.core.metering.service import OperationMeteringService
from app.gateway.auth.dependencies import default_scopes_for_role
from app.gateway.auth.security import create_access_token
from app.inference.ollama_adapter import OllamaAdapter
from app.inference.schemas import ChatMessage, GenerationRequest
from app.inference.vllm_adapter import VLLMAdapter
from app.integrations.external_platform.gateway import (
    ExternalReportResult,
    SandboxExternalPlatformAdapter,
)
from app.integrations.external_platform.outbox import OutboxDispatcher
from app.main import create_app
from app.storage.db import Base, create_engine_and_sessionmaker
from app.storage.models import (
    AuditLog,
    Conversation,
    ExecutionMeteringOutbox,
    FileRecord,
    OperationUsageRecord,
    Session,
    User,
)


class _FlakyGateway:
    def __init__(self, *, fail_count: int = 1) -> None:
        self.fail_count = fail_count
        self.calls = 0

    async def report_operation(self, event: OperationMeteringEvent) -> ExternalReportResult:
        self.calls += 1
        if self.calls <= self.fail_count:
            return ExternalReportResult(
                accepted=False,
                external_operation_id=None,
                status="failed",
                error="Simulated upstream 503",
                sandbox=False,
            )
        return ExternalReportResult(
            accepted=True,
            external_operation_id=f"ext_ok_{event.execution_id}",
            status="delivered",
            error=None,
            sandbox=False,
        )

    async def health(self) -> dict[str, Any]:
        return {"mode": "mock", "healthy": True}


def _build_b2_client(
    tmp_path: Path,
    *,
    raise_on_chat: bool = False,
    call_counter: list[str] | None = None,
) -> TestClient:
    db_file = tmp_path / "b2_test.db"
    settings = Settings(
        environment="test",
        dev_model_profile="dev-minimal",
        database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}",
        redis_url="redis://:invalid@127.0.0.1:63999/0",
        rate_limit_backend="memory",
        rate_limit_default_rpm=200,
        object_store_backend="local",
        local_storage_path=str(tmp_path / "obj"),
        ollama_base_url="http://127.0.0.1:11434",
        jwt_secret_key="unit-test-secret-key-minimum-length-64-characters-long-b2-001",
        admin_bootstrap_token="unit-test-bootstrap-token-minimum-32-chars",
        laya_enabled=False,
    )
    app = create_app(settings)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            return httpx.Response(
                200,
                json={"models": [{"name": "qwen2.5:0.5b", "details": {}}]},
            )
        if request.url.path == "/api/ps":
            return httpx.Response(200, json={"models": [{"name": "qwen2.5:0.5b"}]})
        if request.url.path == "/api/show":
            return httpx.Response(
                200,
                json={
                    "capabilities": ["completion"],
                    "details": {"quantization_level": "Q4_K_M"},
                    "model_info": {"qwen2.context_length": 4096},
                },
            )
        if request.url.path == "/api/chat":
            body = json.loads(request.content.decode("utf-8"))
            if call_counter is not None:
                call_counter.append(str(body.get("model")))
            if raise_on_chat:
                return httpx.Response(503, json={"error": "simulated runtime failure"})
            if body.get("stream"):
                ndjson = (
                    json.dumps({"message": {"content": "Hello "}, "done": False})
                    + "\n"
                    + json.dumps(
                        {
                            "message": {"content": "B2"},
                            "done": True,
                            "done_reason": "stop",
                            "prompt_eval_count": 10,
                            "eval_count": 4,
                        }
                    )
                    + "\n"
                )
                return httpx.Response(200, text=ndjson)
            return httpx.Response(
                200,
                json={
                    "message": {"role": "assistant", "content": "B2 sync reply"},
                    "done": True,
                    "done_reason": "stop",
                    "prompt_eval_count": 12,
                    "eval_count": 5,
                },
            )
        return httpx.Response(404)

    app.state.adapter_manager.register(
        "ollama",
        lambda ep: OllamaAdapter(
            ep,
            client=httpx.AsyncClient(base_url=ep, transport=httpx.MockTransport(handler)),
        ),
    )

    async def _init() -> None:
        async with app.state.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with app.state.session_factory() as db:
            await app.state.model_registry.seed_from_active_profile(db)
            await app.state.model_registry.check_health(db)
            await db.commit()

    asyncio.run(_init())
    return TestClient(app)


def test_default_scopes_and_jwt_role_isolation(tmp_path: Path) -> None:
    assert "*" not in default_scopes_for_role("user")
    assert default_scopes_for_role("user") == [
        "chat:invoke",
        "models:read",
        "conversations:read",
        "conversations:write",
        "files:read",
        "files:write",
        "usage:read",
        "account:read",
        "account:write",
    ]
    assert default_scopes_for_role("admin") == ["*"]
    assert default_scopes_for_role("guest_unknown") == [
        "chat:invoke",
        "models:read",
        "account:read",
    ]

    with _build_b2_client(tmp_path) as client:
        admin_reg = client.post(
            "/api/v1/auth/bootstrap-admin",
            headers={"X-Bootstrap-Token": "unit-test-bootstrap-token-minimum-32-chars"},
            json={"email": "admin-b2@example.com", "password": "StrongPassword123!"},
        )
        assert admin_reg.status_code == 201
        admin_headers = {"Authorization": f"Bearer {admin_reg.json()['access_token']}"}

        user_reg = client.post(
            "/api/v1/auth/register",
            json={"email": "user-b2@example.com", "password": "StrongPassword123!"},
        )
        assert user_reg.status_code == 201
        user_headers = {"Authorization": f"Bearer {user_reg.json()['access_token']}"}

        me_user = client.get("/api/v1/auth/me", headers=user_headers)
        assert me_user.status_code == 200
        me_body = me_user.json()
        assert "*" not in me_body["scopes"]
        assert me_body["scopes"] == default_scopes_for_role("user")
        assert me_body["external_user_id"] is None
        assert me_body["is_active"] is True

        # Regular user JWT must be blocked (403) from admin/system routes
        assert client.get("/api/v1/system/health", headers=user_headers).status_code == 403
        assert client.get("/api/v1/admin/users", headers=user_headers).status_code == 403
        assert client.get("/api/v1/admin/operations", headers=user_headers).status_code == 403
        assert (
            client.post("/api/v1/admin/operations/outbox/flush", headers=user_headers).status_code
            == 403
        )

        # Admin works
        assert client.get("/api/v1/system/health", headers=admin_headers).status_code == 200
        assert client.get("/api/v1/admin/users", headers=admin_headers).status_code == 200
        assert client.get("/api/v1/admin/operations", headers=admin_headers).status_code == 200

        # JWT containing elevated scopes claim cannot escalate past user role
        import jwt as pyjwt

        cfg = client.app.state.settings
        escalated_token = pyjwt.encode(
            {
                "sub": user_reg.json()["user_id"],
                "role": "user",
                "type": "access",
                "scopes": ["*", "system:read", "usage:read"],
                "iat": 1700000000,
                "exp": 4100000000,
            },
            cfg.jwt_secret_key,
            algorithm=cfg.jwt_algorithm,
        )
        esc_me = client.get(
            "/api/v1/auth/me", headers={"Authorization": f"Bearer {escalated_token}"}
        )
        assert esc_me.status_code == 200
        assert esc_me.json()["scopes"] == ["usage:read"]

        # Valid token helper sanity
        tok, _exp = create_access_token(
            user_id=admin_reg.json()["user_id"], role="admin", settings=cfg
        )
        assert (
            client.get(
                "/api/v1/auth/me", headers={"Authorization": f"Bearer {tok}"}
            ).json()["scopes"]
            == ["*"]
        )


def test_sessions_cross_user_isolation_and_refresh_reuse_detection(tmp_path: Path) -> None:
    with _build_b2_client(tmp_path) as client:
        u1 = client.post(
            "/api/v1/auth/register",
            json={"email": "s1@example.com", "password": "StrongPassword123!"},
        ).json()
        u2 = client.post(
            "/api/v1/auth/register",
            json={"email": "s2@example.com", "password": "StrongPassword123!"},
        ).json()

        u1_login = client.post(
            "/api/v1/auth/login",
            json={"email": "s1@example.com", "password": "StrongPassword123!"},
        ).json()

        u1_headers = {"Authorization": f"Bearer {u1['access_token']}"}
        u2_headers = {"Authorization": f"Bearer {u2['access_token']}"}

        sessions_resp = client.get("/api/v1/auth/sessions", headers=u1_headers)
        assert sessions_resp.status_code == 200
        sessions = sessions_resp.json()
        assert len(sessions) == 2
        assert all("refresh_token_hash" not in s for s in sessions)

        # User 2 cannot revoke User 1's session -> 404 anti-enumeration
        # sessions are ordered newest-first; sessions[1] is the older register session
        target_sid = sessions[1]["id"]
        assert (
            client.delete(
                f"/api/v1/auth/sessions/{target_sid}", headers=u2_headers
            ).status_code
            == 404
        )

        # User 1 revokes one session -> 204
        assert (
            client.delete(
                f"/api/v1/auth/sessions/{target_sid}", headers=u1_headers
            ).status_code
            == 204
        )

        # Refresh rotation on remaining active login session
        rotated = client.post(
            "/api/v1/auth/refresh",
            json={"refresh_token": u1_login["refresh_token"]},
        )
        assert rotated.status_code == 200
        new_refresh = rotated.json()["refresh_token"]

        # Reuse of rotated refresh token -> 401 AND revokes all active sessions for u1
        reuse_resp = client.post(
            "/api/v1/auth/refresh",
            json={"refresh_token": u1_login["refresh_token"]},
        )
        assert reuse_resp.status_code == 401

        # Even the newly issued refresh token is now revoked because reuse was detected
        post_reuse = client.post(
            "/api/v1/auth/refresh",
            json={"refresh_token": new_refresh},
        )
        assert post_reuse.status_code == 401

        async def _check_reuse_audit() -> tuple[int, list[AuditLog]]:
            async with client.app.state.session_factory() as db:
                uid = uuid.UUID(u1["user_id"])
                active_sessions = (
                    await db.scalars(
                        select(Session).where(
                            Session.user_id == uid, Session.revoked_at.is_(None)
                        )
                    )
                ).all()
                audits = (
                    await db.scalars(
                        select(AuditLog).where(
                            AuditLog.user_id == uid,
                            AuditLog.action == "auth.refresh.reuse_detected",
                        )
                    )
                ).all()
                return len(active_sessions), audits

        active_count, reuse_audits = asyncio.run(_check_reuse_audit())
        assert active_count == 0
        # 1 from reuse_resp + 1 from post_reuse (using now-revoked new_refresh)
        assert len(reuse_audits) == 2
        assert all(a.status == "denied" for a in reuse_audits)


def test_admin_users_list_and_patch_external_user_id_and_api_key_actor(tmp_path: Path) -> None:
    with _build_b2_client(tmp_path) as client:
        admin = client.post(
            "/api/v1/auth/bootstrap-admin",
            headers={"X-Bootstrap-Token": "unit-test-bootstrap-token-minimum-32-chars"},
            json={"email": "adm-u@example.com", "password": "StrongPassword123!"},
        ).json()
        u1 = client.post(
            "/api/v1/auth/register",
            json={"email": "ext1@example.com", "password": "StrongPassword123!"},
        ).json()
        u2 = client.post(
            "/api/v1/auth/register",
            json={"email": "ext2@example.com", "password": "StrongPassword123!"},
        ).json()

        admin_headers = {"Authorization": f"Bearer {admin['access_token']}"}
        listed = client.get("/api/v1/admin/users", headers=admin_headers)
        assert listed.status_code == 200
        assert len(listed.json()) == 3

        # Link external_user_id to u1
        patch1 = client.patch(
            f"/api/v1/admin/users/{u1['user_id']}",
            headers=admin_headers,
            json={"external_user_id": "ext-platform-user-001"},
        )
        assert patch1.status_code == 200
        assert patch1.json()["external_user_id"] == "ext-platform-user-001"

        # Duplicate external_user_id on u2 -> 409 Conflict
        dup = client.patch(
            f"/api/v1/admin/users/{u2['user_id']}",
            headers=admin_headers,
            json={"external_user_id": "ext-platform-user-001"},
        )
        assert dup.status_code == 409

        # Both JWT and API Key reflect external_user_id on /auth/me
        u1_headers = {"Authorization": f"Bearer {u1['access_token']}"}
        assert (
            client.get("/api/v1/auth/me", headers=u1_headers).json()["external_user_id"]
            == "ext-platform-user-001"
        )
        key_res = client.post(
            "/api/v1/auth/api-keys",
            headers=u1_headers,
            json={"name": "ext-key", "scopes": ["account:read", "chat:invoke", "usage:read"]},
        )
        assert key_res.status_code == 201
        key_headers = {"X-API-Key": key_res.json()["api_key"]}
        me_key = client.get("/api/v1/auth/me", headers=key_headers)
        assert me_key.status_code == 200
        assert me_key.json()["external_user_id"] == "ext-platform-user-001"

        # Disable u2 via admin patch
        disable = client.patch(
            f"/api/v1/admin/users/{u2['user_id']}",
            headers=admin_headers,
            json={"is_active": False},
        )
        assert disable.status_code == 200
        assert disable.json()["is_active"] is False

        # Non-existent user -> 404
        assert (
            client.patch(
                f"/api/v1/admin/users/{uuid.uuid4()}",
                headers=admin_headers,
                json={"is_active": False},
            ).status_code
            == 404
        )


async def test_vllm_adapter_parses_cached_and_reasoning_tokens() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        if not body.get("stream"):
            if body["model"] == "no-usage":
                return httpx.Response(
                    200,
                    json={
                        "id": "cmpl-nousage",
                        "choices": [
                            {
                                "index": 0,
                                "message": {"role": "assistant", "content": "No usage"},
                                "finish_reason": "stop",
                            }
                        ],
                    },
                )
            return httpx.Response(
                200,
                json={
                    "id": "cmpl-details",
                    "model": body["model"],
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", "content": "Reasoned"},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {
                        "prompt_tokens": 120,
                        "completion_tokens": 45,
                        "total_tokens": 165,
                        "prompt_tokens_details": {"cached_tokens": 80},
                        "completion_tokens_details": {"reasoning_tokens": 30},
                    },
                },
            )
        chunk1 = {
            "id": "cmpl-s",
            "choices": [{"index": 0, "delta": {"content": "Ok"}, "finish_reason": None}],
        }
        chunk2 = {
            "id": "cmpl-s",
            "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
            "usage": {
                "prompt_tokens": 50,
                "completion_tokens": 20,
                "total_tokens": 70,
                "prompt_tokens_details": {"cached_tokens": 32},
                "completion_tokens_details": {"reasoning_tokens": 12},
            },
        }
        return httpx.Response(
            200,
            text=f"data: {json.dumps(chunk1)}\n\ndata: {json.dumps(chunk2)}\n\ndata: [DONE]\n\n",
        )

    client = httpx.AsyncClient(
        base_url="http://mock-vllm:8000", transport=httpx.MockTransport(handler)
    )
    adapter = VLLMAdapter("http://mock-vllm:8000", client=client)

    resp = await adapter.chat(
        GenerationRequest(
            model="Qwen/Qwen3-32B",
            messages=[ChatMessage(role="user", content="Think")],
        )
    )
    assert resp.metrics.cached_tokens == 80
    assert resp.metrics.reasoning_tokens == 30
    assert resp.metrics.usage.cached_tokens == 80
    assert resp.metrics.usage.reasoning_tokens == 30
    assert resp.metrics.measurement_quality == "measured"

    no_usage = await adapter.chat(
        GenerationRequest(
            model="no-usage",
            messages=[ChatMessage(role="user", content="Hi")],
        )
    )
    assert no_usage.metrics.cached_tokens is None
    assert no_usage.metrics.reasoning_tokens is None
    assert no_usage.metrics.measurement_quality == "unavailable"

    chunks = [
        c
        async for c in adapter.chat_stream(
            GenerationRequest(
                model="Qwen/Qwen3-32B",
                messages=[ChatMessage(role="user", content="Stream")],
            )
        )
    ]
    assert chunks[-1].done is True
    assert chunks[-1].metrics is not None
    assert chunks[-1].metrics.cached_tokens == 32
    assert chunks[-1].metrics.reasoning_tokens == 12
    assert chunks[-1].metrics.measurement_quality == "measured"


async def test_metering_idempotency_sandbox_and_outbox_retry(tmp_path: Path) -> None:
    db_file = tmp_path / "metering.db"
    engine, sf = create_engine_and_sessionmaker(f"sqlite+aiosqlite:///{db_file.as_posix()}")
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        user_id = uuid.uuid4()
        async with sf() as db:
            db.add(
                User(
                    id=user_id,
                    email="meter@example.com",
                    password_hash="hash",
                    external_user_id="ext-m-1",
                )
            )
            await db.commit()

        sandbox = SandboxExternalPlatformAdapter()
        svc = OperationMeteringService(gateway=sandbox)
        exec_id = uuid.uuid4()
        art_id = uuid.uuid4()
        event = OperationMeteringEvent(
            execution_id=exec_id,
            correlation=CorrelationContext(
                user_id=user_id,
                external_user_id="ext-m-1",
                request_id="req-1",
                execution_id=exec_id,
                model_id="nira-general",
                engine_id="ollama_dev",
                artifact_ids=[art_id],
                idempotency_key="idem-123",
            ),
            operation_type="llm_chat",
            status="completed",
            measurement_quality="measured",
            token_usage=TokenUsageDetail(
                prompt_tokens=10,
                completion_tokens=5,
                total_tokens=15,
                source="measured",
            ),
            latency_ms=42.0,
        )

        async with sf() as db:
            u1, ob1 = await svc.record_operation(db, event=event, dispatch_now=True)
            await db.commit()
            assert u1.external_operation_id == f"sandbox_{exec_id}"
            assert ob1.status == "delivered"
            assert u1.artifact_ids == [str(art_id)]

            # Same execution_id or (user_id, idempotency_key) -> returns existing, no duplicates
            dup_event = event.model_copy(update={"execution_id": uuid.uuid4()})
            dup_event.correlation = dup_event.correlation.model_copy(
                update={"execution_id": dup_event.execution_id}
            )
            u2, ob2 = await svc.record_operation(db, event=dup_event, dispatch_now=True)
            assert u2.id == u1.id
            assert ob2.id == ob1.id

        # Test flaky gateway failure -> outbox stays failed -> flush_pending recovers cleanly
        flaky = _FlakyGateway(fail_count=1)
        dispatcher = OutboxDispatcher(gateway=flaky, max_attempts=3, base_backoff_seconds=1.0)
        flaky_svc = OperationMeteringService(gateway=flaky, outbox_dispatcher=dispatcher)
        exec_2 = uuid.uuid4()
        event_2 = OperationMeteringEvent(
            execution_id=exec_2,
            correlation=CorrelationContext(
                user_id=user_id,
                external_user_id="ext-m-1",
                request_id="req-2",
                execution_id=exec_2,
                model_id="nira-general",
                engine_id="ollama_dev",
            ),
            operation_type="llm_chat",
            status="completed",
            measurement_quality="measured",
        )
        async with sf() as db:
            u_fail, ob_fail = await flaky_svc.record_operation(
                db, event=event_2, dispatch_now=True
            )
            await db.commit()
            assert ob_fail.status == "failed"
            assert ob_fail.attempts == 1
            assert u_fail.external_operation_id is None

            summary = await dispatcher.flush_pending(db, limit=50, ignore_backoff=True)
            assert summary["processed"] == 1
            assert summary["delivered"] == 1

            refreshed_ob = await db.get(ExecutionMeteringOutbox, ob_fail.id)
            refreshed_u = await db.get(OperationUsageRecord, u_fail.id)
            assert refreshed_ob is not None and refreshed_ob.status == "delivered"
            assert refreshed_u is not None
            assert refreshed_u.external_operation_id == f"ext_ok_{exec_2}"
    finally:
        await engine.dispose()


def test_sync_error_persists_audit_and_failed_operation_record(tmp_path: Path) -> None:
    with _build_b2_client(tmp_path, raise_on_chat=True) as client:
        reg = client.post(
            "/api/v1/auth/register",
            json={"email": "err-b2@example.com", "password": "StrongPassword123!"},
        ).json()
        headers = {"Authorization": f"Bearer {reg['access_token']}"}
        user_id = uuid.UUID(reg["user_id"])

        resp = client.post(
            "/api/v1/chat/completions",
            headers=headers,
            json={
                "model": "nira-general",
                "messages": [{"role": "user", "content": "Fail sync"}],
            },
        )
        assert resp.status_code == 503

        async def _verify() -> tuple[list[AuditLog], list[OperationUsageRecord]]:
            async with client.app.state.session_factory() as db:
                audits = (
                    await db.scalars(
                        select(AuditLog).where(
                            AuditLog.user_id == user_id,
                            AuditLog.action == "inference.chat",
                        )
                    )
                ).all()
                ops = (
                    await db.scalars(
                        select(OperationUsageRecord).where(
                            OperationUsageRecord.user_id == user_id
                        )
                    )
                ).all()
                return list(audits), list(ops)

        audits, ops = asyncio.run(_verify())
        assert len(audits) == 1
        assert audits[0].status == "error"
        assert len(ops) == 1
        assert ops[0].status == "failed"
        assert ops[0].error_type == "RuntimeUnavailableError"
        assert ops[0].external_operation_id == f"sandbox_{ops[0].execution_id}"


def test_usage_endpoints_chat_idempotency_and_sse_correlation(tmp_path: Path) -> None:
    calls: list[str] = []
    with _build_b2_client(tmp_path, call_counter=calls) as client:
        admin = client.post(
            "/api/v1/auth/bootstrap-admin",
            headers={"X-Bootstrap-Token": "unit-test-bootstrap-token-minimum-32-chars"},
            json={"email": "adm-usage@example.com", "password": "StrongPassword123!"},
        ).json()
        u1 = client.post(
            "/api/v1/auth/register",
            json={"email": "u1-usage@example.com", "password": "StrongPassword123!"},
        ).json()
        u2 = client.post(
            "/api/v1/auth/register",
            json={"email": "u2-usage@example.com", "password": "StrongPassword123!"},
        ).json()

        admin_headers = {"Authorization": f"Bearer {admin['access_token']}"}
        u1_headers = {"Authorization": f"Bearer {u1['access_token']}"}
        u2_headers = {"Authorization": f"Bearer {u2['access_token']}"}

        # Seed a conversation and owned artifact for u1
        conv_id = uuid.uuid4()
        art1 = uuid.uuid4()

        async def _seed_conv() -> None:
            async with client.app.state.session_factory() as db:
                db.add(
                    Conversation(
                        id=conv_id,
                        user_id=uuid.UUID(u1["user_id"]),
                        title="Usage Conv",
                    )
                )
                db.add(
                    FileRecord(
                        id=art1,
                        user_id=uuid.UUID(u1["user_id"]),
                        conversation_id=conv_id,
                        original_filename="art1.txt",
                        mime_type="text/plain",
                        size_bytes=128,
                        sha256="a" * 64,
                        storage_backend="local",
                        storage_key=f"users/{u1['user_id']}/conversations/{conv_id}/{art1}/art1.txt",
                    )
                )
                await db.commit()

        asyncio.run(_seed_conv())
        # 1. Sync chat with Idempotency-Key and artifact_ids
        r1 = client.post(
            "/api/v1/chat/completions",
            headers={**u1_headers, "Idempotency-Key": "idem-chat-001"},
            json={
                "model": "nira-general",
                "conversation_id": str(conv_id),
                "artifact_ids": [str(art1)],
                "messages": [{"role": "user", "content": "Hello"}],
            },
        )
        assert r1.status_code == 200, r1.text
        nira1 = r1.json()["nira"]
        assert nira1["execution_id"] is not None
        assert nira1["request_id"] is not None
        assert nira1["message_id"] is not None
        assert nira1["artifact_ids"] == [str(art1)]
        assert nira1["measurement_quality"] == "measured"
        assert nira1["external_operation_id"] == f"sandbox_{nira1['execution_id']}"
        assert len(calls) == 1

        # Retry with SAME Idempotency-Key -> replayed without runtime call or duplicate metering
        r1_dup = client.post(
            "/api/v1/chat/completions",
            headers={**u1_headers, "Idempotency-Key": "idem-chat-001"},
            json={
                "model": "nira-general",
                "conversation_id": str(conv_id),
                "artifact_ids": [str(art1)],
                "messages": [{"role": "user", "content": "Hello"}],
            },
        )
        assert r1_dup.status_code == 200
        assert r1_dup.json()["choices"][0]["message"]["content"] == "B2 sync reply"
        assert r1_dup.json()["nira"]["execution_id"] == nira1["execution_id"]
        assert len(calls) == 1

        # 2. Second turn WITHOUT artifact_ids -> must NOT re-count prior turn artifact
        r2 = client.post(
            "/api/v1/chat/completions",
            headers=u1_headers,
            json={
                "model": "nira-general",
                "conversation_id": str(conv_id),
                "messages": [{"role": "user", "content": "Follow up"}],
            },
        )
        assert r2.status_code == 200
        assert r2.json()["nira"]["artifact_ids"] == []
        assert len(calls) == 2

        # 3. SSE stream exposes correlation IDs on start & done chunks
        with client.stream(
            "POST",
            "/api/v1/chat/stream",
            headers=u1_headers,
            json={
                "model": "nira-general",
                "conversation_id": str(conv_id),
                "messages": [{"role": "user", "content": "Stream me"}],
            },
        ) as sse_resp:
            assert sse_resp.status_code == 200
            raw_sse = "".join(sse_resp.iter_text())
            assert '"execution_id":' in raw_sse
            assert '"external_operation_id": "sandbox_' in raw_sse
            assert '"measurement_quality": "measured"' in raw_sse
            assert '"message_id":' in raw_sse
            assert "data: [DONE]" in raw_sse

        # 4. Usage summary & operations for u1 (isolated from u2; zero prices/balances)
        sum_u1 = client.get("/api/v1/usage/summary", headers=u1_headers)
        assert sum_u1.status_code == 200
        sb = sum_u1.json()
        assert sb["total_operations"] == 3
        assert sb["completed_operations"] == 3
        assert sb["failed_operations"] == 0
        assert sb["prompt_tokens"] == 12 + 12 + 10
        assert sb["completion_tokens"] == 5 + 5 + 4
        assert sb["total_tokens"] == 48
        assert sb["by_measurement_quality"]["measured"] == 3
        for forbidden_key in (
            "price",
            "cost",
            "rate_card",
            "unit_rate",
            "balance",
            "currency",
            "topup",
            "payment",
        ):
            assert forbidden_key not in json.dumps(sb).lower()

        ops_u1 = client.get("/api/v1/usage/operations", headers=u1_headers)
        assert ops_u1.status_code == 200
        assert ops_u1.json()["total"] == 3
        artifact_lists = [item["artifact_ids"] for item in ops_u1.json()["items"]]
        assert [str(art1)] in artifact_lists
        assert artifact_lists.count([]) == 2

        # u2 sees 0 operations (strict user_id isolation)
        sum_u2 = client.get("/api/v1/usage/summary", headers=u2_headers)
        assert sum_u2.status_code == 200
        assert sum_u2.json()["total_operations"] == 0
        ops_u2 = client.get("/api/v1/usage/operations", headers=u2_headers)
        assert ops_u2.status_code == 200
        assert ops_u2.json()["total"] == 0

        # 5. Admin operations & outbox flush
        adm_ops = client.get("/api/v1/admin/operations", headers=admin_headers)
        assert adm_ops.status_code == 200
        adm_body = adm_ops.json()
        assert len(adm_body["operations"]) == 3
        assert adm_body["outbox_counts"]["delivered"] == 3
        assert adm_body["gateway_health"]["mode"] == "sandbox"

        flush_resp = client.post(
            "/api/v1/admin/operations/outbox/flush", headers=admin_headers
        )
        assert flush_resp.status_code == 200
        assert flush_resp.json()["processed"] == 0
        assert flush_resp.json()["gateway_health"]["healthy"] is True
