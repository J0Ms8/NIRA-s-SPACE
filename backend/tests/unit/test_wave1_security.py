import asyncio
import logging
import uuid
from io import BytesIO
from pathlib import Path
from typing import Any

import httpx
import jwt as pyjwt
import pytest
from fastapi import FastAPI, HTTPException, UploadFile
from fastapi.testclient import TestClient
from minio.error import S3Error
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.exc import OperationalError, SQLAlchemyError

from app.config.settings import Settings
from app.gateway.auth.security import decode_token
from app.gateway.middleware.error_handlers import register_exception_handlers
from app.gateway.middleware.rate_limit import RateLimiter, resolve_client_ip
from app.gateway.middleware.request_context import RequestContextMiddleware
from app.gateway.routes import auth as auth_routes
from app.gateway.routes import files as files_routes
from app.main import create_app
from app.storage.db import Base
from app.storage.models import ApiKey, AuditLog, Session

BOOTSTRAP_TOKEN = "wave1-sec-bootstrap-token-min-32-chars"
JWT_SECRET = "wave1-sec-jwt-secret-key-minimum-length-64-characters-long-0001"


def _create_sec_app(
    tmp_path: Path,
    *,
    auth_rpm: int = 20,
    default_rpm: int = 200,
    trusted_proxy_cidrs: str = "127.0.0.1/32,::1/128",
) -> FastAPI:
    db_file = tmp_path / "wave1_sec.db"
    settings = Settings(
        environment="test",
        database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}",
        redis_url="redis://:invalid@127.0.0.1:63999/0",
        rate_limit_backend="memory",
        rate_limit_default_rpm=default_rpm,
        auth_rate_limit_rpm=auth_rpm,
        trusted_proxy_cidrs=trusted_proxy_cidrs,
        object_store_backend="local",
        local_storage_path=str(tmp_path / "obj"),
        ollama_base_url="http://127.0.0.1:65432",
        jwt_secret_key=JWT_SECRET,
        admin_bootstrap_token=BOOTSTRAP_TOKEN,
        laya_enabled=False,
    )
    app = create_app(settings)
    register_exception_handlers(app)
    return app


def _build_sec_app(
    tmp_path: Path,
    *,
    auth_rpm: int = 20,
    default_rpm: int = 200,
    trusted_proxy_cidrs: str = "127.0.0.1/32,::1/128",
) -> FastAPI:
    app = _create_sec_app(
        tmp_path,
        auth_rpm=auth_rpm,
        default_rpm=default_rpm,
        trusted_proxy_cidrs=trusted_proxy_cidrs,
    )

    async def _init() -> None:
        async with app.state.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    asyncio.run(_init())
    return app


async def _build_sec_app_async(
    tmp_path: Path,
    *,
    auth_rpm: int = 20,
    default_rpm: int = 200,
    trusted_proxy_cidrs: str = "127.0.0.1/32,::1/128",
) -> FastAPI:
    app = _create_sec_app(
        tmp_path,
        auth_rpm=auth_rpm,
        default_rpm=default_rpm,
        trusted_proxy_cidrs=trusted_proxy_cidrs,
    )
    async with app.state.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    return app


def _register_user(
    client: TestClient, email: str, password: str = "StrongPassword123!"
) -> dict[str, Any]:
    res = client.post("/api/v1/auth/register", json={"email": email, "password": password})
    assert res.status_code == 201, res.text
    return res.json()


def _bootstrap_admin(client: TestClient, email: str = "admin@example.com") -> dict[str, Any]:
    res = client.post(
        "/api/v1/auth/bootstrap-admin",
        headers={"X-Bootstrap-Token": BOOTSTRAP_TOKEN},
        json={"email": email, "password": "StrongPassword123!"},
    )
    assert res.status_code == 201, res.text
    return res.json()


