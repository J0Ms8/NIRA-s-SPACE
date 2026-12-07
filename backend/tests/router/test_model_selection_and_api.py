import asyncio
import json
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from app.config.settings import Settings
from app.inference.ollama_adapter import OllamaAdapter
from app.main import create_app
from app.storage.db import Base


def _build_router_api_client(tmp_path: Path, *, ollama_online: bool = True) -> TestClient:
    db_file = tmp_path / "router_api.db"
    settings = Settings(
        environment="test",
        dev_model_profile="dev-standard",
        database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}",
        redis_url="redis://:invalid@127.0.0.1:63999/0",
        rate_limit_backend="memory",
        object_store_backend="local",
        local_storage_path=str(tmp_path / "obj"),
        ollama_base_url="http://127.0.0.1:11434",
        jwt_secret_key="unit-test-secret-key-minimum-length-64-characters-long-00003",
    )
    app = create_app(settings)

    def handler(request: httpx.Request) -> httpx.Response:
        if not ollama_online:
            raise httpx.ConnectError("ollama stopped", request=request)
        if request.url.path == "/api/tags":
            return httpx.Response(
                200,
                json={
                    "models": [
                        {"name": "granite4:7b-a1b-h", "details": {}},
                        {"name": "llama3.1:8b", "details": {}},
                        {"name": "deepseek-r1:7b", "details": {}},
                        # qwen2.5-coder:3b omitted to test fallback when code specialist missing
                    ]
                },
            )
        if request.url.path == "/api/ps":
            return httpx.Response(200, json={"models": []})
        if request.url.path == "/api/show":
            name = json.loads(request.content.decode("utf-8")).get("name", "")
            caps = (
                ["completion", "tools"]
                if name in ("granite4:7b-a1b-h", "llama3.1:8b")
                else ["completion"]
            )
            return httpx.Response(
                200,
                json={
                    "capabilities": caps,
                    "details": {"quantization_level": "Q4_K_M"},
                    "model_info": {"llama.context_length": 8192},
                },
            )
        if request.url.path == "/api/chat":
            body = json.loads(request.content.decode("utf-8"))
            if body.get("stream"):
                ndjson = (
                    json.dumps({"message": {"content": "Auto "}, "done": False})
                    + "\n"
                    + json.dumps({"message": {"content": "streamed"}, "done": True})
                    + "\n"
                )
                return httpx.Response(200, text=ndjson)
            return httpx.Response(
                200,
                json={
                    "message": {"role": "assistant", "content": f"Handled by {body['model']}"},
                    "done": True,
                    "prompt_eval_count": 10,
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


def test_router_endpoints_fallback_and_nira_auto_chat(tmp_path: Path) -> None:
    with _build_router_api_client(tmp_path, ollama_online=True) as client:
        reg = client.post(
            "/api/v1/auth/register",
            json={"email": "router-user@example.com", "password": "RouterPassword123!"},
        )
        assert reg.status_code == 201
        headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}

        # 1. /router/classify returns TaskAnalysis
        c_res = client.post(
            "/api/v1/router/classify",
            headers=headers,
            json={"message": "Explícame cómo funciona una transformada de Fourier"},
        )
        assert c_res.status_code == 200
        analysis = c_res.json()
        assert analysis["intent"] == "scientific_reasoning"
        assert analysis["requires_reasoning"] is True

        # 2. /router/resolve routes reasoning analysis to nira-reasoning (deepseek-r1:7b)
        r_res = client.post(
            "/api/v1/router/resolve",
            headers=headers,
            json={"analysis": analysis, "message_preview": "transformada de Fourier"},
        )
        assert r_res.status_code == 200
        assert r_res.json()["selected_model"] == "nira-reasoning"
        assert r_res.json()["execution_supported"] is True

        # 3. Greeting reserves agent model (nira-prime) and routes to nira-general
        p_chat = client.post(
            "/api/v1/router/preview",
            headers=headers,
            json={"message": "Hola, ¿cómo estás?"},
        )
        assert p_chat.status_code == 200
        assert p_chat.json()["selected_model"] == "nira-general"
        assert p_chat.json()["intent"] == "general_chat"

        # 4. Controlled fallback when specialist (nira-code) is unavailable in runtime
        p_code = client.post(
            "/api/v1/router/preview",
            headers=headers,
            json={"message": "Escribe una función en Python"},
        )
        assert p_code.status_code == 200
        code_dec = p_code.json()
        assert code_dec["intent"] == "code_generation"
        assert code_dec["execution_supported"] is True
        assert code_dec["fallback"]["occurred"] is True
        assert code_dec["fallback"]["original_model_id"] == "nira-code"
        assert code_dec["selected_model"] is not None

        # 5. Incompatible / missing multimodal engine returns execution_supported=False
        p_audio = client.post(
            "/api/v1/router/preview",
            headers=headers,
            json={"message": "Transcribe este audio"},
        )
        assert p_audio.status_code == 200
        assert p_audio.json()["execution_supported"] is False
        assert p_audio.json()["selected_model"] is None

        # 6. Chat completions with model="nira-auto" executes end-to-end & includes routing metadata
        auto_chat = client.post(
            "/api/v1/chat/completions",
            headers=headers,
            json={
                "model": "nira-auto",
                "messages": [{"role": "user", "content": "Resuelve esta integral"}],
            },
        )
        assert auto_chat.status_code == 200, auto_chat.text
        auto_body = auto_chat.json()
        assert auto_body["nira"]["selection_mode"] == "auto"
        assert auto_body["nira"]["model_id"] == "nira-reasoning"
        assert auto_body["nira"]["routing"]["intent"] == "math_reasoning"
        assert "deepseek-r1:7b" in auto_body["choices"][0]["message"]["content"]

        # 7. SSE streaming with model="nira-auto"
        with client.stream(
            "POST",
            "/api/v1/chat/stream",
            headers=headers,
            json={
                "model": "nira-auto",
                "messages": [{"role": "user", "content": "Hola, ¿cómo estás?"}],
            },
        ) as resp:
            assert resp.status_code == 200
            sse_text = "".join(resp.iter_text())
            assert '"selection_mode": "auto"' in sse_text
            assert '"routing":' in sse_text
            assert "data: [DONE]" in sse_text

        # 8. Incompatible auto request in /chat/completions returns HTTP 422 cleanly
        incompat_auto = client.post(
            "/api/v1/chat/completions",
            headers=headers,
            json={
                "model": "nira-auto",
                "messages": [{"role": "user", "content": "Resume este PDF"}],
            },
        )
        assert incompat_auto.status_code == 422

        # 9. Manual explicit model mode preserved
        manual = client.post(
            "/api/v1/chat/completions",
            headers=headers,
            json={
                "model": "nira-general",
                "messages": [{"role": "user", "content": "Hola"}],
            },
        )
        assert manual.status_code == 200
        assert manual.json()["nira"]["selection_mode"] == "explicit"
        assert manual.json()["nira"]["routing"] is None


def test_router_when_runtime_stopped(tmp_path: Path) -> None:
    with _build_router_api_client(tmp_path, ollama_online=False) as client:
        reg = client.post(
            "/api/v1/auth/register",
            json={"email": "offline-router@example.com", "password": "RouterPassword123!"},
        )
        headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}

        prev = client.post(
            "/api/v1/router/preview",
            headers=headers,
            json={"message": "Hola"},
        )
        assert prev.status_code == 200
        assert prev.json()["execution_supported"] is False
        assert prev.json()["selected_model"] is None

        chat = client.post(
            "/api/v1/chat/completions",
            headers=headers,
            json={
                "model": "nira-auto",
                "messages": [{"role": "user", "content": "Hola"}],
            },
        )
        assert chat.status_code == 503
