import asyncio
import json
import os
import time
import uuid

import asyncpg
import httpx
import pytest

from app.config.settings import Settings


def _live_gate_enabled() -> bool:
    return os.getenv("RUN_INFRA_TESTS") == "1"


def _live_ollama_enabled() -> bool:
    return os.getenv("RUN_OLLAMA_TESTS") == "1"


def _live_backend_url() -> str:
    return os.getenv("LIVE_BACKEND_URL", "http://127.0.0.1:8000").rstrip("/")


def _pg_dsn() -> str:
    url = Settings(environment="development").database_url
    return url.replace("postgresql+asyncpg://", "postgresql://", 1)


@pytest.mark.skipif(
    not _live_gate_enabled(),
    reason="Set RUN_INFRA_TESTS=1 against live Docker Postgres + backend",
)
async def test_live_postgres_auth_commit_atomicity_and_denied_audit() -> None:
    base_url = _live_backend_url()
    conn = await asyncpg.connect(_pg_dsn())
    try:
        async with httpx.AsyncClient(base_url=base_url, timeout=15.0) as client:
            live = await client.get("/api/v1/system/live")
            if live.status_code != 200:
                pytest.skip(f"Live Docker backend not reachable at {base_url}")

            # 1. Zero-delay immediate /auth/me right after POST /auth/register (5x)
            last_reg: dict | None = None
            last_pwd = "GateAtomicPassword123!"
            for i in range(5):
                email = f"atomic-{uuid.uuid4().hex[:10]}-{i}@example.com"
                reg = await client.post(
                    "/api/v1/auth/register",
                    json={"email": email, "password": last_pwd},
                )
                assert reg.status_code == 201, reg.text
                reg_data = reg.json()
                assert reg_data["role"] == "user"
                me = await client.get(
                    "/api/v1/auth/me",
                    headers={"Authorization": f"Bearer {reg_data['access_token']}"},
                )
                assert me.status_code == 200, f"Immediate /me failed on attempt {i}: {me.text}"
                assert me.json()["email"] == email
                last_reg = reg_data

            assert last_reg is not None
            user_headers = {"Authorization": f"Bearer {last_reg['access_token']}"}

            # 2. Zero-delay immediate GET /api/v1/models right after POST /auth/api-keys (3x)
            for i in range(3):
                k_res = await client.post(
                    "/api/v1/auth/api-keys",
                    headers=user_headers,
                    json={"name": f"atomic-key-{i}", "scopes": ["models:read"]},
                )
                assert k_res.status_code == 201, k_res.text
                raw_key = k_res.json()["api_key"]
                models_res = await client.get("/api/v1/models", headers={"X-API-Key": raw_key})
                assert models_res.status_code == 200, (
                    f"Immediate API-key use failed on attempt {i}: {models_res.text}"
                )

            # 3. Immediate refresh rotation atomicity
            ref = await client.post(
                "/api/v1/auth/refresh",
                json={"refresh_token": last_reg["refresh_token"]},
            )
            assert ref.status_code == 200, ref.text
            reused = await client.post(
                "/api/v1/auth/refresh",
                json={"refresh_token": last_reg["refresh_token"]},
            )
            assert reused.status_code == 401
            me_rotated = await client.get(
                "/api/v1/auth/me",
                headers={"Authorization": f"Bearer {ref.json()['access_token']}"},
            )
            assert me_rotated.status_code == 200

            # 4. Denied login persists AuditLog(status='denied') despite HTTPException(401)
            bad_email = f"denied-login-{uuid.uuid4().hex[:8]}@example.com"
            denied_login = await client.post(
                "/api/v1/auth/login",
                json={"email": bad_email, "password": "wrong-password"},
            )
            assert denied_login.status_code == 401

            denied_boot = await client.post(
                "/api/v1/auth/bootstrap-admin",
                headers={"X-Bootstrap-Token": "invalid-bootstrap-token-attempt"},
                json={"email": bad_email, "password": "GateAdminPassword123!"},
            )
            assert denied_boot.status_code == 403

        denied_rows = await conn.fetch(
            "SELECT action, status FROM audit_logs WHERE resource_id = $1 AND status = 'denied'",
            bad_email,
        )
        actions = {row["action"] for row in denied_rows}
        assert "auth.login" in actions, f"Missing denied auth.login audit row: {denied_rows}"
        assert "auth.bootstrap_admin" in actions, (
            f"Missing denied auth.bootstrap_admin audit row: {denied_rows}"
        )
    finally:
        await conn.close()


