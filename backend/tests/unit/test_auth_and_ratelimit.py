import asyncio
from pathlib import Path

from fastapi.testclient import TestClient

from app.config.settings import Settings
from app.main import create_app
from app.storage.db import Base


def _build_test_client(tmp_path: Path, *, rpm_limit: int = 120) -> TestClient:
    db_file = tmp_path / "test_nira.db"
    storage_dir = tmp_path / "obj_storage"
    settings = Settings(
        environment="test",
        database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}",
        redis_url="redis://:invalid@127.0.0.1:63999/0",
        rate_limit_backend="memory",
        rate_limit_default_rpm=rpm_limit,
        object_store_backend="local",
        local_storage_path=str(storage_dir),
        ollama_base_url="http://127.0.0.1:65432",
        jwt_secret_key="unit-test-secret-key-minimum-length-64-characters-long-00001",
        admin_bootstrap_token="unit-test-bootstrap-token-minimum-32-chars",
    )
    app = create_app(settings)

    async def _init_tables() -> None:
        async with app.state.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    asyncio.run(_init_tables())
    return TestClient(app)


def test_register_login_refresh_api_keys_and_user_isolation(tmp_path: Path) -> None:
    with _build_test_client(tmp_path) as client:
        # 1. Public register NEVER creates admin even when user_count == 0
        first_public = client.post(
            "/api/v1/auth/register",
            json={"email": "first-public@example.com", "password": "StrongPassword123!"},
        )
        assert first_public.status_code == 201, first_public.text
        assert first_public.json()["role"] == "user"

        # Controlled admin bootstrap creates initial admin
        r1 = client.post(
            "/api/v1/auth/bootstrap-admin",
            headers={"X-Bootstrap-Token": "unit-test-bootstrap-token-minimum-32-chars"},
            json={"email": "admin@example.com", "password": "StrongPassword123!"},
        )
        assert r1.status_code == 201, r1.text
        admin_tokens = r1.json()
        assert admin_tokens["role"] == "admin"

        # 2. Additional public registration receives standard user role
        r2 = client.post(
            "/api/v1/auth/register",
            json={"email": "user@example.com", "password": "StrongPassword123!"},
        )
        assert r2.status_code == 201, r2.text
        user_tokens = r2.json()
        assert user_tokens["role"] == "user"

        # 3. Login + /me
        login_res = client.post(
            "/api/v1/auth/login",
            json={"email": "user@example.com", "password": "StrongPassword123!"},
        )
        assert login_res.status_code == 200
        user_access = login_res.json()["access_token"]

        me_res = client.get(
            "/api/v1/auth/me", headers={"Authorization": f"Bearer {user_access}"}
        )
        assert me_res.status_code == 200
        assert me_res.json()["email"] == "user@example.com"
        assert me_res.json()["auth_type"] == "jwt"

        # 4. Refresh token rotation
        refresh_res = client.post(
            "/api/v1/auth/refresh",
            json={"refresh_token": login_res.json()["refresh_token"]},
        )
        assert refresh_res.status_code == 200
        # Reusing rotated refresh token must fail
        reused = client.post(
            "/api/v1/auth/refresh",
            json={"refresh_token": login_res.json()["refresh_token"]},
        )
        assert reused.status_code == 401

        # 5. API Key creation, authentication, and cross-user isolation
        admin_headers = {"Authorization": f"Bearer {admin_tokens['access_token']}"}
        key_res = client.post(
            "/api/v1/auth/api-keys",
            headers=admin_headers,
            json={"name": "ci-key", "rate_limit_rpm": 50},
        )
        assert key_res.status_code == 201
        created_key = key_res.json()
        assert created_key["api_key"].startswith("nira_sk_")

        # Authenticate via X-API-Key
        me_key = client.get(
            "/api/v1/auth/me", headers={"X-API-Key": created_key["api_key"]}
        )
        assert me_key.status_code == 200
        assert me_key.json()["auth_type"] == "api_key"
        assert me_key.json()["email"] == "admin@example.com"

        # Refresh reuse revoked active sessions -> rotated token is rejected (SE-05)
        revoked_me = client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {refresh_res.json()['access_token']}"},
        )
        assert revoked_me.status_code == 401

        # Re-login User 2 -> User 2 cannot revoke Admin's API key (anti-enumeration 404)
        relogin_user = client.post(
            "/api/v1/auth/login",
            json={"email": "user@example.com", "password": "StrongPassword123!"},
        )
        assert relogin_user.status_code == 200
        user_headers = {"Authorization": f"Bearer {relogin_user.json()['access_token']}"}
        revoke_forbidden = client.delete(
            f"/api/v1/auth/api-keys/{created_key['id']}", headers=user_headers
        )
        assert revoke_forbidden.status_code == 404

        # Admin revokes own key -> subsequent key auth fails
        revoke_ok = client.delete(
            f"/api/v1/auth/api-keys/{created_key['id']}", headers=admin_headers
        )
        assert revoke_ok.status_code == 204

        me_revoked = client.get(
            "/api/v1/auth/me", headers={"X-API-Key": created_key["api_key"]}
        )
        assert me_revoked.status_code == 401


