from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.router.shadow import (
    ShadowCandidateInfo,
    ShadowEvaluateRequest,
    ShadowEvaluationResponse,
    list_shadow_candidates,
    run_shadow_evaluation,
)
from app.gateway.auth.dependencies import AuthActor, get_db, require_admin, require_scopes
from app.gateway.middleware.rate_limit import enforce_rate_limit
from app.observability.audit import write_audit_log

router = APIRouter(prefix="/api/v1/admin/shadow", tags=["Shadow Evaluation"])


@router.get("/candidates", response_model=list[ShadowCandidateInfo])
async def get_shadow_candidates(
    request: Request,
    include_vllm: bool = Query(default=False),
    admin: AuthActor = Depends(require_admin),
    _scopes: AuthActor = Depends(require_scopes("models:read")),
    _rl: AuthActor = Depends(enforce_rate_limit),
    db: AsyncSession = Depends(get_db),
) -> list[ShadowCandidateInfo]:
    _ = admin
    return await list_shadow_candidates(
        db,
        registry=request.app.state.model_registry,
        adapter_manager=request.app.state.adapter_manager,
        settings=request.app.state.settings,
        include_vllm=include_vllm,
    )


@router.post("/evaluate", response_model=ShadowEvaluationResponse)
async def execute_shadow_evaluation(
    payload: ShadowEvaluateRequest,
    request: Request,
    admin: AuthActor = Depends(require_admin),
    _scopes: AuthActor = Depends(require_scopes("models:read")),
    _rl: AuthActor = Depends(enforce_rate_limit),
    db: AsyncSession = Depends(get_db),
) -> ShadowEvaluationResponse:
    report = await run_shadow_evaluation(
        db,
        payload=payload,
        router_service=request.app.state.nira_router,
        adapter_manager=request.app.state.adapter_manager,
        settings=request.app.state.settings,
    )
    await write_audit_log(
        db,
        action="router.shadow.evaluate",
        resource_type="router",
        resource_id=str(report.evaluation_id),
        status="success",
        user_id=admin.user_id,
        ip_address=request.client.host if request.client else None,
        details={
            "installed": report.candidates_installed,
            "skipped": report.candidates_skipped,
            "result_count": len(report.results),
        },
    )
    return report
