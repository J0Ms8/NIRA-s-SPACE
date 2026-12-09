import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.context.artifacts import ArtifactManager
from app.core.tasks.schemas import (
    AudioSpeechTaskRequest,
    AudioTranscribeTaskRequest,
    ImageTaskRequest,
    TaskListResponse,
    TaskResponse,
    TaskStatus,
    TaskType,
    VideoTaskRequest,
)
from app.core.tasks.service import AsyncTaskService, TaskStateConflictError
from app.gateway.auth.dependencies import (
    AuthActor,
    actor_has_scope,
    get_db,
    require_scopes,
)
from app.gateway.middleware.rate_limit import enforce_rate_limit
from app.inference.errors import (
    CapabilityMismatchError,
    InferenceError,
    InferenceTimeoutError,
    InvalidInferenceRequestError,
    ModelDisabledError,
    ModelNotFoundError,
    ModelNotFoundInRuntimeError,
    RuntimeUnavailableError,
)
from app.observability.logging import request_id_ctx

router = APIRouter(prefix="/api/v1/tasks", tags=["Async Media Tasks"])


def _get_task_service(request: Request) -> AsyncTaskService:
    svc = getattr(request.app.state, "async_task_service", None)
    if svc is not None:
        return svc
    artifact_manager = getattr(request.app.state, "artifact_manager", None)
    if artifact_manager is None:
        artifact_manager = ArtifactManager(request.app.state.object_store)
    return AsyncTaskService(
        registry=request.app.state.model_registry,
        adapter_manager=request.app.state.adapter_manager,
        artifact_manager=artifact_manager,
        redis_wrapper=getattr(request.app.state, "redis_wrapper", None),
        settings=request.app.state.settings,
    )


def _resolve_request_id(request: Request) -> str | None:
    return request_id_ctx.get() or request.headers.get("X-Request-ID")


def _map_task_error(exc: InferenceError) -> HTTPException:
    if isinstance(exc, (ModelNotFoundError, ModelNotFoundInRuntimeError)):
        return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    if isinstance(exc, ModelDisabledError):
        return HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    if isinstance(exc, TaskStateConflictError):
        return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    if isinstance(exc, (CapabilityMismatchError, InvalidInferenceRequestError)):
        return HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        )
    if isinstance(exc, InferenceTimeoutError):
        return HTTPException(status_code=status.HTTP_504_GATEWAY_TIMEOUT, detail=str(exc))
    if isinstance(exc, RuntimeUnavailableError):
        return HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc))
    return HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc))


