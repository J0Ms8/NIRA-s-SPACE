import json

import httpx
import pytest

from client import (
    AuthCredentials,
    ConsoleApiError,
    NiraConsoleClient,
    RouterPendingError,
    is_localhost_url,
)


def test_localhost_guard() -> None:
    assert is_localhost_url("http://127.0.0.1:8000") is True
    assert is_localhost_url("http://localhost:8000") is True
    assert is_localhost_url("https://prod.nira.example.com") is False


def test_client_models_router_detection_and_model_switching() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/system/health":
            return httpx.Response(200, json={"status": "healthy", "environment": "development"})
        if request.url.path == "/api/v1/openapi.json":
            return httpx.Response(200, json={"paths": {"/api/v1/chat/completions": {}}})
        if request.url.path == "/api/v1/models":
            return httpx.Response(
                200,
                json=[
                    {"model_id": "nira-general", "model_name": "qwen2.5:0.5b", "runtime": "ollama"},
                    {"model_id": "nira-prime", "model_name": "granite4:350m", "runtime": "ollama"},
                ],
            )
        if request.url.path == "/api/v1/chat/completions":
            body = json.loads(request.content.decode("utf-8"))
            req_model = body["model"]
            runtime_map = {
                "nira-general": "qwen2.5:0.5b",
                "nira-prime": "granite4:350m",
            }
            return httpx.Response(
                200,
                headers={"X-Request-ID": f"req-{req_model}"},
                json={
                    "id": "cmpl-1",
                    "model": req_model,
                    "choices": [{"message": {"content": f"Reply from {req_model}"}}],
                    "usage": {"prompt_tokens": 5, "completion_tokens": 4, "total_tokens": 9},
                    "nira": {
                        "model_id": req_model,
                        "runtime": "ollama",
                        "runtime_model_id": runtime_map[req_model],
                        "selection_mode": "explicit",
                        "metrics": {
                            "total_latency_ms": {"value": 42.5, "unit": "ms", "source": "measured"},
                            "ttft_ms": {"value": 42.5, "unit": "ms", "source": "measured"},
                            "usage": {
                                "prompt_tokens": 5,
                                "completion_tokens": 4,
                                "total_tokens": 9,
                                "source": "measured",
                            },
                        },
                    },
                },
            )
        return httpx.Response(404)

    http_client = httpx.Client(
        base_url="http://127.0.0.1:8000", transport=httpx.MockTransport(handler)
    )
    client = NiraConsoleClient("http://127.0.0.1:8000", client=http_client)
    auth = AuthCredentials(auth_type="jwt", secret="test-jwt")

    assert client.check_router_endpoint_available() is False
    with pytest.raises(RouterPendingError):
        client.preview_router(auth, {"prompt": "test"})

    models = client.list_models(auth)
    assert [m["model_id"] for m in models] == ["nira-general", "nira-prime"]

    rec1 = client.chat_completion(
        auth, model="nira-general", messages=[{"role": "user", "content": "hi"}]
    )
    rec2 = client.chat_completion(
        auth, model="nira-prime", messages=[{"role": "user", "content": "hi"}]
    )

    assert rec1.resolved_model_id == "nira-general"
    assert rec1.resolved_runtime_model_id == "qwen2.5:0.5b"
    assert rec2.resolved_model_id == "nira-prime"
    assert rec2.resolved_runtime_model_id == "granite4:350m"
    assert rec1.request_id == "req-nira-general"
    assert rec2.latency_ms.source == "measured"


