import os
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.config.settings import Settings
from app.main import create_app
from app.storage.models import RoutingLog


def _live_enabled() -> bool:
    return os.getenv("RUN_OLLAMA_TESTS") == "1"


@pytest.mark.skipif(
    not _live_enabled(),
    reason="Set RUN_OLLAMA_TESTS=1 to run live Phase 3 router integration test",
)
def test_phase3_live_router_preview_nira_auto_and_routing_logs() -> None:
    settings = Settings(
        environment="development",
        dev_model_profile="dev-minimal",
        rate_limit_backend="redis",
    )
    app = create_app(settings)

    with TestClient(app) as client:
        email = f"phase3-{uuid.uuid4().hex[:8]}@example.com"
        reg = client.post(
            "/api/v1/auth/register",
            json={"email": email, "password": "LivePhase3Password123!"},
        )
        assert reg.status_code == 201, reg.text
        headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}

        # Ensure live Ollama models are probed
        health = client.get("/api/v1/models/health", headers=headers)
        assert health.status_code == 200

        # 1. Preview simple greeting -> nira-general (qwen2.5:0.5b)
        p1 = client.post(
            "/api/v1/router/preview",
            headers=headers,
            json={"message": "Hola, ¿cómo estás?"},
        )
        assert p1.status_code == 200
        d1 = p1.json()
        assert d1["intent"] == "general_chat"
        assert d1["selected_model"] == "nira-general"
        assert d1["execution_supported"] is True

        # 2. Preview multimodal unsupported request -> execution_supported=False
        p_vis = client.post(
            "/api/v1/router/preview",
            headers=headers,
            json={"message": "Analiza esta imagen"},
        )
        assert p_vis.status_code == 200
        assert p_vis.json()["execution_supported"] is False
        assert p_vis.json()["selected_model"] is None

        # 3. Live end-to-end chat via model="nira-auto"
        chat = client.post(
            "/api/v1/chat/completions",
            headers=headers,
            json={
                "model": "nira-auto",
                "messages": [{"role": "user", "content": "Explícame qué es una API en una frase."}],
                "max_tokens": 32,
                "temperature": 0.0,
            },
        )
        assert chat.status_code == 200, chat.text
        body = chat.json()
        assert body["nira"]["selection_mode"] == "auto"
        assert body["nira"]["model_id"] == "nira-general"
        assert body["nira"]["routing"]["intent"] == "explanation"
        assert len(body["choices"][0]["message"]["content"].strip()) > 0

        # 4. Verify RoutingLog rows persisted in PostgreSQL
        import asyncio

        from app.storage.db import create_engine_and_sessionmaker

        async def _count_logs() -> int:
            eng, sf = create_engine_and_sessionmaker(settings.database_url)
            try:
                async with sf() as db:
                    rows = (
                        await db.scalars(
                            select(RoutingLog).where(
                                RoutingLog.user_id == uuid.UUID(reg.json()["user_id"])
                            )
                        )
                    ).all()
                    return len(rows)
            finally:
                await eng.dispose()

        assert asyncio.run(_count_logs()) >= 3
