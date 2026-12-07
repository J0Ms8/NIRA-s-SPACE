import os

import pytest

from app.inference.errors import ModelNotFoundInRuntimeError
from app.inference.schemas import ChatMessage, GenerationRequest
from app.inference.vllm_adapter import VLLMAdapter


def _vllm_live_enabled() -> bool:
    return os.getenv("RUN_VLLM_TESTS") == "1" and bool(os.getenv("VLLM_TEST_ENDPOINT"))


@pytest.mark.skipif(
    not _vllm_live_enabled(),
    reason="Set RUN_VLLM_TESTS=1 and VLLM_TEST_ENDPOINT=<url> against a live vLLM server",
)
async def test_vllm_adapter_live_server() -> None:
    endpoint = os.environ["VLLM_TEST_ENDPOINT"]
    api_key = os.getenv("VLLM_API_KEY") or None
    requested_model = os.getenv("VLLM_TEST_MODEL")

    adapter = VLLMAdapter(endpoint=endpoint, api_key=api_key, default_timeout=60.0)
    try:
        health = await adapter.health_check()
        assert health.healthy is True, health.detail
        assert health.source == "measured"
        assert len(health.available_models) >= 1

        models = await adapter.list_models()
        assert len(models) >= 1
        target_model = requested_model or models[0].runtime_model_id

        info = await adapter.get_model_info(target_model)
        assert info.runtime == "vllm"
        assert info.runtime_model_id == target_model

        res = await adapter.chat(
            GenerationRequest(
                model=target_model,
                messages=[ChatMessage(role="user", content="Reply with one word: OK")],
                temperature=0.0,
                max_tokens=16,
                timeout_seconds=30.0,
            )
        )
        assert len(res.content.strip()) > 0
        assert res.metrics.total_latency_ms.source == "measured"
        assert res.metrics.usage.source == "measured"

        chunks = [
            chunk
            async for chunk in adapter.chat_stream(
                GenerationRequest(
                    model=target_model,
                    messages=[ChatMessage(role="user", content="Count: 1, 2")],
                    temperature=0.0,
                    max_tokens=20,
                    timeout_seconds=30.0,
                )
            )
        ]
        assert any(c.delta for c in chunks)
        assert chunks[-1].done is True
        assert chunks[-1].metrics is not None
        assert chunks[-1].metrics.ttft_ms.source == "measured"

        # Cancellation mid-stream closes HTTP stream cleanly without raising
        stream = adapter.chat_stream(
            GenerationRequest(
                model=target_model,
                messages=[ChatMessage(role="user", content="Write numbers 1 to 100")],
                temperature=0.0,
                max_tokens=64,
                timeout_seconds=30.0,
            )
        )
        first = await anext(stream)
        assert first is not None
        await stream.aclose()

        with pytest.raises(ModelNotFoundInRuntimeError):
            await adapter.chat(
                GenerationRequest(
                    model="nonexistent-nira-h200-model",
                    messages=[ChatMessage(role="user", content="hi")],
                    timeout_seconds=15.0,
                )
            )
    finally:
        await adapter.close()
