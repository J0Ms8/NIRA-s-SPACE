import asyncio
import json
import logging
import uuid
from collections.abc import AsyncIterator
from typing import Any

import anyio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.context.artifacts import ArtifactManager
from app.core.context.conversations import MessageService
from app.core.context.manager import DEFAULT_MAX_IMAGE_BYTES, ContextManagerService
from app.core.context.schemas import ContextPackage
from app.core.metering.schemas import (
    CorrelationContext,
    MediaAndToolUsage,
    OperationMeteringEvent,
    TokenUsageDetail,
)
from app.core.metering.service import (
    OperationMeteringService,
    resolve_engine_id,
    resolve_operation_type,
)
from app.core.registry.service import ModelRegistryService, is_model_governance_routable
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
    count_images_in_messages,
    extract_text_from_content,
)
from app.observability.audit import write_audit_log
from app.observability.logging import request_id_ctx
from app.storage.models import Conversation, ModelRecordORM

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
    return extract_text_from_content(last_user.content)


def _validate_multimodal_messages(
    messages: list[ChatMessage],
    *,
    max_image_bytes: int = DEFAULT_MAX_IMAGE_BYTES,
) -> None:
    for msg in messages:
        if not isinstance(msg.content, list):
            continue
        for block in msg.content:
            if not isinstance(block, dict):
                continue
            btype = block.get("type")
            if btype == "image_url":
                raw_img = block.get("image_url")
                url = raw_img.get("url", "") if isinstance(raw_img, dict) else raw_img
                if not isinstance(url, str) or not url.strip():
                    raise InvalidInferenceRequestError("image_url block requires a non-empty url")
                clean_url = url.strip()
                if clean_url.startswith("data:"):
                    if "," not in clean_url:
                        raise InvalidInferenceRequestError("Malformed data URI in image_url block")
                    b64_part = clean_url.split(",", 1)[1].strip()
                    if not b64_part:
                        raise InvalidInferenceRequestError(
                            "Empty base64 payload in image_url block"
                        )
                    approx_bytes = (len(b64_part) * 3) // 4
                    if approx_bytes > max_image_bytes:
                        raise InvalidInferenceRequestError(
                            f"Inline image exceeds maximum allowed size ({max_image_bytes} bytes)"
                        )
            elif btype == "image_base64":
                b64_data = block.get("data") or block.get("image")
                if not isinstance(b64_data, str) or not b64_data.strip():
                    raise InvalidInferenceRequestError("image_base64 block requires non-empty data")
                clean_b64 = b64_data.strip()
                if clean_b64.startswith("data:") and "," in clean_b64:
                    clean_b64 = clean_b64.split(",", 1)[1].strip()
                approx_bytes = (len(clean_b64) * 3) // 4
                if approx_bytes > max_image_bytes:
                    raise InvalidInferenceRequestError(
                        f"Inline image exceeds maximum allowed size ({max_image_bytes} bytes)"
                    )


