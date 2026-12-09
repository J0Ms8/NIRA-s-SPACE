import hmac
import logging
import uuid
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config.settings import Settings
from app.gateway.auth.dependencies import (
    AuthActor,
    actor_has_scope,
    get_db,
    get_settings_dep,
    require_scopes,
)
from app.gateway.auth.schemas import (
    ApiKeyCreatedResponse,
    ApiKeySummaryResponse,
    CreateApiKeyRequest,
    LoginRequest,
    RefreshRequest,
    RegisterRequest,
    SessionSummaryResponse,
    TokenResponse,
    UserMeResponse,
)
from app.gateway.auth.security import (
    create_access_token,
    create_refresh_token,
    decode_token,
    generate_api_key,
    hash_password,
    sha256_hex,
    verify_password,
)
from app.gateway.middleware.rate_limit import (
    enforce_auth_rate_limit,
    enforce_rate_limit,
    resolve_client_ip,
)
from app.observability.audit import write_audit_log
from app.storage.models import ApiKey, Session, User

router = APIRouter(prefix="/api/v1/auth", tags=["Authentication"])
logger = logging.getLogger("nira.gateway.auth")

_PRIVILEGED_API_KEY_SCOPES = {
    "*",
    "system:*",
    "system:read",
    "system:write",
    "models:*",
    "models:write",
    "users:*",
    "users:read",
    "users:write",
    "usage:*",
    "usage:write",
    "admin",
    "admin:*",
    "auth:*",
}


@lru_cache(maxsize=1)
def _get_dummy_password_hash() -> str:
    return hash_password("nira-constant-time-dummy-password-0001")


def _client_ip(request: Request) -> str | None:
    if not request.client or not request.client.host:
        return None
    settings = getattr(request.app.state, "settings", None)
    if settings is not None:
        return resolve_client_ip(request, settings)
    return request.client.host


async def _record_denied_audit(
    request: Request,
    *,
    action: str,
    resource_type: str,
    resource_id: str | None,
    user_id: uuid.UUID | None = None,
    details: dict[str, Any] | None = None,
) -> None:
    """Persist denied auth attempts in a dedicated session so HTTPException never drops them."""
    session_factory = getattr(request.app.state, "session_factory", None)
    if session_factory is None:
        return
    try:
        async with session_factory() as audit_db:
            await write_audit_log(
                audit_db,
                action=action,
                resource_type=resource_type,
                resource_id=resource_id,
                status="denied",
                user_id=user_id,
                ip_address=_client_ip(request),
                details=details,
            )
            await audit_db.commit()
    except Exception:
        logger.exception("Failed persisting denied auth audit log (action=%s)", action)


async def _issue_session_tokens(
    *,
    db: AsyncSession,
    user: User,
    request: Request,
    settings: Settings,
    commit: bool = True,
) -> TokenResponse:
    session_id = uuid.uuid4()
    access_token, expires_in = create_access_token(
        user_id=str(user.id),
        role=user.role,
        settings=settings,
        session_id=str(session_id),
    )
    refresh_token, refresh_exp = create_refresh_token(
        user_id=str(user.id), session_id=str(session_id), settings=settings
    )
    session = Session(
        id=session_id,
        user_id=user.id,
        refresh_token_hash=sha256_hex(refresh_token),
        ip_address=_client_ip(request),
        user_agent=request.headers.get("User-Agent"),
        expires_at=refresh_exp,
    )
    db.add(session)
    if commit:
        await db.commit()
    else:
        await db.flush()
    return TokenResponse(
        access_token=access_token,
        refresh_token=refresh_token,
        expires_in=expires_in,
        user_id=user.id,
        email=user.email,
        role=user.role,
    )


