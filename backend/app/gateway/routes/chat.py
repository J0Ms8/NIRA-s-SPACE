import contextlib
import json
import logging
import uuid
from collections.abc import AsyncIterator
from typing import Any, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.inference_service import CoreInferenceService
from app.core.metering.service import OperationMeteringService
from app.core.router.schemas import RoutingDecision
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
from app.inference.schemas import ChatMessage, InferenceMetrics, TokenUsage
from app.observability.logging import request_id_ctx
from app.observability.schemas import MetricProvenance, MetricValue
from app.storage.models import Message, OperationUsageRecord

router = APIRouter(prefix="/api/v1/chat", tags=["Chat & Inference"])
logger = logging.getLogger("nira.gateway.chat")


class ChatCompletionRequest(BaseModel):
    model: str = Field(default="nira-auto", min_length=1, max_length=128)
    messages: list[ChatMessage] = Field(min_length=1)
    stream: bool = False
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    top_p: float | None = Field(default=None, gt=0.0, le=1.0)
    max_tokens: int | None = Field(default=None, ge=1, le=262144)
    stop: list[str] | None = None
    tools: list[dict[str, Any]] | None = None
    response_format: dict[str, Any] | Literal["json"] | None = None
    conversation_id: uuid.UUID | None = None
    timeout_seconds: float = Field(default=60.0, gt=0.0, le=600.0)
    artifact_ids: list[uuid.UUID] | None = None
    use_server_context: bool = True


class OpenAIChoiceMessage(BaseModel):
    role: Literal["assistant"] = "assistant"
    content: str
    tool_calls: list[dict[str, Any]] | None = None


class OpenAIChoice(BaseModel):
    index: int = 0
    message: OpenAIChoiceMessage
    finish_reason: str | None = "stop"


class OpenAIUsage(BaseModel):
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None


class NiraCompletionMetadata(BaseModel):
    model_id: str
    runtime: str
    runtime_model_id: str
    selection_mode: Literal["auto", "explicit"]
    conversation_id: uuid.UUID | None = None
    execution_id: uuid.UUID | None = None
    request_id: str | None = None
    message_id: uuid.UUID | None = None
    artifact_ids: list[uuid.UUID] = Field(default_factory=list)
    measurement_quality: MetricProvenance = "unavailable"
    external_operation_id: str | None = None
    context_meta: dict[str, Any] | None = None
    metrics: InferenceMetrics
    routing: RoutingDecision | None = None


class ChatCompletionResponse(BaseModel):
    id: str
    object: Literal["chat.completion"] = "chat.completion"
    created: int
    model: str
    choices: list[OpenAIChoice]
    usage: OpenAIUsage
    nira: NiraCompletionMetadata


def _get_core_inference(request: Request) -> CoreInferenceService:
    return request.app.state.core_inference


def _get_metering_service(request: Request) -> OperationMeteringService | None:
    return getattr(request.app.state, "metering_service", None)


