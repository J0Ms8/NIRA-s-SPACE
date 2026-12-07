import os
import subprocess
import uuid

import pytest
from fastapi.testclient import TestClient

from app.config.settings import BACKEND_ROOT, Settings
from app.main import create_app


def _infra_available() -> bool:
    return os.getenv("RUN_INFRA_TESTS") == "1"


@pytest.mark.skipif(
    not _infra_available(),
    reason="Set RUN_INFRA_TESTS=1 when Docker PostgreSQL, Redis, and MinIO are running",
)
def test_live_docker_postgres_redis_minio_and_alembic() -> None:
    # 1. Run Alembic migration upgrade head against live PostgreSQL
    proc = subprocess.run(
        ["uv", "run", "alembic", "upgrade", "head"],
        cwd=str(BACKEND_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr + proc.stdout

    # 2. Verify live /api/v1/system/health, Redis rate-limit, MinIO roundtrip, and auth persistence
    settings = Settings(environment="development", rate_limit_backend="redis")
    app = create_app(settings)

    with TestClient(app) as client:
        health = client.get("/api/v1/system/health")
        assert health.status_code == 200, health.text
        data = health.json()

        assert data["services"]["postgresql"]["status"] == "healthy"
        assert data["services"]["postgresql"]["metadata"]["pgvector_enabled"] is True
        assert data["services"]["redis"]["status"] == "healthy"
        assert data["services"]["object_storage"]["status"] == "healthy"

        # 3. Verify MinIO real put/get/delete via object_store
        key = f"integration-smoke/{uuid.uuid4()}.txt"
        payload = b"nira-space-minio-smoke-test"

        async def _minio_roundtrip() -> bytes:
            await app.state.object_store.put_bytes(key, payload, "text/plain")
            got = await app.state.object_store.get_bytes(key)
            await app.state.object_store.delete(key)
            return got

        import asyncio

        assert asyncio.run(_minio_roundtrip()) == payload

        # 4. Register user against live PostgreSQL + Redis rate limiter
        email = f"smoke-{uuid.uuid4().hex[:8]}@example.com"
        reg = client.post(
            "/api/v1/auth/register",
            json={"email": email, "password": "LiveSmokePassword123!"},
        )
        assert reg.status_code == 201, reg.text
        token = reg.json()["access_token"]
        me = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
        assert me.status_code == 200
        assert me.json()["email"] == email
