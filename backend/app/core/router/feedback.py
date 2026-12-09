import uuid
from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.observability.audit import write_audit_log
from app.storage.models import Conversation, Message, RoutingFeedback

FeedbackCategory = Literal[
    "incorrect_task_classification",
    "incorrect_capability_requirements",
    "wrong_engine",
    "wrong_model",
    "missing_tool",
    "other",
]

FeedbackStatus = Literal[
    "pending",
    "reviewed",
    "accepted",
    "rejected",
    "incorporated_in_evaluation",
]


class SuggestedCorrection(BaseModel):
    suggested_category: str | None = Field(default=None, max_length=128)
    suggested_engine: str | None = Field(default=None, max_length=64)
    suggested_model_id: str | None = Field(default=None, max_length=128)


class RoutingFeedbackCreateRequest(BaseModel):
    conversation_id: uuid.UUID | None = None
    message_id: uuid.UUID | None = None
    request_id: str | None = Field(default=None, max_length=128)
    execution_id: uuid.UUID | None = None
    idempotency_key: str | None = Field(default=None, max_length=128)
    model_id: str | None = Field(default=None, max_length=128)
    engine_id: str | None = Field(default=None, max_length=64)
    decision_engine_version: str | None = Field(default=None, max_length=128)
    original_request_analysis: dict[str, Any] = Field(default_factory=dict)
    feedback_category: FeedbackCategory
    suggested_correction: SuggestedCorrection = Field(default_factory=SuggestedCorrection)
    user_comment: str | None = Field(default=None, max_length=2000)


class RoutingFeedbackResponse(BaseModel):
    feedback_id: uuid.UUID
    user_id: uuid.UUID
    conversation_id: uuid.UUID | None = None
    message_id: uuid.UUID | None = None
    request_id: str | None = None
    execution_id: uuid.UUID | None = None
    idempotency_key: str | None = None
    model_id: str | None = None
    engine_id: str | None = None
    decision_engine_version: str | None = None
    original_request_analysis: dict[str, Any]
    feedback_category: FeedbackCategory | str
    suggested_correction: dict[str, Any]
    user_comment: str | None = None
    status: FeedbackStatus | str
    reviewed_by: uuid.UUID | None = None
    reviewed_at: datetime | None = None
    created_at: datetime


class RoutingFeedbackListResponse(BaseModel):
    items: list[RoutingFeedbackResponse]
    total: int


class RoutingFeedbackReviewRequest(BaseModel):
    status: FeedbackStatus


class RoutingFeedbackExportItem(BaseModel):
    feedback_id: uuid.UUID
    status: str
    feedback_category: str
    decision_engine_version: str | None
    model_id: str | None
    engine_id: str | None
    original_request_analysis: dict[str, Any]
    suggested_correction: dict[str, Any]
    user_comment: str | None
    created_at: datetime


def serialize_feedback(row: RoutingFeedback) -> RoutingFeedbackResponse:
    return RoutingFeedbackResponse(
        feedback_id=row.id,
        user_id=row.user_id,
        conversation_id=row.conversation_id,
        message_id=row.message_id,
        request_id=row.request_id,
        execution_id=row.execution_id,
        idempotency_key=row.idempotency_key,
        model_id=row.model_id,
        engine_id=row.engine_id,
        decision_engine_version=row.decision_engine_version,
        original_request_analysis=dict(row.original_request_analysis or {}),
        feedback_category=row.feedback_category,
        suggested_correction=dict(row.suggested_correction or {}),
        user_comment=row.user_comment,
        status=row.status,
        reviewed_by=row.reviewed_by,
        reviewed_at=row.reviewed_at,
        created_at=row.created_at,
    )


