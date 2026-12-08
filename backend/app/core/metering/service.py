import logging
import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.metering.schemas import OperationMeteringEvent
from app.integrations.external_platform.gateway import ExternalPlatformGateway
from app.integrations.external_platform.outbox import OutboxDispatcher
from app.storage.models import ExecutionMeteringOutbox, OperationUsageRecord

logger = logging.getLogger("nira.metering.service")


def resolve_engine_id(runtime: str, modalities: dict[str, Any] | None = None) -> str:
    """Map runtime + modalities to a canonical logical engine_id."""
    rt = (runtime or "").strip().lower()
    input_mods = {
        str(m).strip().lower() for m in ((modalities or {}).get("input") or []) if m
    }
    output_mods = {
        str(m).strip().lower() for m in ((modalities or {}).get("output") or []) if m
    }
    if rt == "vllm":
        if "image" in input_mods or "video" in input_mods:
            return "vlm_vllm"
        return "llm_vllm"
    if rt == "ollama":
        return "ollama_dev"
    if rt == "diffusers" or "image" in output_mods:
        return "image_diffusers"
    if rt == "wan2.2-pytorch" or "video" in output_mods:
        return "video_wan22"
    if rt == "qwen-asr":
        return "asr_qwen"
    if rt == "qwen-tts":
        return "tts_qwen"
    if rt == "tei":
        return "rag_embedding_tei"
    if rt == "sentence-transformers":
        return "rag_reranker"
    return f"engine_{rt or 'unknown'}"


def resolve_operation_type(
    runtime: str,
    modalities: dict[str, Any] | None = None,
    *,
    has_images: bool = False,
) -> str:
    """Determine canonical operation_type from execution parameters."""
    rt = (runtime or "").strip().lower()
    output_mods = {
        str(m).strip().lower() for m in ((modalities or {}).get("output") or []) if m
    }
    if rt == "diffusers" or "image" in output_mods:
        return "image_generation"
    if rt == "wan2.2-pytorch" or "video" in output_mods:
        return "video_generation"
    if rt == "qwen-asr":
        return "audio_transcription"
    if rt == "qwen-tts":
        return "audio_generation"
    if rt == "tei":
        return "embedding"
    if rt == "sentence-transformers":
        return "rerank"
    if has_images:
        return "vision_analysis"
    return "llm_chat"


class OperationMeteringService:
    """Idempotent per-execution usage persistence, outbox enqueueing, and gateway dispatch."""

    def __init__(
        self,
        gateway: ExternalPlatformGateway,
        outbox_dispatcher: OutboxDispatcher | None = None,
    ) -> None:
        self.gateway = gateway
        self.outbox_dispatcher = outbox_dispatcher or OutboxDispatcher(gateway)

    async def find_existing_by_idempotency(
        self,
        db: AsyncSession,
        user_id: uuid.UUID,
        idempotency_key: str | None,
    ) -> OperationUsageRecord | None:
        if not idempotency_key or not idempotency_key.strip():
            return None
        cleaned = idempotency_key.strip()
        return await db.scalar(
            select(OperationUsageRecord).where(
                OperationUsageRecord.user_id == user_id,
                OperationUsageRecord.idempotency_key == cleaned,
            )
        )

    async def _fetch_existing_pair(
        self,
        db: AsyncSession,
        *,
        execution_id: uuid.UUID,
        user_id: uuid.UUID,
        idempotency_key: str | None,
    ) -> tuple[OperationUsageRecord | None, ExecutionMeteringOutbox | None]:
        usage_row = await db.scalar(
            select(OperationUsageRecord).where(
                OperationUsageRecord.execution_id == execution_id
            )
        )
        if usage_row is None and idempotency_key:
            usage_row = await self.find_existing_by_idempotency(db, user_id, idempotency_key)
        if usage_row is None:
            return None, None
        outbox_row = await db.scalar(
            select(ExecutionMeteringOutbox).where(
                ExecutionMeteringOutbox.execution_id == usage_row.execution_id
            )
        )
        return usage_row, outbox_row

    async def record_operation(
        self,
        db: AsyncSession,
        *,
        event: OperationMeteringEvent,
        dispatch_now: bool = True,
    ) -> tuple[OperationUsageRecord, ExecutionMeteringOutbox]:
        corr = event.correlation
        cleaned_idem = (
            corr.idempotency_key.strip()
            if corr.idempotency_key and corr.idempotency_key.strip()
            else None
        )

        existing_usage, existing_outbox = await self._fetch_existing_pair(
            db,
            execution_id=event.execution_id,
            user_id=corr.user_id,
            idempotency_key=cleaned_idem,
        )
        if existing_usage is not None and existing_outbox is not None:
            return existing_usage, existing_outbox

        usage_row = existing_usage
        outbox_row = existing_outbox
        try:
            async with db.begin_nested():
                if usage_row is None:
                    usage_row = OperationUsageRecord(
                        execution_id=event.execution_id,
                        idempotency_key=cleaned_idem,
                        user_id=corr.user_id,
                        external_user_id=corr.external_user_id,
                        conversation_id=corr.conversation_id,
                        message_id=corr.message_id,
                        request_id=corr.request_id,
                        model_id=corr.model_id,
                        engine_id=corr.engine_id,
                        operation_type=event.operation_type,
                        status=event.status,
                        measurement_quality=event.measurement_quality,
                        token_usage=event.token_usage.model_dump(mode="json"),
                        media_usage=event.media_usage.model_dump(mode="json"),
                        artifact_ids=[str(a) for a in corr.artifact_ids],
                        latency_ms=event.latency_ms,
                        external_operation_id=corr.external_operation_id,
                        error_type=event.error_type,
                    )
                    db.add(usage_row)

                if outbox_row is None:
                    outbox_row = ExecutionMeteringOutbox(
                        execution_id=event.execution_id,
                        event_type=event.event_type,
                        payload=event.model_dump(mode="json"),
                        status="pending",
                        external_operation_id=corr.external_operation_id,
                    )
                    db.add(outbox_row)
                await db.flush()
        except IntegrityError:
            existing_usage, existing_outbox = await self._fetch_existing_pair(
                db,
                execution_id=event.execution_id,
                user_id=corr.user_id,
                idempotency_key=cleaned_idem,
            )
            if existing_usage is not None and existing_outbox is not None:
                return existing_usage, existing_outbox
            raise

        if dispatch_now and outbox_row.status in ("pending", "failed"):
            try:
                await self.outbox_dispatcher.dispatch_item(
                    db, outbox_row, usage_row=usage_row
                )
            except Exception:
                logger.exception(
                    "Unexpected outbox dispatch error (execution_id=%s)",
                    event.execution_id,
                )

        await db.flush()
        return usage_row, outbox_row
