import json

import httpx
import pytest

from app.inference.errors import (
    InferenceTimeoutError,
    InvalidInferenceRequestError,
    ModelNotFoundInRuntimeError,
    RuntimeUnavailableError,
)
from app.inference.schemas import ChatMessage, GenerationRequest
from app.inference.vllm_adapter import VLLMAdapter


def _make_vllm_client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        base_url="http://mock-vllm:8000",
        transport=httpx.MockTransport(handler),
    )


def test_vllm_endpoint_validation_and_capabilities() -> None:
    with pytest.raises(ValueError):
        VLLMAdapter("not-a-valid-url")

    adapter = VLLMAdapter("http://vllm-prime-tp2:8000/v1")
    assert adapter.endpoint == "http://vllm-prime-tp2:8000"
    caps = adapter.get_capabilities()
    assert caps.supports_continuous_batching is True
    assert caps.supports_tensor_parallelism is True
    assert caps.supports_kv_cache_metrics is True
    assert caps.supports_keep_alive is False


async def test_vllm_health_list_chat_and_sse_streaming() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health":
            return httpx.Response(200)
        if request.url.path == "/v1/models":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"id": "Qwen/Qwen2.5-72B-Instruct", "max_model_len": 65536}
                    ]
                },
            )
        if request.url.path == "/v1/chat/completions":
            body = json.loads(request.content.decode("utf-8"))
            if not body.get("stream"):
                return httpx.Response(
                    200,
                    json={
                        "id": "cmpl-1",
                        "model": body["model"],
                        "choices": [
                            {
                                "index": 0,
                                "message": {"role": "assistant", "content": "H200 ready"},
                                "finish_reason": "stop",
                            }
                        ],
                        "usage": {
                            "prompt_tokens": 12,
                            "completion_tokens": 3,
                            "total_tokens": 15,
                        },
                    },
                )
            chunk1 = {
                "id": "cmpl-2",
                "choices": [{"index": 0, "delta": {"content": "Hi "}, "finish_reason": None}],
            }
            chunk2 = {
                "id": "cmpl-2",
                "choices": [
                    {"index": 0, "delta": {"content": "vLLM"}, "finish_reason": "stop"}
                ],
                "usage": {"prompt_tokens": 4, "completion_tokens": 2, "total_tokens": 6},
            }
            sse = f"data: {json.dumps(chunk1)}\n\ndata: {json.dumps(chunk2)}\n\ndata: [DONE]\n\n"
            return httpx.Response(200, text=sse)
        return httpx.Response(404)

    adapter = VLLMAdapter("http://mock-vllm:8000", client=_make_vllm_client(handler))
    health = await adapter.health_check()
    assert health.healthy is True
    assert "Qwen/Qwen2.5-72B-Instruct" in health.available_models

    info = await adapter.get_model_info("Qwen/Qwen2.5-72B-Instruct")
    assert info.context_window == 65536
    assert info.capabilities_source == "estimated"

    chat = await adapter.chat(
        GenerationRequest(
            model="Qwen/Qwen2.5-72B-Instruct",
            messages=[ChatMessage(role="user", content="Ping")],
        )
    )
    assert chat.content == "H200 ready"
    assert chat.metrics.usage.total_tokens == 15

    chunks = [
        c
        async for c in adapter.chat_stream(
            GenerationRequest(
                model="Qwen/Qwen2.5-72B-Instruct",
                messages=[ChatMessage(role="user", content="Ping")],
            )
        )
    ]
    assert "".join(c.delta for c in chunks) == "Hi vLLM"
    assert chunks[-1].done is True
    assert chunks[-1].metrics is not None
    assert chunks[-1].metrics.usage.total_tokens == 6


async def test_vllm_http_errors_and_timeouts() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/completions":
            return httpx.Response(404, json={"error": "model not found"})
        if request.url.path == "/v1/chat/completions":
            body = json.loads(request.content.decode("utf-8"))
            if body["model"] == "bad-param":
                return httpx.Response(400, json={"error": "invalid max_tokens"})
            return httpx.Response(503, json={"error": "engine overloaded"})
        return httpx.Response(500)

    adapter = VLLMAdapter("http://mock-vllm:8000", client=_make_vllm_client(handler))

    with pytest.raises(ModelNotFoundInRuntimeError):
        await adapter.generate(GenerationRequest(model="nope", prompt="hello"))

    with pytest.raises(InvalidInferenceRequestError):
        await adapter.chat(
            GenerationRequest(
                model="bad-param", messages=[ChatMessage(role="user", content="hi")]
            )
        )

    with pytest.raises(RuntimeUnavailableError):
        await adapter.chat(
            GenerationRequest(
                model="busy", messages=[ChatMessage(role="user", content="hi")]
            )
        )

    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("vllm timeout", request=request)

    t_adapter = VLLMAdapter("http://mock-vllm:8000", client=_make_vllm_client(timeout_handler))
    with pytest.raises(InferenceTimeoutError):
        await t_adapter.chat(
            GenerationRequest(
                model="m",
                messages=[ChatMessage(role="user", content="hi")],
                timeout_seconds=1.0,
            )
        )