async def test_se02_xff_spoof_blocked_for_untrusted_peer_and_trusted_proxy_uses_rightmost(
    tmp_path: Path,
) -> None:
    app = await _build_sec_app_async(
        tmp_path, auth_rpm=2, trusted_proxy_cidrs="127.0.0.1/32,10.0.0.0/8"
    )

    try:
        # 1. Untrusted client (198.51.100.20) cannot spoof X-Forwarded-For to bypass 2 RPM
        untrusted_transport = httpx.ASGITransport(app=app, client=("198.51.100.20", 50000))
        async with httpx.AsyncClient(
            transport=untrusted_transport, base_url="http://testserver"
        ) as client:
            for idx in range(2):
                r = await client.post(
                    "/api/v1/auth/login",
                    headers={"X-Forwarded-For": f"203.0.113.{idx + 10}"},
                    json={"email": "nobody@example.com", "password": "wrong"},
                )
                assert r.status_code == 401
            blocked = await client.post(
                "/api/v1/auth/login",
                headers={"X-Forwarded-For": "203.0.113.99"},
                json={"email": "nobody@example.com", "password": "wrong"},
            )
            assert blocked.status_code == 429

        # 2. Trusted proxy (127.0.0.1) uses right-most untrusted hop, ignoring spoofed prefix
        trusted_transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 50001))
        async with httpx.AsyncClient(
            transport=trusted_transport, base_url="http://testserver"
        ) as client:
            r1 = await client.post(
                "/api/v1/auth/login",
                headers={"X-Forwarded-For": "1.1.1.1, 198.51.100.77, 10.0.0.5"},
                json={"email": "nobody@example.com", "password": "wrong"},
            )
            r2 = await client.post(
                "/api/v1/auth/login",
                headers={"X-Forwarded-For": "2.2.2.2, 198.51.100.77"},
                json={"email": "nobody@example.com", "password": "wrong"},
            )
            assert r1.status_code == 401
            assert r2.status_code == 401

            # Rotating the left-most spoofed IP still hits the same 198.51.100.77 bucket -> 429
            r3 = await client.post(
                "/api/v1/auth/login",
                headers={"X-Forwarded-For": "3.3.3.3, 198.51.100.77"},
                json={"email": "nobody@example.com", "password": "wrong"},
            )
            assert r3.status_code == 429

            # A genuinely different downstream client IP gets its own bucket
            r_other = await client.post(
                "/api/v1/auth/login",
                headers={"X-Forwarded-For": "198.51.100.88"},
                json={"email": "nobody@example.com", "password": "wrong"},
            )
            assert r_other.status_code == 401
    finally:
        await app.state.engine.dispose()


def test_se02_resolve_client_ip_edge_cases() -> None:
    cfg = Settings(environment="test", trusted_proxy_cidrs="127.0.0.1/32")

    class _FakeClient:
        def __init__(self, host: str) -> None:
            self.host = host

    class _FakeReq:
        def __init__(self, host: str | None, xff: str = "") -> None:
            self.client = _FakeClient(host) if host else None
            self.headers = {"X-Forwarded-For": xff} if xff else {}

    assert resolve_client_ip(_FakeReq(None, "1.2.3.4"), cfg) == "unknown"  # type: ignore[arg-type]
    assert resolve_client_ip(_FakeReq("testclient", "1.2.3.4"), cfg) == "testclient"  # type: ignore[arg-type]
    assert resolve_client_ip(_FakeReq("198.51.100.5", "1.2.3.4"), cfg) == "198.51.100.5"  # type: ignore[arg-type]
    assert resolve_client_ip(_FakeReq("127.0.0.1", "garbage, 203.0.113.9"), cfg) == "203.0.113.9"  # type: ignore[arg-type]
    assert resolve_client_ip(_FakeReq("127.0.0.1", "127.0.0.1"), cfg) == "127.0.0.1"  # type: ignore[arg-type]


async def test_se14_rate_limiter_redis_outage_prunes_stale_buckets_and_warns(
    caplog: pytest.LogCaptureFixture,
) -> None:
    class _BrokenRedisClient:
        async def incr(self, _key: str) -> int:
            raise ConnectionError("redis://:supersecret@10.0.0.5:6379/0 unreachable")

    class _BrokenRedisWrapper:
        client = _BrokenRedisClient()

    limiter = RateLimiter(backend="redis")
    limiter._memory_counters["nira:rl:user-old:100"] = 9
    limiter._memory_counters["nira:rl:user-old:101"] = 4

    with caplog.at_level(logging.WARNING, logger="nira.gateway.rate_limit"):
        allowed, remaining, _reset = await limiter.check(
            actor_key="user-1",
            limit_rpm=5,
            redis_wrapper=_BrokenRedisWrapper(),  # type: ignore[arg-type]
        )

    assert allowed is True
    assert remaining == 4
    assert "nira:rl:user-old:100" not in limiter._memory_counters
    assert "nira:rl:user-old:101" not in limiter._memory_counters
    assert len(limiter._memory_counters) == 1
    assert "using pruned in-memory fallback" in caplog.text
    assert "supersecret" not in caplog.text


