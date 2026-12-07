import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.storage.models import AuditLog


async def write_audit_log(
    db: AsyncSession,
    *,
    action: str,
    resource_type: str,
    status: str,
    user_id: uuid.UUID | None = None,
    api_key_id: uuid.UUID | None = None,
    resource_id: str | None = None,
    ip_address: str | None = None,
    details: dict[str, Any] | None = None,
) -> None:
    entry = AuditLog(
        user_id=user_id,
        api_key_id=api_key_id,
        action=action,
        resource_type=resource_type,
        resource_id=resource_id,
        status=status,
        ip_address=ip_address,
        details=details or {},
    )
    db.add(entry)
    await db.flush()
