import asyncio
import json
import logging
import uuid
from collections.abc import AsyncIterator
from typing import Any

import anyio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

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
        session_factory: async_sessionmaker[AsyncSession] | None = None,
    ) -> None:
        self.registry = registry
        self.adapter_manager = adapter_manager
        self.router = router
        self.session_factory = session_factory

    async def _validate_conversation(
        self, db: AsyncSession, conversation_id: uuid.UUID | None, actor: AuthActor
    ) -> Conversation | None:
        if conversation_id is None:
            return None
        conv = await db.get(Conversation, conversation_id)
        if not conv or conv.user_id != actor.user_id:
            raise ModelNotFoundError("Conversation not found for current user")
        return conv

    @staticmethod
    def _persist_chat_messages(
        db: AsyncSession,
        *,
        conversation_id: uuid.UUID,
        user_content: str,
        assistant_content: str,
        model_id: str,
        routing_decision: RoutingDecision | None,
        token_usage: dict[str, Any] | None,
        latency_ms: float | None,
    ) -> None:
        db.add(
            Message(
                conversation_id=conversation_id,
                role="user",
                content=user_content,
            )
        )
        db.add(
            Message(
                conversation_id=conversation_id,
                role="assistant",
                content=assistant_content,
                model_used_id=model_id,
                routing_decision=(
                    routing_decision.model_dump(mode="json") if routing_decision else None
                ),
                token_usage=token_usage,
                latency_ms=latency_ms,
            )
        )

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

        if (
            max_tokens is not None
            and model_row.context_window is not None
            and max_tokens > model_row.context_window
        ):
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

    async def _reverify_pre_execution(
        self,
        db: AsyncSession,
        *,
        model_id: str,
        messages: list[ChatMessage],
        stream: bool,
        tools: list[dict[str, Any]] | None,
        response_format: dict[str, Any] | str | None,
        max_tokens: int | None,
        routing_decision: RoutingDecision | None,
    ) -> ModelRecordORM:
        """Re-check model eligibility against fresh DB state right before invoking runtime."""
        if routing_decision is not None:
            req_caps = list(routing_decision.required_capabilities)
            req_mods = list(routing_decision.modality)
        else:
            req_caps, req_mods = infer_requirements(
                messages=messages,
                stream=stream,
                tools=tools,
                response_format=response_format,
            )

        return await self.registry.assert_execution_eligible(
            db,
            model_id,
            required_capabilities=req_caps,
            required_input_modalities=req_mods,
            max_tokens=max_tokens,
            usage_mode="auto" if routing_decision is not None else "manual",
        )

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
        model_row = await self._reverify_pre_execution(
            db,
            model_id=model_row.id,
            messages=messages,
            stream=False,
            tools=tools,
            response_format=response_format,
            max_tokens=max_tokens,
            routing_decision=routing_decision,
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
            self._persist_chat_messages(
                db,
                conversation_id=conversation_id,
                user_content=_flatten_message_text(messages),
                assistant_content=result.content,
                model_id=model_row.id,
                routing_decision=routing_decision,
                token_usage=result.metrics.usage.model_dump(),
                latency_ms=result.metrics.total_latency_ms.value,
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

    async def _finalize_stream_persistence(
        self,
        *,
        fallback_db: AsyncSession,
        actor: AuthActor,
        model_row: ModelRecordORM,
        conversation_id: uuid.UUID | None,
        user_content: str,
        assistant_content: str,
        routing_decision: RoutingDecision | None,
        stream_status: str,
        stream_completed: bool,
        metrics: Any,
        err_msg: str | None,
        ip_address: str | None,
        request_id: str | None,
    ) -> None:
        usage_dict = metrics.usage.model_dump() if metrics else None
        latency_ms = metrics.total_latency_ms.value if metrics else None
        ttft_ms = metrics.ttft_ms.value if metrics else None
        extra_details = {
            "chars_generated": len(assistant_content),
            "completed": stream_completed,
        }

        async def _write_records(target_db: AsyncSession) -> None:
            # Never persist incomplete responses from failed/cancelled streams as messages.
            if stream_status == "success" and stream_completed and conversation_id is not None:
                self._persist_chat_messages(
                    target_db,
                    conversation_id=conversation_id,
                    user_content=user_content,
                    assistant_content=assistant_content,
                    model_id=model_row.id,
                    routing_decision=routing_decision,
                    token_usage=usage_dict,
                    latency_ms=latency_ms,
                )
            await self._record_execution_audit(
                target_db,
                actor=actor,
                model_row=model_row,
                conversation_id=conversation_id,
                status=stream_status,
                latency_ms=latency_ms,
                ttft_ms=ttft_ms,
                usage=usage_dict,
                error=err_msg,
                ip_address=ip_address,
                action="inference.stream",
                event="inference.stream",
                request_id=request_id,
                extra_details=extra_details,
            )
            await target_db.commit()

        try:
            with anyio.CancelScope(shield=True):
                with anyio.fail_after(5.0):
                    if self.session_factory is not None:
                        async with self.session_factory() as persist_db:
                            try:
                                await _write_records(persist_db)
                            except Exception:
                                if persist_db.in_transaction():
                                    await persist_db.rollback()
                                raise
                    else:
                        try:
                            await _write_records(fallback_db)
                        except Exception:
                            if fallback_db.in_transaction():
                                await fallback_db.rollback()
                            raise
        except Exception:
            logger.exception(
                "Failed persisting stream audit/messages (request_id=%s, status=%s)",
                request_id,
                stream_status,
            )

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
        model_row = await self._reverify_pre_execution(
            db,
            model_id=model_row.id,
            messages=messages,
            stream=True,
            tools=tools,
            response_format=response_format,
            max_tokens=max_tokens,
            routing_decision=routing_decision,
        )
        adapter = self.adapter_manager.get_adapter(model_row.runtime, model_row.endpoint)
        upstream = adapter.chat_stream(gen_req)
        captured_request_id = request_id_ctx.get()
        user_text = _flatten_message_text(messages)
        # Commit routing trace / auth metadata before opening a long-lived SSE stream
        # so the request session holds no open DB write transaction during generation.
        if db.in_transaction():
            await db.commit()

        async def _observed_stream() -> AsyncIterator[StreamChunk]:
            collected: list[str] = []
            final_chunk: StreamChunk | None = None
            stream_completed = False
            stream_status = "error"
            err_msg: str | None = None
            try:
                async for chunk in upstream:
                    if chunk.delta:
                        collected.append(chunk.delta)
                    if chunk.done:
                        final_chunk = chunk
                        stream_completed = True
                        stream_status = "success"
                    yield chunk
                if not stream_completed:
                    stream_status = "error"
                    err_msg = "Stream ended without completion sentinel"
            except (asyncio.CancelledError, GeneratorExit):
                stream_status = "cancelled"
                err_msg = "Stream cancelled or client disconnected before completion"
                raise
            except Exception as exc:
                stream_status = "error"
                err_msg = str(exc)
                raise
            finally:
                with anyio.CancelScope(shield=True):
                    aclose = getattr(upstream, "aclose", None)
                    if callable(aclose):
                        try:
                            with anyio.fail_after(3.0):
                                await aclose()
                        except Exception:
                            logger.debug("Ignoring error closing upstream stream", exc_info=True)
                    metrics = final_chunk.metrics if final_chunk else None
                    await self._finalize_stream_persistence(
                        fallback_db=db,
                        actor=actor,
                        model_row=model_row,
                        conversation_id=conversation_id,
                        user_content=user_text,
                        assistant_content="".join(collected),
                        routing_decision=routing_decision,
                        stream_status=stream_status,
                        stream_completed=stream_completed,
                        metrics=metrics,
                        err_msg=err_msg,
                        ip_address=ip_address,
                        request_id=captured_request_id,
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
        action: str = "inference.chat",
        event: str = "inference.chat",
        request_id: str | None = None,
        extra_details: dict[str, Any] | None = None,
    ) -> None:
        req_id = request_id if request_id is not None else request_id_ctx.get()
        logger.info(
            json.dumps(
                {
                    "event": event,
                    "request_id": req_id,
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
        details: dict[str, Any] = {
            "request_id": req_id,
            "conversation_id": str(conversation_id) if conversation_id else None,
            "runtime": model_row.runtime,
            "latency_ms": latency_ms,
            "ttft_ms": ttft_ms,
            "usage": usage,
            "error": error,
        }
        if extra_details:
            details.update(extra_details)

        await write_audit_log(
            db,
            action=action,
            resource_type="model",
            resource_id=model_row.id,
            status=status,
            user_id=actor.user_id,
            api_key_id=actor.api_key_id,
            ip_address=ip_address,
            details=details,
        )
