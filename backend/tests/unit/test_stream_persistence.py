import asyncio
import json
import uuid
from pathlib import Path

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.config.settings import Settings
from app.gateway.auth.dependencies import AuthActor
from app.inference.base import InferenceAdapter
from app.inference.errors import RuntimeUnavailableError
from app.inference.ollama_adapter import OllamaAdapter
from app.inference.schemas import (
    AdapterCapabilities,
    ChatMessage,
    GenerationRequest,
    GenerationResponse,
    InferenceMetrics,
    StreamChunk,
    TokenUsage,
)
from app.main import create_app
from app.observability.schemas import MetricValue
from app.storage.db import Base
from app.storage.models import AuditLog, Conversation, Message


class _ControllableStreamAdapter(InferenceAdapter):
    runtime = "ollama"

    def __init__(self, mode: str) -> None:
        self.mode = mode  # "ok" | "mid_error" | "no_done"

    def get_capabilities(self) -> AdapterCapabilities:
        return AdapterCapabilities(runtime="ollama", supports_streaming=True)

    async def health_check(self):
        raise NotImplementedError

    async def list_models(self):
        return []

    async def get_model_info(self, model_name: str):
        raise NotImplementedError

    async def generate(self, request: GenerationRequest) -> GenerationResponse:
        raise NotImplementedError

    async def generate_stream(self, request: GenerationRequest):
        yield StreamChunk(id="g1", model=request.model, runtime="ollama", delta="x", done=True)

    async def chat(self, request: GenerationRequest) -> GenerationResponse:
        raise NotImplementedError

    async def chat_stream(self, request: GenerationRequest):
        yield StreamChunk(id="s1", model=request.model, runtime="ollama", delta="Hola ")
        if self.mode == "mid_error":
            raise RuntimeUnavailableError("Upstream died mid-generation")
        if self.mode == "no_done":
            return
        yield StreamChunk(
            id="s1",
            model=request.model,
            runtime="ollama",
            delta="mundo",
            done=True,
            finish_reason="stop",
            metrics=InferenceMetrics(
                total_latency_ms=MetricValue[float](value=45.0, unit="ms", source="measured"),
                ttft_ms=MetricValue[float](value=12.0, unit="ms", source="measured"),
                usage=TokenUsage(
                    prompt_tokens=5, completion_tokens=2, total_tokens=7, source="measured"
                ),
            ),
        )

    async def close(self) -> None:
        return None


async def _setup_app_async(
    tmp_path: Path, mode: str
) -> tuple[TestClient, str, uuid.UUID, uuid.UUID]:
    db_file = tmp_path / f"stream_{mode}.db"
    settings = Settings(
        environment="test",
        database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}",
        redis_url="redis://:invalid@127.0.0.1:63999/0",
        rate_limit_backend="memory",
        object_store_backend="local",
        local_storage_path=str(tmp_path / "obj"),
        ollama_base_url="http://127.0.0.1:11434",
        jwt_secret_key="unit-test-secret-key-minimum-length-64-characters-long-00010",
    )
    app = create_app(settings)
    app.state.adapter_manager.register("ollama", lambda _ep: _ControllableStreamAdapter(mode))

    async with app.state.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with app.state.session_factory() as db:
        await app.state.model_registry.seed_from_active_profile(db)
        for row in await app.state.model_registry.list_models(db):
            row.runtime_available = True
            row.health_status = "healthy"
            row.status = "available"
        await db.commit()

    client = TestClient(app)
    reg = client.post(
        "/api/v1/auth/register",
        json={"email": f"{mode}@example.com", "password": "StrongPassword123!"},
    )
    assert reg.status_code == 201
    token = reg.json()["access_token"]
    user_id = uuid.UUID(reg.json()["user_id"])
    conv_id = uuid.uuid4()

    async with app.state.session_factory() as db:
        db.add(Conversation(id=conv_id, user_id=user_id, title="Stream Test"))
        await db.commit()

    return client, token, user_id, conv_id


def _setup_app(tmp_path: Path, mode: str) -> tuple[TestClient, str, uuid.UUID, uuid.UUID]:
    return asyncio.run(_setup_app_async(tmp_path, mode))


