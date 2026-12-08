import uuid
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.gateway.auth.dependencies import AuthActor, get_db, require_admin, require_scopes
from app.gateway.middleware.rate_limit import enforce_rate_limit
from app.observability.audit import write_audit_log
from app.storage.models import ExecutionMeteringOutbox, OperationUsageRecord

router = APIRouter(tags=["Usage & Operations"])


class UsageSummaryResponse(BaseModel):
    user_id: uuid.UUID
    external_user_id: str | None = None
    total_operations: int
    completed_operations: int
    failed_operations: int
    cancelled_operations: int
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    cached_tokens: int
    reasoning_tokens: int
    media_totals: dict[str, int | float] = Field(default_factory=dict)
    by_model: dict[str, dict[str, int]] = Field(default_factory=dict)
    by_measurement_quality: dict[str, int] = Field(default_factory=dict)


class OperationUsageItemResponse(BaseModel):
    id: uuid.UUID
    execution_id: uuid.UUID
    idempotency_key: str | None = None
    user_id: uuid.UUID
    external_user_id: str | None = None
    conversation_id: uuid.UUID | None = None
    message_id: uuid.UUID | None = None
    request_id: str
    model_id: str | None = None
    engine_id: str | None = None
    operation_type: str
    status: str
    measurement_quality: str
    token_usage: dict[str, Any] = Field(default_factory=dict)
    media_usage: dict[str, Any] = Field(default_factory=dict)
    artifact_ids: list[str] = Field(default_factory=list)
    latency_ms: float | None = None
    external_operation_id: str | None = None
    error_type: str | None = None
    created_at: datetime


class OperationUsageListResponse(BaseModel):
    items: list[OperationUsageItemResponse]
    total: int
    limit: int
    offset: int


class OutboxItemResponse(BaseModel):
    id: uuid.UUID
    execution_id: uuid.UUID
    event_type: str
    status: str
    attempts: int
    last_error: str | None = None
    external_operation_id: str | None = None
    next_retry_at: datetime | None = None
    delivered_at: datetime | None = None
    created_at: datetime


class AdminOperationsResponse(BaseModel):
    operations: list[OperationUsageItemResponse]
    outbox_items: list[OutboxItemResponse]
    outbox_counts: dict[str, int]
    gateway_health: dict[str, Any]


class OutboxFlushResponse(BaseModel):
    processed: int
    delivered: int
    failed: int
    dead_letter: int
    gateway_health: dict[str, Any]


def _to_operation_item(row: OperationUsageRecord) -> OperationUsageItemResponse:
    return OperationUsageItemResponse(
        id=row.id,
        execution_id=row.execution_id,
        idempotency_key=row.idempotency_key,
        user_id=row.user_id,
        external_user_id=row.external_user_id,
        conversation_id=row.conversation_id,
        message_id=row.message_id,
        request_id=row.request_id,
        model_id=row.model_id,
        engine_id=row.engine_id,
        operation_type=row.operation_type,
        status=row.status,
        measurement_quality=row.measurement_quality,
        token_usage=dict(row.token_usage or {}),
        media_usage=dict(row.media_usage or {}),
        artifact_ids=list(row.artifact_ids or []),
        latency_ms=row.latency_ms,
        external_operation_id=row.external_operation_id,
        error_type=row.error_type,
        created_at=row.created_at,
    )


def _to_outbox_item(row: ExecutionMeteringOutbox) -> OutboxItemResponse:
    return OutboxItemResponse(
        id=row.id,
        execution_id=row.execution_id,
        event_type=row.event_type,
        status=row.status,
        attempts=row.attempts,
        last_error=row.last_error,
        external_operation_id=row.external_operation_id,
        next_retry_at=row.next_retry_at,
        delivered_at=row.delivered_at,
        created_at=row.created_at,
    )