def test_se03_api_key_privilege_escalation_blocked_and_audit_includes_api_key_id(
    tmp_path: Path,
) -> None:
    app = _build_sec_app(tmp_path)
    with TestClient(app) as client:
        admin = _bootstrap_admin(client)
        user = _register_user(client, "user-se03@example.com")
        admin_headers = {"Authorization": f"Bearer {admin['access_token']}"}
        user_headers = {"Authorization": f"Bearer {user['access_token']}"}

        # 1. Non-admin JWT user blocked from expanded privileged scopes
        for priv_scope in (
            "*",
            "users:*",
            "users:read",
            "users:write",
            "usage:*",
            "usage:write",
            "admin:*",
            "auth:*",
        ):
            res = client.post(
                "/api/v1/auth/api-keys",
                headers=user_headers,
                json={"name": f"esc-{priv_scope}", "scopes": [priv_scope]},
            )
            assert res.status_code == 403, f"Expected 403 for {priv_scope}, got {res.status_code}"

        # 2. API key with only account:write CANNOT mint new API keys (missing auth:keys)
        acct_key = client.post(
            "/api/v1/auth/api-keys",
            headers=user_headers,
            json={"name": "acct-only", "scopes": ["account:write"]},
        )
        assert acct_key.status_code == 201
        acct_key_headers = {"X-API-Key": acct_key.json()["api_key"]}
        mint_from_acct = client.post(
            "/api/v1/auth/api-keys",
            headers=acct_key_headers,
            json={"name": "escalated", "scopes": ["chat:invoke"]},
        )
        assert mint_from_acct.status_code == 403

        # 3. API key WITH auth:keys CANNOT mint scopes outside its own authority
        admin_limited_key = client.post(
            "/api/v1/auth/api-keys",
            headers=admin_headers,
            json={"name": "auth-chat-only", "scopes": ["auth:keys", "chat:invoke"]},
        )
        assert admin_limited_key.status_code == 201
        limited_headers = {"X-API-Key": admin_limited_key.json()["api_key"]}

        for illegal_scope in ("*", "models:read", "users:read", "admin:*", "files:write"):
            esc_res = client.post(
                "/api/v1/auth/api-keys",
                headers=limited_headers,
                json={"name": "bad-child", "scopes": [illegal_scope]},
            )
            assert esc_res.status_code == 403, f"Expected 403 for {illegal_scope}"

        # Subset scope held by the parent key succeeds
        child_res = client.post(
            "/api/v1/auth/api-keys",
            headers=limited_headers,
            json={"name": "valid-child", "scopes": ["chat:invoke"]},
        )
        assert child_res.status_code == 201
        child_id = child_res.json()["id"]

        # Revoke child key using the parent key
        rev_res = client.delete(f"/api/v1/auth/api-keys/{child_id}", headers=limited_headers)
        assert rev_res.status_code == 204

        async def _check_audits() -> tuple[AuditLog | None, AuditLog | None]:
            async with app.state.session_factory() as db:
                create_log = await db.scalar(
                    select(AuditLog).where(
                        AuditLog.action == "auth.api_key.create",
                        AuditLog.resource_id == str(child_id),
                    )
                )
                revoke_log = await db.scalar(
                    select(AuditLog).where(
                        AuditLog.action == "auth.api_key.revoke",
                        AuditLog.resource_id == str(child_id),
                    )
                )
                return create_log, revoke_log

        create_log, revoke_log = asyncio.run(_check_audits())
        parent_key_id = admin_limited_key.json()["id"]
        assert create_log is not None and str(create_log.api_key_id) == parent_key_id
        assert revoke_log is not None and str(revoke_log.api_key_id) == parent_key_id