@router.post("/register", response_model=TokenResponse, status_code=status.HTTP_201_CREATED)
async def register(
    payload: RegisterRequest,
    request: Request,
    _auth_rl: None = Depends(enforce_auth_rate_limit),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings_dep),
) -> TokenResponse:
    normalized_email = payload.email.strip().lower()
    if not settings.public_registration_enabled:
        await _record_denied_audit(
            request,
            action="auth.register",
            resource_type="user",
            resource_id=normalized_email,
            details={"reason": "public_registration_disabled"},
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Public registration is disabled in this environment",
        )

    existing = await db.scalar(select(User).where(User.email == normalized_email))
    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="Email already registered"
        )

    # Public registration never grants administrator privileges.
    assigned_role = "user"
    user = User(
        email=normalized_email,
        password_hash=hash_password(payload.password),
        role=assigned_role,
        is_active=True,
    )
    db.add(user)
    await db.flush()

    await write_audit_log(
        db,
        action="auth.register",
        resource_type="user",
        resource_id=str(user.id),
        status="success",
        user_id=user.id,
        ip_address=_client_ip(request),
        details={"role": assigned_role},
    )
    return await _issue_session_tokens(
        db=db, user=user, request=request, settings=settings, commit=True
    )


@router.post(
    "/bootstrap-admin",
    response_model=TokenResponse,
    status_code=status.HTTP_201_CREATED,
)
async def bootstrap_admin(
    payload: RegisterRequest,
    request: Request,
    x_bootstrap_token: str | None = Header(default=None, alias="X-Bootstrap-Token"),
    _auth_rl: None = Depends(enforce_auth_rate_limit),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings_dep),
) -> TokenResponse:
    """Controlled initial administrator creation guarded by ADMIN_BOOTSTRAP_TOKEN."""
    normalized_email = payload.email.strip().lower()
    expected = (settings.admin_bootstrap_token or "").strip()
    if not expected:
        await _record_denied_audit(
            request,
            action="auth.bootstrap_admin",
            resource_type="user",
            resource_id=normalized_email,
            details={"reason": "bootstrap_disabled"},
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin bootstrap endpoint is disabled (configure ADMIN_BOOTSTRAP_TOKEN)",
        )

    if not x_bootstrap_token or not hmac.compare_digest(x_bootstrap_token.strip(), expected):
        await _record_denied_audit(
            request,
            action="auth.bootstrap_admin",
            resource_type="user",
            resource_id=normalized_email,
            details={"reason": "invalid_bootstrap_token"},
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid bootstrap token",
        )

    admin_count = await db.scalar(
        select(func.count()).select_from(User).where(User.role == "admin")
    )
    if (admin_count or 0) > 0:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An administrator account already exists",
        )

    existing = await db.scalar(select(User).where(User.email == normalized_email))
    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="Email already registered"
        )

    admin_user = User(
        email=normalized_email,
        password_hash=hash_password(payload.password),
        role="admin",
        is_active=True,
    )
    db.add(admin_user)
    await db.flush()

    await write_audit_log(
        db,
        action="auth.bootstrap_admin",
        resource_type="user",
        resource_id=str(admin_user.id),
        status="success",
        user_id=admin_user.id,
        ip_address=_client_ip(request),
        details={"method": "api"},
    )
    return await _issue_session_tokens(
        db=db, user=admin_user, request=request, settings=settings, commit=True
    )


@router.post("/login", response_model=TokenResponse)
async def login(
    payload: LoginRequest,
    request: Request,
    _auth_rl: None = Depends(enforce_auth_rate_limit),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings_dep),
) -> TokenResponse:
    normalized_email = payload.email.strip().lower()
    user = await db.scalar(select(User).where(User.email == normalized_email))
    if user is None:
        # Constant-time Argon2 verification to mitigate email enumeration timing oracle.
        verify_password(payload.password, _get_dummy_password_hash())
        password_ok = False
    else:
        password_ok = verify_password(payload.password, user.password_hash)

    if not user or not password_ok:
        await _record_denied_audit(
            request,
            action="auth.login",
            resource_type="user",
            resource_id=normalized_email,
            details={"reason": "invalid_credentials"},
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid email or password"
        )
    if not user.is_active:
        await _record_denied_audit(
            request,
            action="auth.login",
            resource_type="user",
            resource_id=str(user.id),
            user_id=user.id,
            details={"reason": "user_disabled"},
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="User account disabled"
        )

    await write_audit_log(
        db,
        action="auth.login",
        resource_type="user",
        resource_id=str(user.id),
        status="success",
        user_id=user.id,
        ip_address=_client_ip(request),
    )
    return await _issue_session_tokens(
        db=db, user=user, request=request, settings=settings, commit=True
    )


