import asyncio
import hashlib
import json
import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.config.settings import Settings
from app.core.context.artifacts import ArtifactManager
from app.core.context.manager import ContextManagerService
from app.core.context.schemas import RetentionPolicySpec
from app.inference.ollama_adapter import OllamaAdapter
from app.inference.schemas import ChatMessage
from app.main import create_app
from app.storage.db import Base, create_engine_and_sessionmaker
from app.storage.models import (
    AuditLog,
    Conversation,
    FileRecord,
    Message,
    MessageArtifact,
    ModelRecordORM,
    OperationUsageRecord,
    User,
    utcnow,
)
from app.storage.object_store import LocalFilesystemObjectStore


def _build_b3_client(
    tmp_path: Path,
    *,
    captured_requests: list[dict[str, Any]] | None = None,
) -> TestClient:
    db_file = tmp_path / "b3_test.db"
    settings = Settings(
        environment="test",
        dev_model_profile="dev-minimal",
        database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}",
        redis_url="redis://:invalid@127.0.0.1:63999/0",
        rate_limit_backend="memory",
        rate_limit_default_rpm=300,
        object_store_backend="local",
        local_storage_path=str(tmp_path / "obj"),
        ollama_base_url="http://127.0.0.1:11434",
        jwt_secret_key="unit-test-secret-key-minimum-length-64-characters-long-b3-001",
        admin_bootstrap_token="unit-test-bootstrap-token-minimum-32-chars",
        laya_enabled=False,
    )
    app = create_app(settings)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            return httpx.Response(
                200,
                json={
                    "models": [
                        {"name": "qwen2.5:0.5b", "details": {}},
                        {"name": "qwen2.5-slogan:3b", "details": {}},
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
                    "model_info": {"qwen2.context_length": 4096},
                },
            )
        if request.url.path == "/api/chat":
            body = json.loads(request.content.decode("utf-8"))
            if captured_requests is not None:
                captured_requests.append(body)
            reply = "Slogan: NovaTech — Precision in Navy & Gold"
            if "logo" in json.dumps(body).lower() and body.get("model") == "qwen2.5:0.5b":
                reply = "Generated NovaTech navy & gold lion logo."
            if body.get("stream"):
                ndjson = (
                    json.dumps({"message": {"content": "Stream "}, "done": False})
                    + "\n"
                    + json.dumps(
                        {
                            "message": {"content": "Context OK"},
                            "done": True,
                            "done_reason": "stop",
                            "prompt_eval_count": 15,
                            "eval_count": 5,
                        }
                    )
                    + "\n"
                )
                return httpx.Response(200, text=ndjson)
            return httpx.Response(
                200,
                json={
                    "message": {"role": "assistant", "content": reply},
                    "done": True,
                    "done_reason": "stop",
                    "prompt_eval_count": 18,
                    "eval_count": 8,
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
            # Register a distinct second text model/engine target for cross-engine test
            db.add(
                ModelRecordORM(
                    id="nira-slogan-text",
                    name="NIRA Slogan Writer",
                    description="Dedicated text copywriting model",
                    provider="ollama",
                    runtime="ollama",
                    runtime_model_id="qwen2.5-slogan:3b",
                    endpoint="http://127.0.0.1:11434",
                    modalities={"input": ["text"], "output": ["text"]},
                    capabilities=["text", "chat", "streaming"],
                    estimated_size_gb=1.8,
                    estimated_vram_gb=2.5,
                    quantization="Q4_K_M",
                    gpu_assignment={
                        "device_ids": [0],
                        "tensor_parallel_size": 1,
                        "nvlink_required": False,
                        "max_vram_gb": 8.0,
                    },
                    residency_policy="on_demand",
                    status="available",
                    enabled=True,
                    runtime_available=True,
                    is_active=True,
                    health_status="healthy",
                    priority=60,
                    context_window=8192,
                    download_status="downloaded",
                    validation_status="validated",
                    availability_status="available",
                )
            )
            await db.commit()

    asyncio.run(_init())
    return TestClient(app)


def test_conversation_crud_archive_memory_and_execution_correlation(tmp_path: Path) -> None:
    with _build_b3_client(tmp_path) as client:
        u1 = client.post(
            "/api/v1/auth/register",
            json={"email": "conv-u1@example.com", "password": "StrongPassword123!"},
        ).json()
        u1_headers = {"Authorization": f"Bearer {u1['access_token']}"}

        # Create conversation
        created = client.post(
            "/api/v1/conversations",
            headers=u1_headers,
            json={
                "title": "NovaTech Branding",
                "default_mode": "auto",
                "default_model_id": "nira-general",
            },
        )
        assert created.status_code == 201, created.text
        conv = created.json()
        conv_id = conv["id"]
        assert conv["title"] == "NovaTech Branding"
        assert conv["default_mode"] == "auto"
        assert conv["default_model_id"] == "nira-general"
        assert conv["archived"] is False
        assert conv["message_count"] == 0

        # List active conversations
        listed = client.get("/api/v1/conversations", headers=u1_headers)
        assert listed.status_code == 200
        assert len(listed.json()) == 1

        # Archive conversation -> excluded from default list, included with include_archived=true
        archived = client.patch(
            f"/api/v1/conversations/{conv_id}",
            headers=u1_headers,
            json={"archived": True, "title": "NovaTech Branding v2"},
        )
        assert archived.status_code == 200
        assert archived.json()["archived"] is True
        assert archived.json()["status"] == "archived"
        assert archived.json()["title"] == "NovaTech Branding v2"

        assert client.get("/api/v1/conversations", headers=u1_headers).json() == []
        with_arch = client.get(
            "/api/v1/conversations?include_archived=true", headers=u1_headers
        )
        assert with_arch.status_code == 200
        assert len(with_arch.json()) == 1

        # Unarchive
        unarch = client.patch(
            f"/api/v1/conversations/{conv_id}",
            headers=u1_headers,
            json={"archived": False, "default_model_id": None},
        )
        assert unarch.status_code == 200
        assert unarch.json()["archived"] is False
        assert unarch.json()["default_model_id"] is None

        # Chat turn inside conversation -> persists messages, execution_id, summary & memory
        chat_res = client.post(
            "/api/v1/chat/completions",
            headers=u1_headers,
            json={
                "model": "nira-general",
                "conversation_id": conv_id,
                "messages": [
                    {"role": "user", "content": 'Generate branding ideas for "NovaTech"'}
                ],
            },
        )
        assert chat_res.status_code == 200, chat_res.text
        nira_meta = chat_res.json()["nira"]
        exec_id = nira_meta["execution_id"]
        msg_id = nira_meta["message_id"]
        assert exec_id is not None
        assert msg_id is not None
        assert nira_meta["context_meta"]["use_server_context"] is True

        detail = client.get(f"/api/v1/conversations/{conv_id}", headers=u1_headers)
        assert detail.status_code == 200
        d_body = detail.json()
        assert d_body["message_count"] == 2
        assert d_body["last_message_at"] is not None
        assert d_body["summary_text"] is not None
        assert d_body["summary_updated_at"] is not None
        mem = d_body["structured_memory"]
        assert mem["turn_count"] == 1
        assert "NovaTech" in mem["key_entities"]
        assert mem["preferred_language"] == "en"

        msgs_res = client.get(f"/api/v1/conversations/{conv_id}/messages", headers=u1_headers)
        assert msgs_res.status_code == 200
        msgs = msgs_res.json()
        assert [m["role"] for m in msgs] == ["user", "assistant"]
        assert msgs[1]["id"] == msg_id
        assert msgs[1]["execution_id"] == exec_id

        async def _verify_metering_msg_link() -> None:
            async with client.app.state.session_factory() as db:
                usage = await db.scalar(
                    select(OperationUsageRecord).where(
                        OperationUsageRecord.execution_id == uuid.UUID(exec_id)
                    )
                )
                assert usage is not None
                assert str(usage.message_id) == msg_id

        asyncio.run(_verify_metering_msg_link())

        # Delete conversation -> 204 and subsequent GET -> 404
        del_res = client.delete(f"/api/v1/conversations/{conv_id}", headers=u1_headers)
        assert del_res.status_code == 204
        assert client.get(f"/api/v1/conversations/{conv_id}", headers=u1_headers).status_code == 404


def test_file_upload_download_soft_delete_restore_and_expired_grace(tmp_path: Path) -> None:
    with _build_b3_client(tmp_path) as client:
        u1 = client.post(
            "/api/v1/auth/register",
            json={"email": "files-u1@example.com", "password": "StrongPassword123!"},
        ).json()
        u1_headers = {"Authorization": f"Bearer {u1['access_token']}"}

        conv = client.post(
            "/api/v1/conversations",
            headers=u1_headers,
            json={"title": "Files Conv"},
        ).json()

        raw_bytes = b"\x89PNG\r\n\x1a\nfake-png-logo-content"
        expected_sha = hashlib.sha256(raw_bytes).hexdigest()

        up = client.post(
            "/api/v1/files",
            headers=u1_headers,
            data={
                "conversation_id": conv["id"],
                "artifact_type": "brand_logo",
                "summary": "Primary brand logo",
            },
            files={"file": ("logo.png", raw_bytes, "image/png")},
        )
        assert up.status_code == 201, up.text
        f_body = up.json()
        file_id = f_body["id"]
        assert f_body["sha256"] == expected_sha
        assert f_body["size_bytes"] == len(raw_bytes)
        assert f_body["modality"] == "image"
        assert f_body["artifact_type"] == "brand_logo"
        assert f_body["retention_policy"] == "default"
        assert f_body["retention_source"] == "system_default"
        assert f_body["expires_at"] is not None

        # Download bytes match exactly
        dl = client.get(f"/api/v1/files/{file_id}/download", headers=u1_headers)
        assert dl.status_code == 200
        assert dl.content == raw_bytes
        assert "logo.png" in dl.headers["content-disposition"]

        # Soft delete -> hidden from default list, get & download return 404
        d_res = client.delete(f"/api/v1/files/{file_id}", headers=u1_headers)
        assert d_res.status_code == 204
        assert client.get("/api/v1/files", headers=u1_headers).json() == []
        assert (
            len(client.get("/api/v1/files?include_deleted=true", headers=u1_headers).json())
            == 1
        )
        assert client.get(f"/api/v1/files/{file_id}", headers=u1_headers).status_code == 404
        assert (
            client.get(f"/api/v1/files/{file_id}/download", headers=u1_headers).status_code
            == 404
        )

        # Restore within grace period -> succeeds
        restored = client.post(f"/api/v1/files/{file_id}/restore", headers=u1_headers)
        assert restored.status_code == 200
        assert restored.json()["deleted_at"] is None
        dl_restored = client.get(f"/api/v1/files/{file_id}/download", headers=u1_headers)
        assert dl_restored.content == raw_bytes

        # Soft delete again, backdate deleted_at past soft_delete_grace_days -> restore returns 410
        assert client.delete(f"/api/v1/files/{file_id}", headers=u1_headers).status_code == 204

        async def _expire_grace() -> None:
            async with client.app.state.session_factory() as db:
                row = await db.get(FileRecord, uuid.UUID(file_id))
                assert row is not None
                row.deleted_at = utcnow() - timedelta(days=45)
                await db.commit()

        asyncio.run(_expire_grace())
        expired_res = client.post(f"/api/v1/files/{file_id}/restore", headers=u1_headers)
        assert expired_res.status_code == 410

        # Audit logs recorded upload, soft_delete, restore
        async def _check_audits() -> list[str]:
            async with client.app.state.session_factory() as db:
                rows = (
                    await db.scalars(
                        select(AuditLog).where(
                            AuditLog.user_id == uuid.UUID(u1["user_id"]),
                            AuditLog.resource_type == "file",
                        )
                    )
                ).all()
                return [r.action for r in rows]

        actions = asyncio.run(_check_audits())
        assert "file.upload" in actions
        assert "file.soft_delete" in actions
        assert "file.restore" in actions


async def test_retention_policy_precedence(tmp_path: Path) -> None:
    db_file = tmp_path / "retention.db"
    engine, sf = create_engine_and_sessionmaker(f"sqlite+aiosqlite:///{db_file.as_posix()}")
    store = LocalFilesystemObjectStore(tmp_path / "store")
    mgr = ArtifactManager(store)

    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        u_special = uuid.uuid4()
        u_regular = uuid.uuid4()
        async with sf() as db:
            db.add(User(id=u_special, email="spec@example.com", password_hash="x"))
            db.add(User(id=u_regular, email="reg@example.com", password_hash="x"))
            await db.commit()

        async with sf() as db:
            # 0. No policies -> system fallback (default, ttl=30, grace=30)
            r0 = await mgr.resolve_retention(
                db, user_id=u_regular, file_type="image", artifact_type="upload"
            )
            assert r0.policy_name == "default"
            assert r0.retention_source == "system_default"
            assert r0.ttl_days == 30
            assert r0.soft_delete_grace_days == 30
            assert r0.expires_at is not None

            # Add policies bottom-up to verify strict precedence:
            # user > plan > artifact_type > file_type > global > system_default
            await mgr.upsert_policies(
                db,
                [
                    RetentionPolicySpec(
                        scope_type="global",
                        scope_value="*",
                        policy_name="global-90d",
                        ttl_days=90,
                    ),
                    RetentionPolicySpec(
                        scope_type="file_type",
                        scope_value="image",
                        policy_name="image-60d",
                        ttl_days=60,
                    ),
                    RetentionPolicySpec(
                        scope_type="artifact_type",
                        scope_value="generated_image",
                        policy_name="gen-img-45d",
                        ttl_days=45,
                    ),
                    RetentionPolicySpec(
                        scope_type="plan",
                        scope_value="pro",
                        policy_name="pro-persistent",
                        ttl_days=None,
                    ),
                    RetentionPolicySpec(
                        scope_type="user",
                        scope_value=str(u_special),
                        policy_name="vip-user-365d",
                        ttl_days=365,
                    ),
                ],
            )
            await db.commit()

            # Matches global
            r_glob = await mgr.resolve_retention(
                db, user_id=u_regular, file_type="document", artifact_type="upload"
            )
            assert r_glob.retention_source == "global"
            assert r_glob.policy_name == "global-90d"
            assert r_glob.ttl_days == 90

            # Matches file_type over global
            r_ft = await mgr.resolve_retention(
                db, user_id=u_regular, file_type="image", artifact_type="upload"
            )
            assert r_ft.retention_source == "file_type"
            assert r_ft.policy_name == "image-60d"

            # Matches artifact_type over file_type & global
            r_at = await mgr.resolve_retention(
                db, user_id=u_regular, file_type="image", artifact_type="generated_image"
            )
            assert r_at.retention_source == "artifact_type"
            assert r_at.policy_name == "gen-img-45d"

            # Matches plan over artifact_type & file_type & global (and ttl=None -> persistent)
            r_plan = await mgr.resolve_retention(
                db,
                user_id=u_regular,
                file_type="image",
                artifact_type="generated_image",
                plan="pro",
            )
            assert r_plan.retention_source == "plan"
            assert r_plan.policy_name == "pro-persistent"
            assert r_plan.ttl_days is None
            assert r_plan.expires_at is None

            # Matches user over plan & everything else
            r_user = await mgr.resolve_retention(
                db,
                user_id=u_special,
                file_type="image",
                artifact_type="generated_image",
                plan="pro",
            )
            assert r_user.retention_source == "user"
            assert r_user.policy_name == "vip-user-365d"
            assert r_user.ttl_days == 365
    finally:
        await engine.dispose()


def test_admin_retention_policies_endpoints(tmp_path: Path) -> None:
    with _build_b3_client(tmp_path) as client:
        adm = client.post(
            "/api/v1/auth/bootstrap-admin",
            headers={"X-Bootstrap-Token": "unit-test-bootstrap-token-minimum-32-chars"},
            json={"email": "ret-adm@example.com", "password": "StrongPassword123!"},
        ).json()
        usr = client.post(
            "/api/v1/auth/register",
            json={"email": "ret-usr@example.com", "password": "StrongPassword123!"},
        ).json()
        adm_h = {"Authorization": f"Bearer {adm['access_token']}"}
        usr_h = {"Authorization": f"Bearer {usr['access_token']}"}

        assert client.get("/api/v1/admin/retention-policies", headers=usr_h).status_code == 403
        assert (
            client.put(
                "/api/v1/admin/retention-policies",
                headers=usr_h,
                json=[{"artifact_type": "upload", "retention_days": 14}],
            ).status_code
            == 403
        )

        # Put list supporting both frontend shape and scoped shape
        put_res = client.put(
            "/api/v1/admin/retention-policies",
            headers=adm_h,
            json=[
                {
                    "artifact_type": "generated_image",
                    "retention_days": 120,
                    "soft_delete_grace_days": 15,
                    "auto_purge": True,
                },
                {
                    "scope_type": "plan",
                    "scope_value": "enterprise",
                    "policy_name": "ent-persistent",
                    "ttl_days": None,
                    "soft_delete_grace_days": 60,
                },
            ],
        )
        assert put_res.status_code == 200, put_res.text
        policies = put_res.json()
        assert len(policies) == 2

        get_res = client.get("/api/v1/admin/retention-policies", headers=adm_h)
        assert get_res.status_code == 200
        assert len(get_res.json()) == 2


def test_multi_user_isolation_returns_404(tmp_path: Path) -> None:
    with _build_b3_client(tmp_path) as client:
        user_a = client.post(
            "/api/v1/auth/register",
            json={"email": "iso-a@example.com", "password": "StrongPassword123!"},
        ).json()
        user_b = client.post(
            "/api/v1/auth/register",
            json={"email": "iso-b@example.com", "password": "StrongPassword123!"},
        ).json()
        headers_a = {"Authorization": f"Bearer {user_a['access_token']}"}
        headers_b = {"Authorization": f"Bearer {user_b['access_token']}"}

        conv_a = client.post(
            "/api/v1/conversations",
            headers=headers_a,
            json={"title": "User A Secret"},
        ).json()
        conv_a_id = conv_a["id"]

        file_a = client.post(
            "/api/v1/files",
            headers=headers_a,
            data={"conversation_id": conv_a_id},
            files={"file": ("secret.txt", b"top secret", "text/plain")},
        ).json()
        file_a_id = file_a["id"]

        # User B gets 404 across all conversation, file, and chat endpoints
        assert (
            client.get(f"/api/v1/conversations/{conv_a_id}", headers=headers_b).status_code
            == 404
        )
        assert (
            client.patch(
                f"/api/v1/conversations/{conv_a_id}",
                headers=headers_b,
                json={"title": "Hijacked"},
            ).status_code
            == 404
        )
        assert (
            client.delete(f"/api/v1/conversations/{conv_a_id}", headers=headers_b).status_code
            == 404
        )
        assert (
            client.get(f"/api/v1/conversations/{conv_a_id}/messages", headers=headers_b).status_code
            == 404
        )

        # User B cannot upload into User A's conversation
        assert (
            client.post(
                "/api/v1/files",
                headers=headers_b,
                data={"conversation_id": conv_a_id},
                files={"file": ("sneaky.txt", b"x", "text/plain")},
            ).status_code
            == 404
        )

        assert client.get(f"/api/v1/files/{file_a_id}", headers=headers_b).status_code == 404
        assert (
            client.get(f"/api/v1/files/{file_a_id}/download", headers=headers_b).status_code
            == 404
        )
        assert client.delete(f"/api/v1/files/{file_a_id}", headers=headers_b).status_code == 404
        assert (
            client.post(f"/api/v1/files/{file_a_id}/restore", headers=headers_b).status_code
            == 404
        )

        # User B cannot reference User A's artifact_ids in /chat/completions (stateless or own conv)
        conv_b = client.post(
            "/api/v1/conversations",
            headers=headers_b,
            json={"title": "User B Own"},
        ).json()
        chat_cross_stateless = client.post(
            "/api/v1/chat/completions",
            headers=headers_b,
            json={
                "model": "nira-general",
                "artifact_ids": [file_a_id],
                "messages": [{"role": "user", "content": "Read A's file"}],
            },
        )
        assert chat_cross_stateless.status_code == 404

        chat_cross_conv = client.post(
            "/api/v1/chat/completions",
            headers=headers_b,
            json={
                "model": "nira-general",
                "conversation_id": conv_b["id"],
                "artifact_ids": [file_a_id],
                "messages": [{"role": "user", "content": "Read A's file in B's conv"}],
            },
        )
        assert chat_cross_conv.status_code == 404


def test_cross_engine_multimodal_continuity_logo_to_slogan_zero_rebilling(
    tmp_path: Path,
) -> None:
    captured_requests: list[dict[str, Any]] = []
    with _build_b3_client(tmp_path, captured_requests=captured_requests) as client:
        u1 = client.post(
            "/api/v1/auth/register",
            json={"email": "continuity@example.com", "password": "StrongPassword123!"},
        ).json()
        headers = {"Authorization": f"Bearer {u1['access_token']}"}
        user_id = uuid.UUID(u1["user_id"])

        conv = client.post(
            "/api/v1/conversations",
            headers=headers,
            json={"title": "NovaTech Identity"},
        ).json()
        conv_id = uuid.UUID(conv["id"])

        # Turn 1: Execute on model 1 ("nira-general") and register generated logo artifact
        logo_bytes = b"\x89PNG\r\n\x1a\nnovatech-lion-logo-bytes"
        turn1_resp = client.post(
            "/api/v1/chat/completions",
            headers=headers,
            json={
                "model": "nira-general",
                "conversation_id": str(conv_id),
                "messages": [
                    {
                        "role": "user",
                        "content": "Create a minimalist navy and gold lion logo for NovaTech",
                    }
                ],
            },
        )
        assert turn1_resp.status_code == 200, turn1_resp.text
        turn1_nira = turn1_resp.json()["nira"]
        turn1_exec_id = uuid.UUID(turn1_nira["execution_id"])
        turn1_msg_id = uuid.UUID(turn1_nira["message_id"])

        # Register the Turn 1 generated logo artifact via ArtifactManager and link as output
        async def _attach_generated_logo() -> uuid.UUID:
            async with client.app.state.session_factory() as db:
                art_mgr: ArtifactManager = client.app.state.artifact_manager
                logo_rec = await art_mgr.register_generated_artifact(
                    db,
                    user_id=user_id,
                    filename="novatech_logo.png",
                    mime_type="image/png",
                    data=logo_bytes,
                    source_execution_id=turn1_exec_id,
                    source_model_id="qwen-image-2512",
                    conversation_id=conv_id,
                    artifact_type="generated_image",
                    summary="Minimalist navy and gold geometric lion emblem for NovaTech",
                )
                db.add(
                    MessageArtifact(
                        message_id=turn1_msg_id,
                        file_id=logo_rec.id,
                        role="output",
                    )
                )
                msg = await db.get(Message, turn1_msg_id)
                assert msg is not None
                msg.artifact_ids = [str(logo_rec.id)]
                conv_row = await db.get(Conversation, conv_id)
                assert conv_row is not None
                await client.app.state.message_service.refresh_summary_and_memory(db, conv_row)
                await db.commit()
                return logo_rec.id

        logo_id = asyncio.run(_attach_generated_logo())

        # Turn 2: Different text model/engine ("nira-slogan-text") with use_server_context=True
        turn2_resp = client.post(
            "/api/v1/chat/completions",
            headers=headers,
            json={
                "model": "nira-slogan-text",
                "conversation_id": str(conv_id),
                "use_server_context": True,
                "messages": [{"role": "user", "content": "Generate a matching slogan"}],
            },
        )
        assert turn2_resp.status_code == 200, turn2_resp.text
        turn2_body = turn2_resp.json()
        turn2_nira = turn2_body["nira"]

        # Verify model 2 was actually invoked and received logo continuity context
        assert len(captured_requests) == 2
        model2_payload = captured_requests[1]
        assert model2_payload["model"] == "qwen2.5-slogan:3b"
        serialized_msgs = json.dumps(model2_payload["messages"])
        assert str(logo_id) in serialized_msgs
        assert "novatech_logo.png" in serialized_msgs
        assert "qwen-image-2512" in serialized_msgs
        assert "Minimalist navy and gold geometric lion emblem for NovaTech" in serialized_msgs

        # Verify Turn 2 did NOT re-bill / re-count Turn 1's logo artifact!
        assert turn2_nira["artifact_ids"] == []
        assert turn2_nira["context_meta"]["inherited_artifact_ids"] == [str(logo_id)]
        assert turn2_nira["context_meta"]["explicit_artifact_ids"] == []

        async def _verify_turn2_metering_and_messages() -> None:
            async with client.app.state.session_factory() as db:
                t2_exec_id = uuid.UUID(turn2_nira["execution_id"])
                t2_usage = await db.scalar(
                    select(OperationUsageRecord).where(
                        OperationUsageRecord.execution_id == t2_exec_id
                    )
                )
                assert t2_usage is not None
                assert t2_usage.model_id == "nira-slogan-text"
                assert t2_usage.artifact_ids == []
                assert t2_usage.media_usage.get("images_processed_count", 0) == 0
                assert t2_usage.media_usage.get("images_generated_count", 0) == 0
                assert str(t2_usage.message_id) == turn2_nira["message_id"]

                # Direct ContextManagerService check: inherited vs explicit & no duplicate history
                ctx_mgr: ContextManagerService = client.app.state.context_manager
                pkg = await ctx_mgr.build_context_package(
                    db,
                    user_id=user_id,
                    conversation_id=conv_id,
                    incoming_messages=[
                        ChatMessage(role="user", content="Create a tagline variation")
                    ],
                    use_server_context=True,
                )
                assert pkg.inherited_artifact_ids == [logo_id]
                assert pkg.explicit_artifact_ids == []
                assert any(a.file_id == logo_id and a.inherited for a in pkg.active_artifacts)

                # If client echoes prior history, ContextManagerService must NOT duplicate it
                pkg_dedup = await ctx_mgr.build_context_package(
                    db,
                    user_id=user_id,
                    conversation_id=conv_id,
                    incoming_messages=[
                        ChatMessage(
                            role="user",
                            content="Create a minimalist navy and gold lion logo for NovaTech",
                        ),
                        ChatMessage(
                            role="assistant",
                            content="Generated NovaTech navy & gold lion logo.",
                        ),
                        ChatMessage(role="user", content="Generate a matching slogan"),
                    ],
                    use_server_context=True,
                )
                user_occurrences = sum(
                    1
                    for m in pkg_dedup.assembled_messages
                    if m.role == "user"
                    and m.content
                    == "Create a minimalist navy and gold lion logo for NovaTech"
                )
                assert user_occurrences == 1

        asyncio.run(_verify_turn2_metering_and_messages())

        # Conversation messages endpoint includes artifact badges on Turn 1 assistant message
        msgs = client.get(f"/api/v1/conversations/{conv_id}/messages", headers=headers).json()
        assert len(msgs) == 4
        assert msgs[1]["artifacts"][0]["file_id"] == str(logo_id)
        assert msgs[1]["artifacts"][0]["filename"] == "novatech_logo.png"
        assert msgs[1]["artifacts"][0]["role"] == "output"
        assert msgs[3]["artifacts"] == []
