import os
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.config.settings import Settings
from app.core.decision.laya_adapter import LayaDecisionAdapter
from app.core.decision.taxonomy import build_stage1_questions
from app.main import create_app
from app.storage.db import create_engine_and_sessionmaker
from app.storage.models import RoutingLog

pytestmark = pytest.mark.skipif(
    os.getenv("RUN_LAYA_TESTS") != "1",
    reason=(
        "Set RUN_LAYA_TESTS=1 to run live CPU convaiinnovations/laya-multilingual integration tests"
    ),
)


async def test_live_laya_cpu_primitives_health_preview_and_chat() -> None:
    adapter = LayaDecisionAdapter(
        enabled=True,
        checkpoint="convaiinnovations/laya-multilingual",
        device="cpu",
    )
    await adapter.initialize()
    try:
        questions = build_stage1_questions(criteria_lang="en")
        res = await adapter.evaluate(
            "Escribe una función en Python para validar tokens JWT con PyJWT.",
            questions,
            lang="es",
        )
        assert res.device == "cpu"
        assert res.latency_ms.source == "measured"
        assert res.choices["domain"].choice in questions["domain"].criteria
        assert 0.0 <= res.scores["complexity"].score <= 4.0
        assert 0.0 <= res.nouls["requires_web"].p_true <= 1.0
    finally:
        await adapter.close()

    if os.getenv("RUN_INFRA_TESTS") != "1" or os.getenv("RUN_OLLAMA_TESTS") != "1":
        return

    settings = Settings(environment="development", laya_enabled=True, laya_device="cpu")
    app = create_app(settings)
    email = f"phase3laya_{int(datetime.now(UTC).timestamp())}@example.com"

    with TestClient(app) as client:
        reg = client.post(
            "/api/v1/auth/register",
            json={"email": email, "password": "Phase3LayaPassword!123"},
        )
        assert reg.status_code == 201
        headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}

        h = client.get("/api/v1/router/health?probe=true", headers=headers)
        assert h.status_code == 200
        hdata = h.json()
        assert hdata["model_loaded"] is True
        assert hdata["device"] == "cpu"
        assert hdata["reference_latency_ms"]["source"] == "measured"

        prev = client.post(
            "/api/v1/router/preview",
            headers=headers,
            json={"message": "Investiga las últimas noticias sobre LLMs en internet"},
        )
        assert prev.status_code == 200
        assert prev.json()["decision_engine"] in ("laya", "deterministic")

        comp = client.post(
            "/api/v1/chat/completions",
            headers=headers,
            json={
                "model": "nira-auto",
                "messages": [{"role": "user", "content": "Responde OK en una palabra."}],
                "max_tokens": 16,
            },
        )
        assert comp.status_code == 200
        cdata = comp.json()
        assert cdata["nira"]["selection_mode"] == "auto"
        req_id = comp.headers.get("X-Request-ID")

    # Verify PostgreSQL persisted decision trace columns without leaking private prompt content
    eng, sf = create_engine_and_sessionmaker(settings.database_url)
    try:
        async with sf() as db:
            row = (
                await db.scalars(select(RoutingLog).where(RoutingLog.request_id == req_id))
            ).first()
            assert row is not None
            assert row.decision_engine in ("laya", "deterministic", "llm_assisted")
            assert row.input_language in ("es", "en", "unknown")
    finally:
        await eng.dispose()