def test_stream_success_persists_messages_and_audit_log(tmp_path: Path) -> None:
    client, token, user_id, conv_id = _setup_app(tmp_path, "ok")
    with client:
        with client.stream(
            "POST",
            "/api/v1/chat/completions",
            headers={"Authorization": f"Bearer {token}"},
            json={
                "model": "nira-general",
                "conversation_id": str(conv_id),
                "stream": True,
                "messages": [{"role": "user", "content": "Saluda"}],
            },
        ) as resp:
            assert resp.status_code == 200
            raw = "".join(resp.iter_text())
            assert "Hola " in raw
            assert "mundo" in raw
            assert "data: [DONE]" in raw

        async def _verify():
            async with client.app.state.session_factory() as db:
                msgs = (
                    await db.scalars(
                        select(Message)
                        .where(Message.conversation_id == conv_id)
                        .order_by(Message.created_at.asc())
                    )
                ).all()
                audits = (
                    await db.scalars(
                        select(AuditLog).where(
                            AuditLog.user_id == user_id,
                            AuditLog.action == "inference.stream",
                        )
                    )
                ).all()
                return msgs, audits

        msgs, audits = asyncio.run(_verify())
        assert [m.role for m in msgs] == ["user", "assistant"]
        assert msgs[0].content == "Saluda"
        assert msgs[1].content == "Hola mundo"
        assert msgs[1].model_used_id == "nira-general"
        assert msgs[1].token_usage["total_tokens"] == 7
        assert len(audits) == 1
        assert audits[0].status == "success"
        assert audits[0].details["completed"] is True


def test_stream_failure_never_saves_partial_assistant_message(tmp_path: Path) -> None:
    client, token, user_id, conv_id = _setup_app(tmp_path, "mid_error")
    with client:
        with client.stream(
            "POST",
            "/api/v1/chat/stream",
            headers={"Authorization": f"Bearer {token}"},
            json={
                "model": "nira-general",
                "conversation_id": str(conv_id),
                "messages": [{"role": "user", "content": "Falla a mitad"}],
            },
        ) as resp:
            assert resp.status_code == 200
            raw = "".join(resp.iter_text())
            assert "event: error" in raw

        async def _verify():
            async with client.app.state.session_factory() as db:
                msgs = (
                    await db.scalars(select(Message).where(Message.conversation_id == conv_id))
                ).all()
                audits = (
                    await db.scalars(
                        select(AuditLog).where(
                            AuditLog.user_id == user_id,
                            AuditLog.action == "inference.stream",
                        )
                    )
                ).all()
                return msgs, audits

        msgs, audits = asyncio.run(_verify())
        assert msgs == []
        assert len(audits) == 1
        assert audits[0].status == "error"
        assert audits[0].details["completed"] is False
        assert audits[0].details["chars_generated"] == len("Hola ")


async def test_stream_cancellation_records_cancelled_audit_without_partial_message(
    tmp_path: Path,
) -> None:
    client, _token, user_id, conv_id = await _setup_app_async(tmp_path, "ok")
    with client:
        actor = AuthActor(
            user_id=user_id,
            email="cancel@example.com",
            role="user",
            auth_type="jwt",
            api_key_id=None,
            scopes=["*"],
            rate_limit_rpm=120,
        )
        async with client.app.state.session_factory() as db:
            _row, stream, _rd = await client.app.state.core_inference.chat_stream(
                db,
                actor=actor,
                requested_model="nira-general",
                messages=[ChatMessage(role="user", content="Cancelar")],
                conversation_id=conv_id,
            )
            first = await anext(stream)
            assert first.delta == "Hola "
            await stream.aclose()

        async with client.app.state.session_factory() as db:
            msgs = (
                await db.scalars(select(Message).where(Message.conversation_id == conv_id))
            ).all()
            audits = (
                await db.scalars(
                    select(AuditLog).where(
                        AuditLog.user_id == user_id,
                        AuditLog.action == "inference.stream",
                    )
                )
            ).all()
            assert msgs == []
            assert len(audits) == 1
            assert audits[0].status == "cancelled"
            assert audits[0].details["completed"] is False


def test_ollama_ndjson_mock_import_sanity() -> None:
    adapter = OllamaAdapter("http://127.0.0.1:11434")
    assert adapter.runtime == "ollama"
    _ = (json, httpx)
