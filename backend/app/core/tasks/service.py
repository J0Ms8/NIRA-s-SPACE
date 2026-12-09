import contextlib
import logging
import os
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config.settings import Settings
from app.core.context.artifacts import ArtifactManager
from app.core.metering.service import resolve_engine_id
from app.core.registry.service import ModelRegistryService
from app.core.tasks.schemas import (
    AudioSpeechTaskRequest,
    AudioTranscribeTaskRequest,
    ImageTaskRequest,
    TaskArtifactSummary,
    TaskResponse,
    TaskType,
    VideoTaskRequest,
)
from app.gateway.auth.dependencies import AuthActor
from app.inference.errors import (
    CapabilityMismatchError,
    InferenceError,
    InvalidInferenceRequestError,
    ModelNotFoundError,
    RuntimeUnavailableError,
)
from app.inference.factory import AdapterManager
from app.observability.audit import write_audit_log
from app.observability.logging import request_id_ctx
from app.storage.models import Conversation, FileRecord, ModelRecordORM, Task, utcnow
from app.storage.redis_client import QueueNamespaces, RedisWrapper

logger = logging.getLogger("nira.tasks.service")


class TaskStateConflictError(InferenceError):
    """Raised when a task state transition (e.g. cancelling a completed task) is invalid."""


@dataclass(frozen=True)
class TaskExecutionSpec:
    task_type: TaskType
    runtime: str
    input_modalities: tuple[str, ...]
    output_modalities: tuple[str, ...]


TASK_SPECS: dict[TaskType, TaskExecutionSpec] = {
    "image_generation": TaskExecutionSpec(
        task_type="image_generation",
        runtime="diffusers",
        input_modalities=("text",),
        output_modalities=("image",),
    ),
    "video_generation": TaskExecutionSpec(
        task_type="video_generation",
        runtime="wan2.2-pytorch",
        input_modalities=("text",),
        output_modalities=("video",),
    ),
    "audio_transcription": TaskExecutionSpec(
        task_type="audio_transcription",
        runtime="qwen-asr",
        input_modalities=("audio",),
        output_modalities=("text",),
    ),
    "audio_synthesis": TaskExecutionSpec(
        task_type="audio_synthesis",
        runtime="qwen-tts",
        input_modalities=("text",),
        output_modalities=("audio",),
    ),
}


def resolve_media_endpoint(raw_endpoint: str, runtime: str, settings: Settings | None) -> str:
    """Resolve optional ${*_ENDPOINT} placeholders or fall back to Settings endpoints."""
    ep = (raw_endpoint or "").strip()
    if settings is not None:
        placeholders = {
            "${DIFFUSERS_ENDPOINT}": settings.diffusers_endpoint
            or os.getenv("DIFFUSERS_ENDPOINT", ""),
            "${WAN_ENDPOINT}": settings.wan_endpoint or os.getenv("WAN_ENDPOINT", ""),
            "${ASR_ENDPOINT}": settings.asr_endpoint or os.getenv("ASR_ENDPOINT", ""),
            "${TTS_ENDPOINT}": settings.tts_endpoint or os.getenv("TTS_ENDPOINT", ""),
        }
        for key, val in placeholders.items():
            if key in ep:
                ep = ep.replace(key, val.strip())
        if not ep:
            fallback_map = {
                "diffusers": settings.diffusers_endpoint,
                "wan2.2-pytorch": settings.wan_endpoint,
                "qwen-asr": settings.asr_endpoint,
                "qwen-tts": settings.tts_endpoint,
            }
            ep = (fallback_map.get(runtime.strip().lower(), "") or "").strip()
    return ep


