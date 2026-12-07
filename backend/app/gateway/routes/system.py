from fastapi import APIRouter, Depends, Request

from app.gateway.auth.dependencies import AuthActor, require_admin, require_scopes
from app.gateway.middleware.rate_limit import enforce_rate_limit
from app.observability.schemas import QueueLaneInfo, SystemHealthResponse
from app.observability.telemetry import build_system_health, collect_queue_lanes

router = APIRouter(prefix="/api/v1/system", tags=["System & Observability"])


@router.get("/live")
async def system_live(request: Request) -> dict[str, str]:
    """Minimal unauthenticated liveness check without internal infrastructure details."""
    settings = request.app.state.settings
    return {"status": "ok", "environment": settings.environment}


@router.get("/health", response_model=SystemHealthResponse)
async def system_health(
    request: Request,
    admin: AuthActor = Depends(require_admin),
    _scopes: AuthActor = Depends(require_scopes("system:read")),
    _rl: AuthActor = Depends(enforce_rate_limit),
) -> SystemHealthResponse:
    _ = admin
    return await build_system_health(
        settings=request.app.state.settings,
        engine=request.app.state.engine,
        redis_wrapper=request.app.state.redis_wrapper,
        object_store=request.app.state.object_store,
    )


@router.get("/queues", response_model=list[QueueLaneInfo])
async def system_queues(
    request: Request,
    admin: AuthActor = Depends(require_admin),
    _scopes: AuthActor = Depends(require_scopes("system:read")),
    _rl: AuthActor = Depends(enforce_rate_limit),
) -> list[QueueLaneInfo]:
    _ = admin
    return await collect_queue_lanes(request.app.state.redis_wrapper)