async def _handle_refresh_reuse(
    *,
    request: Request,
    db: AsyncSession,
    session: Session,
    now: datetime,
) -> None:
    """Revoke all active sessions for the user when refresh token reuse or race is detected."""
    session_factory = getattr(request.app.state, "session_factory", None)
    if session_factory is not None:
        try:
            async with session_factory() as rev_db:
                await rev_db.execute(
                    update(Session)
                    .where(Session.user_id == session.user_id, Session.revoked_at.is_(None))
                    .values(revoked_at=now)
                )
                await write_audit_log(
                    rev_db,
                    action="auth.refresh.reuse_detected",
                    resource_type="session",
                    resource_id=str(session.id),
                    status="denied",
                    user_id=session.user_id,
                    ip_address=_client_ip(request),
                    details={"reason": "revoked_refresh_token_reused"},
                )
                await rev_db.commit()
        except Exception:
            logger.exception("Failed persisting refresh reuse revocation")
    else:
        await db.execute(
            update(Session)
            .where(Session.user_id == session.user_id, Session.revoked_at.is_(None))
            .values(revoked_at=now)
        )
        await write_audit_log(
            db,
            action="auth.refresh.reuse_detected",
            resource_type="session",
            resource_id=str(session.id),
            status="denied",
            user_id=session.user_id,
            ip_address=_client_ip(request),
            details={"reason": "revoked_refresh_token_reused"},
        )
        await db.commit()


@router.post("/refresh", response_model=TokenResponse)
async def refresh_session(
    payload: RefreshRequest,
    request: Request,
    _auth_rl: None = Depends(enforce_auth_rate_limit),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings_dep),
) -> TokenResponse:
    try:
        claims = decode_token(payload.refresh_token, settings)
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid refresh token"
        ) from exc

    if claims.get("type") != "refresh":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token type"
        )

    token_hash = sha256_hex(payload.refresh_token)
    stmt = select(Session).where(Session.refresh_token_hash == token_hash)
    bind = db.bind
    if bind is not None and getattr(getattr(bind, "dialect", None), "name", "") != "sqlite":
        stmt = stmt.with_for_update()
    session = await db.scalar(stmt)
    now = datetime.now(UTC)
    if not session:
        await _record_denied_audit(
            request,
            action="auth.refresh",
            resource_type="session",
            resource_id=str(claims.get("sid")) if claims.get("sid") else None,
            details={"reason": "session_not_found"},
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Session revoked or not found"
        )
    if session.revoked_at is not None:
        await _handle_refresh_reuse(request=request, db=db, session=session, now=now)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Session revoked or not found"
        )
    exp = session.expires_at
    if exp.tzinfo is None:
        exp = exp.replace(tzinfo=UTC)
    if exp <= now:
        await _record_denied_audit(
            request,
            action="auth.refresh",
            resource_type="session",
            resource_id=str(session.id),
            user_id=session.user_id,
            details={"reason": "session_expired"},
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Refresh session expired"
        )

    user = await db.get(User, session.user_id)
    if not user or not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="User inactive or missing"
        )

    # Atomically claim the refresh session so concurrent rotation requests cannot race.
    claim_res = await db.execute(
        update(Session)
        .where(Session.id == session.id, Session.revoked_at.is_(None))
        .values(revoked_at=now)
    )
    if (claim_res.rowcount or 0) == 0:
        await db.rollback()
        await _handle_refresh_reuse(request=request, db=db, session=session, now=now)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Session revoked or not found"
        )
    db.expire(session)

    return await _issue_session_tokens(
        db=db, user=user, request=request, settings=settings, commit=True
    )


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(
    payload: RefreshRequest,
    request: Request,
    actor: AuthActor = Depends(enforce_rate_limit),
    db: AsyncSession = Depends(get_db),
) -> None:
    token_hash = sha256_hex(payload.refresh_token)
    session = await db.scalar(
        select(Session).where(
            Session.refresh_token_hash == token_hash,
            Session.user_id == actor.user_id,
        )
    )
    if session and session.revoked_at is None:
        session.revoked_at = datetime.now(UTC)
    await write_audit_log(
        db,
        action="auth.logout",
        resource_type="session",
        resource_id=str(session.id) if session else None,
        status="success",
        user_id=actor.user_id,
        ip_address=_client_ip(request),
    )
    await db.commit()


