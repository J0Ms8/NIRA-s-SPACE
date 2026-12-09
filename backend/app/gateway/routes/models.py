from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.registry.schemas import (
    DiscoveredModelItem,
    ModelDiscoverOnboardRequest,
    ModelDiscoverRequest,
    ModelDiscoveryResponse,
    ModelPublicResponse,
    ModelRegisterRequest,
    ModelsHealthResponse,
    ModelUpdateRequest,
)
from app.core.registry.service import ModelRegistryService, orm_to_public
from app.gateway.auth.dependencies import AuthActor, get_db, require_admin, require_scopes
from app.gateway.middleware.rate_limit import enforce_rate_limit
from app.inference.errors import InvalidInferenceRequestError, ModelNotFoundError
from app.observability.audit import write_audit_log

router = APIRouter(prefix="/api/v1/models", tags=["Model Registry"])


class ModelDeleteResponse(BaseModel):
    model_id: str
    action: str


def _get_registry(request: Request) -> ModelRegistryService:
    return request.app.state.model_registry


@router.get("", response_model=list[ModelPublicResponse])
async def list_models(
    enabled_only: bool = Query(default=False),
    routable_only: bool = Query(default=False),
    refresh_health: bool = Query(default=False),
    actor: AuthActor = Depends(enforce_rate_limit),
    _scopes: AuthActor = Depends(require_scopes("models:read")),
    db: AsyncSession = Depends(get_db),
    registry: ModelRegistryService = Depends(_get_registry),
) -> list[ModelPublicResponse]:
    _ = actor
    if refresh_health:
        await registry.check_health(db)
    rows = await registry.list_models(
        db, enabled_only=enabled_only, routable_only=routable_only
    )
    return [orm_to_public(r) for r in rows]


@router.get("/health", response_model=ModelsHealthResponse)
async def models_health(
    actor: AuthActor = Depends(enforce_rate_limit),
    _scopes: AuthActor = Depends(require_scopes("models:read")),
    db: AsyncSession = Depends(get_db),
    registry: ModelRegistryService = Depends(_get_registry),
) -> ModelsHealthResponse:
    _ = actor
    return await registry.check_health(db)


@router.post("/discover", response_model=ModelDiscoveryResponse)
async def discover_models(
    request: Request,
    include_vllm: bool = Query(default=False),
    payload: ModelDiscoverRequest | None = Body(default=None),
    admin: AuthActor = Depends(require_admin),
    _scopes: AuthActor = Depends(require_scopes("models:write")),
    _rl: AuthActor = Depends(enforce_rate_limit),
    db: AsyncSession = Depends(get_db),
    registry: ModelRegistryService = Depends(_get_registry),
) -> ModelDiscoveryResponse:
    effective_include_vllm = include_vllm or (payload.include_vllm if payload else False)
    register_new = payload.register_new if payload is not None else True
    result = await registry.discover_from_runtimes(
        db, include_vllm=effective_include_vllm, register_new=register_new
    )
    await write_audit_log(
        db,
        action="models.discover",
        resource_type="model",
        resource_id=None,
        status="success" if result.runtime_reachable else "degraded",
        user_id=admin.user_id,
        ip_address=request.client.host if request.client else None,
        details={
            "include_vllm": effective_include_vllm,
            "register_new": register_new,
            "runtime_reachable": result.runtime_reachable,
            "discovered_count": result.discovered_count,
            "registered_new_count": result.registered_new_count,
            "already_registered_count": result.already_registered_count,
        },
    )
    return result


