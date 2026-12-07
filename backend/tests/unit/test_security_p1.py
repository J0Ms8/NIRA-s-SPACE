import asyncio
import json
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app.cli.bootstrap_admin import bootstrap_admin_user
from app.config.settings import Settings
from app.inference.ollama_adapter import OllamaAdapter
from app.main import create_app
from app.storage.db import Base
from app.storage.object_store import LocalFilesystemObjectStore


def _build_hardened_client(
    tmp_path: Path,
    *,
    public_reg: bool = True,
    api_docs: bool = True,
    auth_rpm: int = 20,
) -> TestClient:
    db_file = tmp_path / "sec_p1.db"
    settings = Settings(
        environment="test",
        database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}",
        redis_url="redis://:invalid@127.0.0.1:63999/0",
        rate_limit_backend="memory",
        rate_limit_default_rpm=120,
        auth_rate_limit_rpm=auth_rpm,
        allow_public_registration=public_reg,
        enable_api_docs=api_docs,
        admin_bootstrap_token="test-bootstrap-token-secret-32chars!",
        object_store_backend="local",
        local_storage_path=str(tmp_path / "obj"),
        ollama_base_url="http://127.0.0.1:11434",
        jwt_secret_key="unit-test-secret-key-minimum-length-64-characters-long-00009",
    )
    app = create_app(settings)

    def _mock_ollama(endpoint: str) -> OllamaAdapter:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/api/chat":
                body = json.loads(request.content.decode("utf-8"))
                if body.get("stream"):
                    raise httpx.ConnectError("secret-internal-url://user:pass@ollama:11434")
                return httpx.Response(
                    200,
                    json={
                        "message": {"role": "assistant", "content": "OK"},
                        "done": True,
                        "prompt_eval_count": 3,
                        "eval_count": 1,
                    },
                )
            return httpx.Response(200, json={"models": []})

        return OllamaAdapter(
            endpoint=endpoint,
            client=httpx.AsyncClient(base_url=endpoint, transport=httpx.MockTransport(handler)),
        )

    app.state.adapter_manager.register("ollama", _mock_ollama)

    async def _init() -> None:
        async with app.state.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with app.state.session_factory() as db:
            await app.state.model_registry.seed_from_active_profile(db)
            for row in await app.state.model_registry.list_models(db):
                row.runtime_available = True
                row.health_status = "healthy"
                row.status = "available"
            await db.commit()

    asyncio.run(_init())
    return TestClient(app)


def test_public_registration_disabled_and_controlled_admin_bootstrap(tmp_path: Path) -> None:
    with _build_hardened_client(tmp_path, public_reg=False, api_docs=False) as client:
        # 1. Docs & OpenAPI disabled when enable_api_docs=False
        assert client.get("/docs").status_code == 404
        assert client.get("/api/v1/openapi.json").status_code == 404

        # 2. Public registration rejected with 403
        reg = client.post(
            "/api/v1/auth/register",
            json={"email": "attacker@example.com", "password": "StrongPassword123!"},
        )
        assert reg.status_code == 403

        # 3. Wrong bootstrap token rejected
        bad_boot = client.post(
            "/api/v1/auth/bootstrap-admin",
            headers={"X-Bootstrap-Token": "wrong-token"},
            json={"email": "admin@example.com", "password": "StrongPassword123!"},
        )
        assert bad_boot.status_code == 403

        # 4. Valid bootstrap token creates single admin; second call returns 409
        ok_boot = client.post(
            "/api/v1/auth/bootstrap-admin",
            headers={"X-Bootstrap-Token": "test-bootstrap-token-secret-32chars!"},
            json={"email": "admin@example.com", "password": "StrongPassword123!"},
        )
        assert ok_boot.status_code == 201
        assert ok_boot.json()["role"] == "admin"

        dup_boot = client.post(
            "/api/v1/auth/bootstrap-admin",
            headers={"X-Bootstrap-Token": "test-bootstrap-token-secret-32chars!"},
            json={"email": "admin2@example.com", "password": "StrongPassword123!"},
        )
        assert dup_boot.status_code == 409

        # 5. Denied attempts persist AuditLog(status='denied') even when HTTPException raised
        bad_login = client.post(
            "/api/v1/auth/login",
            json={"email": "denied-unit@example.com", "password": "wrong"},
        )
        assert bad_login.status_code == 401

        from sqlalchemy import select

        from app.storage.models import AuditLog

        async def _fetch_denied() -> list[tuple[str, str]]:
            async with client.app.state.session_factory() as db:
                rows = (
                    await db.scalars(
                        select(AuditLog).where(AuditLog.status == "denied")
                    )
                ).all()
                return [(r.action, r.resource_id or "") for r in rows]

        denied_pairs = asyncio.run(_fetch_denied())
        assert ("auth.register", "attacker@example.com") in denied_pairs
        assert ("auth.bootstrap_admin", "admin@example.com") in denied_pairs
        assert ("auth.login", "denied-unit@example.com") in denied_pairs