@router.get("/me", response_model=UserMeResponse)
async def me(
    actor: AuthActor = Depends(enforce_rate_limit),
    db: AsyncSession = Depends(get_db),
) -> UserMeResponse:
    user = await db.get(User, actor.user_id)
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    return UserMeResponse(
        id=user.id,
        email=user.email,
        role=user.role,
        external_user_id=user.external_user_id,
        scopes=list(actor.scopes),
        is_active=user.is_active,
        auth_type=actor.auth_type,
        created_at=user.created_at,
    )


@router.get("/sessions", response_model=list[SessionSummaryResponse])
async def list_sessions(
    actor: AuthActor = Depends(enforce_rate_limit),
    _scopes: AuthActor = Depends(require_scopes("account:read")),
    db: AsyncSession = Depends(get_db),
) -> list[SessionSummaryResponse]:
    stmt = (
        select(Session)
        .where(Session.user_id == actor.user_id)
        .order_by(Session.created_at.desc())
    )
    rows = (await db.scalars(stmt)).all()
    return [
        SessionSummaryResponse(
            id=row.id,
            ip_address=row.ip_address,
            user_agent=row.user_agent,
            expires_at=row.expires_at,
            revoked_at=row.revoked_at,
            created_at=row.created_at,
        )
        for row in rows
    ]


@router.delete("/sessions/{session_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_session(
    session_id: uuid.UUID,
    request: Request,
    actor: AuthActor = Depends(enforce_rate_limit),
    _scopes: AuthActor = Depends(require_scopes("account:write")),
    db: AsyncSession = Depends(get_db),
) -> None:
    session = await db.scalar(
        select(Session).where(Session.id == session_id, Session.user_id == actor.user_id)
    )
    if not session:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Session not found"
        )
    if session.revoked_at is None:
        session.revoked_at = datetime.now(UTC)
    await write_audit_log(
        db,
        action="auth.session.revoke",
        resource_type="session",
        resource_id=str(session.id),
        status="success",
        user_id=actor.user_id,
        api_key_id=actor.api_key_id,
        ip_address=_client_ip(request),
    )
    await db.commit()


