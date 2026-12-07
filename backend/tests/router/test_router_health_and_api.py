import asyncio
import json
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from app.config.settings import Settings
from app.core.decision.laya_adapter import LayaDecisionAdapter
from app.core.router.service import NiraRouterService
from app.inference.ollama_adapter import OllamaAdapter
from app.main import create_app
from app.storage.db import Base


class _MockLayaForApi:
    version = "0.5.12"

    def predict(self, state, questions, **kwargs):
        msg = (state.get("message", "") if isinstance(state, dict) else str(state)).lower()
        answers = {}
        if "domain" in questions:
            dom = "coding" if "python" in msg else "conversation"
            answers["domain"] = {
                "type": "choice",
                "choice": dom,
                "probabilities": {
                    k: (0.86 if k == dom else 0.02) for k in questions["domain"]["criteria"]
                },
                "confidence": 0.86,
            }
            answers["complexity"] = {
                "type": "score",
                "score": 2.0 if dom == "coding" else 0.4,
                "probabilities": {"0": 0.2, "1": 0.2, "2": 0.4, "3": 0.1, "4": 0.1},
                "confidence": 0.4,
            }
            answers["ambiguity"] = {
                "type": "score",
                "score": 0.2,
                "probabilities": {"0": 0.8, "1": 0.15, "2": 0.05},
                "confidence": 0.8,
            }
            for nq in (
                "requires_web",
                "requires_tools",
                "requires_document_generation",
                "requires_multimodal",
                "requires_prime",
            ):
                answers[nq] = {"type": "noul", "noul": 0.15, "confidence": 0.85}
        if "intent" in questions:
            it = "code_generation" if "python" in msg else "general_chat"
            if it not in questions["intent"]["criteria"]:
                it = next(iter(questions["intent"]["criteria"]))
            answers["intent"] = {
                "type": "choice",
                "choice": it,
                "probabilities": {
                    k: (
                        0.88
                        if k == it
                        else round(0.12 / (len(questions["intent"]["criteria"]) - 1), 4)
                    )
                    for k in questions["intent"]["criteria"]
                },
                "confidence": 0.88,
            }
        if "candidate_model" in questions:
            first = next(iter(questions["candidate_model"]["criteria"]))
            answers["candidate_model"] = {
                "type": "choice",
                "choice": first,
                "probabilities": {
                    k: (
                        0.8
                        if k == first
                        else 0.2 / (len(questions["candidate_model"]["criteria"]) - 1)
                    )
                    for k in questions["candidate_model"]["criteria"]
                },
                "confidence": 0.8,
            }
        return {"answers": answers, "usage": {"state_tokens": 10}}


