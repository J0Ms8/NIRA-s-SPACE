import asyncio
import json
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from app.config.settings import Settings
from app.inference.ollama_adapter import OllamaAdapter
from app.main import create_app
from app.storage.db import Base
from app.storage.models import Conversation


def _make_mock_ollama_adapter(endpoint: str) -> OllamaAdapter:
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
            if body.get("stream"):
                ndjson = (
                    json.dumps({"message": {"content": "Stream "}, "done": False})
                    + "\n"
                    + json.dumps(
                        {
                            "message": {"content": "OK"},
                            "done": True,
                            "done_reason": "stop",
                            "prompt_eval_count": 4,
                            "eval_count": 2,
                        }
                    )
                    + "\n"
                )
                return httpx.Response(200, text=ndjson)
            return httpx.Response(
                200,
                json={
                    "message": {"role": "assistant", "content": "Mocked Ollama reply"},
                    "done": True,
                    "done_reason": "stop",
                    "prompt_eval_count": 8,
                    "eval_count": 3,
                },
            )
        return httpx.Response(404)

    client = httpx.AsyncClient(
        base_url=endpoint,
        transport=httpx.MockTransport(handler),
    )
    return OllamaAdapter(endpoint=endpoint, client=client)


def _build_api_client(tmp_path: Path) -> TestClient:
    db_file = tmp_path / "phase2_api.db"
    settings = Settings(
        environment="test",
        dev_model_profile="dev-minimal",
        database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}",
        redis_url="redis://:invalid@127.0.0.1:63999/0",
        rate_limit_backend="memory",
        object_store_backend="local",
        local_storage_path=str(tmp_path / "obj"),
        ollama_base_url="http://127.0.0.1:11434",
        jwt_secret_key="unit-test-secret-key-minimum-length-64-characters-long-00002",
        admin_bootstrap_token="unit-test-bootstrap-token-minimum-32-chars",
    )
    app = create_app(settings)
    app.state.adapter_manager.register("ollama", _make_mock_ollama_adapter)

    async def _init() -> None:
        async with app.state.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    asyncio.run(_init())
    return TestClient(app)