@router.post(
    "/api-keys", response_model=ApiKeyCreatedResponse, status_code=status.HTTP_201_CREATED
)
async def create_api_key(
    payload: CreateApiKeyRequest,
    request: Request,
    actor: AuthActor = Depends(enforce_rate_limit),
    _scopes: AuthActor = Depends(require_scopes("auth:keys", "account:write")),
    db: AsyncSession = Depends(get_db),
) -> ApiKeyCreatedResponse:
    cleaned_scopes = [s.strip().lower() for s in payload.scopes if s and s.strip()]
    if not cleaned_scopes:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="API key must declare at least one scope",
        )
    if actor.auth_type == "api_key":
        if not actor_has_scope(actor, "auth:keys"):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="API keys must hold 'auth:keys' scope to mint new API keys",
            )
        actor_granted = {s.strip().lower() for s in actor.scopes if s and s.strip()}
        unauthorized = [
            s
            for s in cleaned_scopes
            if (s == "*" and "*" not in actor_granted) or not actor_has_scope(actor, s)
        ]
        if unauthorized:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"API key cannot grant scopes outside its own authority: {unauthorized}",
            )

    if actor.role != "admin":
        forbidden = [
            s
            for s in cleaned_scopes
            if s in _PRIVILEGED_API_KEY_SCOPES
            or s.startswith(("admin:", "system:", "users:"))
        ]
        if forbidden:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Non-admin users cannot create API keys with scopes: {forbidden}",
            )

    plaintext, prefix, key_hash = generate_api_key()
    expires_at = (
        datetime.now(UTC) + timedelta(days=payload.expires_in_days)
        if payload.expires_in_days
        else None
    )
    api_key = ApiKey(
        user_id=actor.user_id,
        name=payload.name.strip(),
        key_prefix=prefix,
        key_hash=key_hash,
        scopes=cleaned_scopes,
        rate_limit_rpm=payload.rate_limit_rpm,
        expires_at=expires_at,
    )
    db.add(api_key)
    await db.flush()

    await write_audit_log(
        db,
        action="auth.api_key.create",
        resource_type="api_key",
        resource_id=str(api_key.id),
        status="success",
        user_id=actor.user_id,
        api_key_id=actor.api_key_id or api_key.id,
        ip_address=_client_ip(request),
        details={
            "prefix": prefix,
            "scopes": cleaned_scopes,
            "created_api_key_id": str(api_key.id),
        },
    )
    await db.commit()
    return ApiKeyCreatedResponse(
        id=api_key.id,
        name=api_key.name,
        key_prefix=api_key.key_prefix,
        api_key=plaintext,
        scopes=api_key.scopes,
        rate_limit_rpm=api_key.rate_limit_rpm,
        expires_at=api_key.expires_at,
        created_at=api_key.created_at,
    )


@router.get("/api-keys", response_model=list[ApiKeySummaryResponse])
async def list_api_keys(
    actor: AuthActor = Depends(enforce_rate_limit),
    _scopes: AuthActor = Depends(require_scopes("auth:keys", "account:read", "account:write")),
    db: AsyncSession = Depends(get_db),
) -> list[ApiKeySummaryResponse]:
    stmt = (
        select(ApiKey)
        .where(ApiKey.user_id == actor.user_id)
        .order_by(ApiKey.created_at.desc())
    )
    rows = (await db.scalars(stmt)).all()
    return [
        ApiKeySummaryResponse(
            id=row.id,
            name=row.name,
            key_prefix=row.key_prefix,
            scopes=list(row.scopes),
            rate_limit_rpm=row.rate_limit_rpm,
            expires_at=row.expires_at,
            revoked_at=row.revoked_at,
            last_used_at=row.last_used_at,
            created_at=row.created_at,
        )
        for row in rows
    ]


@router.delete("/api-keys/{key_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_api_key(
    key_id: uuid.UUID,
    request: Request,
    actor: AuthActor = Depends(enforce_rate_limit),
    _scopes: AuthActor = Depends(require_scopes("auth:keys", "account:write")),
    db: AsyncSession = Depends(get_db),
) -> None:
    api_key = await db.scalar(
        select(ApiKey).where(ApiKey.id == key_id, ApiKey.user_id == actor.user_id)
    )
    if not api_key:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="API key not found"
        )
    if api_key.revoked_at is None:
        api_key.revoked_at = datetime.now(UTC)
    await write_audit_log(
        db,
        action="auth.api_key.revoke",
        resource_type="api_key",
        resource_id=str(api_key.id),
        status="success",
        user_id=actor.user_id,
        api_key_id=actor.api_key_id or api_key.id,
        ip_address=_client_ip(request),
        details={"revoked_api_key_id": str(api_key.id)},
    )
    await db.commit()