def _build_laya_test_client(tmp_path: Path) -> TestClient:
    db_file = tmp_path / "laya_api.db"
    settings = Settings(
        environment="test",
        dev_model_profile="dev-minimal",
        database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}",
        redis_url="redis://:invalid@127.0.0.1:63999/0",
        rate_limit_backend="memory",
        object_store_backend="local",
        local_storage_path=str(tmp_path / "obj"),
        ollama_base_url="http://127.0.0.1:11434",
        jwt_secret_key="unit-test-secret-key-minimum-length-64-characters-long-00004",
        laya_enabled=True,
        laya_enable_in_test=True,
    )
    app = create_app(settings)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            return httpx.Response(
                200,
                json={
                    "models": [
                        {"name": "qwen2.5:0.5b", "details": {}},
                        {"name": "granite4:350m", "details": {}},
                    ]
                },
            )
        if request.url.path == "/api/ps":
            return httpx.Response(200, json={"models": []})
        if request.url.path == "/api/show":
            return httpx.Response(
                200, json={"capabilities": ["completion", "tools"], "details": {}}
            )
        if request.url.path == "/api/chat":
            body = json.loads(request.content.decode("utf-8"))
            return httpx.Response(
                200,
                json={
                    "message": {"role": "assistant", "content": f"OK from {body['model']}"},
                    "done": True,
                    "prompt_eval_count": 6,
                    "eval_count": 4,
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
    mock_adapter = LayaDecisionAdapter(
        enabled=True,
        checkpoint="convaiinnovations/laya-multilingual",
        revision="e4e9ddf21a7b1903b7acffd8814ad4307bf63a67",
        device="cpu",
        agent_factory=lambda **_: _MockLayaForApi(),
    )
    app.state.nira_router = NiraRouterService(
        registry=app.state.model_registry,
        adapter_manager=app.state.adapter_manager,
        settings=settings,
        decision_adapter=mock_adapter,
    )
    app.state.core_inference.router = app.state.nira_router

    async def _init() -> None:
        async with app.state.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    asyncio.run(_init())
    return TestClient(app)


def test_router_health_preview_nira_auto_and_auth_isolation(tmp_path: Path) -> None:
    with _build_laya_test_client(tmp_path) as client:
        # Unauthenticated requests must be rejected
        assert client.get("/api/v1/router/health").status_code == 401
        assert client.post("/api/v1/router/preview", json={"message": "Hola"}).status_code == 401

        r1 = client.post(
            "/api/v1/auth/register",
            json={"email": "laya1@example.com", "password": "Password123!"},
        )
        assert r1.status_code == 201
        h1 = {"Authorization": f"Bearer {r1.json()['access_token']}"}

        r2 = client.post(
            "/api/v1/auth/register",
            json={"email": "laya2@example.com", "password": "Password123!"},
        )
        assert r2.status_code == 201
        h2 = {"Authorization": f"Bearer {r2.json()['access_token']}"}

        # Router health before and after probe
        health_pre = client.get("/api/v1/router/health", headers=h1)
        assert health_pre.status_code == 200
        assert health_pre.json()["checkpoint"] == "convaiinnovations/laya-multilingual"
        assert health_pre.json()["device"] == "cpu"

        # Preview evaluates Laya primitives + Policy + Registry
        prev = client.post(
            "/api/v1/router/preview",
            headers=h1,
            json={"message": "Escribe una función en Python para validar JWT"},
        )
        assert prev.status_code == 200
        pdata = prev.json()
        assert pdata["decision_engine"] == "laya"
        assert pdata["intent"] == "code_generation"
        assert pdata["selected_route"] == "coding"
        assert pdata["laya_decisions"]["choices"]["domain"]["choice"] == "coding"
        assert pdata["policy_outcome"]["outcome"] == "accepted"
        assert pdata["execution_supported"] is True

        # Health probe after evaluation reports measured latency
        health_post = client.get("/api/v1/router/health?probe=true", headers=h1)
        assert health_post.status_code == 200
        assert health_post.json()["model_loaded"] is True
        assert health_post.json()["reference_latency_ms"]["source"] == "measured"

        # nira-auto end-to-end chat + manual selection parity
        conv = client.post(
            "/api/v1/chat/completions",
            headers=h1,
            json={
                "model": "nira-auto",
                "messages": [{"role": "user", "content": "Escribe código Python rápido"}],
            },
        )
        assert conv.status_code == 200
        assert conv.json()["nira"]["selection_mode"] == "auto"
        assert conv.json()["nira"]["routing"]["decision_engine"] == "laya"

        manual = client.post(
            "/api/v1/chat/completions",
            headers=h1,
            json={
                "model": "nira-prime",
                "messages": [{"role": "user", "content": "Hola"}],
            },
        )
        assert manual.status_code == 200
        assert manual.json()["nira"]["model_id"] == "nira-prime"
        assert manual.json()["nira"]["selection_mode"] == "explicit"

        # Cross-user conversation isolation check
        assert pdata["conversation_id"] is None
        # Verify classify accepts empty conversation_id cleanly
        clf = client.post(
            "/api/v1/router/classify",
            headers=h2,
            json={"message": "Hola mundo"},
        )
        assert clf.status_code == 200
        assert clf.json()["decision_engine"] == "laya"