def test_se05_jwt_sid_revoked_on_logout_reuse_and_admin_deactivation_or_role_change(
    tmp_path: Path,
) -> None:
    app = _build_sec_app(tmp_path)
    with TestClient(app) as client:
        admin = _bootstrap_admin(client)
        admin_headers = {"Authorization": f"Bearer {admin['access_token']}"}

        # 1. Access JWT carries sid and is invalidated immediately after /logout
        u1 = _register_user(client, "logout-check@example.com")
        claims = decode_token(u1["access_token"], app.state.settings)
        assert "sid" in claims

        u1_headers = {"Authorization": f"Bearer {u1['access_token']}"}
        assert client.get("/api/v1/auth/me", headers=u1_headers).status_code == 200

        logout_res = client.post(
            "/api/v1/auth/logout",
            headers=u1_headers,
            json={"refresh_token": u1["refresh_token"]},
        )
        assert logout_res.status_code == 204
        after_logout_me = client.get("/api/v1/auth/me", headers=u1_headers)
        assert after_logout_me.status_code == 401
        assert after_logout_me.json()["detail"] == "Session revoked or expired"

        # 2. Refresh reuse detection revokes access JWTs too
        u2 = _register_user(client, "reuse-check@example.com")
        rot = client.post("/api/v1/auth/refresh", json={"refresh_token": u2["refresh_token"]})
        assert rot.status_code == 200
        rot_access_headers = {"Authorization": f"Bearer {rot.json()['access_token']}"}
        assert client.get("/api/v1/auth/me", headers=rot_access_headers).status_code == 200

        # Replay old refresh token -> triggers reuse detection -> revokes rotated session
        replay_res = client.post(
            "/api/v1/auth/refresh", json={"refresh_token": u2["refresh_token"]}
        )
        assert replay_res.status_code == 401
        assert client.get("/api/v1/auth/me", headers=rot_access_headers).status_code == 401

        # 3. Admin deactivation (is_active=False) revokes all sessions & API keys
        u3 = _register_user(client, "deactivate-check@example.com")
        u3_headers = {"Authorization": f"Bearer {u3['access_token']}"}
        u3_key = client.post(
            "/api/v1/auth/api-keys",
            headers=u3_headers,
            json={"name": "u3-key", "scopes": ["chat:invoke"]},
        ).json()
        me_key_ok = client.get("/api/v1/auth/me", headers={"X-API-Key": u3_key["api_key"]})
        assert me_key_ok.status_code == 200

        deact = client.patch(
            f"/api/v1/admin/users/{u3['user_id']}",
            headers=admin_headers,
            json={"is_active": False},
        )
        assert deact.status_code == 200

        assert client.get("/api/v1/auth/me", headers=u3_headers).status_code == 401
        assert (
            client.get("/api/v1/auth/me", headers={"X-API-Key": u3_key["api_key"]}).status_code
            == 401
        )

        # 4. Admin role change revokes all active sessions & API keys
        u4 = _register_user(client, "role-change@example.com")
        u4_headers = {"Authorization": f"Bearer {u4['access_token']}"}
        u4_key = client.post(
            "/api/v1/auth/api-keys",
            headers=u4_headers,
            json={"name": "u4-key", "scopes": ["chat:invoke"]},
        ).json()

        promote = client.patch(
            f"/api/v1/admin/users/{u4['user_id']}",
            headers=admin_headers,
            json={"role": "admin"},
        )
        assert promote.status_code == 200
        assert promote.json()["role"] == "admin"

        # Old JWT & old API key must be rejected until re-login
        assert client.get("/api/v1/auth/me", headers=u4_headers).status_code == 401
        assert (
            client.get("/api/v1/auth/me", headers={"X-API-Key": u4_key["api_key"]}).status_code
            == 401
        )

        async def _verify_db_revoked(uid_str: str) -> tuple[int, int]:
            uid = uuid.UUID(uid_str)
            async with app.state.session_factory() as db:
                active_sess = (
                    await db.scalars(
                        select(Session).where(Session.user_id == uid, Session.revoked_at.is_(None))
                    )
                ).all()
                active_keys = (
                    await db.scalars(
                        select(ApiKey).where(ApiKey.user_id == uid, ApiKey.revoked_at.is_(None))
                    )
                ).all()
                return len(active_sess), len(active_keys)

        assert asyncio.run(_verify_db_revoked(u3["user_id"])) == (0, 0)
        assert asyncio.run(_verify_db_revoked(u4["user_id"])) == (0, 0)

        # 5. PyJWT internal error details are sanitized on bad tokens
        bad_jwt = pyjwt.encode({"sub": "123", "type": "access"}, "wrong-secret", algorithm="HS256")
        bad_res = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {bad_jwt}"})
        assert bad_res.status_code == 401
        assert bad_res.json()["detail"] == "Invalid or expired token"