@router.get("/api/v1/usage/summary", response_model=UsageSummaryResponse)
async def get_usage_summary(
    from_date: datetime | None = Query(default=None),
    to_date: datetime | None = Query(default=None),
    model_id: str | None = Query(default=None),
    actor: AuthActor = Depends(enforce_rate_limit),
    _scopes: AuthActor = Depends(require_scopes("usage:read")),
    db: AsyncSession = Depends(get_db),
) -> UsageSummaryResponse:
    stmt = select(OperationUsageRecord).where(OperationUsageRecord.user_id == actor.user_id)
    if from_date is not None:
        stmt = stmt.where(OperationUsageRecord.created_at >= from_date)
    if to_date is not None:
        stmt = stmt.where(OperationUsageRecord.created_at <= to_date)
    if model_id is not None:
        stmt = stmt.where(OperationUsageRecord.model_id == model_id)

    rows = (await db.scalars(stmt)).all()

    total_ops = len(rows)
    completed_ops = 0
    failed_ops = 0
    cancelled_ops = 0
    prompt_tokens = 0
    completion_tokens = 0
    total_tokens = 0
    cached_tokens = 0
    reasoning_tokens = 0
    media_totals: dict[str, int | float] = {
        "images_processed_count": 0,
        "images_generated_count": 0,
        "audio_input_seconds": 0.0,
        "audio_output_seconds": 0.0,
        "video_input_seconds": 0.0,
        "video_output_seconds": 0.0,
        "chunks_count": 0,
        "documents_ranked": 0,
        "tool_invocations": 0,
    }
    by_model: dict[str, dict[str, int]] = {}
    by_quality: dict[str, int] = {"measured": 0, "estimated": 0, "unavailable": 0}

    for row in rows:
        if row.status in ("completed", "success"):
            completed_ops += 1
        elif row.status == "cancelled":
            cancelled_ops += 1
        else:
            failed_ops += 1

        qual = row.measurement_quality or "unavailable"
        by_quality[qual] = by_quality.get(qual, 0) + 1

        tu = row.token_usage or {}
        p = int(tu.get("prompt_tokens") or 0)
        c = int(tu.get("completion_tokens") or 0)
        t = int(tu.get("total_tokens") or (p + c if (p or c) else 0))
        ca = int(tu.get("cached_tokens") or 0)
        re = int(tu.get("reasoning_tokens") or 0)

        prompt_tokens += p
        completion_tokens += c
        total_tokens += t
        cached_tokens += ca
        reasoning_tokens += re

        m_key = row.model_id or "unknown"
        bucket = by_model.setdefault(
            m_key,
            {
                "operations": 0,
                "completed_operations": 0,
                "failed_operations": 0,
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "total_tokens": 0,
                "cached_tokens": 0,
                "reasoning_tokens": 0,
            },
        )
        bucket["operations"] += 1
        if row.status in ("completed", "success"):
            bucket["completed_operations"] += 1
        elif row.status != "cancelled":
            bucket["failed_operations"] += 1
        bucket["prompt_tokens"] += p
        bucket["completion_tokens"] += c
        bucket["total_tokens"] += t
        bucket["cached_tokens"] += ca
        bucket["reasoning_tokens"] += re

        mu = row.media_usage or {}
        for k in (
            "images_processed_count",
            "images_generated_count",
            "chunks_count",
            "documents_ranked",
            "tool_invocations",
        ):
            val = mu.get(k)
            if val:
                media_totals[k] = int(media_totals[k]) + int(val)
        for k in (
            "audio_input_seconds",
            "audio_output_seconds",
            "video_input_seconds",
            "video_output_seconds",
        ):
            val = mu.get(k)
            if val:
                media_totals[k] = float(media_totals[k]) + float(val)

    return UsageSummaryResponse(
        user_id=actor.user_id,
        external_user_id=actor.external_user_id,
        total_operations=total_ops,
        completed_operations=completed_ops,
        failed_operations=failed_ops,
        cancelled_operations=cancelled_ops,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        total_tokens=total_tokens,
        cached_tokens=cached_tokens,
        reasoning_tokens=reasoning_tokens,
        media_totals=media_totals,
        by_model=by_model,
        by_measurement_quality=by_quality,
    )


