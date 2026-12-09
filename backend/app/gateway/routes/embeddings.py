import uuid
from typing import Any, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.context.artifacts import ArtifactManager
from app.core.rag.service import (
    RAG_VECTOR_DIMENSIONS,
    RagIngestResult,
    RagRetrieveResult,
    RagService,
)
from app.gateway.auth.dependencies import AuthActor, get_db, require_scopes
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
from app.inference.schemas import EmbeddingData, TokenUsage
from app.observability.schemas import MetricProvenance

router = APIRouter(prefix="/api/v1", tags=["Embeddings & RAG"])


class EmbeddingsAPIRequest(BaseModel):
    model: str = Field(default="nira-embed", min_length=1, max_length=128)
    input: str | list[str]
    dimensions: int | None = Field(default=RAG_VECTOR_DIMENSIONS, ge=1, le=8192)
    idempotency_key: str | None = Field(default=None, max_length=128)


class EmbeddingsAPIResponse(BaseModel):
    id: str
    object: Literal["list"] = "list"
    model: str
    model_id: str
    runtime: str
    runtime_model_id: str
    dimensions: int | None = None
    data: list[EmbeddingData]
    execution_id: uuid.UUID
    request_id: str
    external_operation_id: str | None = None
    measurement_quality: MetricProvenance = "unavailable"
    usage: TokenUsage


class RagIngestAPIRequest(BaseModel):
    file_id: uuid.UUID
    model_id: str | None = Field(default=None, max_length=128)
    chunk_size: int = Field(default=800, ge=16, le=8000)
    chunk_overlap: int = Field(default=120, ge=0, le=4000)


class RagRetrieveAPIRequest(BaseModel):
    query: str = Field(min_length=1, max_length=16000)
    file_ids: list[uuid.UUID] | None = None
    top_k: int = Field(default=5, ge=1, le=100)
    rerank: bool = False
    rerank_model_id: str | None = Field(default=None, max_length=128)
    embedding_model_id: str | None = Field(default=None, max_length=128)


def get_rag_service(request: Request) -> RagService:
    existing = getattr(request.app.state, "rag_service", None)
    if existing is not None:
        return existing

    artifact_mgr = getattr(request.app.state, "artifact_manager", None)
    if artifact_mgr is None:
        artifact_mgr = ArtifactManager(request.app.state.object_store)

    rag = RagService(
        registry=request.app.state.model_registry,
        adapter_manager=request.app.state.adapter_manager,
        artifact_manager=artifact_mgr,
        metering_service=getattr(request.app.state, "metering_service", None),
        settings=getattr(request.app.state, "settings", None),
    )
    request.app.state.rag_service = rag
    return rag


def _map_rag_error(exc: InferenceError) -> HTTPException:
    if isinstance(exc, (ModelNotFoundError, ModelNotFoundInRuntimeError)):
        return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    if isinstance(exc, ModelDisabledError):
        return HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    if isinstance(exc, (CapabilityMismatchError, InvalidInferenceRequestError)):
        return HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        )
    if isinstance(exc, InferenceTimeoutError):
        return HTTPException(status_code=status.HTTP_504_GATEWAY_TIMEOUT, detail=str(exc))
    if isinstance(exc, RuntimeUnavailableError):
        return HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc))
    return HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc))


@router.post("/embeddings", response_model=EmbeddingsAPIResponse)
async def create_embeddings(
    payload: EmbeddingsAPIRequest,
    request: Request,
    idempotency_header: str | None = Header(default=None, alias="Idempotency-Key"),
    actor: AuthActor = Depends(enforce_rate_limit),
    _scopes: AuthActor = Depends(require_scopes("chat:invoke", "rag:write")),
    db: AsyncSession = Depends(get_db),
    rag: RagService = Depends(get_rag_service),
) -> EmbeddingsAPIResponse:
    ip = request.client.host if request.client else None
    idem_key = idempotency_header or payload.idempotency_key
    try:
        res = await rag.create_embeddings(
            db,
            actor=actor,
            model=payload.model,
            inputs=payload.input,
            dimensions=payload.dimensions,
            idempotency_key=idem_key,
            ip_address=ip,
        )
    except InferenceError as exc:
        raise _map_rag_error(exc) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc

    return EmbeddingsAPIResponse(
        id=res.response.id,
        model=res.model_id,
        model_id=res.model_id,
        runtime=res.runtime,
        runtime_model_id=res.runtime_model_id,
        dimensions=res.response.dimensions,
        data=res.response.data,
        execution_id=res.execution_id,
        request_id=res.request_id,
        external_operation_id=res.external_operation_id,
        measurement_quality=res.response.measurement_quality,
        usage=res.response.usage,
    )


@router.post("/rag/ingest", response_model=RagIngestResult)
async def ingest_rag_document(
    payload: RagIngestAPIRequest,
    request: Request,
    actor: AuthActor = Depends(enforce_rate_limit),
    _scopes: AuthActor = Depends(require_scopes("files:write")),
    db: AsyncSession = Depends(get_db),
    rag: RagService = Depends(get_rag_service),
) -> RagIngestResult:
    ip = request.client.host if request.client else None
    try:
        return await rag.ingest_file(
            db,
            actor=actor,
            file_id=payload.file_id,
            model_id=payload.model_id,
            chunk_size=payload.chunk_size,
            chunk_overlap=payload.chunk_overlap,
            ip_address=ip,
        )
    except InferenceError as exc:
        raise _map_rag_error(exc) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc


@router.post("/rag/retrieve", response_model=RagRetrieveResult)
async def retrieve_rag_chunks(
    payload: RagRetrieveAPIRequest,
    request: Request,
    actor: AuthActor = Depends(enforce_rate_limit),
    _scopes: AuthActor = Depends(require_scopes("files:read")),
    db: AsyncSession = Depends(get_db),
    rag: RagService = Depends(get_rag_service),
) -> RagRetrieveResult:
    ip = request.client.host if request.client else None
    try:
        return await rag.retrieve(
            db,
            actor=actor,
            query=payload.query,
            file_ids=payload.file_ids,
            top_k=payload.top_k,
            rerank=payload.rerank,
            rerank_model_id=payload.rerank_model_id,
            embedding_model_id=payload.embedding_model_id,
            ip_address=ip,
        )
    except InferenceError as exc:
        raise _map_rag_error(exc) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc


# Ensure Any is not imported unused; keep public helper export tidy
__all__: list[Any] = ["router", "get_rag_service"]
