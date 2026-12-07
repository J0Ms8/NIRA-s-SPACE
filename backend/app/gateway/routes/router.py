from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.decision.schemas import DecisionEngineHealth
from app.core.router.schemas import (
    RouterClassifyRequest,
    RouterPreviewRequest,
    RouterResolveRequest,
    RoutingDecision,
    TaskAnalysis,
)
from app.core.router.service import NiraRouterService
from app.gateway.auth.dependencies import AuthActor, get_db, require_scopes
from app.gateway.middleware.rate_limit import enforce_rate_limit
from app.storage.models import Conversation

router = APIRouter(prefix="/api/v1/router", tags=["NIRA Router"])


def _get_router_service(request: Request) -> NiraRouterService:
    return request.app.state.nira_router


async def _check_conversation_access(
    db: AsyncSession, actor: AuthActor, conversation_id
) -> None:
    if conversation_id is None:
        return
    conv = await db.get(Conversation, conversation_id)
    if not conv or conv.user_id != actor.user_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Conversation not found for current user",
        )


@router.post("/classify", response_model=TaskAnalysis)
async def classify_request(
    payload: RouterClassifyRequest,
    actor: AuthActor = Depends(enforce_rate_limit),
    _scopes: AuthActor = Depends(require_scopes("router:invoke", "chat:invoke")),
    db: AsyncSession = Depends(get_db),
    nira_router: NiraRouterService = Depends(_get_router_service),
) -> TaskAnalysis:
    await _check_conversation_access(db, actor, payload.conversation_id)
    return await nira_router.classify(
        db,
        actor=actor,
        message=payload.message,
        messages=payload.messages,
        conversation_id=payload.conversation_id,
        attachments=payload.attachments,
        stream=payload.stream,
        tools=payload.tools,
        response_format=payload.response_format,
        use_llm_classifier=payload.use_llm_classifier,
    )


@router.post("/resolve", response_model=RoutingDecision)
async def resolve_analysis(
    payload: RouterResolveRequest,
    actor: AuthActor = Depends(enforce_rate_limit),
    _scopes: AuthActor = Depends(require_scopes("router:invoke", "chat:invoke")),
    db: AsyncSession = Depends(get_db),
    nira_router: NiraRouterService = Depends(_get_router_service),
) -> RoutingDecision:
    await _check_conversation_access(db, actor, payload.conversation_id)
    return await nira_router.resolve(
        db,
        analysis=payload.analysis,
        actor=actor,
        conversation_id=payload.conversation_id,
        message_preview=payload.message_preview,
        max_tokens=payload.max_tokens,
    )


@router.get("/health", response_model=DecisionEngineHealth)
async def router_health(
    probe: bool = Query(default=False),
    actor: AuthActor = Depends(enforce_rate_limit),
    _scopes: AuthActor = Depends(require_scopes("router:read", "models:read")),
    nira_router: NiraRouterService = Depends(_get_router_service),
) -> DecisionEngineHealth:
    _ = actor
    return await nira_router.health(run_reference=probe)


@router.post("/preview", response_model=RoutingDecision)
async def preview_route(
    payload: RouterPreviewRequest,
    actor: AuthActor = Depends(enforce_rate_limit),
    _scopes: AuthActor = Depends(require_scopes("router:invoke", "chat:invoke")),
    db: AsyncSession = Depends(get_db),
    nira_router: NiraRouterService = Depends(_get_router_service),
) -> RoutingDecision:
    await _check_conversation_access(db, actor, payload.conversation_id)
    return await nira_router.route(
        db,
        actor=actor,
        message=payload.message,
        messages=payload.messages,
        conversation_id=payload.conversation_id,
        attachments=payload.attachments,
        stream=payload.stream,
        tools=payload.tools,
        response_format=payload.response_format,
        max_tokens=payload.max_tokens,
        use_llm_classifier=payload.use_llm_classifier,
    )