@pytest.mark.skipif(
    not (_live_gate_enabled() and _live_ollama_enabled()),
    reason="Set RUN_INFRA_TESTS=1 and RUN_OLLAMA_TESTS=1 against live Docker backend + Ollama",
)
async def test_live_tcp_sse_cancellation_persists_audit_without_partial_message() -> None:
    base_url = _live_backend_url()
    conn = await asyncpg.connect(_pg_dsn())
    conv_id = uuid.uuid4()
    try:
        async with httpx.AsyncClient(base_url=base_url, timeout=60.0) as client:
            email = f"sse-cancel-{uuid.uuid4().hex[:8]}@example.com"
            reg = await client.post(
                "/api/v1/auth/register",
                json={"email": email, "password": "SseCancelPassword123!"},
            )
            assert reg.status_code == 201, reg.text
            reg_data = reg.json()
            user_id = uuid.UUID(reg_data["user_id"])
            headers = {"Authorization": f"Bearer {reg_data['access_token']}"}

            mh = await client.get("/api/v1/models/health", headers=headers)
            assert mh.status_code == 200, mh.text

            await conn.execute(
                "INSERT INTO conversations "
                "(id, user_id, title, default_mode, created_at, updated_at) "
                "VALUES ($1, $2, 'Live TCP SSE Cancel', 'AUTO', NOW(), NOW())",
                conv_id,
                user_id,
            )

            # Force disconnect immediately after receiving the first content delta over real TCP
            got_delta = False
            async with client.stream(
                "POST",
                "/api/v1/chat/stream",
                headers=headers,
                json={
                    "model": "nira-general",
                    "conversation_id": str(conv_id),
                    "messages": [
                        {
                            "role": "user",
                            "content": (
                                "Escribe una lista numerada del 1 al 250 con una explicación "
                                "de dos oraciones para cada número."
                            ),
                        }
                    ],
                    "max_tokens": 300,
                    "temperature": 0.2,
                },
            ) as resp:
                assert resp.status_code == 200, resp.text
                async for line in resp.aiter_lines():
                    if line.startswith("data: ") and line != "data: [DONE]":
                        payload = json.loads(line[6:])
                        choices = payload.get("choices") or []
                        if choices and (choices[0].get("delta") or {}).get("content"):
                            got_delta = True
                            break

            assert got_delta is True, "Did not receive initial delta before disconnecting"

        # Poll briefly up to 3s for shielded finally persistence in Postgres
        audit_row = None
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            audit_row = await conn.fetchrow(
                "SELECT status, details FROM audit_logs "
                "WHERE user_id = $1 AND action = 'inference.stream' "
                "AND details->>'conversation_id' = $2 "
                "ORDER BY created_at DESC LIMIT 1",
                user_id,
                str(conv_id),
            )
            if audit_row is not None:
                break
            await asyncio.sleep(0.15)

        msg_count = await conn.fetchval(
            "SELECT COUNT(*) FROM messages WHERE conversation_id = $1",
            conv_id,
        )
        idle_in_tx = await conn.fetchval(
            "SELECT COUNT(*) FROM pg_stat_activity "
            "WHERE datname = current_database() AND state = 'idle in transaction'"
        )

        assert msg_count == 0, f"Partial message persisted despite cancellation: {msg_count}"
        assert audit_row is not None, "Missing cancelled inference.stream AuditLog in PostgreSQL"
        assert audit_row["status"] == "cancelled"
        details = (
            json.loads(audit_row["details"])
            if isinstance(audit_row["details"], str)
            else dict(audit_row["details"])
        )
        assert details.get("completed") is False
        assert idle_in_tx == 0, f"Found {idle_in_tx} lingering idle-in-transaction DB sessions"
    finally:
        await conn.close()
