import json
import logging
import uuid
from collections.abc import AsyncIterator
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.registry.service import ModelRegistryService
from app.core.router.classifier import extract_latest_user_message
from app.core.router.schemas import RoutingDecision
from app.core.router.service import NiraRouterService
from app.gateway.auth.dependencies import AuthActor
from app.inference.errors import (
    CapabilityMismatchError,
    InvalidInferenceRequestError,
    ModelNotFoundError,
    RuntimeUnavailableError,
)
from app.inference.factory import AdapterManager
from app.inference.schemas import (
    ChatMessage,
    GenerationRequest,
    GenerationResponse,
    StreamChunk,
)
from app.observability.audit import write_audit_log
from app.observability.logging import request_id_ctx
from app.storage.models import Conversation, Message, ModelRecordORM

logger = logging.getLogger("nira.inference.core")


def infer_requirements(
    *,
    messages: list[ChatMessage],
    stream: bool,
    tools: list[dict[str, Any]] | None,
    response_format: dict[str, Any] | str | None,
) -> tuple[list[str], list[str]]:
    caps = ["chat"]
    modalities = ["text"]
    if stream:
        caps.append("streaming")
    if tools:
        caps.append("tool_calling")
    if response_format is not None:
        caps.append("json_mode")

    has_image = False
    for msg in messages:
        if isinstance(msg.content, list):
            for block in msg.content:
                if block.get("type") in ("image_url", "image_base64"):
                    has_image = True
    if has_image:
        caps.append("vision")
        modalities.append("image")

    return caps, modalities


def _flatten_message_text(messages: list[ChatMessage]) -> str:
    last_user = next((m for m in reversed(messages) if m.role == "user"), None)
    if not last_user:
        return ""
    if isinstance(last_user.content, str):
        return last_user.content
    parts = [
        b["text"]
        for b in last_user.content
        if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str)
    ]
    return "\n".join(parts)


