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


async def test_vllm_api_key_forwarding_auth_errors_and_registry_sync(
    tmp_path,
) -> None:
    from pathlib import Path

    from app.config.settings import Settings
    from app.core.registry.service import ModelRegistryService
    from app.inference.factory import AdapterManager
    from app.storage.db import Base, create_engine_and_sessionmaker

    seen_auth_headers: list[str | None] = []

    def auth_handler(request: httpx.Request) -> httpx.Response:
        seen_auth_headers.append(request.headers.get("Authorization"))
        if request.headers.get("Authorization") != "Bearer test-vllm-secret-123":
            return httpx.Response(401, json={"error": "unauthorized"})
        if request.url.path == "/health":
            return httpx.Response(200)
        if request.url.path == "/v1/models":
            return httpx.Response(
                200,
                json={"data": [{"id": "Qwen/Qwen2.5-72B-Instruct", "max_model_len": 16384}]},
            )
        if request.url.path == "/v1/chat/completions":
            chunk = {
                "id": "c1",
                "choices": [{"index": 0, "delta": {"content": "Hi"}, "finish_reason": None}],
            }
            done_chunk = {
                "id": "c1",
                "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
            }
            sse = (
                f"data: {json.dumps(chunk)}\n\n"
                f"data: {json.dumps(done_chunk)}\n\n"
                "data: [DONE]\n\n"
            )
            return httpx.Response(200, text=sse)
        return httpx.Response(404)

    # AdapterManager forwards vllm_api_key automatically
    mgr = AdapterManager(vllm_api_key="test-vllm-secret-123")
    real_created = mgr.get_adapter("vllm", "http://vllm-prime:8000/v1")
    assert isinstance(real_created, VLLMAdapter)
    assert real_created._client.headers.get("Authorization") == "Bearer test-vllm-secret-123"
    await mgr.close_all()

    # Unauthorized response fails health_check clearly
    unauth_adapter = VLLMAdapter(
        "http://mock-vllm:8000", client=_make_vllm_client(auth_handler)
    )
    bad_health = await unauth_adapter.health_check()
    assert bad_health.healthy is False
    assert "authentication failed" in bad_health.detail.lower()

    # Cancellation via aclose() mid-stream terminates cleanly without raising
    auth_client = httpx.AsyncClient(
        base_url="http://mock-vllm:8000",
        headers={"Authorization": "Bearer test-vllm-secret-123"},
        transport=httpx.MockTransport(auth_handler),
    )
    ok_adapter = VLLMAdapter(
        "http://mock-vllm:8000", api_key="test-vllm-secret-123", client=auth_client
    )
    stream = ok_adapter.chat_stream(
        GenerationRequest(
            model="Qwen/Qwen2.5-72B-Instruct",
            messages=[ChatMessage(role="user", content="Hello")],
        )
    )
    first_chunk = await anext(stream)
    assert first_chunk.delta == "Hi"
    await stream.aclose()

    # Registry seeds prod endpoints and syncs max_model_len from vLLM /v1/models
    db_file = Path(tmp_path) / "vllm_reg.db"
    settings = Settings(
        environment="production",
        database_url="postgresql+asyncpg://nira:prod_secret_123456@postgres:5432/nira_space",
        redis_url="redis://:prod_redis_secret_123456@redis:6379/0",
        minio_root_user="prod_minio_admin",
        minio_root_password="prod_minio_secret_123456",
        allowed_origins="https://nira.internal.local",
        jwt_secret_key="prod_jwt_secret_key_with_sufficient_entropy_64chars_0001",
        vllm_enabled=True,
        vllm_api_key="test-vllm-secret-123",
        vllm_prime_endpoint="http://vllm-prime:8000/v1",
        vllm_code_endpoint="http://vllm-code:8001/v1",
        vllm_vision_endpoint="http://vllm-vision:8002/v1",
    )
    engine, sf = create_engine_and_sessionmaker(f"sqlite+aiosqlite:///{db_file.as_posix()}")
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        reg_mgr = AdapterManager(vllm_api_key=settings.vllm_api_key)
        reg_mgr.register("vllm", lambda _ep: ok_adapter)
        registry = ModelRegistryService(adapter_manager=reg_mgr, settings=settings)
        async with sf() as db:
            await registry.seed_from_active_profile(db)
            await registry.check_health(db)
            prime = await registry.get_model(db, "nira-prime")
            assert prime.endpoint == "http://vllm-prime:8000/v1"
            assert prime.runtime_available is True
            assert prime.context_window == 16384  # synced down from 32768 to vLLM max_model_len
            # Re-seeding updates endpoint cleanly if config changes
            settings.vllm_prime_endpoint = "http://vllm-prime-v2:8000/v1"
            await registry.seed_from_active_profile(db)
            prime_updated = await registry.get_model(db, "nira-prime")
            assert prime_updated.endpoint == "http://vllm-prime-v2:8000/v1"
    finally:
        await engine.dispose()