def test_rate_limiter_returns_429_and_headers(tmp_path: Path) -> None:
    with _build_test_client(tmp_path, rpm_limit=3) as client:
        reg = client.post(
            "/api/v1/auth/register",
            json={"email": "rl@example.com", "password": "StrongPassword123!"},
        )
        token = reg.json()["access_token"]
        headers = {"Authorization": f"Bearer {token}"}

        for _ in range(3):
            ok = client.get("/api/v1/auth/me", headers=headers)
            assert ok.status_code == 200
            assert ok.headers["X-RateLimit-Limit"] == "3"

        blocked = client.get("/api/v1/auth/me", headers=headers)
        assert blocked.status_code == 429
        assert "Retry-After" in blocked.headers


def test_system_health_and_queues_work_with_offline_ollama(tmp_path: Path) -> None:
    with _build_test_client(tmp_path) as client:
        # Public minimal liveness check stays open without leaking internal telemetry
        live = client.get("/api/v1/system/live")
        assert live.status_code == 200
        assert live.json()["status"] == "ok"

        # Admin telemetry & queues require authentication and admin role
        assert client.get("/api/v1/system/health").status_code == 401
        assert client.get("/api/v1/system/queues").status_code == 401

        user_reg = client.post(
            "/api/v1/auth/register",
            json={"email": "user@example.com", "password": "StrongPassword123!"},
        )
        user_headers = {"Authorization": f"Bearer {user_reg.json()['access_token']}"}
        assert client.get("/api/v1/system/health", headers=user_headers).status_code == 403

        admin_reg = client.post(
            "/api/v1/auth/bootstrap-admin",
            headers={"X-Bootstrap-Token": "unit-test-bootstrap-token-minimum-32-chars"},
            json={"email": "sysadmin@example.com", "password": "StrongPassword123!"},
        )
        admin_headers = {"Authorization": f"Bearer {admin_reg.json()['access_token']}"}

        resp = client.get("/api/v1/system/health", headers=admin_headers)
        assert resp.status_code == 200
        body = resp.json()
        assert body["services"]["postgresql"]["status"] == "healthy"
        assert body["services"]["redis"]["status"] == "unavailable"
        assert body["services"]["ollama"]["status"] == "unavailable"
        assert body["services"]["object_storage"]["status"] == "healthy"
        assert body["health_scope"] == "infra_degraded"
        assert len(body["queue_lanes"]) == 4

        queues = client.get("/api/v1/system/queues", headers=admin_headers)
        assert queues.status_code == 200
        patterns = {q["key_pattern"] for q in queues.json()}
        assert "nira:queue:inference:*" in patterns
        assert "nira:queue:tasks:prime" in patterns
        assert "nira:queue:tasks:media" in patterns
        assert "nira:queue:tasks:documents" in patterns