def test_auth_endpoints_enforce_rate_limiting(tmp_path: Path) -> None:
    with _build_hardened_client(tmp_path, auth_rpm=2) as client:
        for _ in range(2):
            resp = client.post(
                "/api/v1/auth/login",
                json={"email": "nobody@example.com", "password": "wrong"},
            )
            assert resp.status_code == 401
            assert resp.headers["X-RateLimit-Limit"] == "2"
        blocked = client.post(
            "/api/v1/auth/login",
            json={"email": "nobody@example.com", "password": "wrong"},
        )
        assert blocked.status_code == 429
        assert "Retry-After" in blocked.headers


def test_api_key_scopes_enforced_and_sse_errors_sanitized(tmp_path: Path) -> None:
    with _build_hardened_client(tmp_path, public_reg=True) as client:
        user_reg = client.post(
            "/api/v1/auth/register",
            json={"email": "scoped@example.com", "password": "StrongPassword123!"},
        )
        user_headers = {"Authorization": f"Bearer {user_reg.json()['access_token']}"}

        # Non-admin cannot mint privileged wildcard or system scopes
        priv_key = client.post(
            "/api/v1/auth/api-keys",
            headers=user_headers,
            json={"name": "priv", "scopes": ["*"]},
        )
        assert priv_key.status_code == 403

        # Read-only models key cannot invoke chat
        ro_key_res = client.post(
            "/api/v1/auth/api-keys",
            headers=user_headers,
            json={"name": "models-only", "scopes": ["models:read"]},
        )
        assert ro_key_res.status_code == 201
        ro_headers = {"X-API-Key": ro_key_res.json()["api_key"]}

        assert client.get("/api/v1/models", headers=ro_headers).status_code == 200
        denied_chat = client.post(
            "/api/v1/chat/completions",
            headers=ro_headers,
            json={"model": "nira-general", "messages": [{"role": "user", "content": "Hi"}]},
        )
        assert denied_chat.status_code == 403

        # Key with chat:invoke succeeds on chat; SSE errors are sanitized (no secret/URL leaked)
        chat_key_res = client.post(
            "/api/v1/auth/api-keys",
            headers=user_headers,
            json={"name": "chat-only", "scopes": ["chat:invoke"]},
        )
        chat_headers = {"X-API-Key": chat_key_res.json()["api_key"]}
        with client.stream(
            "POST",
            "/api/v1/chat/stream",
            headers=chat_headers,
            json={"model": "nira-general", "messages": [{"role": "user", "content": "Hi"}]},
        ) as sse_resp:
            assert sse_resp.status_code == 200
            raw = "".join(sse_resp.iter_text())
            assert "secret-internal-url" not in raw
            assert "event: error" in raw
            assert "Inference runtime is currently unavailable" in raw


async def test_local_object_store_delete_blocks_traversal_and_cli_bootstrap(
    tmp_path: Path,
) -> None:
    store = LocalFilesystemObjectStore(tmp_path / "bucket")
    await store.ensure_ready()
    with pytest.raises(ValueError, match="Path traversal blocked"):
        await store.delete("../outside.txt")

    from app.storage.db import create_engine_and_sessionmaker

    eng, sf = create_engine_and_sessionmaker(
        f"sqlite+aiosqlite:///{(tmp_path / 'cli.db').as_posix()}"
    )
    try:
        async with eng.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        admin = await bootstrap_admin_user(
            sf, email="cli-admin@example.com", password="CliAdminPassword123!"
        )
        assert admin.role == "admin"
        with pytest.raises(RuntimeError, match="already exists"):
            await bootstrap_admin_user(
                sf, email="cli-admin2@example.com", password="CliAdminPassword123!"
            )
    finally:
        await eng.dispose()