@router.post("/discover/onboard", response_model=DiscoveredModelItem)
async def onboard_discovered_model(
    payload: ModelDiscoverOnboardRequest,
    request: Request,
    admin: AuthActor = Depends(require_admin),
    _scopes: AuthActor = Depends(require_scopes("models:write")),
    _rl: AuthActor = Depends(enforce_rate_limit),
    db: AsyncSession = Depends(get_db),
    registry: ModelRegistryService = Depends(_get_registry),
) -> DiscoveredModelItem:
    try:
        item = await registry.onboard_discovered_model(
            db,
            runtime=payload.runtime,
            runtime_model_id=payload.runtime_model_id,
            display_name=payload.name,
        )
    except ModelNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    await write_audit_log(
        db,
        action="models.discover.onboard",
        resource_type="model",
        resource_id=item.model_id,
        status="success",
        user_id=admin.user_id,
        ip_address=request.client.host if request.client else None,
        details={"runtime": item.runtime, "runtime_model_id": item.runtime_model_id},
    )
    return item


@router.get("/{model_id}", response_model=ModelPublicResponse)
async def get_model(
    model_id: str,
    actor: AuthActor = Depends(enforce_rate_limit),
    _scopes: AuthActor = Depends(require_scopes("models:read")),
    db: AsyncSession = Depends(get_db),
    registry: ModelRegistryService = Depends(_get_registry),
) -> ModelPublicResponse:
    _ = actor
    try:
        row = await registry.get_model(db, model_id)
        return orm_to_public(row)
    except ModelNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.post("", response_model=ModelPublicResponse, status_code=status.HTTP_201_CREATED)
async def register_model(
    payload: ModelRegisterRequest,
    request: Request,
    admin: AuthActor = Depends(require_admin),
    _scopes: AuthActor = Depends(require_scopes("models:write")),
    _rl: AuthActor = Depends(enforce_rate_limit),
    db: AsyncSession = Depends(get_db),
    registry: ModelRegistryService = Depends(_get_registry),
) -> ModelPublicResponse:
    try:
        row = await registry.register_model(db, payload)
    except InvalidInferenceRequestError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc

    await write_audit_log(
        db,
        action="models.register",
        resource_type="model",
        resource_id=row.id,
        status="success",
        user_id=admin.user_id,
        ip_address=request.client.host if request.client else None,
        details={"runtime": row.runtime, "model_name": row.runtime_model_id},
    )
    return orm_to_public(row)


@router.patch("/{model_id}", response_model=ModelPublicResponse)
async def update_model(
    model_id: str,
    payload: ModelUpdateRequest,
    request: Request,
    admin: AuthActor = Depends(require_admin),
    _scopes: AuthActor = Depends(require_scopes("models:write")),
    _rl: AuthActor = Depends(enforce_rate_limit),
    db: AsyncSession = Depends(get_db),
    registry: ModelRegistryService = Depends(_get_registry),
) -> ModelPublicResponse:
    try:
        row = await registry.update_model(db, model_id, payload)
    except ModelNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except InvalidInferenceRequestError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc

    await write_audit_log(
        db,
        action="models.update",
        resource_type="model",
        resource_id=row.id,
        status="success",
        user_id=admin.user_id,
        ip_address=request.client.host if request.client else None,
        details=payload.model_dump(exclude_unset=True),
    )
    return orm_to_public(row)


@router.delete("/{model_id}", response_model=ModelDeleteResponse)
async def delete_or_disable_model(
    model_id: str,
    request: Request,
    hard_delete: bool = Query(default=False),
    admin: AuthActor = Depends(require_admin),
    _scopes: AuthActor = Depends(require_scopes("models:write")),
    _rl: AuthActor = Depends(enforce_rate_limit),
    db: AsyncSession = Depends(get_db),
    registry: ModelRegistryService = Depends(_get_registry),
) -> ModelDeleteResponse:
    try:
        action = await registry.disable_or_delete_model(
            db, model_id, hard_delete=hard_delete
        )
    except ModelNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    await write_audit_log(
        db,
        action=f"models.{action}",
        resource_type="model",
        resource_id=model_id,
        status="success",
        user_id=admin.user_id,
        ip_address=request.client.host if request.client else None,
    )
    return ModelDeleteResponse(model_id=model_id, action=action)
