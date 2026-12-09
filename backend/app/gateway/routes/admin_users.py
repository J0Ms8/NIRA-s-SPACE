import uuid
from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.gateway.auth.dependencies import AuthActor, get_db, require_admin, require_scopes
from app.gateway.middleware.rate_limit import enforce_rate_limit
from app.observability.audit import write_audit_log
from app.storage.models import ApiKey, Session, User

router = APIRouter(prefix="/api/v1/admin/users", tags=["Admin Users"])


class AdminUserResponse(BaseModel):
    id: uuid.UUID
    email: str
    role: str
    is_active: bool
    external_user_id: str | None = None
    created_at: datetime
    updated_at: datetime


class AdminUserUpdateRequest(BaseModel):
    is_active: bool | None = None
    role: Literal["user", "admin"] | None = None
    external_user_id: str | None = Field(default=None, max_length=128)


def _to_admin_user_response(user: User) -> AdminUserResponse:
    return AdminUserResponse(
        id=user.id,
        email=user.email,
        role=user.role,
        is_active=user.is_active,
        external_user_id=user.external_user_id,
        created_at=user.created_at,
        updated_at=user.updated_at,
    )


@router.get("", response_model=list[AdminUserResponse])
async def list_admin_users(
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    admin: AuthActor = Depends(require_admin),
    _scopes: AuthActor = Depends(require_scopes("users:read", "admin")),
    _rl: AuthActor = Depends(enforce_rate_limit),
    db: AsyncSession = Depends(get_db),
) -> list[AdminUserResponse]:
    _ = admin
    stmt = select(User).order_by(User.created_at.asc()).offset(offset).limit(limit)
    rows = (await db.scalars(stmt)).all()
    return [_to_admin_user_response(u) for u in rows]


@router.patch("/{user_id}", response_model=AdminUserResponse)
async def update_admin_user(
    user_id: uuid.UUID,
    payload: AdminUserUpdateRequest,
    request: Request,
    admin: AuthActor = Depends(require_admin),
    _scopes: AuthActor = Depends(require_scopes("users:write", "admin")),
    _rl: AuthActor = Depends(enforce_rate_limit),
    db: AsyncSession = Depends(get_db),
) -> AdminUserResponse:
    user = await db.get(User, user_id)
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")

    changes: dict[str, Any] = {}
    revoke_credentials = False
    if "is_active" in payload.model_fields_set and payload.is_active is not None:
        if payload.is_active is False:
            revoke_credentials = True
        user.is_active = payload.is_active
        changes["is_active"] = payload.is_active

    if "role" in payload.model_fields_set and payload.role is not None:
        if payload.role != user.role:
            revoke_credentials = True
        user.role = payload.role
        changes["role"] = payload.role

    if "external_user_id" in payload.model_fields_set:
        cleaned = payload.external_user_id.strip() if payload.external_user_id else None
        if cleaned:
            existing = await db.scalar(
                select(User).where(User.external_user_id == cleaned, User.id != user_id)
            )
            if existing is not None:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="external_user_id is already linked to another user",
                )
        user.external_user_id = cleaned
        changes["external_user_id"] = cleaned

    if revoke_credentials:
        now = datetime.now(UTC)
        await db.execute(
            update(Session)
            .where(Session.user_id == user.id, Session.revoked_at.is_(None))
            .values(revoked_at=now)
        )
        await db.execute(
            update(ApiKey)
            .where(ApiKey.user_id == user.id, ApiKey.revoked_at.is_(None))
            .values(revoked_at=now)
        )
        changes["credentials_revoked"] = True

    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="external_user_id is already linked to another user",
        ) from exc

    await write_audit_log(
        db,
        action="admin.user.update",
        resource_type="user",
        resource_id=str(user.id),
        status="success",
        user_id=admin.user_id,
        api_key_id=admin.api_key_id,
        ip_address=request.client.host if request.client else None,
        details=changes,
    )
    await db.commit()
    await db.refresh(user)
    return _to_admin_user_response(user)
