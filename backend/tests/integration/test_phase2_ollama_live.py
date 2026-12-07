import os
import uuid

import pytest
from fastapi.testclient import TestClient

from app.config.settings import Settings
from app.inference.errors import ModelNotFoundInRuntimeError
from app.inference.ollama_adapter import OllamaAdapter
from app.inference.schemas import ChatMessage, GenerationRequest
from app.main import create_app


def _ollama_live_enabled() -> bool:
    return os.getenv("RUN_OLLAMA_TESTS") == "1"


@pytest.mark.skipif(
    not _ollama_live_enabled(),
    reason="Set RUN_OLLAMA_TESTS=1 to run live tests against local Ollama (qwen2.5:0.5b)",
)
async def test_ollama_adapter_live_tiny_model() -> None:
    adapter = OllamaAdapter("http://127.0.0.1:11434")
    try:
        health = await adapter.health_check()
        assert health.healthy is True
        assert health.source == "measured"
        assert "qwen2.5:0.5b" in health.available_models

        models = await adapter.list_models()
        assert any(m.runtime_model_id == "qwen2.5:0.5b" for m in models)

        info = await adapter.get_model_info("qwen2.5:0.5b")
        assert info.capabilities_source == "measured"
        assert info.capabilities.chat is True
        assert info.capabilities.vision is False

        res = await adapter.chat(
            GenerationRequest(
                model="qwen2.5:0.5b",
                messages=[ChatMessage(role="user", content="Reply with one word: OK")],
                temperature=0.0,
                max_tokens=12,
                keep_alive="1m",
            )
        )
        assert len(res.content.strip()) > 0
        assert res.metrics.total_latency_ms.source == "measured"
        assert res.metrics.usage.source == "measured"

        chunks = [
            c
            async for c in adapter.chat_stream(
                GenerationRequest(
                    model="qwen2.5:0.5b",
                    messages=[ChatMessage(role="user", content="Count: 1, 2")],
                    temperature=0.0,
                    max_tokens=16,
                    keep_alive="1m",
                )
            )
        ]
        assert any(c.delta for c in chunks)
        assert chunks[-1].done is True
        assert chunks[-1].metrics is not None
        assert chunks[-1].metrics.ttft_ms.source == "measured"

        with pytest.raises(ModelNotFoundInRuntimeError):
            await adapter.chat(
                GenerationRequest(
                    model="nonexistent-nira-model:0.0b",
                    messages=[ChatMessage(role="user", content="hi")],
                )
            )
    finally:
        await adapter.close()


@pytest.mark.skipif(
    not _ollama_live_enabled(),
    reason="Set RUN_OLLAMA_TESTS=1 to run live API tests against Postgres + Redis + Ollama",
)
def test_phase2_api_live_chat_and_stream_with_postgres_and_ollama() -> None:
    settings = Settings(
        environment="development",
        dev_model_profile="dev-minimal",
        rate_limit_backend="redis",
    )
    app = create_app(settings)

    with TestClient(app) as client:
        email = f"phase2-{uuid.uuid4().hex[:8]}@example.com"
        reg = client.post(
            "/api/v1/auth/register",
            json={"email": email, "password": "LivePhase2Password123!"},
        )
        assert reg.status_code == 201, reg.text
        headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}

        # Probe /models/health against real local Ollama
        health = client.get("/api/v1/models/health", headers=headers)
        assert health.status_code == 200, health.text
        assert health.json()["runtimes"][0]["healthy"] is True

        # Live explicit chat completion via nira-general (qwen2.5:0.5b)
        chat = client.post(
            "/api/v1/chat/completions",
            headers=headers,
            json={
                "model": "nira-general",
                "messages": [{"role": "user", "content": "Say hello in three words."}],
                "max_tokens": 24,
                "temperature": 0.0,
            },
        )
        assert chat.status_code == 200, chat.text
        chat_data = chat.json()
        assert len(chat_data["choices"][0]["message"]["content"].strip()) > 0
        assert chat_data["nira"]["model_id"] == "nira-general"
        assert chat_data["nira"]["runtime"] == "ollama"

        # Live SSE stream via /api/v1/chat/stream
        with client.stream(
            "POST",
            "/api/v1/chat/stream",
            headers=headers,
            json={
                "model": "nira-general",
                "messages": [{"role": "user", "content": "Say hi."}],
                "max_tokens": 16,
                "temperature": 0.0,
            },
        ) as resp:
            assert resp.status_code == 200
            sse_text = "".join(resp.iter_text())
            assert "chat.completion.chunk" in sse_text
            assert "data: [DONE]" in sse_text