def test_router_preview_and_auto_routing_metadata() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/openapi.json":
            return httpx.Response(200, json={"paths": {"/api/v1/router/preview": {}}})
        if request.url.path == "/api/v1/router/health":
            return httpx.Response(
                200,
                json={
                    "status": "healthy",
                    "decision_engine": "laya",
                    "model_loaded": True,
                    "checkpoint": "convaiinnovations/laya-multilingual",
                    "device": "cpu",
                    "reference_latency_ms": {"value": 38.4, "unit": "ms", "source": "measured"},
                    "init_time_ms": {"value": 920.0, "unit": "ms", "source": "measured"},
                    "fallback_available": True,
                    "fallback_order": ["laya", "deterministic", "llm_assisted"],
                    "experimental_mode": True,
                },
            )
        if request.url.path == "/api/v1/router/preview":
            return httpx.Response(
                200,
                json={
                    "intent": "math_reasoning",
                    "task_type": "reasoning",
                    "modality": ["text"],
                    "complexity": "medium",
                    "required_capabilities": ["chat"],
                    "selected_model": "nira-general",
                    "runtime": "ollama",
                    "execution_supported": True,
                    "laya_decisions": {
                        "checkpoint": "convaiinnovations/laya-multilingual",
                        "choices": {"domain": {"choice": "reasoning", "top1_prob": 0.88}},
                    },
                    "policy_outcome": {"outcome": "accepted", "selected_route": "reasoning"},
                },
            )
        if request.url.path == "/api/v1/chat/stream":
            ev_start = {
                "event": "start",
                "nira": {
                    "model_id": "nira-general",
                    "runtime": "ollama",
                    "runtime_model_id": "qwen2.5:0.5b",
                    "selection_mode": "auto",
                    "routing": {"intent": "math_reasoning", "selected_model": "nira-general"},
                },
            }
            ev_d = {
                "id": "1",
                "choices": [{"delta": {"content": "42"}}],
                "nira": {"model_id": "nira-general", "runtime": "ollama", "done": True},
            }
            sse = f"data: {json.dumps(ev_start)}\n\ndata: {json.dumps(ev_d)}\n\ndata: [DONE]\n\n"
            return httpx.Response(200, headers={"X-Request-ID": "req-auto-1"}, text=sse)
        return httpx.Response(404)

    http_client = httpx.Client(
        base_url="http://127.0.0.1:8000", transport=httpx.MockTransport(handler)
    )
    client = NiraConsoleClient("http://127.0.0.1:8000", client=http_client)
    auth = AuthCredentials(auth_type="jwt", secret="test-jwt")

    assert client.check_router_endpoint_available() is True
    rh = client.get_router_health(auth)
    assert rh["checkpoint"] == "convaiinnovations/laya-multilingual"
    assert rh["device"] == "cpu"
    dec = client.preview_router(auth, {"message": "Resuelve esta integral"})
    assert dec["intent"] == "math_reasoning"
    assert dec["selected_model"] == "nira-general"
    assert dec["policy_outcome"]["outcome"] == "accepted"

    updates = list(
        client.stream_chat(
            auth,
            model="nira-auto",
            messages=[{"role": "user", "content": "Resuelve esta integral"}],
        )
    )
    last = updates[-1]
    assert last.record.resolved_model_id == "nira-general"
    assert last.record.resolved_runtime_model_id == "qwen2.5:0.5b"
    assert last.record.routing_decision is not None
    assert last.record.routing_decision["intent"] == "math_reasoning"


def test_stream_chat_and_connection_error_handling() -> None:
    def stream_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/chat/stream":
            ev_start = {
                "event": "start",
                "nira": {
                    "model_id": "nira-general",
                    "runtime": "ollama",
                    "selection_mode": "explicit",
                },
            }
            ev_d1 = {
                "id": "1",
                "choices": [{"delta": {"content": "Hi "}}],
                "nira": {"model_id": "nira-general", "runtime": "ollama", "done": False},
            }
            ev_d2 = {
                "id": "1",
                "choices": [{"delta": {"content": "NIRA"}}],
                "nira": {
                    "model_id": "nira-general",
                    "runtime": "ollama",
                    "done": True,
                    "metrics": {
                        "total_latency_ms": {"value": 50.0, "unit": "ms", "source": "measured"},
                        "ttft_ms": {"value": 15.0, "unit": "ms", "source": "measured"},
                        "usage": {
                            "prompt_tokens": 3,
                            "completion_tokens": 2,
                            "total_tokens": 5,
                            "source": "measured",
                        },
                    },
                },
            }
            sse = (
                f"data: {json.dumps(ev_start)}\n\n"
                f"data: {json.dumps(ev_d1)}\n\n"
                f"data: {json.dumps(ev_d2)}\n\n"
                "data: [DONE]\n\n"
            )
            return httpx.Response(200, headers={"X-Request-ID": "req-stream-1"}, text=sse)
        return httpx.Response(404)

    http_client = httpx.Client(
        base_url="http://127.0.0.1:8000", transport=httpx.MockTransport(stream_handler)
    )
    client = NiraConsoleClient("http://127.0.0.1:8000", client=http_client)
    auth = AuthCredentials(auth_type="api_key", secret="nira_sk_test")

    updates = list(
        client.stream_chat(auth, model="nira-general", messages=[{"role": "user", "content": "hi"}])
    )
    assert updates[-1].stage == "complete"
    assert updates[-1].accumulated_text == "Hi NIRA"
    assert updates[-1].record.request_id == "req-stream-1"
    assert updates[-1].record.resolved_model_id == "nira-general"
    assert updates[-1].record.total_tokens.value == 5

    def offline_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    offline = NiraConsoleClient(
        "http://127.0.0.1:8000",
        client=httpx.Client(
            base_url="http://127.0.0.1:8000",
            transport=httpx.MockTransport(offline_handler),
        ),
    )
    with pytest.raises(ConsoleApiError, match="Backend unreachable"):
        offline.get_system_health()