@router.post(
    "/media/image",
    response_model=TaskResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def create_image_task(
    payload: ImageTaskRequest,
    request: Request,
    actor: AuthActor = Depends(enforce_rate_limit),
    _scopes: AuthActor = Depends(require_scopes("chat:invoke", "media:write")),
    db: AsyncSession = Depends(get_db),
    service: AsyncTaskService = Depends(_get_task_service),
) -> TaskResponse:
    try:
        task, _ = await service.submit_image_task(
            db,
            actor=actor,
            payload=payload,
            request_id=_resolve_request_id(request),
        )
    except InferenceError as exc:
        raise _map_task_error(exc) from exc
    return await service.serialize_task(db, task)


@router.post(
    "/media/video",
    response_model=TaskResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def create_video_task(
    payload: VideoTaskRequest,
    request: Request,
    actor: AuthActor = Depends(enforce_rate_limit),
    _scopes: AuthActor = Depends(require_scopes("chat:invoke", "media:write")),
    db: AsyncSession = Depends(get_db),
    service: AsyncTaskService = Depends(_get_task_service),
) -> TaskResponse:
    if not request.app.state.settings.video_modality_enabled:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Video modality is deferred in Launch v1",
        )
    if payload.source_file_id is not None and not actor_has_scope(actor, "files:read"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Missing required scope: files:read",
        )
    try:
        task, _ = await service.submit_video_task(
            db,
            actor=actor,
            payload=payload,
            request_id=_resolve_request_id(request),
        )
    except InferenceError as exc:
        raise _map_task_error(exc) from exc
    return await service.serialize_task(db, task)


@router.post(
    "/audio/transcribe",
    response_model=TaskResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def create_audio_transcribe_task(
    payload: AudioTranscribeTaskRequest,
    request: Request,
    actor: AuthActor = Depends(enforce_rate_limit),
    _scopes: AuthActor = Depends(require_scopes("chat:invoke", "media:write")),
    _file_scope: AuthActor = Depends(require_scopes("files:read")),
    db: AsyncSession = Depends(get_db),
    service: AsyncTaskService = Depends(_get_task_service),
) -> TaskResponse:
    try:
        task, _ = await service.submit_audio_transcribe_task(
            db,
            actor=actor,
            payload=payload,
            request_id=_resolve_request_id(request),
        )
    except InferenceError as exc:
        raise _map_task_error(exc) from exc
    return await service.serialize_task(db, task)


@router.post(
    "/audio/speech",
    response_model=TaskResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def create_audio_speech_task(
    payload: AudioSpeechTaskRequest,
    request: Request,
    actor: AuthActor = Depends(enforce_rate_limit),
    _scopes: AuthActor = Depends(require_scopes("chat:invoke", "media:write")),
    db: AsyncSession = Depends(get_db),
    service: AsyncTaskService = Depends(_get_task_service),
) -> TaskResponse:
    try:
        task, _ = await service.submit_audio_speech_task(
            db,
            actor=actor,
            payload=payload,
            request_id=_resolve_request_id(request),
        )
    except InferenceError as exc:
        raise _map_task_error(exc) from exc
    return await service.serialize_task(db, task)


@router.get("", response_model=TaskListResponse)
async def list_tasks(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    status_filter: TaskStatus | None = Query(default=None, alias="status"),
    task_type: TaskType | None = Query(default=None),
    actor: AuthActor = Depends(enforce_rate_limit),
    _scopes: AuthActor = Depends(
        require_scopes("chat:invoke", "media:write", "media:read", "tasks:read")
    ),
    db: AsyncSession = Depends(get_db),
    service: AsyncTaskService = Depends(_get_task_service),
) -> TaskListResponse:
    rows, total = await service.list_tasks(
        db,
        actor=actor,
        status_filter=status_filter,
        task_type=task_type,
        limit=limit,
        offset=offset,
    )
    items = [await service.serialize_task(db, row) for row in rows]
    return TaskListResponse(items=items, total=total, limit=limit, offset=offset)


@router.get("/{task_id}", response_model=TaskResponse)
async def get_task(
    task_id: uuid.UUID,
    actor: AuthActor = Depends(enforce_rate_limit),
    _scopes: AuthActor = Depends(
        require_scopes("chat:invoke", "media:write", "media:read", "tasks:read")
    ),
    db: AsyncSession = Depends(get_db),
    service: AsyncTaskService = Depends(_get_task_service),
) -> TaskResponse:
    try:
        row = await service.get_task(db, actor=actor, task_id=task_id)
    except InferenceError as exc:
        raise _map_task_error(exc) from exc
    return await service.serialize_task(db, row)


@router.post("/{task_id}/cancel", response_model=TaskResponse)
async def cancel_task(
    task_id: uuid.UUID,
    actor: AuthActor = Depends(enforce_rate_limit),
    _scopes: AuthActor = Depends(require_scopes("chat:invoke", "media:write", "tasks:write")),
    db: AsyncSession = Depends(get_db),
    service: AsyncTaskService = Depends(_get_task_service),
) -> TaskResponse:
    try:
        row = await service.cancel_task(db, actor=actor, task_id=task_id)
    except InferenceError as exc:
        raise _map_task_error(exc) from exc
    return await service.serialize_task(db, row)
