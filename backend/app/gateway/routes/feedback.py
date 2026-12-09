import uuid

from fastapi import APIRouter, Depends, Header, Query, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.router.feedback import (
    FeedbackCategory,
    FeedbackStatus,
    RoutingFeedbackCreateRequest,
    RoutingFeedbackExportItem,
    RoutingFeedbackListResponse,
    RoutingFeedbackResponse,
    RoutingFeedbackReviewRequest,
    list_admin_feedback,
    list_user_feedback,
    review_feedback_status,
    serialize_feedback,
    submit_routing_feedback,
)
from app.gateway.auth.dependencies import AuthActor, get_db, require_admin, require_scopes
from app.gateway.middleware.rate_limit import enforce_rate_limit, resolve_client_ip

router = APIRouter(tags=["Routing Feedback"])


@router.post(
    "/api/v1/router/feedback",
    response_model=RoutingFeedbackResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_routing_feedback(
    payload: RoutingFeedbackCreateRequest,
    request: Request,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    actor: AuthActor = Depends(enforce_rate_limit),
    _scopes: AuthActor = Depends(require_scopes("chat:invoke")),
    db: AsyncSession = Depends(get_db),
) -> RoutingFeedbackResponse:
    row, _ = await submit_routing_feedback(
        db,
        user_id=actor.user_id,
        payload=payload,
        header_idempotency_key=idempotency_key,
        ip_address=resolve_client_ip(request, request.app.state.settings),
    )
    return serialize_feedback(row)


@router.get("/api/v1/router/feedback", response_model=RoutingFeedbackListResponse)
async def get_my_routing_feedback(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    actor: AuthActor = Depends(enforce_rate_limit),
    _scopes: AuthActor = Depends(require_scopes("chat:invoke")),
    db: AsyncSession = Depends(get_db),
) -> RoutingFeedbackListResponse:
    return await list_user_feedback(db, user_id=actor.user_id, limit=limit, offset=offset)


@router.get("/api/v1/admin/routing-feedback", response_model=RoutingFeedbackListResponse)
async def admin_list_routing_feedback(
    status_filter: FeedbackStatus | None = Query(default=None, alias="status"),
    category: FeedbackCategory | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    admin: AuthActor = Depends(require_admin),
    _rl: AuthActor = Depends(enforce_rate_limit),
    db: AsyncSession = Depends(get_db),
) -> RoutingFeedbackListResponse:
    _ = admin
    return await list_admin_feedback(
        db,
        status_filter=status_filter,
        category_filter=category,
        limit=limit,
        offset=offset,
    )


@router.get(
    "/api/v1/admin/routing-feedback/export",
    response_model=list[RoutingFeedbackExportItem],
)
async def admin_export_routing_feedback(
    status_filter: FeedbackStatus | None = Query(default=None, alias="status"),
    limit: int = Query(default=500, ge=1, le=2000),
    admin: AuthActor = Depends(require_admin),
    _rl: AuthActor = Depends(enforce_rate_limit),
    db: AsyncSession = Depends(get_db),
) -> list[RoutingFeedbackExportItem]:
    _ = admin
    listing = await list_admin_feedback(db, status_filter=status_filter, limit=limit, offset=0)
    return [
        RoutingFeedbackExportItem(
            feedback_id=item.feedback_id,
            status=item.status,
            feedback_category=item.feedback_category,
            decision_engine_version=item.decision_engine_version,
            model_id=item.model_id,
            engine_id=item.engine_id,
            original_request_analysis=item.original_request_analysis,
            suggested_correction=item.suggested_correction,
            user_comment=item.user_comment,
            created_at=item.created_at,
        )
        for item in listing.items
    ]


@router.patch(
    "/api/v1/admin/routing-feedback/{feedback_id}",
    response_model=RoutingFeedbackResponse,
)
async def admin_review_routing_feedback(
    feedback_id: uuid.UUID,
    payload: RoutingFeedbackReviewRequest,
    request: Request,
    admin: AuthActor = Depends(require_admin),
    _rl: AuthActor = Depends(enforce_rate_limit),
    db: AsyncSession = Depends(get_db),
) -> RoutingFeedbackResponse:
    row = await review_feedback_status(
        db,
        feedback_id=feedback_id,
        admin_user_id=admin.user_id,
        new_status=payload.status,
        ip_address=resolve_client_ip(request, request.app.state.settings),
    )
    return serialize_feedback(row)