async def _build_idempotent_replay(
    db: AsyncSession,
    *,
    existing: OperationUsageRecord,
    selection_mode: Literal["auto", "explicit"],
    requested_model: str,
) -> ChatCompletionResponse:
    content = ""
    context_meta: dict[str, Any] | None = None
    if existing.message_id is not None:
        msg = await db.get(Message, existing.message_id)
        if msg is not None:
            content = msg.content
            context_meta = msg.context_meta
    tu = existing.token_usage or {}
    quality: MetricProvenance = (
        existing.measurement_quality  # type: ignore[assignment]
        if existing.measurement_quality in ("measured", "estimated", "unavailable")
        else "unavailable"
    )
    usage_source: MetricProvenance = (
        tu.get("source")
        if tu.get("source") in ("measured", "estimated", "unavailable")
        else quality
    )
    latency_val = existing.latency_ms
    metrics = InferenceMetrics(
        total_latency_ms=MetricValue[float](
            value=latency_val,
            unit="ms",
            source="measured" if latency_val is not None else "unavailable",
        ),
        ttft_ms=MetricValue[float](
            value=latency_val,
            unit="ms",
            source="measured" if latency_val is not None else "unavailable",
        ),
        usage=TokenUsage(
            prompt_tokens=tu.get("prompt_tokens"),
            completion_tokens=tu.get("completion_tokens"),
            total_tokens=tu.get("total_tokens"),
            cached_tokens=tu.get("cached_tokens"),
            reasoning_tokens=tu.get("reasoning_tokens"),
            source=usage_source,
        ),
        cached_tokens=tu.get("cached_tokens"),
        reasoning_tokens=tu.get("reasoning_tokens"),
        measurement_quality=quality,
    )
    artifact_uuids: list[uuid.UUID] = []
    for raw_aid in existing.artifact_ids or []:
        with contextlib.suppress(ValueError):
            artifact_uuids.append(uuid.UUID(str(raw_aid)))
    return ChatCompletionResponse(
        id=f"nira-replay-{existing.execution_id.hex[:12]}",
        created=int(existing.created_at.timestamp()),
        model=existing.model_id or requested_model,
        choices=[OpenAIChoice(message=OpenAIChoiceMessage(content=content))],
        usage=OpenAIUsage(
            prompt_tokens=tu.get("prompt_tokens"),
            completion_tokens=tu.get("completion_tokens"),
            total_tokens=tu.get("total_tokens"),
        ),
        nira=NiraCompletionMetadata(
            model_id=existing.model_id or requested_model,
            runtime=existing.engine_id or "unknown",
            runtime_model_id=existing.model_id or requested_model,
            selection_mode=selection_mode,
            conversation_id=existing.conversation_id,
            execution_id=existing.execution_id,
            request_id=existing.request_id,
            message_id=existing.message_id,
            artifact_ids=artifact_uuids,
            measurement_quality=quality,
            external_operation_id=existing.external_operation_id,
            context_meta=context_meta,
            metrics=metrics,
            routing=None,
        ),
    )


async def _sse_replay_generator(
    *,
    replay: ChatCompletionResponse,
) -> AsyncIterator[str]:
    nira_meta = replay.nira
    start_payload = {
        "event": "start",
        "nira": {
            "model_id": nira_meta.model_id,
            "runtime": nira_meta.runtime,
            "runtime_model_id": nira_meta.runtime_model_id,
            "selection_mode": nira_meta.selection_mode,
            "conversation_id": (
                str(nira_meta.conversation_id) if nira_meta.conversation_id else None
            ),
            "execution_id": (
                str(nira_meta.execution_id) if nira_meta.execution_id else None
            ),
            "request_id": nira_meta.request_id,
            "artifact_ids": [str(a) for a in nira_meta.artifact_ids],
        },
    }
    yield f"data: {json.dumps(start_payload)}\n\n"
    content = replay.choices[0].message.content if replay.choices else ""
    if content:
        delta_payload = {
            "id": replay.id,
            "object": "chat.completion.chunk",
            "model": replay.model,
            "choices": [
                {"index": 0, "delta": {"content": content}, "finish_reason": None}
            ],
            "nira": {
                "model_id": nira_meta.model_id,
                "runtime": nira_meta.runtime,
                "done": False,
            },
        }
        yield f"data: {json.dumps(delta_payload)}\n\n"
    done_payload = {
        "id": replay.id,
        "object": "chat.completion.chunk",
        "model": replay.model,
        "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
        "nira": {
            "model_id": nira_meta.model_id,
            "runtime": nira_meta.runtime,
            "done": True,
            "execution_id": (
                str(nira_meta.execution_id) if nira_meta.execution_id else None
            ),
            "request_id": nira_meta.request_id,
            "message_id": str(nira_meta.message_id) if nira_meta.message_id else None,
            "artifact_ids": [str(a) for a in nira_meta.artifact_ids],
            "measurement_quality": nira_meta.measurement_quality,
            "external_operation_id": nira_meta.external_operation_id,
            "metrics": nira_meta.metrics.model_dump(mode="json"),
        },
    }
    yield f"data: {json.dumps(done_payload)}\n\n"
    yield "data: [DONE]\n\n"