def test_models_rbac_endpoint_hiding_and_chat_completions_stream(tmp_path: Path) -> None:
    with _build_api_client(tmp_path) as client:
        # Unauthenticated rejected
        assert client.get("/api/v1/models").status_code == 401

        # User 1 = bootstrapped admin, User 2 = regular user
        r1 = client.post(
            "/api/v1/auth/bootstrap-admin",
            headers={"X-Bootstrap-Token": "unit-test-bootstrap-token-minimum-32-chars"},
            json={"email": "admin2@example.com", "password": "StrongPassword123!"},
        )
        assert r1.status_code == 201
        admin_headers = {"Authorization": f"Bearer {r1.json()['access_token']}"}

        r2 = client.post(
            "/api/v1/auth/register",
            json={"email": "user2@example.com", "password": "StrongPassword123!"},
        )
        assert r2.status_code == 201
        user_headers = {"Authorization": f"Bearer {r2.json()['access_token']}"}
        user2_id = r2.json()["user_id"]

        # Non-admin cannot register/update/delete models
        register_payload = {
            "model_id": "custom-text",
            "name": "Custom Text",
            "description": "Custom",
            "provider": "ollama",
            "runtime": "ollama",
            "model_name": "qwen2.5:0.5b",
            "endpoint": "http://127.0.0.1:11434",
            "modalities": {"input": ["text"], "output": ["text"]},
            "capabilities": ["text", "chat", "streaming"],
            "estimated_size_gb": 0.37,
            "estimated_vram_gb": 0.9,
            "quantization": "Q4_K_M",
            "gpu_assignment": {
                "device_ids": [0],
                "tensor_parallel_size": 1,
                "nvlink_required": False,
                "max_vram_gb": 8.0,
            },
        }
        assert (
            client.post(
                "/api/v1/models", headers=user_headers, json=register_payload
            ).status_code
            == 403
        )

        # Admin registers model + runs /models/health
        reg_ok = client.post(
            "/api/v1/models", headers=admin_headers, json=register_payload
        )
        assert reg_ok.status_code == 201
        assert "endpoint" not in reg_ok.json()

        health = client.get("/api/v1/models/health", headers=user_headers)
        assert health.status_code == 200
        assert health.json()["runtimes"][0]["healthy"] is True

        # List & get hide raw internal endpoint
        listed = client.get("/api/v1/models", headers=user_headers)
        assert listed.status_code == 200
        assert all("endpoint" not in m for m in listed.json())

        # Chat completion (explicit model)
        chat_res = client.post(
            "/api/v1/chat/completions",
            headers=user_headers,
            json={
                "model": "nira-general",
                "messages": [{"role": "user", "content": "Hello"}],
            },
        )
        assert chat_res.status_code == 200, chat_res.text
        chat_body = chat_res.json()
        assert chat_body["choices"][0]["message"]["content"] == "Mocked Ollama reply"
        assert chat_body["nira"]["model_id"] == "nira-general"
        assert chat_body["nira"]["selection_mode"] == "explicit"

        # Chat completion (nira-auto)
        auto_res = client.post(
            "/api/v1/chat/completions",
            headers=user_headers,
            json={
                "model": "nira-auto",
                "messages": [{"role": "user", "content": "Hi auto"}],
            },
        )
        assert auto_res.status_code == 200
        assert auto_res.json()["nira"]["selection_mode"] == "auto"

        # SSE stream via /api/v1/chat/stream
        with client.stream(
            "POST",
            "/api/v1/chat/stream",
            headers=user_headers,
            json={
                "model": "nira-general",
                "messages": [{"role": "user", "content": "Stream"}],
            },
        ) as stream_resp:
            assert stream_resp.status_code == 200
            raw_sse = "".join(stream_resp.iter_text())
            assert "Stream " in raw_sse
            assert "data: [DONE]" in raw_sse

        # Non-existent model -> 404
        missing = client.post(
            "/api/v1/chat/completions",
            headers=user_headers,
            json={
                "model": "does-not-exist",
                "messages": [{"role": "user", "content": "Hi"}],
            },
        )
        assert missing.status_code == 404

        # Incompatible capability (vision on text-only model) -> 422
        incompat = client.post(
            "/api/v1/chat/completions",
            headers=user_headers,
            json={
                "model": "nira-general",
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": "What is this?"},
                            {
                                "type": "image_url",
                                "image_url": {"url": "data:image/png;base64,AA=="},
                            },
                        ],
                    }
                ],
            },
        )
        assert incompat.status_code == 422

        # Token limit exceeding context_window -> 422
        too_many_tokens = client.post(
            "/api/v1/chat/completions",
            headers=user_headers,
            json={
                "model": "nira-general",
                "max_tokens": 99999,
                "messages": [{"role": "user", "content": "Hi"}],
            },
        )
        assert too_many_tokens.status_code == 422

        # Conversation isolation: user2 cannot post into admin's conversation
        import uuid

        conv_id = uuid.uuid4()

        async def _seed_admin_conv() -> None:
            async with client.app.state.session_factory() as db:
                db.add(
                    Conversation(
                        id=conv_id,
                        user_id=uuid.UUID(r1.json()["user_id"]),
                        title="Admin Private",
                    )
                )
                await db.commit()

        asyncio.run(_seed_admin_conv())
        assert user2_id != r1.json()["user_id"]
        isolated = client.post(
            "/api/v1/chat/completions",
            headers=user_headers,
            json={
                "model": "nira-general",
                "conversation_id": str(conv_id),
                "messages": [{"role": "user", "content": "Peek"}],
            },
        )
        assert isolated.status_code == 404

        # Disable custom-text -> 403 when invoked
        dis = client.delete("/api/v1/models/custom-text", headers=admin_headers)
        assert dis.status_code == 200
        assert dis.json()["action"] == "disabled"
        disabled_call = client.post(
            "/api/v1/chat/completions",
            headers=user_headers,
            json={
                "model": "custom-text",
                "messages": [{"role": "user", "content": "Hi"}],
            },
        )
        assert disabled_call.status_code == 403
