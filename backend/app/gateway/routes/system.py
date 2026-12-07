from fastapi import APIRouter, Request

from app.observability.schemas import QueueLaneInfo, SystemHealthResponse
from app.observability.telemetry import build_system_health, collect_queue_lanes

router = APIRouter(prefix="/api/v1/system", tags=["System & Observability"])


@router.get("/health", response_model=SystemHealthResponse)
async def system_health(request: Request) -> SystemHealthResponse:
    return await build_system_health(
        settings=request.app.state.settings,
        engine=request.app.state.engine,
        redis_wrapper=request.app.state.redis_wrapper,
        object_store=request.app.state.object_store,
    )


@router.get("/queues", response_model=list[QueueLaneInfo])
async def system_queues(request: Request) -> list[QueueLaneInfo]:
    return await collect_queue_lanes(request.app.state.redis_wrapper)