def _map_inference_error(exc: InferenceError) -> HTTPException:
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


def _sanitize_sse_error(exc: Exception) -> dict[str, Any]:
    req_id = request_id_ctx.get()
    if isinstance(exc, InferenceTimeoutError):
        return {
            "error": {
                "type": "InferenceTimeoutError",
                "message": "Inference request timed out",
                "request_id": req_id,
            }
        }
    if isinstance(exc, RuntimeUnavailableError):
        return {
            "error": {
                "type": "RuntimeUnavailableError",
                "message": "Inference runtime is currently unavailable",
                "request_id": req_id,
            }
        }
    if isinstance(exc, (ModelNotFoundError, ModelNotFoundInRuntimeError)):
        return {
            "error": {
                "type": type(exc).__name__,
                "message": "Requested model is not available",
                "request_id": req_id,
            }
        }
    if isinstance(exc, CapabilityMismatchError):
        return {
            "error": {
                "type": "CapabilityMismatchError",
                "message": "Selected model does not support the requested capabilities",
                "request_id": req_id,
            }
        }
    if isinstance(exc, InvalidInferenceRequestError):
        return {
            "error": {
                "type": "InvalidInferenceRequestError",
                "message": "Invalid inference request parameters",
                "request_id": req_id,
            }
        }
    if isinstance(exc, InferenceError):
        return {
            "error": {
                "type": type(exc).__name__,
                "message": "Inference execution failed",
                "request_id": req_id,
            }
        }
    return {
        "error": {
            "type": "InternalStreamError",
            "message": "An internal error occurred during streaming",
            "request_id": req_id,
        }
    }


async def _sse_generator(
    *,
    request: Request,
    model_id: str,
    runtime: str,
    runtime_model_id: str,
    selection_mode: str,
    stream: AsyncIterator,
    conversation_id: uuid.UUID | None = None,
    execution_id: uuid.UUID | None = None,
    request_id: str | None = None,
    artifact_ids: list[uuid.UUID] | None = None,
    routing_decision: RoutingDecision | None = None,
) -> AsyncIterator[str]:
    client_disconnected = False
    resolved_req_id = request_id or request_id_ctx.get()
    artifact_str_ids = [str(a) for a in (artifact_ids or [])]
    try:
        start_nira: dict[str, Any] = {
            "model_id": model_id,
            "runtime": runtime,
            "runtime_model_id": runtime_model_id,
            "selection_mode": selection_mode,
            "conversation_id": str(conversation_id) if conversation_id else None,
            "execution_id": str(execution_id) if execution_id else None,
            "request_id": resolved_req_id,
            "artifact_ids": artifact_str_ids,
        }
        if routing_decision is not None:
            start_nira["routing"] = routing_decision.model_dump(mode="json")
        start_payload = {
            "event": "start",
            "nira": start_nira,
        }
        yield f"data: {json.dumps(start_payload)}\n\n"

        async for chunk in stream:
            if await request.is_disconnected():
                client_disconnected = True
                break
            nira_chunk: dict[str, Any] = {
                "model_id": model_id,
                "runtime": runtime,
                "done": chunk.done,
            }
            if chunk.done:
                nira_chunk["execution_id"] = (
                    str(chunk.execution_id)
                    if chunk.execution_id
                    else (str(execution_id) if execution_id else None)
                )
                nira_chunk["request_id"] = chunk.request_id or resolved_req_id
                nira_chunk["message_id"] = (
                    str(chunk.message_id) if chunk.message_id else None
                )
                nira_chunk["artifact_ids"] = artifact_str_ids
                nira_chunk["measurement_quality"] = chunk.measurement_quality or (
                    chunk.metrics.measurement_quality if chunk.metrics else "unavailable"
                )
                nira_chunk["external_operation_id"] = chunk.external_operation_id
                if chunk.context_meta is not None:
                    nira_chunk["context_meta"] = chunk.context_meta
            payload: dict[str, Any] = {
                "id": chunk.id,
                "object": "chat.completion.chunk",
                "model": model_id,
                "choices": [
                    {
                        "index": 0,
                        "delta": {"content": chunk.delta}
                        if chunk.delta
                        else {},
                        "finish_reason": chunk.finish_reason,
                    }
                ],
                "nira": nira_chunk,
            }
            if chunk.tool_calls:
                payload["choices"][0]["delta"]["tool_calls"] = chunk.tool_calls
            if chunk.metrics is not None:
                payload["nira"]["metrics"] = chunk.metrics.model_dump(mode="json")
            yield f"data: {json.dumps(payload)}\n\n"
    except InferenceError as exc:
        logger.warning(
            "SSE inference error (request_id=%s, type=%s): %s",
            request_id_ctx.get(),
            type(exc).__name__,
            exc,
        )
        yield f"event: error\ndata: {json.dumps(_sanitize_sse_error(exc))}\n\n"
    except Exception:
        logger.exception("Unhandled SSE streaming error (request_id=%s)", request_id_ctx.get())
        err_payload = _sanitize_sse_error(RuntimeError("internal"))
        yield f"event: error\ndata: {json.dumps(err_payload)}\n\n"
    finally:
        aclose = getattr(stream, "aclose", None)
        if callable(aclose):
            await aclose()
        if not client_disconnected:
            yield "data: [DONE]\n\n"


