import uuid
from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.context.conversations import ConversationService
from app.core.context.schemas import ArtifactReference
from app.gateway.auth.dependencies import AuthActor, get_db, require_scopes
from app.gateway.middleware.rate_limit import enforce_rate_limit
from app.inference.errors import InvalidInferenceRequestError, ModelNotFoundError
from app.observability.audit import write_audit_log
from app.storage.models import Conversation, Message

router = APIRouter(prefix="/api/v1/conversations", tags=["Conversations"])


class ConversationCreateRequest(BaseModel):
    title: str | None = Field(default=None, max_length=255)
    default_mode: str = Field(default="AUTO", max_length=16)
    default_model_id: str | None = Field(default=None, max_length=128)


class ConversationUpdateRequest(BaseModel):
    title: str | None = Field(default=None, max_length=255)
    default_mode: str | None = Field(default=None, max_length=16)
    default_model_id: str | None = Field(default=None, max_length=128)
    archived: bool | None = None
    status: Literal["active", "archived"] | None = None


class ConversationResponse(BaseModel):
    id: uuid.UUID
    user_id: uuid.UUID
    title: str
    default_mode: str
    default_model_id: str | None = None
    status: str = "active"
    archived: bool = False
    archived_at: datetime | None = None
    message_count: int = 0
    created_at: datetime
    updated_at: datetime
    last_message_at: datetime | None = None


class ConversationDetailResponse(ConversationResponse):
    summary_text: str | None = None
    summary_updated_at: datetime | None = None
    structured_memory: dict[str, Any] = Field(default_factory=dict)


class MessageArtifactBadgeResponse(BaseModel):
    id: uuid.UUID
    file_id: uuid.UUID
    original_filename: str
    filename: str
    mime_type: str
    modality: str
    artifact_type: str
    role: str
    role_in_message: str
    size_bytes: int | None = None
    source_model_id: str | None = None
    summary: str | None = None


class ConversationMessageResponse(BaseModel):
    id: uuid.UUID
    conversation_id: uuid.UUID
    role: str
    content: str
    model_used_id: str | None = None
    routing_decision: dict[str, Any] | None = None
    token_usage: dict[str, Any] | None = None
    latency_ms: float | None = None
    execution_id: uuid.UUID | None = None
    artifact_ids: list[str] = Field(default_factory=list)
    artifacts: list[MessageArtifactBadgeResponse] = Field(default_factory=list)
    attachments: list[dict[str, Any]] = Field(default_factory=list)
    context_meta: dict[str, Any] | None = None
    created_at: datetime


def _get_conv_service(request: Request) -> ConversationService:
    svc = getattr(request.app.state, "conversation_service", None)
    if svc is None:
        return ConversationService()
    return svc


def _to_conv_detail(
    conv: Conversation,
    *,
    message_count: int = 0,
) -> ConversationDetailResponse:
    is_archived = conv.archived_at is not None
    return ConversationDetailResponse(
        id=conv.id,
        user_id=conv.user_id,
        title=conv.title,
        default_mode=conv.default_mode,
        default_model_id=conv.default_model_id,
        status="archived" if is_archived else "active",
        archived=is_archived,
        archived_at=conv.archived_at,
        message_count=message_count,
        created_at=conv.created_at,
        updated_at=conv.updated_at,
        last_message_at=conv.last_message_at,
        summary_text=conv.summary_text,
        summary_updated_at=conv.summary_updated_at,
        structured_memory=dict(conv.structured_memory or {}),
    )


def _to_conv_summary(conv: Conversation, *, message_count: int = 0) -> ConversationResponse:
    is_archived = conv.archived_at is not None
    return ConversationResponse(
        id=conv.id,
        user_id=conv.user_id,
        title=conv.title,
        default_mode=conv.default_mode,
        default_model_id=conv.default_model_id,
        status="archived" if is_archived else "active",
        archived=is_archived,
        archived_at=conv.archived_at,
        message_count=message_count,
        created_at=conv.created_at,
        updated_at=conv.updated_at,
        last_message_at=conv.last_message_at,
    )


def _to_artifact_badge(ref: ArtifactReference) -> MessageArtifactBadgeResponse:
    return MessageArtifactBadgeResponse(
        id=ref.file_id,
        file_id=ref.file_id,
        original_filename=ref.filename,
        filename=ref.filename,
        mime_type=ref.mime_type,
        modality=ref.file_type,
        artifact_type=ref.artifact_type,
        role=ref.role,
        role_in_message=ref.role,
        size_bytes=ref.size_bytes,
        source_model_id=ref.source_model_id,
        summary=ref.summary,
    )


def _to_message_response(
    msg: Message,
    artifacts: list[ArtifactReference],
) -> ConversationMessageResponse:
    return ConversationMessageResponse(
        id=msg.id,
        conversation_id=msg.conversation_id,
        role=msg.role,
        content=msg.content,
        model_used_id=msg.model_used_id,
        routing_decision=msg.routing_decision,
        token_usage=msg.token_usage,
        latency_ms=msg.latency_ms,
        execution_id=msg.execution_id,
        artifact_ids=list(msg.artifact_ids or []),
        artifacts=[_to_artifact_badge(a) for a in artifacts],
        attachments=list(msg.attachments or []),
        context_meta=msg.context_meta,
        created_at=msg.created_at,
    )