@router.get("/api/v1/usage/operations", response_model=OperationUsageListResponse)
async def list_user_operations(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    conversation_id: uuid.UUID | None = Query(default=None),
    status_filter: str | None = Query(default=None, alias="status"),
    actor: AuthActor = Depends(enforce_rate_limit),
    _scopes: AuthActor = Depends(require_scopes("usage:read")),
    db: AsyncSession = Depends(get_db),
) -> OperationUsageListResponse:
    base_where = [OperationUsageRecord.user_id == actor.user_id]
    if conversation_id is not None:
        base_where.append(OperationUsageRecord.conversation_id == conversation_id)
    if status_filter is not None:
        base_where.append(OperationUsageRecord.status == status_filter)

    total = int(
        (
            await db.scalar(
                select(func.count()).select_from(OperationUsageRecord).where(*base_where)
            )
        )
        or 0
    )
    stmt = (
        select(OperationUsageRecord)
        .where(*base_where)
        .order_by(OperationUsageRecord.created_at.desc())
        .offset(offset)
        .limit(limit)
    )
    rows = (await db.scalars(stmt)).all()
    return OperationUsageListResponse(
        items=[_to_operation_item(r) for r in rows],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get("/api/v1/admin/operations", response_model=AdminOperationsResponse)
async def list_admin_operations(
    request: Request,
    limit: int = Query(default=50, ge=1, le=200),
    status_filter: str | None = Query(default=None, alias="status"),
    admin: AuthActor = Depends(require_admin),
    _scopes: AuthActor = Depends(require_scopes("usage:read", "admin")),
    _rl: AuthActor = Depends(enforce_rate_limit),
    db: AsyncSession = Depends(get_db),
) -> AdminOperationsResponse:
    _ = admin
    op_stmt = select(OperationUsageRecord)
    if status_filter is not None:
        op_stmt = op_stmt.where(OperationUsageRecord.status == status_filter)
    op_stmt = op_stmt.order_by(OperationUsageRecord.created_at.desc()).limit(limit)
    ops = (await db.scalars(op_stmt)).all()

    outbox_stmt = (
        select(ExecutionMeteringOutbox)
        .order_by(ExecutionMeteringOutbox.created_at.desc())
        .limit(limit)
    )
    outbox_rows = (await db.scalars(outbox_stmt)).all()

    counts_stmt = select(
        ExecutionMeteringOutbox.status, func.count()
    ).group_by(ExecutionMeteringOutbox.status)
    count_rows = (await db.execute(counts_stmt)).all()
    outbox_counts: dict[str, int] = {
        "pending": 0,
        "delivered": 0,
        "failed": 0,
        "dead_letter": 0,
        "total": 0,
    }
    for st, cnt in count_rows:
        outbox_counts[str(st)] = int(cnt)
        outbox_counts["total"] += int(cnt)

    gateway = request.app.state.external_platform_gateway
    gateway_health = await gateway.health()
    return AdminOperationsResponse(
        operations=[_to_operation_item(r) for r in ops],
        outbox_items=[_to_outbox_item(r) for r in outbox_rows],
        outbox_counts=outbox_counts,
        gateway_health=gateway_health,
    )


@router.post("/api/v1/admin/operations/outbox/flush", response_model=OutboxFlushResponse)
async def flush_operations_outbox(
    request: Request,
    limit: int = Query(default=50, ge=1, le=500),
    ignore_backoff: bool = Query(default=False),
    admin: AuthActor = Depends(require_admin),
    _scopes: AuthActor = Depends(require_scopes("usage:write", "admin")),
    _rl: AuthActor = Depends(enforce_rate_limit),
    db: AsyncSession = Depends(get_db),
) -> OutboxFlushResponse:
    dispatcher = request.app.state.outbox_dispatcher
    summary = await dispatcher.flush_pending(
        db, limit=limit, ignore_backoff=ignore_backoff
    )
    await write_audit_log(
        db,
        action="admin.outbox.flush",
        resource_type="outbox",
        status="success",
        user_id=admin.user_id,
        api_key_id=admin.api_key_id,
        ip_address=request.client.host if request.client else None,
        details=summary,
    )
    await db.commit()
    gateway_health = await request.app.state.external_platform_gateway.health()
    return OutboxFlushResponse(
        processed=summary["processed"],
        delivered=summary["delivered"],
        failed=summary["failed"],
        dead_letter=summary["dead_letter"],
        gateway_health=gateway_health,
    )