class AsyncTaskService:
    """Lifecycle service for asynchronous media & audio generation/processing tasks."""

    def __init__(
        self,
        *,
        registry: ModelRegistryService,
        adapter_manager: AdapterManager,
        artifact_manager: ArtifactManager,
        redis_wrapper: RedisWrapper | None = None,
        settings: Settings | None = None,
    ) -> None:
        self.registry = registry
        self.adapter_manager = adapter_manager
        self.artifact_manager = artifact_manager
        self.redis_wrapper = redis_wrapper
        self.settings = settings

    @staticmethod
    def _clean_idempotency_key(raw: str | None) -> str | None:
        if raw is None:
            return None
        cleaned = raw.strip()
        return cleaned or None

    async def _find_existing_by_idempotency(
        self,
        db: AsyncSession,
        user_id: uuid.UUID,
        idempotency_key: str | None,
    ) -> Task | None:
        if not idempotency_key:
            return None
        return await db.scalar(
            select(Task).where(
                Task.user_id == user_id,
                Task.idempotency_key == idempotency_key,
            )
        )

    async def _assert_owned_conversation(
        self,
        db: AsyncSession,
        user_id: uuid.UUID,
        conversation_id: uuid.UUID | None,
    ) -> None:
        if conversation_id is None:
            return
        conv = await db.get(Conversation, conversation_id)
        if conv is None or conv.user_id != user_id:
            raise ModelNotFoundError("Conversation not found for current user")

    async def _resolve_routable_model(
        self,
        db: AsyncSession,
        *,
        task_type: TaskType,
        requested_model_id: str | None,
        input_modalities: list[str],
        output_modalities: list[str],
        duration_sec: float | None = None,
    ) -> ModelRecordORM:
        spec = TASK_SPECS[task_type]
        if requested_model_id is not None and requested_model_id.strip():
            model_id = requested_model_id.strip()
            row = await self.registry.get_model(db, model_id)
            if row.runtime.strip().lower() != spec.runtime:
                raise CapabilityMismatchError(
                    f"Model '{row.id}' uses runtime '{row.runtime}', expected '{spec.runtime}' "
                    f"for task_type '{task_type}'"
                )
            eligible_row = await self.registry.assert_execution_eligible(
                db,
                row.id,
                required_input_modalities=input_modalities,
                required_output_modalities=output_modalities,
                usage_mode="manual",
            )
            if (
                duration_sec is not None
                and eligible_row.maximum_video_duration_sec is not None
                and duration_sec > eligible_row.maximum_video_duration_sec
            ):
                raise InvalidInferenceRequestError(
                    f"Requested duration_sec={duration_sec} exceeds model "
                    f"'{eligible_row.id}' limit ({eligible_row.maximum_video_duration_sec}s)"
                )
            return eligible_row

        candidates = await self.registry.list_models(db, routable_only=True)
        for candidate in candidates:
            if candidate.runtime.strip().lower() != spec.runtime:
                continue
            ok, _ = self.registry.evaluate_eligibility(
                candidate,
                required_input_modalities=input_modalities,
                required_output_modalities=output_modalities,
                usage_mode="auto",
            )
            if not ok:
                continue
            if (
                duration_sec is not None
                and candidate.maximum_video_duration_sec is not None
                and duration_sec > candidate.maximum_video_duration_sec
            ):
                continue
            return candidate

        raise RuntimeUnavailableError(
            f"No routable '{spec.runtime}' model is currently available for '{task_type}'"
        )

    async def _enqueue_media_task(self, task_id: uuid.UUID) -> None:
        if self.redis_wrapper is None:
            return
        queue_key = QueueNamespaces.task_queue("media")
        try:
            await self.redis_wrapper.client.rpush(queue_key, str(task_id))
        except Exception as exc:
            logger.warning(
                "Redis enqueue skipped/unavailable for task %s on %s (%s)",
                task_id,
                queue_key,
                exc.__class__.__name__,
            )

    async def _create_and_enqueue_task(
        self,
        db: AsyncSession,
        *,
        actor: AuthActor,
        task_type: TaskType,
        model_row: ModelRecordORM,
        input_payload: dict[str, Any],
        conversation_id: uuid.UUID | None,
        idempotency_key: str | None,
        timeout_seconds: float | None,
        max_retries: int | None,
        request_id: str | None,
    ) -> tuple[Task, bool]:
        default_timeout = (
            self.settings.media_timeout_seconds if self.settings is not None else 300.0
        )
        eff_timeout = float(timeout_seconds if timeout_seconds is not None else default_timeout)
        eff_retries = int(max_retries if max_retries is not None else 1)
        engine_id = resolve_engine_id(model_row.runtime, model_row.modalities)
        eff_request_id = request_id or request_id_ctx.get() or str(uuid.uuid4())

        row = Task(
            user_id=actor.user_id,
            conversation_id=conversation_id,
            execution_id=None,
            request_id=eff_request_id,
            engine_id=engine_id,
            idempotency_key=idempotency_key,
            task_type=task_type,
            queue_lane="media",
            status="queued",
            priority=50,
            assigned_model_id=model_row.id,
            progress_pct=0.0,
            attempt_count=0,
            max_retries=eff_retries,
            timeout_seconds=eff_timeout,
            input_payload=input_payload,
            result_payload=None,
            output_artifact_ids=[],
            error_message=None,
        )
        try:
            async with db.begin_nested():
                db.add(row)
                await db.flush()
        except IntegrityError:
            if idempotency_key:
                existing = await self._find_existing_by_idempotency(
                    db, actor.user_id, idempotency_key
                )
                if existing is not None:
                    return existing, True
            raise

        await write_audit_log(
            db,
            action="task.submitted",
            resource_type="task",
            resource_id=str(row.id),
            status="success",
            user_id=actor.user_id,
            api_key_id=actor.api_key_id,
            details={
                "task_type": task_type,
                "queue_lane": "media",
                "model_id": model_row.id,
                "engine_id": engine_id,
                "request_id": eff_request_id,
            },
        )
        await db.commit()
        await db.refresh(row)
        await self._enqueue_media_task(row.id)
        return row, False

    async def submit_image_task(
        self,
        db: AsyncSession,
        *,
        actor: AuthActor,
        payload: ImageTaskRequest,
        request_id: str | None = None,
    ) -> tuple[Task, bool]:
        cleaned_idem = self._clean_idempotency_key(payload.idempotency_key)
        existing = await self._find_existing_by_idempotency(db, actor.user_id, cleaned_idem)
        if existing is not None:
            return existing, True

        await self._assert_owned_conversation(db, actor.user_id, payload.conversation_id)
        model_row = await self._resolve_routable_model(
            db,
            task_type="image_generation",
            requested_model_id=payload.model_id,
            input_modalities=["text"],
            output_modalities=["image"],
        )
        input_data: dict[str, Any] = {
            "prompt": payload.prompt,
            "negative_prompt": payload.negative_prompt,
            "width": payload.width,
            "height": payload.height,
            "steps": payload.steps,
            "seed": payload.seed,
            "guidance_scale": payload.guidance_scale,
        }
        return await self._create_and_enqueue_task(
            db,
            actor=actor,
            task_type="image_generation",
            model_row=model_row,
            input_payload=input_data,
            conversation_id=payload.conversation_id,
            idempotency_key=cleaned_idem,
            timeout_seconds=payload.timeout_seconds,
            max_retries=payload.max_retries,
            request_id=request_id,
        )

    async def submit_video_task(
        self,
        db: AsyncSession,
        *,
        actor: AuthActor,
        payload: VideoTaskRequest,
        request_id: str | None = None,
    ) -> tuple[Task, bool]:
        cleaned_idem = self._clean_idempotency_key(payload.idempotency_key)
        existing = await self._find_existing_by_idempotency(db, actor.user_id, cleaned_idem)
        if existing is not None:
            return existing, True

        await self._assert_owned_conversation(db, actor.user_id, payload.conversation_id)
        input_mods = ["text"]
        if payload.source_file_id is not None:
            await self.artifact_manager.get_owned_file(
                db, actor.user_id, payload.source_file_id, allow_deleted=False
            )
            input_mods.append("image")

        model_row = await self._resolve_routable_model(
            db,
            task_type="video_generation",
            requested_model_id=payload.model_id,
            input_modalities=input_mods,
            output_modalities=["video"],
            duration_sec=payload.duration_sec,
        )
        input_data: dict[str, Any] = {
            "prompt": payload.prompt,
            "source_file_id": str(payload.source_file_id) if payload.source_file_id else None,
            "duration_sec": payload.duration_sec,
            "fps": payload.fps,
            "resolution": payload.resolution,
            "seed": payload.seed,
        }
        return await self._create_and_enqueue_task(
            db,
            actor=actor,
            task_type="video_generation",
            model_row=model_row,
            input_payload=input_data,
            conversation_id=payload.conversation_id,
            idempotency_key=cleaned_idem,
            timeout_seconds=payload.timeout_seconds,
            max_retries=payload.max_retries,
            request_id=request_id,
        )

    async def submit_audio_transcribe_task(
        self,
        db: AsyncSession,
        *,
        actor: AuthActor,
        payload: AudioTranscribeTaskRequest,
        request_id: str | None = None,
    ) -> tuple[Task, bool]:
        cleaned_idem = self._clean_idempotency_key(payload.idempotency_key)
        existing = await self._find_existing_by_idempotency(db, actor.user_id, cleaned_idem)
        if existing is not None:
            return existing, True

        await self._assert_owned_conversation(db, actor.user_id, payload.conversation_id)
        await self.artifact_manager.get_owned_file(
            db, actor.user_id, payload.file_id, allow_deleted=False
        )
        model_row = await self._resolve_routable_model(
            db,
            task_type="audio_transcription",
            requested_model_id=payload.model_id,
            input_modalities=["audio"],
            output_modalities=["text"],
        )
        input_data: dict[str, Any] = {
            "file_id": str(payload.file_id),
            "language": payload.language,
            "timestamps": payload.timestamps,
        }
        return await self._create_and_enqueue_task(
            db,
            actor=actor,
            task_type="audio_transcription",
            model_row=model_row,
            input_payload=input_data,
            conversation_id=payload.conversation_id,
            idempotency_key=cleaned_idem,
            timeout_seconds=payload.timeout_seconds,
            max_retries=payload.max_retries,
            request_id=request_id,
        )

    async def submit_audio_speech_task(
        self,
        db: AsyncSession,
        *,
        actor: AuthActor,
        payload: AudioSpeechTaskRequest,
        request_id: str | None = None,
    ) -> tuple[Task, bool]:
        cleaned_idem = self._clean_idempotency_key(payload.idempotency_key)
        existing = await self._find_existing_by_idempotency(db, actor.user_id, cleaned_idem)
        if existing is not None:
            return existing, True

        await self._assert_owned_conversation(db, actor.user_id, payload.conversation_id)
        model_row = await self._resolve_routable_model(
            db,
            task_type="audio_synthesis",
            requested_model_id=payload.model_id,
            input_modalities=["text"],
            output_modalities=["audio"],
        )
        input_data: dict[str, Any] = {
            "text": payload.text,
            "voice": payload.voice,
            "language": payload.language,
            "format": payload.format,
            "speed": payload.speed,
        }
        return await self._create_and_enqueue_task(
            db,
            actor=actor,
            task_type="audio_synthesis",
            model_row=model_row,
            input_payload=input_data,
            conversation_id=payload.conversation_id,
            idempotency_key=cleaned_idem,
            timeout_seconds=payload.timeout_seconds,
            max_retries=payload.max_retries,
            request_id=request_id,
        )

    async def get_task(
        self,
        db: AsyncSession,
        *,
        actor: AuthActor,
        task_id: uuid.UUID,
    ) -> Task:
        row = await db.get(Task, task_id, populate_existing=True)
        if row is None or row.user_id != actor.user_id:
            raise ModelNotFoundError("Task not found for current user")
        return row

    async def list_tasks(
        self,
        db: AsyncSession,
        *,
        actor: AuthActor,
        status_filter: str | None = None,
        task_type: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[Task], int]:
        base = select(Task).where(Task.user_id == actor.user_id)
        count_stmt = select(func.count(Task.id)).where(Task.user_id == actor.user_id)

        if status_filter and status_filter.strip():
            cleaned_status = status_filter.strip()
            base = base.where(Task.status == cleaned_status)
            count_stmt = count_stmt.where(Task.status == cleaned_status)
        if task_type and task_type.strip():
            cleaned_type = task_type.strip()
            base = base.where(Task.task_type == cleaned_type)
            count_stmt = count_stmt.where(Task.task_type == cleaned_type)

        total = int((await db.scalar(count_stmt)) or 0)
        rows = list(
            (
                await db.scalars(
                    base.order_by(Task.created_at.desc()).offset(offset).limit(limit)
                )
            ).all()
        )
        return rows, total

    async def cancel_task(
        self,
        db: AsyncSession,
        *,
        actor: AuthActor,
        task_id: uuid.UUID,
    ) -> Task:
        row = await self.get_task(db, actor=actor, task_id=task_id)
        if row.status == "cancelled":
            return row
        if row.status in ("succeeded", "failed"):
            raise TaskStateConflictError(
                f"Task '{row.id}' is already in terminal status '{row.status}'"
            )

        now = utcnow()
        row.cancel_requested_at = row.cancel_requested_at or now
        was_running = row.status == "running"
        if row.status == "queued":
            row.status = "cancelled"
            row.completed_at = now

        await db.flush()
        await write_audit_log(
            db,
            action="task.cancelled" if row.status == "cancelled" else "task.cancel_requested",
            resource_type="task",
            resource_id=str(row.id),
            status="success",
            user_id=actor.user_id,
            api_key_id=actor.api_key_id,
            details={"status": row.status, "task_type": row.task_type},
        )
        await db.commit()
        await db.refresh(row)

        if was_running:
            await self._best_effort_remote_cancel(db, row)
        return row

    async def _best_effort_remote_cancel(self, db: AsyncSession, task: Task) -> None:
        if not task.assigned_model_id:
            return
        remote_job_id: str | None = None
        if isinstance(task.result_payload, dict):
            raw_jid = task.result_payload.get("remote_job_id")
            if isinstance(raw_jid, str) and raw_jid.strip():
                remote_job_id = raw_jid.strip()
        if not remote_job_id:
            return

        model = await db.get(ModelRecordORM, task.assigned_model_id)
        if model is None or not self.adapter_manager.supports_runtime(model.runtime):
            return
        endpoint = resolve_media_endpoint(model.endpoint, model.runtime, self.settings)
        if not endpoint:
            return
        try:
            adapter = self.adapter_manager.get_adapter(model.runtime, endpoint)
            cancel_fn = getattr(adapter, "cancel_job", None)
            if callable(cancel_fn):
                await cancel_fn(remote_job_id)
        except Exception as exc:
            logger.debug("Best-effort remote cancel failed for task %s: %s", task.id, exc)

    async def serialize_task(self, db: AsyncSession, task: Task) -> TaskResponse:
        artifact_uuids: list[uuid.UUID] = []
        for raw in task.output_artifact_ids or []:
            with contextlib.suppress(ValueError):
                artifact_uuids.append(uuid.UUID(str(raw)))

        artifacts: list[TaskArtifactSummary] = []
        if artifact_uuids:
            stmt = select(FileRecord).where(
                FileRecord.id.in_(artifact_uuids),
                FileRecord.user_id == task.user_id,
                FileRecord.deleted_at.is_(None),
            )
            file_rows = {f.id: f for f in (await db.scalars(stmt)).all()}
            for aid in artifact_uuids:
                f = file_rows.get(aid)
                if f is not None:
                    artifacts.append(
                        TaskArtifactSummary(
                            artifact_id=f.id,
                            filename=f.original_filename,
                            mime_type=f.mime_type,
                            size_bytes=f.size_bytes,
                            artifact_type=f.artifact_type,
                            download_url=f"/api/v1/files/{f.id}/download",
                        )
                    )

        return TaskResponse(
            task_id=task.id,
            execution_id=task.execution_id,
            request_id=task.request_id,
            conversation_id=task.conversation_id,
            model_id=task.assigned_model_id,
            engine_id=task.engine_id,
            task_type=task.task_type,
            queue_lane=task.queue_lane,
            status=task.status,
            progress_pct=task.progress_pct,
            attempt_count=task.attempt_count,
            max_retries=task.max_retries,
            timeout_seconds=task.timeout_seconds,
            output_artifact_ids=artifact_uuids,
            artifacts=artifacts,
            result_payload=task.result_payload,
            error_message=task.error_message,
            cancel_requested_at=task.cancel_requested_at,
            started_at=task.started_at,
            completed_at=task.completed_at,
            created_at=task.created_at,
            updated_at=task.updated_at,
        )