@router.post(
    "",
    response_model=ConversationDetailResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_conversation(
    payload: ConversationCreateRequest,
    request: Request,
    actor: AuthActor = Depends(enforce_rate_limit),
    _scopes: AuthActor = Depends(require_scopes("conversations:write")),
    db: AsyncSession = Depends(get_db),
    svc: ConversationService = Depends(_get_conv_service),
) -> ConversationDetailResponse:
    try:
        conv = await svc.create_conversation(
            db,
            user_id=actor.user_id,
            title=payload.title,
            default_mode=payload.default_mode,
            default_model_id=payload.default_model_id,
        )
    except ModelNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except InvalidInferenceRequestError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc

    await write_audit_log(
        db,
        action="conversation.create",
        resource_type="conversation",
        resource_id=str(conv.id),
        status="success",
        user_id=actor.user_id,
        api_key_id=actor.api_key_id,
        ip_address=request.client.host if request.client else None,
        details={"title": conv.title, "default_mode": conv.default_mode},
    )
    await db.commit()
    await db.refresh(conv)
    return _to_conv_detail(conv, message_count=0)


@router.get("", response_model=list[ConversationResponse])
async def list_conversations(
    include_archived: bool = Query(default=False),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    actor: AuthActor = Depends(enforce_rate_limit),
    _scopes: AuthActor = Depends(require_scopes("conversations:read")),
    db: AsyncSession = Depends(get_db),
    svc: ConversationService = Depends(_get_conv_service),
) -> list[ConversationResponse]:
    rows = await svc.list_conversations(
        db,
        user_id=actor.user_id,
        include_archived=include_archived,
        limit=limit,
        offset=offset,
    )
    counts = await svc.count_messages_map(db, [c.id for c in rows])
    return [_to_conv_summary(c, message_count=counts.get(c.id, 0)) for c in rows]


@router.get("/{conversation_id}", response_model=ConversationDetailResponse)
async def get_conversation(
    conversation_id: uuid.UUID,
    actor: AuthActor = Depends(enforce_rate_limit),
    _scopes: AuthActor = Depends(require_scopes("conversations:read")),
    db: AsyncSession = Depends(get_db),
    svc: ConversationService = Depends(_get_conv_service),
) -> ConversationDetailResponse:
    conv = await svc.get_conversation(
        db, user_id=actor.user_id, conversation_id=conversation_id
    )
    if conv is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Conversation not found for current user",
        )
    counts = await svc.count_messages_map(db, [conv.id])
    return _to_conv_detail(conv, message_count=counts.get(conv.id, 0))


@router.patch("/{conversation_id}", response_model=ConversationDetailResponse)
async def update_conversation(
    conversation_id: uuid.UUID,
    payload: ConversationUpdateRequest,
    request: Request,
    actor: AuthActor = Depends(enforce_rate_limit),
    _scopes: AuthActor = Depends(require_scopes("conversations:write")),
    db: AsyncSession = Depends(get_db),
    svc: ConversationService = Depends(_get_conv_service),
) -> ConversationDetailResponse:
    kwargs: dict[str, Any] = {}
    if "title" in payload.model_fields_set and payload.title is not None:
        kwargs["title"] = payload.title
    if "default_mode" in payload.model_fields_set and payload.default_mode is not None:
        kwargs["default_mode"] = payload.default_mode
    if "default_model_id" in payload.model_fields_set:
        kwargs["default_model_id"] = payload.default_model_id
    if "archived" in payload.model_fields_set and payload.archived is not None:
        kwargs["archived"] = payload.archived
    elif "status" in payload.model_fields_set and payload.status is not None:
        kwargs["archived"] = payload.status == "archived"

    try:
        conv = await svc.update_conversation(
            db,
            user_id=actor.user_id,
            conversation_id=conversation_id,
            **kwargs,
        )
    except ModelNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except InvalidInferenceRequestError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc

    if conv is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Conversation not found for current user",
        )

    await write_audit_log(
        db,
        action="conversation.update",
        resource_type="conversation",
        resource_id=str(conv.id),
        status="success",
        user_id=actor.user_id,
        api_key_id=actor.api_key_id,
        ip_address=request.client.host if request.client else None,
        details={k: str(v) if isinstance(v, uuid.UUID) else v for k, v in kwargs.items()},
    )
    await db.commit()
    await db.refresh(conv)
    counts = await svc.count_messages_map(db, [conv.id])
    return _to_conv_detail(conv, message_count=counts.get(conv.id, 0))


@router.delete("/{conversation_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_conversation(
    conversation_id: uuid.UUID,
    request: Request,
    actor: AuthActor = Depends(enforce_rate_limit),
    _scopes: AuthActor = Depends(require_scopes("conversations:write")),
    db: AsyncSession = Depends(get_db),
    svc: ConversationService = Depends(_get_conv_service),
) -> Response:
    deleted = await svc.delete_conversation(
        db, user_id=actor.user_id, conversation_id=conversation_id
    )
    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Conversation not found for current user",
        )
    await write_audit_log(
        db,
        action="conversation.delete",
        resource_type="conversation",
        resource_id=str(conversation_id),
        status="success",
        user_id=actor.user_id,
        api_key_id=actor.api_key_id,
        ip_address=request.client.host if request.client else None,
    )
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/{conversation_id}/messages", response_model=list[ConversationMessageResponse])
async def list_conversation_messages(
    conversation_id: uuid.UUID,
    limit: int = Query(default=200, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    actor: AuthActor = Depends(enforce_rate_limit),
    _scopes: AuthActor = Depends(require_scopes("conversations:read")),
    db: AsyncSession = Depends(get_db),
    svc: ConversationService = Depends(_get_conv_service),
) -> list[ConversationMessageResponse]:
    messages = await svc.list_messages(
        db,
        user_id=actor.user_id,
        conversation_id=conversation_id,
        limit=limit,
        offset=offset,
    )
    if messages is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Conversation not found for current user",
        )
    art_map = await svc.get_message_artifacts_map(
        db,
        user_id=actor.user_id,
        message_ids=[m.id for m in messages],
    )
    return [_to_message_response(m, art_map.get(m.id, [])) for m in messages]