class CoreInferenceService:
    """Orchestrates Gateway -> NIRA Router -> Model Registry -> InferenceAdapter."""

    def __init__(
        self,
        registry: ModelRegistryService,
        adapter_manager: AdapterManager,
        router: NiraRouterService | None = None,
        session_factory: async_sessionmaker[AsyncSession] | None = None,
        metering_service: OperationMeteringService | None = None,
        context_manager: ContextManagerService | None = None,
        message_service: MessageService | None = None,
        artifact_manager: ArtifactManager | None = None,
    ) -> None:
        self.registry = registry
        self.adapter_manager = adapter_manager
        self.router = router
        self.session_factory = session_factory
        self.metering_service = metering_service
        self.context_manager = context_manager
        self.message_service = message_service or MessageService()
        self.artifact_manager = artifact_manager

    async def _should_attach_history_images(
        self,
        db: AsyncSession,
        *,
        requested_model: str,
        conversation_id: uuid.UUID | None,
    ) -> bool:
        if conversation_id is None or requested_model.strip().lower() == "nira-auto":
            return False
        try:
            row = await self.registry.get_model(db, requested_model)
        except ModelNotFoundError:
            return False
        caps = {str(c).strip().lower() for c in (row.capabilities or []) if c}
        mods = {str(m).strip().lower() for m in ((row.modalities or {}).get("input") or []) if m}
        return ("vision" in caps or "ocr" in caps) and ("image" in mods)

    async def _build_context_package(
        self,
        db: AsyncSession,
        *,
        actor: AuthActor,
        conversation_id: uuid.UUID | None,
        messages: list[ChatMessage],
        artifact_ids: list[uuid.UUID] | None,
        use_server_context: bool,
        max_context_tokens: int = 4096,
        attach_persisted_history_images: bool = False,
    ) -> ContextPackage | None:
        if self.context_manager is not None:
            if conversation_id is not None or artifact_ids:
                return await self.context_manager.build_context_package(
                    db,
                    user_id=actor.user_id,
                    conversation_id=conversation_id,
                    incoming_messages=messages,
                    explicit_artifact_ids=artifact_ids,
                    max_context_tokens=max_context_tokens,
                    use_server_context=use_server_context,
                    attach_persisted_history_images=attach_persisted_history_images,
                )
            return None
        if self.artifact_manager is not None and artifact_ids:
            for fid in dict.fromkeys(artifact_ids):
                await self.artifact_manager.get_owned_file(
                    db, actor.user_id, fid, allow_deleted=False
                )
        return None

    async def _validate_conversation(
        self, db: AsyncSession, conversation_id: uuid.UUID | None, actor: AuthActor
    ) -> Conversation | None:
        if conversation_id is None:
            return None
        conv = await db.get(Conversation, conversation_id)
        if not conv or conv.user_id != actor.user_id:
            raise ModelNotFoundError("Conversation not found for current user")
        return conv

    async def _persist_chat_turn(
        self,
        db: AsyncSession,
        *,
        user_id: uuid.UUID,
        conversation_id: uuid.UUID,
        user_content: str,
        assistant_content: str,
        model_id: str,
        execution_id: uuid.UUID | None,
        routing_decision: RoutingDecision | None,
        token_usage: dict[str, Any] | None,
        latency_ms: float | None,
        input_artifact_ids: list[uuid.UUID] | None = None,
        output_artifact_ids: list[uuid.UUID] | None = None,
        context_meta: dict[str, Any] | None = None,
    ) -> uuid.UUID:
        routing_dict = routing_decision.model_dump(mode="json") if routing_decision else None
        _user_msg, assistant_msg = await self.message_service.persist_turn(
            db,
            user_id=user_id,
            conversation_id=conversation_id,
            user_content=user_content,
            assistant_content=assistant_content,
            model_id=model_id,
            execution_id=execution_id,
            routing_decision=routing_dict,
            token_usage=token_usage,
            latency_ms=latency_ms,
            input_artifact_ids=input_artifact_ids,
            output_artifact_ids=output_artifact_ids,
            context_meta=context_meta,
        )
        return assistant_msg.id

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

    async def _persist_sync_error(
        self,
        *,
        fallback_db: AsyncSession,
        actor: AuthActor,
        model_row: ModelRecordORM,
        conversation_id: uuid.UUID | None,
        execution_id: uuid.UUID,
        request_id: str,
        idempotency_key: str | None,
        artifact_ids: list[uuid.UUID],
        external_operation_id: str | None,
        operation_type: str,
        engine_id: str,
        exc: Exception,
        ip_address: str | None,
        images_processed_count: int = 0,
    ) -> None:
        async def _write(target_db: AsyncSession) -> None:
            await self._record_execution_audit(
                target_db,
                actor=actor,
                model_row=model_row,
                conversation_id=conversation_id,
                status="error",
                latency_ms=None,
                ttft_ms=None,
                usage=None,
                error=str(exc),
                ip_address=ip_address,
                request_id=request_id,
                extra_details={
                    "execution_id": str(execution_id),
                    "error_type": type(exc).__name__,
                },
            )
            if self.metering_service is not None:
                corr = CorrelationContext(
                    user_id=actor.user_id,
                    external_user_id=actor.external_user_id,
                    conversation_id=conversation_id,
                    message_id=None,
                    request_id=request_id,
                    execution_id=execution_id,
                    model_id=model_row.id,
                    engine_id=engine_id,
                    artifact_ids=list(artifact_ids),
                    external_operation_id=external_operation_id,
                    api_key_id=actor.api_key_id,
                    idempotency_key=idempotency_key,
                    runtime=model_row.runtime,
                    runtime_model_id=model_row.runtime_model_id,
                )
                event = OperationMeteringEvent(
                    execution_id=execution_id,
                    event_type="operation.failed",
                    correlation=corr,
                    operation_type=operation_type,
                    status="failed",
                    measurement_quality="unavailable",
                    media_usage=MediaAndToolUsage(
                        images_processed_count=images_processed_count,
                        source="unavailable",
                    ),
                    error_type=type(exc).__name__,
                    error_detail=str(exc)[:500],
                )
                await self.metering_service.record_operation(
                    target_db, event=event, dispatch_now=True
                )
            await target_db.commit()

        try:
            with anyio.CancelScope(shield=True):
                if self.session_factory is not None:
                    async with self.session_factory() as err_db:
                        try:
                            await _write(err_db)
                        except Exception:
                            if err_db.in_transaction():
                                await err_db.rollback()
                            raise
                else:
                    await _write(fallback_db)
        except Exception:
            logger.exception(
                "Failed persisting sync error audit/metering (execution_id=%s, request_id=%s)",
                execution_id,
                request_id,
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
        execution_id: uuid.UUID | None = None,
        idempotency_key: str | None = None,
        artifact_ids: list[uuid.UUID] | None = None,
        external_operation_id: str | None = None,
        use_server_context: bool = True,
    ) -> tuple[ModelRecordORM, GenerationResponse, RoutingDecision | None]:
        exec_id = execution_id or uuid.uuid4()
        req_id = request_id_ctx.get() or f"internal-{exec_id.hex[:12]}"
        explicit_artifacts = list(dict.fromkeys(artifact_ids or []))

        attach_history_imgs = await self._should_attach_history_images(
            db,
            requested_model=requested_model,
            conversation_id=conversation_id,
        )
        context_package = await self._build_context_package(
            db,
            actor=actor,
            conversation_id=conversation_id,
            messages=messages,
            artifact_ids=explicit_artifacts,
            use_server_context=use_server_context,
            attach_persisted_history_images=attach_history_imgs,
        )
        effective_messages = (
            context_package.assembled_messages if context_package is not None else messages
        )
        _validate_multimodal_messages(effective_messages)
        images_count = count_images_in_messages(effective_messages)
        context_meta = context_package.context_meta if context_package is not None else None

        model_row, gen_req, routing_decision = await self.prepare_execution(
            db,
            actor=actor,
            requested_model=requested_model,
            messages=effective_messages,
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
            messages=effective_messages,
            stream=False,
            tools=tools,
            response_format=response_format,
            max_tokens=max_tokens,
            routing_decision=routing_decision,
        )
        if not is_model_governance_routable(model_row):
            raise RuntimeUnavailableError(
                f"Model '{model_row.id}' failed governance routability verification"
            )
        adapter = self.adapter_manager.get_adapter(model_row.runtime, model_row.endpoint)
        if images_count > 0 and not adapter.get_capabilities().supports_vision:
            raise CapabilityMismatchError(
                f"Runtime '{model_row.runtime}' does not support vision image inputs",
                missing_capabilities=["vision"],
                missing_modalities=["image"],
            )
        engine_id = resolve_engine_id(model_row.runtime, model_row.modalities)
        _, inferred_mods = infer_requirements(
            messages=effective_messages,
            stream=False,
            tools=tools,
            response_format=response_format,
        )
        op_type = resolve_operation_type(
            model_row.runtime,
            model_row.modalities,
            has_images=("image" in inferred_mods) or (images_count > 0),
        )
        try:
            result = await adapter.chat(gen_req)
        except Exception as exc:
            await self._persist_sync_error(
                fallback_db=db,
                actor=actor,
                model_row=model_row,
                conversation_id=conversation_id,
                execution_id=exec_id,
                request_id=req_id,
                idempotency_key=idempotency_key,
                artifact_ids=explicit_artifacts,
                external_operation_id=external_operation_id,
                operation_type=op_type,
                engine_id=engine_id,
                exc=exc,
                ip_address=ip_address,
                images_processed_count=images_count,
            )
            raise

        assistant_message_id: uuid.UUID | None = None
        if conversation_id is not None:
            assistant_message_id = await self._persist_chat_turn(
                db,
                user_id=actor.user_id,
                conversation_id=conversation_id,
                user_content=_flatten_message_text(messages),
                assistant_content=result.content,
                model_id=model_row.id,
                execution_id=exec_id,
                routing_decision=routing_decision,
                token_usage=result.metrics.usage.model_dump(),
                latency_ms=result.metrics.total_latency_ms.value,
                input_artifact_ids=explicit_artifacts,
                output_artifact_ids=[],
                context_meta=context_meta,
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
            request_id=req_id,
            extra_details={"execution_id": str(exec_id)},
        )

        resolved_ext_op_id = external_operation_id
        if self.metering_service is not None:
            corr = CorrelationContext(
                user_id=actor.user_id,
                external_user_id=actor.external_user_id,
                conversation_id=conversation_id,
                message_id=assistant_message_id,
                request_id=req_id,
                execution_id=exec_id,
                model_id=model_row.id,
                engine_id=engine_id,
                artifact_ids=explicit_artifacts,
                external_operation_id=external_operation_id,
                api_key_id=actor.api_key_id,
                idempotency_key=idempotency_key,
                runtime=model_row.runtime,
                runtime_model_id=model_row.runtime_model_id,
            )
            event = OperationMeteringEvent(
                execution_id=exec_id,
                event_type="operation.completed",
                correlation=corr,
                operation_type=op_type,
                status="completed",
                measurement_quality=result.metrics.measurement_quality,
                token_usage=TokenUsageDetail(
                    prompt_tokens=result.metrics.usage.prompt_tokens,
                    completion_tokens=result.metrics.usage.completion_tokens,
                    total_tokens=result.metrics.usage.total_tokens,
                    cached_tokens=result.metrics.cached_tokens,
                    reasoning_tokens=result.metrics.reasoning_tokens,
                    source=result.metrics.usage.source,
                ),
                media_usage=MediaAndToolUsage(
                    images_processed_count=images_count,
                    chars_generated=len(result.content),
                    source=result.metrics.measurement_quality,
                ),
                latency_ms=result.metrics.total_latency_ms.value,
                ttft_ms=result.metrics.ttft_ms.value,
            )
            usage_row, _outbox_row = await self.metering_service.record_operation(
                db, event=event, dispatch_now=True
            )
            resolved_ext_op_id = usage_row.external_operation_id

        result.execution_id = exec_id
        result.request_id = req_id
        result.message_id = assistant_message_id
        result.external_operation_id = resolved_ext_op_id
        result.measurement_quality = result.metrics.measurement_quality
        result.context_meta = context_meta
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
        err_type: str | None,
        ip_address: str | None,
        request_id: str | None,
        execution_id: uuid.UUID,
        idempotency_key: str | None,
        artifact_ids: list[uuid.UUID],
        external_operation_id: str | None,
        operation_type: str,
        engine_id: str,
        context_meta: dict[str, Any] | None = None,
        images_processed_count: int = 0,
    ) -> tuple[uuid.UUID | None, str | None]:
        usage_dict = metrics.usage.model_dump() if metrics else None
        latency_ms = metrics.total_latency_ms.value if metrics else None
        ttft_ms = metrics.ttft_ms.value if metrics else None
        extra_details = {
            "chars_generated": len(assistant_content),
            "completed": stream_completed,
            "execution_id": str(execution_id),
        }
        if err_type:
            extra_details["error_type"] = err_type

        persisted_message_id: uuid.UUID | None = None
        resolved_ext_op_id: str | None = external_operation_id

        async def _write_records(target_db: AsyncSession) -> None:
            nonlocal persisted_message_id, resolved_ext_op_id
            # Never persist incomplete responses from failed/cancelled streams as messages.
            if stream_status == "success" and stream_completed and conversation_id is not None:
                persisted_message_id = await self._persist_chat_turn(
                    target_db,
                    user_id=actor.user_id,
                    conversation_id=conversation_id,
                    user_content=user_content,
                    assistant_content=assistant_content,
                    model_id=model_row.id,
                    execution_id=execution_id,
                    routing_decision=routing_decision,
                    token_usage=usage_dict,
                    latency_ms=latency_ms,
                    input_artifact_ids=artifact_ids,
                    output_artifact_ids=[],
                    context_meta=context_meta,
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
            if self.metering_service is not None:
                if stream_status == "success" and stream_completed:
                    op_status = "completed"
                    ev_type = "operation.completed"
                elif stream_status == "cancelled":
                    op_status = "cancelled"
                    ev_type = "operation.cancelled"
                else:
                    op_status = "failed"
                    ev_type = "operation.failed"

                if metrics is not None:
                    meas_quality = metrics.measurement_quality
                    tok_detail = TokenUsageDetail(
                        prompt_tokens=metrics.usage.prompt_tokens,
                        completion_tokens=metrics.usage.completion_tokens,
                        total_tokens=metrics.usage.total_tokens,
                        cached_tokens=metrics.cached_tokens,
                        reasoning_tokens=metrics.reasoning_tokens,
                        source=metrics.usage.source,
                    )
                    media_detail = MediaAndToolUsage(
                        images_processed_count=images_processed_count,
                        chars_generated=len(assistant_content),
                        source=meas_quality,
                    )
                elif assistant_content:
                    meas_quality = "estimated"
                    tok_detail = TokenUsageDetail(source="unavailable")
                    media_detail = MediaAndToolUsage(
                        images_processed_count=images_processed_count,
                        chars_generated=len(assistant_content),
                        source="estimated",
                    )
                else:
                    meas_quality = "unavailable"
                    tok_detail = TokenUsageDetail(source="unavailable")
                    media_detail = MediaAndToolUsage(
                        images_processed_count=images_processed_count,
                        chars_generated=0,
                        source="unavailable",
                    )

                corr = CorrelationContext(
                    user_id=actor.user_id,
                    external_user_id=actor.external_user_id,
                    conversation_id=conversation_id,
                    message_id=persisted_message_id,
                    request_id=(
                        request_id or request_id_ctx.get() or f"internal-{execution_id.hex[:12]}"
                    ),
                    execution_id=execution_id,
                    model_id=model_row.id,
                    engine_id=engine_id,
                    artifact_ids=list(artifact_ids),
                    external_operation_id=external_operation_id,
                    api_key_id=actor.api_key_id,
                    idempotency_key=idempotency_key,
                    runtime=model_row.runtime,
                    runtime_model_id=model_row.runtime_model_id,
                )
                event = OperationMeteringEvent(
                    execution_id=execution_id,
                    event_type=ev_type,
                    correlation=corr,
                    operation_type=operation_type,
                    status=op_status,
                    measurement_quality=meas_quality,
                    token_usage=tok_detail,
                    media_usage=media_detail,
                    latency_ms=latency_ms,
                    ttft_ms=ttft_ms,
                    error_type=err_type,
                    error_detail=err_msg[:500] if err_msg else None,
                )
                usage_row, _outbox_row = await self.metering_service.record_operation(
                    target_db, event=event, dispatch_now=True
                )
                resolved_ext_op_id = usage_row.external_operation_id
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
        return persisted_message_id, resolved_ext_op_id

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
        execution_id: uuid.UUID | None = None,
        idempotency_key: str | None = None,
        artifact_ids: list[uuid.UUID] | None = None,
        external_operation_id: str | None = None,
        use_server_context: bool = True,
    ) -> tuple[ModelRecordORM, AsyncIterator[StreamChunk], RoutingDecision | None]:
        exec_id = execution_id or uuid.uuid4()
        explicit_artifacts = list(dict.fromkeys(artifact_ids or []))

        attach_history_imgs = await self._should_attach_history_images(
            db,
            requested_model=requested_model,
            conversation_id=conversation_id,
        )
        context_package = await self._build_context_package(
            db,
            actor=actor,
            conversation_id=conversation_id,
            messages=messages,
            artifact_ids=explicit_artifacts,
            use_server_context=use_server_context,
            attach_persisted_history_images=attach_history_imgs,
        )
        effective_messages = (
            context_package.assembled_messages if context_package is not None else messages
        )
        _validate_multimodal_messages(effective_messages)
        images_count = count_images_in_messages(effective_messages)
        context_meta = context_package.context_meta if context_package is not None else None

        model_row, gen_req, routing_decision = await self.prepare_execution(
            db,
            actor=actor,
            requested_model=requested_model,
            messages=effective_messages,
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
            messages=effective_messages,
            stream=True,
            tools=tools,
            response_format=response_format,
            max_tokens=max_tokens,
            routing_decision=routing_decision,
        )
        if not is_model_governance_routable(model_row):
            raise RuntimeUnavailableError(
                f"Model '{model_row.id}' failed governance routability verification"
            )
        adapter = self.adapter_manager.get_adapter(model_row.runtime, model_row.endpoint)
        if images_count > 0 and not adapter.get_capabilities().supports_vision:
            raise CapabilityMismatchError(
                f"Runtime '{model_row.runtime}' does not support vision image inputs",
                missing_capabilities=["vision"],
                missing_modalities=["image"],
            )
        engine_id = resolve_engine_id(model_row.runtime, model_row.modalities)
        _, inferred_mods = infer_requirements(
            messages=effective_messages,
            stream=True,
            tools=tools,
            response_format=response_format,
        )
        op_type = resolve_operation_type(
            model_row.runtime,
            model_row.modalities,
            has_images=("image" in inferred_mods) or (images_count > 0),
        )
        upstream = adapter.chat_stream(gen_req)
        captured_request_id = request_id_ctx.get() or f"internal-{exec_id.hex[:12]}"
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
            err_type: str | None = None
            finalized = False
            try:
                async for chunk in upstream:
                    if chunk.delta:
                        collected.append(chunk.delta)
                    if chunk.done:
                        final_chunk = chunk
                        stream_completed = True
                        stream_status = "success"
                        msg_id, ext_op_id = await self._finalize_stream_persistence(
                            fallback_db=db,
                            actor=actor,
                            model_row=model_row,
                            conversation_id=conversation_id,
                            user_content=user_text,
                            assistant_content="".join(collected),
                            routing_decision=routing_decision,
                            stream_status=stream_status,
                            stream_completed=stream_completed,
                            metrics=chunk.metrics,
                            err_msg=None,
                            err_type=None,
                            ip_address=ip_address,
                            request_id=captured_request_id,
                            execution_id=exec_id,
                            idempotency_key=idempotency_key,
                            artifact_ids=explicit_artifacts,
                            external_operation_id=external_operation_id,
                            operation_type=op_type,
                            engine_id=engine_id,
                            context_meta=context_meta,
                            images_processed_count=images_count,
                        )
                        finalized = True
                        chunk.execution_id = exec_id
                        chunk.request_id = captured_request_id
                        chunk.message_id = msg_id
                        chunk.external_operation_id = ext_op_id
                        chunk.context_meta = context_meta
                        chunk.measurement_quality = (
                            chunk.metrics.measurement_quality
                            if chunk.metrics
                            else "unavailable"
                        )
                    yield chunk
                if not stream_completed:
                    stream_status = "error"
                    err_msg = "Stream ended without completion sentinel"
                    err_type = "IncompleteStreamError"
            except (asyncio.CancelledError, GeneratorExit):
                stream_status = "cancelled"
                err_msg = "Stream cancelled or client disconnected before completion"
                err_type = "StreamCancelled"
                raise
            except Exception as exc:
                stream_status = "error"
                err_msg = str(exc)
                err_type = type(exc).__name__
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
                    if not finalized:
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
                            err_type=err_type,
                            ip_address=ip_address,
                            request_id=captured_request_id,
                            execution_id=exec_id,
                            idempotency_key=idempotency_key,
                            artifact_ids=explicit_artifacts,
                            external_operation_id=external_operation_id,
                            operation_type=op_type,
                            engine_id=engine_id,
                            context_meta=context_meta,
                            images_processed_count=images_count,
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