async def test_se05_concurrent_refresh_atomic_single_use(tmp_path: Path) -> None:
    app = await _build_sec_app_async(tmp_path)
    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            reg = await client.post(
                "/api/v1/auth/register",
                json={"email": "race@example.com", "password": "StrongPassword123!"},
            )
            assert reg.status_code == 201
            refresh_token = reg.json()["refresh_token"]

            r1, r2 = await asyncio.gather(
                client.post("/api/v1/auth/refresh", json={"refresh_token": refresh_token}),
                client.post("/api/v1/auth/refresh", json={"refresh_token": refresh_token}),
            )
            statuses = sorted([r1.status_code, r2.status_code])
            assert statuses == [200, 401]
    finally:
        await app.state.engine.dispose()


def test_se15_login_runs_dummy_argon2_verify_for_unknown_email(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _build_sec_app(tmp_path)
    calls: list[bool] = []
    real_verify = auth_routes.verify_password

    def _spy_verify(password: str, hashed: str) -> bool:
        calls.append(True)
        return real_verify(password, hashed)

    monkeypatch.setattr(auth_routes, "verify_password", _spy_verify)

    with TestClient(app) as client:
        res = client.post(
            "/api/v1/auth/login",
            json={"email": "nonexistent@example.com", "password": "WrongPassword123!"},
        )
        assert res.status_code == 401
        assert len(calls) == 1


def test_se06_streaming_upload_aborts_413_early_and_storage_failure_returns_503(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _build_sec_app(tmp_path)
    monkeypatch.setattr(files_routes, "_MAX_UPLOAD_BYTES", 256 * 1024)
    monkeypatch.setattr(files_routes, "_UPLOAD_CHUNK_SIZE", 64 * 1024)

    read_calls: list[int] = []
    orig_read = UploadFile.read

    async def _counting_read(self: UploadFile, size: int = -1) -> bytes:
        chunk = await orig_read(self, size)
        read_calls.append(len(chunk))
        return chunk

    monkeypatch.setattr(UploadFile, "read", _counting_read)

    with TestClient(app) as client:
        user = _register_user(client, "files-se06@example.com")
        headers = {"Authorization": f"Bearer {user['access_token']}"}

        # 1 MB upload against 256 KB limit -> aborts after 5 reads (320 KB), never buffers 1 MB
        oversized = b"x" * (1024 * 1024)
        up_res = client.post(
            "/api/v1/files",
            headers=headers,
            files={"file": ("big.bin", BytesIO(oversized), "application/octet-stream")},
        )
        assert up_res.status_code == 413
        assert sum(read_calls) <= 320 * 1024

        # Storage failure on upload -> 503
        async def _broken_put(*_args: Any, **_kwargs: Any) -> None:
            raise ConnectionError("minio://internal:9000 connection refused")

        monkeypatch.setattr(app.state.object_store, "put_bytes", _broken_put)
        down_up = client.post(
            "/api/v1/files",
            headers=headers,
            files={"file": ("ok.txt", BytesIO(b"hello"), "text/plain")},
        )
        assert down_up.status_code == 503
        assert down_up.json()["detail"] == "Object storage temporarily unavailable"
        assert "minio://internal" not in down_up.text

        # Restore upload, test download storage failure -> 503 and NoSuchKey -> 404
        monkeypatch.undo()
        monkeypatch.setattr(files_routes, "_MAX_UPLOAD_BYTES", 100 * 1024 * 1024)
        ok_up = client.post(
            "/api/v1/files",
            headers=headers,
            files={"file": ("ok.txt", BytesIO(b"hello"), "text/plain")},
        )
        assert ok_up.status_code == 201
        file_id = ok_up.json()["id"]

        async def _broken_get(*_args: Any, **_kwargs: Any) -> bytes:
            raise TimeoutError("minio timed out")

        monkeypatch.setattr(app.state.object_store, "get_bytes", _broken_get)
        down_dl = client.get(f"/api/v1/files/{file_id}/download", headers=headers)
        assert down_dl.status_code == 503
        assert down_dl.json()["detail"] == "Object storage temporarily unavailable"

        async def _nosuchkey_get(*_args: Any, **_kwargs: Any) -> bytes:
            raise S3Error(
                response=None,  # type: ignore[arg-type]
                code="NoSuchKey",
                message="Not found",
                resource="/bucket/key",
                request_id="req",
                host_id="host",
            )

        monkeypatch.setattr(app.state.object_store, "get_bytes", _nosuchkey_get)
        missing_dl = client.get(f"/api/v1/files/{file_id}/download", headers=headers)
        assert missing_dl.status_code == 404


def test_se04_global_error_handlers_sanitize_json_and_propagate_request_id() -> None:
    app = FastAPI()
    app.add_middleware(RequestContextMiddleware)
    register_exception_handlers(app)

    class _Item(BaseModel):
        count: int

    @app.get("/db-down")
    async def _db_down() -> None:
        raise OperationalError(
            "SELECT * FROM users WHERE password_hash = 'secret'",
            {},
            Exception("pg down"),
        )

    @app.get("/s3-down")
    async def _s3_down() -> None:
        raise S3Error(
            response=None,  # type: ignore[arg-type]
            code="ServiceUnavailable",
            message="http://minio-internal:9000 down",
            resource="/nira",
            request_id="s3-1",
            host_id="h1",
        )

    @app.get("/boom")
    async def _boom() -> None:
        raise RuntimeError("SECRET_INTERNAL_STACK_DETAIL_DO_NOT_LEAK")

    @app.get("/http-err")
    async def _http_err() -> None:
        raise HTTPException(status_code=404, detail="Resource missing")

    @app.post("/validate")
    async def _validate(item: _Item) -> dict[str, int]:
        return {"count": item.count}

    with TestClient(app, raise_server_exceptions=False) as client:
        r_db = client.get("/db-down", headers={"X-Request-ID": "req-db-1"})
        assert r_db.status_code == 503
        assert r_db.headers["X-Request-ID"] == "req-db-1"
        body_db = r_db.json()
        assert body_db == {
            "detail": "Database service temporarily unavailable",
            "error_type": "service_unavailable",
            "request_id": "req-db-1",
        }
        assert "password_hash" not in r_db.text

        r_s3 = client.get("/s3-down", headers={"X-Request-ID": "req-s3-1"})
        assert r_s3.status_code == 503
        assert r_s3.headers["X-Request-ID"] == "req-s3-1"
        assert r_s3.json() == {
            "detail": "Object storage temporarily unavailable",
            "error_type": "service_unavailable",
            "request_id": "req-s3-1",
        }
        assert "minio-internal" not in r_s3.text

        r_boom = client.get("/boom", headers={"X-Request-ID": "req-boom-1"})
        assert r_boom.status_code == 500
        assert r_boom.headers["X-Request-ID"] == "req-boom-1"
        assert r_boom.json() == {
            "detail": "An unexpected internal error occurred",
            "error_type": "internal_error",
            "request_id": "req-boom-1",
        }
        assert "SECRET_INTERNAL_STACK_DETAIL" not in r_boom.text
        assert "Traceback" not in r_boom.text

        r_http = client.get("/http-err")
        assert r_http.status_code == 404
        assert "X-Request-ID" in r_http.headers
        assert r_http.json()["error_type"] == "http_error"
        assert r_http.json()["request_id"] == r_http.headers["X-Request-ID"]

        r_val = client.post("/validate", json={"count": "bad"})
        assert r_val.status_code == 422
        assert "X-Request-ID" in r_val.headers
        assert r_val.json()["error_type"] == "http_error"
        assert r_val.json()["request_id"] == r_val.headers["X-Request-ID"]

        # Verify SQLAlchemyError subclass directly handled too
        assert issubclass(OperationalError, SQLAlchemyError)