class CoreInferenceService:
    """Orchestrates Gateway -> NIRA Router -> Model Registry -> InferenceAdapter."""

    def __init__(
        self,
        registry: ModelRegistryService,
        adapter_manager: AdapterManager,
        router: NiraRouterService | None = None,
    ) -> None:
        self.registry = registry
        self.adapter_manager = adapter_manager
        self.router = router

    async def _validate_conversation(
        self, db: AsyncSession, conversation_id: uuid.UUID | None, actor: AuthActor
    ) -> Conversation | None:
        if conversation_id is None:
            return None
        conv = await db.get(Conversation, conversation_id)
        if not conv or conv.user_id != actor.user_id:
            raise ModelNotFoundError("Conversation not found for current user")
        return conv

    async def prepare_execution(
        self,
        db: AsyncSession,
        *,
        actor: AuthActor,
        requested_model: str,
        messages: list[ChatMessage],
        stream: bool,
        max_tokens: int | None,
        temperature: float | None,
        top_p: float | None,
        stop: list[str] | None,
        tools: list[dict[str, Any]] | None,
        response_format: dict[str, Any] | str | None,
        conversation_id: uuid.UUID | None,
        timeout_seconds: float,
    ) -> tuple[ModelRecordORM, GenerationRequest, RoutingDecision | None]:
        await self._validate_conversation(db, conversation_id, actor)
        routing_decision: RoutingDecision | None = None

        if requested_model.strip().lower() == "nira-auto" and self.router is not None:
            latest_msg = extract_latest_user_message(messages)
            routing_decision = await self.router.route(
                db,
                actor=actor,
                message=latest_msg or "(empty prompt)",
                messages=messages,
                conversation_id=conversation_id,
                stream=stream,
                tools=tools,
                response_format=response_format,
                max_tokens=max_tokens,
            )
            if not routing_decision.execution_supported or routing_decision.selected_model is None:
                reason = routing_decision.unsupported_reason or routing_decision.selection_reason
                if any(
                    c
                    in {
                        "vision",
                        "audio_transcription",
                        "audio_generation",
                        "video_analysis",
                        "document_analysis",
                        "document_generation",
                        "web_research",
                        "tool_calling",
                    }
                    for c in routing_decision.required_capabilities
                ):
                    raise CapabilityMismatchError(
                        reason,
                        missing_capabilities=routing_decision.required_capabilities,
                        missing_modalities=routing_decision.modality,
                    )
                raise RuntimeUnavailableError(reason)
            model_row = await self.registry.get_model(db, routing_decision.selected_model)
        else:
            req_caps, req_mods = infer_requirements(
                messages=messages,
                stream=stream,
                tools=tools,
                response_format=response_format,
            )
            model_row = await self.registry.resolve_model(
                db,
                requested_model=requested_model,
                required_capabilities=req_caps,
                required_input_modalities=req_mods,
            )

        if max_tokens is not None and max_tokens > model_row.context_window:
            raise InvalidInferenceRequestError(
                f"max_tokens={max_tokens} exceeds model '{model_row.id}' "
                f"context_window={model_row.context_window}"
            )

        inf_cfg = dict(model_row.inference_config or {})
        gen_req = GenerationRequest(
            model=model_row.runtime_model_id,
            messages=messages,
            temperature=(
                temperature if temperature is not None else inf_cfg.get("temperature")
            ),
            top_p=top_p,
            max_tokens=max_tokens,
            stop=stop,
            tools=tools,
            response_format=response_format,  # type: ignore[arg-type]
            keep_alive=inf_cfg.get("keep_alive"),
            timeout_seconds=timeout_seconds,
        )
        return model_row, gen_req, routing_decision

    async def chat_completion(
        self,
        db: AsyncSession,
        *,
        actor: AuthActor,
        requested_model: str,
        messages: list[ChatMessage],
        max_tokens: int | None = None,
        temperature: float | None = None,
        top_p: float | None = None,
        stop: list[str] | None = None,
        tools: list[dict[str, Any]] | None = None,
        response_format: dict[str, Any] | str | None = None,
        conversation_id: uuid.UUID | None = None,
        timeout_seconds: float = 60.0,
        ip_address: str | None = None,
    ) -> tuple[ModelRecordORM, GenerationResponse, RoutingDecision | None]:
        model_row, gen_req, routing_decision = await self.prepare_execution(
            db,
            actor=actor,
            requested_model=requested_model,
            messages=messages,
            stream=False,
            max_tokens=max_tokens,
            temperature=temperature,
            top_p=top_p,
            stop=stop,
            tools=tools,
            response_format=response_format,
            conversation_id=conversation_id,
            timeout_seconds=timeout_seconds,
        )
        adapter = self.adapter_manager.get_adapter(model_row.runtime, model_row.endpoint)
        try:
            result = await adapter.chat(gen_req)
        except Exception as exc:
            await self._record_execution_audit(
                db,
                actor=actor,
                model_row=model_row,
                conversation_id=conversation_id,
                status="error",
                latency_ms=None,
                ttft_ms=None,
                usage=None,
                error=str(exc),
                ip_address=ip_address,
            )
            raise

        if conversation_id is not None:
            db.add(
                Message(
                    conversation_id=conversation_id,
                    role="user",
                    content=_flatten_message_text(messages),
                )
            )
            db.add(
                Message(
                    conversation_id=conversation_id,
                    role="assistant",
                    content=result.content,
                    model_used_id=model_row.id,
                    routing_decision=(
                        routing_decision.model_dump(mode="json") if routing_decision else None
                    ),
                    token_usage=result.metrics.usage.model_dump(),
                    latency_ms=result.metrics.total_latency_ms.value,
                )
            )

        await self._record_execution_audit(
            db,
            actor=actor,
            model_row=model_row,
            conversation_id=conversation_id,
            status="success",
            latency_ms=result.metrics.total_latency_ms.value,
            ttft_ms=result.metrics.ttft_ms.value,
            usage=result.metrics.usage.model_dump(),
            error=None,
            ip_address=ip_address,
        )
        return model_row, result, routing_decision

    async def chat_stream(
        self,
        db: AsyncSession,
        *,
        actor: AuthActor,
        requested_model: str,
        messages: list[ChatMessage],
        max_tokens: int | None = None,
        temperature: float | None = None,
        top_p: float | None = None,
        stop: list[str] | None = None,
        tools: list[dict[str, Any]] | None = None,
        response_format: dict[str, Any] | str | None = None,
        conversation_id: uuid.UUID | None = None,
        timeout_seconds: float = 60.0,
        ip_address: str | None = None,
    ) -> tuple[ModelRecordORM, AsyncIterator[StreamChunk], RoutingDecision | None]:
        model_row, gen_req, routing_decision = await self.prepare_execution(
            db,
            actor=actor,
            requested_model=requested_model,
            messages=messages,
            stream=True,
            max_tokens=max_tokens,
            temperature=temperature,
            top_p=top_p,
            stop=stop,
            tools=tools,
            response_format=response_format,
            conversation_id=conversation_id,
            timeout_seconds=timeout_seconds,
        )
        adapter = self.adapter_manager.get_adapter(model_row.runtime, model_row.endpoint)
        upstream = adapter.chat_stream(gen_req)

        async def _observed_stream() -> AsyncIterator[StreamChunk]:
            collected: list[str] = []
            final_chunk: StreamChunk | None = None
            status = "success"
            err_msg: str | None = None
            try:
                async for chunk in upstream:
                    if chunk.delta:
                        collected.append(chunk.delta)
                    if chunk.done:
                        final_chunk = chunk
                    yield chunk
            except Exception as exc:
                status = "error"
                err_msg = str(exc)
                raise
            finally:
                aclose = getattr(upstream, "aclose", None)
                if callable(aclose):
                    await aclose()
                metrics = final_chunk.metrics if final_chunk else None
                logger.info(
                    json.dumps(
                        {
                            "event": "inference.stream",
                            "request_id": request_id_ctx.get(),
                            "user_id": str(actor.user_id),
                            "conversation_id": str(conversation_id)
                            if conversation_id
                            else None,
                            "model_id": model_row.id,
                            "runtime": model_row.runtime,
                            "status": status,
                            "latency_ms": metrics.total_latency_ms.value
                            if metrics
                            else None,
                            "ttft_ms": metrics.ttft_ms.value if metrics else None,
                            "usage": metrics.usage.model_dump() if metrics else None,
                            "error": err_msg,
                        }
                    )
                )

        return model_row, _observed_stream(), routing_decision

    async def _record_execution_audit(
        self,
        db: AsyncSession,
        *,
        actor: AuthActor,
        model_row: ModelRecordORM,
        conversation_id: uuid.UUID | None,
        status: str,
        latency_ms: float | None,
        ttft_ms: float | None,
        usage: dict[str, Any] | None,
        error: str | None,
        ip_address: str | None,
    ) -> None:
        logger.info(
            json.dumps(
                {
                    "event": "inference.chat",
                    "request_id": request_id_ctx.get(),
                    "user_id": str(actor.user_id),
                    "conversation_id": str(conversation_id) if conversation_id else None,
                    "model_id": model_row.id,
                    "runtime": model_row.runtime,
                    "status": status,
                    "latency_ms": latency_ms,
                    "ttft_ms": ttft_ms,
                    "usage": usage,
                    "error": error,
                }
            )
        )
        await write_audit_log(
            db,
            action="inference.chat",
            resource_type="model",
            resource_id=model_row.id,
            status=status,
            user_id=actor.user_id,
            api_key_id=actor.api_key_id,
            ip_address=ip_address,
            details={
                "request_id": request_id_ctx.get(),
                "conversation_id": str(conversation_id) if conversation_id else None,
                "runtime": model_row.runtime,
                "latency_ms": latency_ms,
                "ttft_ms": ttft_ms,
                "usage": usage,
                "error": error,
            },
        )