@router.post("/completions")
async def chat_completions(
    payload: ChatCompletionRequest,
    request: Request,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    actor: AuthActor = Depends(enforce_rate_limit),
    _scopes: AuthActor = Depends(require_scopes("chat:invoke")),
    db: AsyncSession = Depends(get_db),
    core: CoreInferenceService = Depends(_get_core_inference),
):
    selection_mode: Literal["auto", "explicit"] = (
        "auto" if payload.model.strip().lower() == "nira-auto" else "explicit"
    )
    ip = request.client.host if request.client else None
    req_id = request_id_ctx.get()
    produced_artifacts = list(payload.artifact_ids or [])
    metering = _get_metering_service(request)

    if idempotency_key and metering is not None:
        existing = await metering.find_existing_by_idempotency(
            db, actor.user_id, idempotency_key
        )
        if existing is not None and existing.status in ("completed", "success"):
            replay = await _build_idempotent_replay(
                db,
                existing=existing,
                selection_mode=selection_mode,
                requested_model=payload.model,
            )
            if payload.stream:
                return StreamingResponse(
                    _sse_replay_generator(replay=replay),
                    media_type="text/event-stream",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
                )
            return replay

    exec_id = uuid.uuid4()
    if payload.stream:
        try:
            model_row, stream, routing_decision = await core.chat_stream(
                db,
                actor=actor,
                requested_model=payload.model,
                messages=payload.messages,
                max_tokens=payload.max_tokens,
                temperature=payload.temperature,
                top_p=payload.top_p,
                stop=payload.stop,
                tools=payload.tools,
                response_format=payload.response_format,
                conversation_id=payload.conversation_id,
                timeout_seconds=payload.timeout_seconds,
                ip_address=ip,
                execution_id=exec_id,
                idempotency_key=idempotency_key,
                artifact_ids=produced_artifacts,
                use_server_context=payload.use_server_context,
            )
        except InferenceError as exc:
            raise _map_inference_error(exc) from exc

        return StreamingResponse(
            _sse_generator(
                request=request,
                model_id=model_row.id,
                runtime=model_row.runtime,
                runtime_model_id=model_row.runtime_model_id,
                selection_mode=selection_mode,
                stream=stream,
                conversation_id=payload.conversation_id,
                execution_id=exec_id,
                request_id=req_id,
                artifact_ids=produced_artifacts,
                routing_decision=routing_decision,
            ),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    try:
        model_row, result, routing_decision = await core.chat_completion(
            db,
            actor=actor,
            requested_model=payload.model,
            messages=payload.messages,
            max_tokens=payload.max_tokens,
            temperature=payload.temperature,
            top_p=payload.top_p,
            stop=payload.stop,
            tools=payload.tools,
            response_format=payload.response_format,
            conversation_id=payload.conversation_id,
            timeout_seconds=payload.timeout_seconds,
            ip_address=ip,
            execution_id=exec_id,
            idempotency_key=idempotency_key,
            artifact_ids=produced_artifacts,
            use_server_context=payload.use_server_context,
        )
    except InferenceError as exc:
        raise _map_inference_error(exc) from exc

    return ChatCompletionResponse(
        id=result.id,
        created=int(result.created_at.timestamp()),
        model=model_row.id,
        choices=[
            OpenAIChoice(
                message=OpenAIChoiceMessage(
                    content=result.content,
                    tool_calls=result.tool_calls,
                ),
                finish_reason=result.finish_reason,
            )
        ],
        usage=OpenAIUsage(
            prompt_tokens=result.metrics.usage.prompt_tokens,
            completion_tokens=result.metrics.usage.completion_tokens,
            total_tokens=result.metrics.usage.total_tokens,
        ),
        nira=NiraCompletionMetadata(
            model_id=model_row.id,
            runtime=model_row.runtime,
            runtime_model_id=model_row.runtime_model_id,
            selection_mode=selection_mode,
            conversation_id=payload.conversation_id,
            execution_id=result.execution_id,
            request_id=result.request_id,
            message_id=result.message_id,
            artifact_ids=produced_artifacts,
            measurement_quality=result.measurement_quality,
            external_operation_id=result.external_operation_id,
            context_meta=result.context_meta,
            metrics=result.metrics,
            routing=routing_decision,
        ),
    )


@router.post("/stream")
async def chat_stream(
    payload: ChatCompletionRequest,
    request: Request,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    actor: AuthActor = Depends(enforce_rate_limit),
    _scopes: AuthActor = Depends(require_scopes("chat:invoke")),
    db: AsyncSession = Depends(get_db),
    core: CoreInferenceService = Depends(_get_core_inference),
) -> StreamingResponse:
    selection_mode: Literal["auto", "explicit"] = (
        "auto" if payload.model.strip().lower() == "nira-auto" else "explicit"
    )
    ip = request.client.host if request.client else None
    req_id = request_id_ctx.get()
    exec_id = uuid.uuid4()
    produced_artifacts = list(payload.artifact_ids or [])
    metering = _get_metering_service(request)

    if idempotency_key and metering is not None:
        existing = await metering.find_existing_by_idempotency(
            db, actor.user_id, idempotency_key
        )
        if existing is not None and existing.status in ("completed", "success"):
            replay = await _build_idempotent_replay(
                db,
                existing=existing,
                selection_mode=selection_mode,
                requested_model=payload.model,
            )
            return StreamingResponse(
                _sse_replay_generator(replay=replay),
                media_type="text/event-stream",
                headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
            )
    try:
        model_row, stream, routing_decision = await core.chat_stream(
            db,
            actor=actor,
            requested_model=payload.model,
            messages=payload.messages,
            max_tokens=payload.max_tokens,
            temperature=payload.temperature,
            top_p=payload.top_p,
            stop=payload.stop,
            tools=payload.tools,
            response_format=payload.response_format,
            conversation_id=payload.conversation_id,
            timeout_seconds=payload.timeout_seconds,
            ip_address=ip,
            execution_id=exec_id,
            idempotency_key=idempotency_key,
            artifact_ids=produced_artifacts,
            use_server_context=payload.use_server_context,
        )
    except InferenceError as exc:
        raise _map_inference_error(exc) from exc

    return StreamingResponse(
        _sse_generator(
            request=request,
            model_id=model_row.id,
            runtime=model_row.runtime,
            runtime_model_id=model_row.runtime_model_id,
            selection_mode=selection_mode,
            stream=stream,
            conversation_id=payload.conversation_id,
            execution_id=exec_id,
            request_id=req_id,
            artifact_ids=produced_artifacts,
            routing_decision=routing_decision,
        ),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