async def submit_routing_feedback(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    payload: RoutingFeedbackCreateRequest,
    header_idempotency_key: str | None = None,
    ip_address: str | None = None,
) -> tuple[RoutingFeedback, bool]:
    """Create a pending routing feedback record without modifying routing weights/rules."""
    raw_idem = payload.idempotency_key or header_idempotency_key
    clean_idem = raw_idem.strip()[:128] if raw_idem and raw_idem.strip() else None

    if clean_idem:
        existing = await db.scalar(
            select(RoutingFeedback).where(
                RoutingFeedback.user_id == user_id,
                RoutingFeedback.idempotency_key == clean_idem,
            )
        )
        if existing is not None:
            return existing, True

    if payload.conversation_id is not None:
        conv = await db.get(Conversation, payload.conversation_id)
        if conv is None or conv.user_id != user_id:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Conversation not found",
            )

    if payload.message_id is not None:
        msg = await db.get(Message, payload.message_id)
        if msg is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Message not found",
            )
        parent_conv = await db.get(Conversation, msg.conversation_id)
        if parent_conv is None or parent_conv.user_id != user_id:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Message not found",
            )
        if payload.conversation_id is not None and msg.conversation_id != payload.conversation_id:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Message not found in specified conversation",
            )

    if (
        payload.conversation_id is None
        and payload.message_id is None
        and not (payload.request_id and payload.request_id.strip())
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="At least one of conversation_id, message_id, or request_id is required",
        )

    row = RoutingFeedback(
        user_id=user_id,
        conversation_id=payload.conversation_id,
        message_id=payload.message_id,
        request_id=payload.request_id.strip() if payload.request_id else None,
        execution_id=payload.execution_id,
        idempotency_key=clean_idem,
        model_id=payload.model_id,
        engine_id=payload.engine_id,
        decision_engine_version=payload.decision_engine_version,
        original_request_analysis=dict(payload.original_request_analysis),
        feedback_category=payload.feedback_category,
        suggested_correction=payload.suggested_correction.model_dump(exclude_none=True),
        user_comment=payload.user_comment.strip() if payload.user_comment else None,
        status="pending",
    )
    db.add(row)
    await db.flush()

    await write_audit_log(
        db,
        action="router.feedback.submit",
        resource_type="routing_feedback",
        resource_id=str(row.id),
        status="success",
        user_id=user_id,
        ip_address=ip_address,
        details={
            "category": row.feedback_category,
            "model_id": row.model_id,
            "engine_id": row.engine_id,
            "feedback_status": row.status,
        },
    )
    return row, False


async def list_user_feedback(
    db: AsyncSession, *, user_id: uuid.UUID, limit: int = 50, offset: int = 0
) -> RoutingFeedbackListResponse:
    total = int(
        await db.scalar(
            select(func.count())
            .select_from(RoutingFeedback)
            .where(RoutingFeedback.user_id == user_id)
        )
        or 0
    )
    rows = (
        await db.scalars(
            select(RoutingFeedback)
            .where(RoutingFeedback.user_id == user_id)
            .order_by(RoutingFeedback.created_at.desc())
            .offset(offset)
            .limit(limit)
        )
    ).all()
    return RoutingFeedbackListResponse(items=[serialize_feedback(r) for r in rows], total=total)


async def list_admin_feedback(
    db: AsyncSession,
    *,
    status_filter: FeedbackStatus | None = None,
    category_filter: FeedbackCategory | None = None,
    limit: int = 100,
    offset: int = 0,
) -> RoutingFeedbackListResponse:
    stmt = select(RoutingFeedback)
    count_stmt = select(func.count()).select_from(RoutingFeedback)
    if status_filter:
        stmt = stmt.where(RoutingFeedback.status == status_filter)
        count_stmt = count_stmt.where(RoutingFeedback.status == status_filter)
    if category_filter:
        stmt = stmt.where(RoutingFeedback.feedback_category == category_filter)
        count_stmt = count_stmt.where(RoutingFeedback.feedback_category == category_filter)
    total = int(await db.scalar(count_stmt) or 0)
    rows = (
        await db.scalars(
            stmt.order_by(RoutingFeedback.created_at.desc()).offset(offset).limit(limit)
        )
    ).all()
    return RoutingFeedbackListResponse(items=[serialize_feedback(r) for r in rows], total=total)


async def review_feedback_status(
    db: AsyncSession,
    *,
    feedback_id: uuid.UUID,
    admin_user_id: uuid.UUID,
    new_status: FeedbackStatus,
    ip_address: str | None = None,
) -> RoutingFeedback:
    row = await db.get(RoutingFeedback, feedback_id)
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Routing feedback not found",
        )
    row.status = new_status
    row.reviewed_by = admin_user_id
    row.reviewed_at = datetime.now(UTC)
    await db.flush()
    await write_audit_log(
        db,
        action="router.feedback.review",
        resource_type="routing_feedback",
        resource_id=str(row.id),
        status="success",
        user_id=admin_user_id,
        ip_address=ip_address,
        details={"new_status": new_status},
    )
    return row
