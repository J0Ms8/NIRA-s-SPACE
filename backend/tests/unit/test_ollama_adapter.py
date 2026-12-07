import json

import httpx
import pytest

from app.inference.errors import (
    InferenceTimeoutError,
    ModelNotFoundInRuntimeError,
    RuntimeUnavailableError,
)
from app.inference.ollama_adapter import OllamaAdapter
from app.inference.schemas import ChatMessage, GenerationRequest


def _make_ollama_client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        base_url="http://mock-ollama:11434",
        transport=httpx.MockTransport(handler),
    )


async def test_ollama_health_list_and_show_capabilities() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            return httpx.Response(
                200,
                json={
                    "models": [
                        {
                            "name": "qwen2.5:0.5b",
                            "size": 397821319,
                            "details": {
                                "family": "qwen2",
                                "families": ["qwen2"],
                                "parameter_size": "494.03M",
                                "quantization_level": "Q4_K_M",
                            },
                        }
                    ]
                },
            )
        if request.url.path == "/api/ps":
            return httpx.Response(200, json={"models": [{"name": "qwen2.5:0.5b"}]})
        if request.url.path == "/api/show":
            return httpx.Response(
                200,
                json={
                    "capabilities": ["completion", "tools"],
                    "details": {
                        "family": "qwen2",
                        "families": ["qwen2"],
                        "parameter_size": "494.03M",
                        "quantization_level": "Q4_K_M",
                    },
                    "model_info": {"qwen2.context_length": 32768},
                },
            )
        return httpx.Response(404)

    adapter = OllamaAdapter("http://mock-ollama:11434", client=_make_ollama_client(handler))
    caps = adapter.get_capabilities()
    assert caps.supports_keep_alive is True
    assert caps.supports_continuous_batching is False

    health = await adapter.health_check()
    assert health.healthy is True
    assert health.source == "measured"
    assert "qwen2.5:0.5b" in health.available_models
    assert "qwen2.5:0.5b" in health.active_models

    models = await adapter.list_models()
    assert len(models) == 1
    assert models[0].loaded_in_memory is True

    info = await adapter.get_model_info("qwen2.5:0.5b")
    assert info.capabilities_source == "measured"
    assert info.capabilities.tool_calling is True
    assert info.capabilities.vision is False
    assert info.context_window == 32768


async def test_ollama_chat_generate_and_streaming_keep_alive() -> None:
    captured_payloads: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        captured_payloads.append(body)
        if request.url.path == "/api/generate" and not body["stream"]:
            return httpx.Response(
                200,
                json={
                    "response": "4",
                    "done": True,
                    "done_reason": "stop",
                    "prompt_eval_count": 5,
                    "eval_count": 2,
                },
            )
        if request.url.path == "/api/chat" and not body["stream"]:
            return httpx.Response(
                200,
                json={
                    "message": {"role": "assistant", "content": "Hello from Ollama"},
                    "done": True,
                    "done_reason": "stop",
                    "prompt_eval_count": 10,
                    "eval_count": 4,
                },
            )
        if request.url.path == "/api/chat" and body["stream"]:
            ndjson = (
                json.dumps({"message": {"content": "Hel"}, "done": False})
                + "\n"
                + json.dumps(
                    {
                        "message": {"content": "lo"},
                        "done": True,
                        "done_reason": "stop",
                        "prompt_eval_count": 6,
                        "eval_count": 2,
                    }
                )
                + "\n"
            )
            return httpx.Response(200, text=ndjson)
        return httpx.Response(404)

    adapter = OllamaAdapter("http://mock-ollama:11434", client=_make_ollama_client(handler))
    gen = await adapter.generate(
        GenerationRequest(
            model="qwen2.5:0.5b",
            prompt="2+2?",
            keep_alive="5m",
            temperature=0.1,
            max_tokens=16,
        )
    )
    assert gen.content == "4"
    assert gen.metrics.usage.total_tokens == 7
    assert captured_payloads[0]["keep_alive"] == "5m"
    assert captured_payloads[0]["options"]["num_predict"] == 16

    chat_res = await adapter.chat(
        GenerationRequest(
            model="qwen2.5:0.5b",
            messages=[ChatMessage(role="user", content="Hi")],
        )
    )
    assert chat_res.content == "Hello from Ollama"

    chunks = [
        c
        async for c in adapter.chat_stream(
            GenerationRequest(
                model="qwen2.5:0.5b",
                messages=[ChatMessage(role="user", content="Hi")],
            )
        )
    ]
    assert "".join(c.delta for c in chunks) == "Hello"
    assert chunks[-1].done is True
    assert chunks[-1].metrics is not None
    assert chunks[-1].metrics.ttft_ms.source == "measured"


async def test_ollama_error_handling_stopped_missing_and_timeout() -> None:
    def err_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/chat":
            return httpx.Response(404, json={"error": "model 'missing:latest' not found"})
        raise httpx.ConnectError("connection refused", request=request)

    adapter = OllamaAdapter("http://mock-ollama:11434", client=_make_ollama_client(err_handler))
    health = await adapter.health_check()
    assert health.healthy is False
    assert health.status == "unavailable"

    with pytest.raises(ModelNotFoundInRuntimeError):
        await adapter.chat(
            GenerationRequest(
                model="missing:latest",
                messages=[ChatMessage(role="user", content="test")],
            )
        )

    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    timeout_adapter = OllamaAdapter(
        "http://mock-ollama:11434", client=_make_ollama_client(timeout_handler)
    )
    with pytest.raises(InferenceTimeoutError):
        await timeout_adapter.chat(
            GenerationRequest(
                model="qwen2.5:0.5b",
                messages=[ChatMessage(role="user", content="test")],
                timeout_seconds=1.0,
            )
        )

    def conn_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline", request=request)

    offline_adapter = OllamaAdapter(
        "http://mock-ollama:11434", client=_make_ollama_client(conn_handler)
    )
    with pytest.raises(RuntimeUnavailableError):
        await offline_adapter.list_models()
