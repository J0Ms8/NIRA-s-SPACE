import uuid
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from datetime import UTC, datetime

import jwt
from fastapi import Depends, Header, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config.settings import Settings
from app.gateway.auth.security import decode_token, sha256_hex
from app.storage.db import get_db_session
from app.storage.models import ApiKey, User


@dataclass
class AuthActor:
    user_id: uuid.UUID
    email: str
    role: str
    auth_type: str  # "jwt" | "api_key"
    api_key_id: uuid.UUID | None
    scopes: list[str]
    rate_limit_rpm: int


def actor_has_scope(actor: AuthActor, *accepted_scopes: str) -> bool:
    """Evaluate granted scopes, supporting exact matches, '*', and '<namespace>:*'."""
    if not accepted_scopes:
        return True
    granted = {s.strip().lower() for s in actor.scopes if s and s.strip()}
    if "*" in granted:
        return True
    for candidate in accepted_scopes:
        req = candidate.strip().lower()
        if req in granted:
            return True
        if ":" in req:
            ns = req.split(":", 1)[0]
            if f"{ns}:*" in granted:
                return True
    return False


def require_scopes(*accepted_scopes: str) -> Callable[[AuthActor], AuthActor]:
    """Dependency enforcing that the authenticated actor (JWT or API key) has required scopes."""

    async def _dependency(actor: AuthActor = Depends(get_current_actor)) -> AuthActor:
        if not actor_has_scope(actor, *accepted_scopes):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Missing required scope: {' or '.join(accepted_scopes)}",
            )
        return actor

    return _dependency


async def get_settings_dep(request: Request) -> Settings:
    return request.app.state.settings


async def get_db(request: Request) -> AsyncIterator[AsyncSession]:
    async for session in get_db_session(request.app.state.session_factory):
        yield session


async def get_current_actor(
    request: Request,
    authorization: str | None = Header(default=None),
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings_dep),
) -> AuthActor:
    raw_api_key = x_api_key
    bearer_token: str | None = None

    if authorization:
        parts = authorization.split(" ", 1)
        if len(parts) == 2 and parts[0].lower() == "bearer":
            candidate = parts[1].strip()
            if candidate.startswith("nira_sk_"):
                raw_api_key = candidate
            else:
                bearer_token = candidate

    if raw_api_key:
        key_hash = sha256_hex(raw_api_key)
        stmt = (
            select(ApiKey, User)
            .join(User, ApiKey.user_id == User.id)
            .where(ApiKey.key_hash == key_hash)
        )
        row = (await db.execute(stmt)).first()
        if not row:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid API key"
            )
        api_key, user = row
        now = datetime.now(UTC)
        if api_key.revoked_at is not None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED, detail="API key revoked"
            )
        if api_key.expires_at is not None:
            exp = api_key.expires_at
            if exp.tzinfo is None:
                exp = exp.replace(tzinfo=UTC)
            if exp <= now:
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED, detail="API key expired"
                )
        if not user.is_active:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN, detail="User account disabled"
            )
        api_key.last_used_at = now
        actor = AuthActor(
            user_id=user.id,
            email=user.email,
            role=user.role,
            auth_type="api_key",
            api_key_id=api_key.id,
            scopes=list(api_key.scopes),
            rate_limit_rpm=api_key.rate_limit_rpm,
        )
        request.state.actor = actor
        return actor

    if bearer_token:
        try:
            payload = decode_token(bearer_token, settings)
        except jwt.PyJWTError as exc:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=f"Invalid or expired token: {exc}",
            ) from exc
        if payload.get("type") != "access":
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token type"
            )
        try:
            user_uuid = uuid.UUID(str(payload["sub"]))
        except (KeyError, ValueError) as exc:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED, detail="Malformed token subject"
            ) from exc
        user = await db.get(User, user_uuid)
        if not user or not user.is_active:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED, detail="User not found or inactive"
            )
        actor = AuthActor(
            user_id=user.id,
            email=user.email,
            role=user.role,
            auth_type="jwt",
            api_key_id=None,
            scopes=["*"],
            rate_limit_rpm=settings.rate_limit_default_rpm,
        )
        request.state.actor = actor
        return actor

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Authentication credentials required (Bearer JWT or X-API-Key)",
    )


async def require_admin(actor: AuthActor = Depends(get_current_actor)) -> AuthActor:
    if actor.role != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Administrator role required",
        )
    return actor
