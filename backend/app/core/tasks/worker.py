import asyncio
import contextlib
import json
import logging
import signal
import time
import uuid
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config.settings import Settings, get_settings
from app.core.context.artifacts import ArtifactManager
from app.core.metering.schemas import (
    CorrelationContext,
    MediaAndToolUsage,
    OperationMeteringEvent,
)
from app.core.metering.service import (
    OperationMeteringService,
    resolve_engine_id,
    resolve_operation_type,
)
from app.core.registry.service import ModelRegistryService
from app.core.tasks.service import TASK_SPECS, resolve_media_endpoint
from app.inference.errors import (
    CapabilityMismatchError,
    InferenceTimeoutError,
    InvalidInferenceRequestError,
    ModelDisabledError,
    ModelNotFoundError,
    ModelNotFoundInRuntimeError,
    RuntimeUnavailableError,
)
from app.inference.factory import AdapterManager
from app.inference.media.audio_adapter import QwenASRAdapter, QwenTTSAdapter
from app.inference.media.diffusers_adapter import DiffusersAdapter, image_extension_for_mime
from app.inference.media.wan_adapter import WanVideoAdapter
from app.integrations.external_platform.gateway import SandboxExternalPlatformAdapter
from app.integrations.external_platform.outbox import OutboxDispatcher
from app.observability.audit import write_audit_log
from app.observability.logging import configure_logging
from app.storage.db import create_engine_and_sessionmaker
from app.storage.models import ModelRecordORM, Task, User, utcnow
from app.storage.object_store import LocalFilesystemObjectStore, MinIOObjectStore, ObjectStore
from app.storage.redis_client import QueueNamespaces, RedisWrapper

logger = logging.getLogger("nira.tasks.worker")

_NON_RETRYABLE_ERRORS = (
    ModelNotFoundError,
    ModelDisabledError,
    CapabilityMismatchError,
    InvalidInferenceRequestError,
    ModelNotFoundInRuntimeError,
    ValueError,
)


def ensure_media_adapters_registered(
    adapter_manager: AdapterManager,
    settings: Settings,
) -> None:
    """Register media/audio HTTP adapters on AdapterManager if not already wired."""
    timeout = float(settings.media_timeout_seconds)
    if not adapter_manager.supports_runtime("diffusers"):
        adapter_manager.register(
            "diffusers",
            lambda ep: DiffusersAdapter(endpoint=ep, default_timeout=timeout),
        )
    if not adapter_manager.supports_runtime("wan2.2-pytorch"):
        adapter_manager.register(
            "wan2.2-pytorch",
            lambda ep: WanVideoAdapter(endpoint=ep, default_timeout=timeout),
        )
    if not adapter_manager.supports_runtime("qwen-asr"):
        adapter_manager.register(
            "qwen-asr",
            lambda ep: QwenASRAdapter(
                endpoint=ep,
                api_key=settings.vllm_api_key,
                default_timeout=timeout,
            ),
        )
    if not adapter_manager.supports_runtime("qwen-tts"):
        adapter_manager.register(
            "qwen-tts",
            lambda ep: QwenTTSAdapter(endpoint=ep, default_timeout=timeout),
        )


def _build_worker_object_store(settings: Settings) -> ObjectStore:
    if settings.object_store_backend == "local":
        return LocalFilesystemObjectStore(Path(settings.local_storage_path))
    return MinIOObjectStore(
        endpoint=settings.minio_endpoint,
        access_key=settings.minio_root_user,
        secret_key=settings.minio_root_password,
        bucket=settings.minio_bucket,
        secure=settings.minio_secure,
    )


class AsyncMediaWorker:
    """Consumes nira:queue:tasks:media and executes isolated HTTP media/audio tasks."""

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        registry: ModelRegistryService,
        adapter_manager: AdapterManager,
        artifact_manager: ArtifactManager,
        metering_service: OperationMeteringService,
        redis_wrapper: RedisWrapper | None = None,
        settings: Settings | None = None,
        retry_backoff_seconds: float = 0.5,
        wan_poll_interval_seconds: float = 1.0,
    ) -> None:
        self.session_factory = session_factory
        self.registry = registry
        self.adapter_manager = adapter_manager
        self.artifact_manager = artifact_manager
        self.metering_service = metering_service
        self.redis_wrapper = redis_wrapper
        self.settings = settings
        self.retry_backoff_seconds = retry_backoff_seconds
        self.wan_poll_interval_seconds = wan_poll_interval_seconds

    async def _pop_next_task_id(self, *, block_seconds: int = 0) -> uuid.UUID | None:
        queue_key = QueueNamespaces.task_queue("media")
        if self.redis_wrapper is not None:
            try:
                raw: str | None = None
                if block_seconds > 0:
                    res = await self.redis_wrapper.client.blpop([queue_key], timeout=block_seconds)
                    if res and len(res) == 2:
                        raw = str(res[1])
                else:
                    popped = await self.redis_wrapper.client.lpop(queue_key)
                    if popped is not None:
                        raw = str(popped)
                if raw:
                    return uuid.UUID(raw.strip())
            except Exception as exc:
                logger.debug("Redis pop unavailable (%s); falling back to DB poll", exc)

        async with self.session_factory() as db:
            row = await db.scalar(
                select(Task)
                .where(Task.queue_lane == "media", Task.status == "queued")
                .order_by(Task.priority.desc(), Task.created_at.asc())
                .limit(1)
            )
            return row.id if row is not None else None

    async def _is_cancel_requested(self, task_id: uuid.UUID) -> bool:
        async with self.session_factory() as db:
            row = await db.get(Task, task_id, populate_existing=True)
            if row is None:
                return True
            return row.cancel_requested_at is not None or row.status == "cancelled"

    async def _update_task_progress(
        self,
        task_id: uuid.UUID,
        *,
        progress_pct: float | None = None,
        remote_job_id: str | None = None,
    ) -> None:
        async with self.session_factory() as db:
            row = await db.get(Task, task_id, populate_existing=True)
            if row is None:
                return
            if progress_pct is not None:
                row.progress_pct = max(0.0, min(100.0, float(progress_pct)))
            if remote_job_id:
                current = dict(row.result_payload or {})
                current["remote_job_id"] = remote_job_id
                row.result_payload = current
            await db.commit()

    async def _resolve_model_for_execution(
        self,
        db: AsyncSession,
        task: Task,
    ) -> ModelRecordORM:
        if not task.assigned_model_id:
            raise ModelNotFoundError(f"Task '{task.id}' has no assigned_model_id")
        spec = TASK_SPECS.get(task.task_type)  # type: ignore[arg-type]
        if spec is None:
            raise InvalidInferenceRequestError(f"Unsupported task_type '{task.task_type}'")
        input_mods = list(spec.input_modalities)
        if (
            task.task_type == "video_generation"
            and (task.input_payload or {}).get("source_file_id")
            and "image" not in input_mods
        ):
            input_mods.append("image")
        return await self.registry.assert_execution_eligible(
            db,
            task.assigned_model_id,
            required_input_modalities=input_mods,
            required_output_modalities=list(spec.output_modalities),
            usage_mode="manual",
        )

    async def _record_attempt_metering(
        self,
        db: AsyncSession,
        *,
        task: Task,
        model_row: ModelRecordORM | None,
        execution_id: uuid.UUID,
        status: str,
        measurement_quality: str,
        media_usage: MediaAndToolUsage,
        artifact_ids: list[uuid.UUID],
        latency_ms: float | None,
        error_type: str | None = None,
        error_detail: str | None = None,
    ) -> None:
        user_row = await db.get(User, task.user_id)
        external_user_id = user_row.external_user_id if user_row is not None else None
        runtime = model_row.runtime if model_row is not None else "unknown"
        modalities = model_row.modalities if model_row is not None else None
        engine_id = task.engine_id or resolve_engine_id(runtime, modalities)
        op_type = resolve_operation_type(runtime, modalities)
        if task.task_type == "audio_synthesis":
            op_type = "audio_generation"
        elif task.task_type == "audio_transcription":
            op_type = "audio_transcription"
        elif task.task_type == "image_generation":
            op_type = "image_generation"
        elif task.task_type == "video_generation":
            op_type = "video_generation"

        idem_base = task.idempotency_key or f"task:{task.id}"
        attempt_idem = f"{idem_base}:exec:{execution_id}"

        corr = CorrelationContext(
            user_id=task.user_id,
            external_user_id=external_user_id,
            conversation_id=task.conversation_id,
            message_id=None,
            request_id=task.request_id or str(task.id),
            execution_id=execution_id,
            model_id=task.assigned_model_id,
            engine_id=engine_id,
            artifact_ids=artifact_ids,
            idempotency_key=attempt_idem,
            runtime=runtime,
            runtime_model_id=model_row.runtime_model_id if model_row is not None else None,
        )
        event = OperationMeteringEvent(
            execution_id=execution_id,
            event_type="operation.completed" if status == "succeeded" else "operation.failed",
            correlation=corr,
            operation_type=op_type,
            status=status,
            measurement_quality=measurement_quality,  # type: ignore[arg-type]
            media_usage=media_usage,
            latency_ms=latency_ms,
            error_type=error_type,
            error_detail=error_detail,
        )
        await self.metering_service.record_operation(db, event=event, dispatch_now=True)

    async def _prepare_inputs_and_call_adapter(
        self,
        *,
        task_id: uuid.UUID,
        task_type: str,
        task_timeout: float,
        payload: dict[str, Any],
        model_id: str,
        runtime: str,
        runtime_model_id: str,
        endpoint: str,
        src_bytes: bytes | None = None,
        src_mime: str | None = None,
        src_filename: str | None = None,
    ) -> dict[str, Any]:
        adapter = self.adapter_manager.get_adapter(runtime, endpoint)

        if task_type == "image_generation":
            assert isinstance(adapter, DiffusersAdapter)
            res = await adapter.generate_image(
                model=runtime_model_id,
                prompt=str(payload.get("prompt") or ""),
                negative_prompt=payload.get("negative_prompt"),
                width=int(payload.get("width") or 1024),
                height=int(payload.get("height") or 1024),
                steps=int(payload.get("steps") or 28),
                seed=payload.get("seed"),
                guidance_scale=payload.get("guidance_scale"),
                timeout_seconds=task_timeout,
            )
            return {"kind": "image", "result": res, "model_id": model_id}

        if task_type == "video_generation":
            assert isinstance(adapter, WanVideoAdapter)

            async def _on_job(job_id: str) -> None:
                await self._update_task_progress(task_id, progress_pct=15.0, remote_job_id=job_id)

            async def _on_prog(pct: float) -> None:
                await self._update_task_progress(task_id, progress_pct=min(90.0, max(15.0, pct)))

            async def _cancel_chk() -> bool:
                return await self._is_cancel_requested(task_id)

            res = await adapter.generate_video(
                model=runtime_model_id,
                prompt=str(payload.get("prompt") or ""),
                source_image_bytes=src_bytes,
                source_image_mime_type=src_mime,
                duration_sec=payload.get("duration_sec"),
                fps=payload.get("fps"),
                resolution=payload.get("resolution"),
                seed=payload.get("seed"),
                timeout_seconds=task_timeout,
                poll_interval_seconds=self.wan_poll_interval_seconds,
                on_job_created=_on_job,
                on_progress=_on_prog,
                cancel_check=_cancel_chk,
            )
            return {
                "kind": "video",
                "result": res,
                "model_id": model_id,
                "seed_image_used": src_bytes is not None,
            }

        if task_type == "audio_transcription":
            assert isinstance(adapter, QwenASRAdapter)
            assert src_bytes is not None
            res = await adapter.transcribe(
                model=runtime_model_id,
                audio_bytes=src_bytes,
                filename=src_filename or "audio.wav",
                mime_type=src_mime or "audio/wav",
                language=payload.get("language"),
                timestamps=bool(payload.get("timestamps", False)),
                timeout_seconds=task_timeout,
            )
            return {
                "kind": "asr",
                "result": res,
                "model_id": model_id,
                "source_file_id": str(payload["file_id"]),
            }

        if task_type == "audio_synthesis":
            assert isinstance(adapter, QwenTTSAdapter)
            fmt = str(payload.get("format") or "wav")
            res = await adapter.synthesize_speech(
                model=runtime_model_id,
                text=str(payload.get("text") or ""),
                voice=str(payload.get("voice") or "default"),
                language=payload.get("language"),
                response_format=fmt,
                speed=payload.get("speed"),
                timeout_seconds=task_timeout,
            )
            return {
                "kind": "tts",
                "result": res,
                "model_id": model_id,
                "voice": payload.get("voice"),
                "language": payload.get("language"),
            }

        raise InvalidInferenceRequestError(f"Unsupported task_type '{task_type}'")

    async def _persist_execution_outcome(
        self,
        db: AsyncSession,
        *,
        task: Task,
        model_id: str,
        execution_id: uuid.UUID,
        outcome: dict[str, Any],
    ) -> tuple[dict[str, Any], list[uuid.UUID], MediaAndToolUsage, str]:
        kind = outcome["kind"]
        if kind == "image":
            res = outcome["result"]
            ext = image_extension_for_mime(res.mime_type)
            artifact = await self.artifact_manager.register_generated_artifact(
                db,
                user_id=task.user_id,
                filename=f"image_{execution_id.hex[:12]}.{ext}",
                mime_type=res.mime_type,
                data=res.image_bytes,
                source_execution_id=execution_id,
                source_model_id=model_id,
                conversation_id=task.conversation_id,
                artifact_type="generated_image",
                metadata={
                    "task_id": str(task.id),
                    "width": res.width,
                    "height": res.height,
                    "steps": res.steps,
                    "seed": res.seed,
                },
            )
            result_data = {
                "artifact_ids": [str(artifact.id)],
                "mime_type": res.mime_type,
                "width": res.width,
                "height": res.height,
                "steps": res.steps,
                "seed": res.seed,
                "size_bytes": len(res.image_bytes),
                "latency_ms": res.latency_ms,
                "revised_prompt": res.revised_prompt,
            }
            media_usage = MediaAndToolUsage(
                images_generated_count=1,
                width=res.width,
                height=res.height,
                steps=res.steps,
                output_bytes=len(res.image_bytes),
                source="measured",
            )
            return result_data, [artifact.id], media_usage, "measured"

        if kind == "video":
            res = outcome["result"]
            artifact = await self.artifact_manager.register_generated_artifact(
                db,
                user_id=task.user_id,
                filename=f"video_{execution_id.hex[:12]}.mp4",
                mime_type=res.mime_type or "video/mp4",
                data=res.video_bytes,
                source_execution_id=execution_id,
                source_model_id=model_id,
                conversation_id=task.conversation_id,
                artifact_type="generated_video",
                metadata={
                    "task_id": str(task.id),
                    "duration_sec": res.duration_sec,
                    "fps": res.fps,
                    "resolution": res.resolution,
                    "frames_generated": res.frames_generated,
                    "remote_job_id": res.job_id,
                },
            )
            result_data = {
                "artifact_ids": [str(artifact.id)],
                "mime_type": res.mime_type,
                "duration_sec": res.duration_sec,
                "fps": res.fps,
                "resolution": res.resolution,
                "frames_generated": res.frames_generated,
                "remote_job_id": res.job_id,
                "size_bytes": len(res.video_bytes),
                "latency_ms": res.latency_ms,
            }
            quality = "measured" if res.duration_sec is not None else "estimated"
            media_usage = MediaAndToolUsage(
                video_output_seconds=res.duration_sec,
                frames_generated=res.frames_generated,
                fps=float(res.fps) if res.fps is not None else None,
                seed_image_used=bool(outcome.get("seed_image_used")),
                output_bytes=len(res.video_bytes),
                source=quality,  # type: ignore[arg-type]
            )
            return result_data, [artifact.id], media_usage, quality

        if kind == "asr":
            res = outcome["result"]
            transcript_doc = {
                "text": res.text,
                "language": res.language,
                "duration_sec": res.duration_sec,
                "segments": res.segments,
                "words": res.words,
            }
            transcript_bytes = json.dumps(transcript_doc, ensure_ascii=False, indent=2).encode(
                "utf-8"
            )
            artifact = await self.artifact_manager.register_generated_artifact(
                db,
                user_id=task.user_id,
                filename=f"transcript_{execution_id.hex[:12]}.json",
                mime_type="application/json",
                data=transcript_bytes,
                source_execution_id=execution_id,
                source_model_id=model_id,
                conversation_id=task.conversation_id,
                artifact_type="audio_transcript",
                metadata={
                    "task_id": str(task.id),
                    "source_file_id": outcome["source_file_id"],
                    "language": res.language,
                    "duration_sec": res.duration_sec,
                },
            )
            result_data = {
                **transcript_doc,
                "artifact_ids": [str(artifact.id)],
                "latency_ms": res.latency_ms,
            }
            quality = "measured" if res.duration_sec is not None else "estimated"
            media_usage = MediaAndToolUsage(
                audio_input_seconds=res.duration_sec,
                output_characters=len(res.text),
                chars_generated=len(res.text),
                output_bytes=len(transcript_bytes),
                source=quality,  # type: ignore[arg-type]
            )
            return result_data, [artifact.id], media_usage, quality

        res = outcome["result"]
        artifact = await self.artifact_manager.register_generated_artifact(
            db,
            user_id=task.user_id,
            filename=f"speech_{execution_id.hex[:12]}.{res.format}",
            mime_type=res.mime_type,
            data=res.audio_bytes,
            source_execution_id=execution_id,
            source_model_id=model_id,
            conversation_id=task.conversation_id,
            artifact_type="generated_audio",
            metadata={
                "task_id": str(task.id),
                "voice": outcome.get("voice"),
                "language": outcome.get("language"),
                "format": res.format,
                "duration_sec": res.duration_sec,
            },
        )
        result_data = {
            "artifact_ids": [str(artifact.id)],
            "mime_type": res.mime_type,
            "format": res.format,
            "duration_sec": res.duration_sec,
            "voice": outcome.get("voice"),
            "language": outcome.get("language"),
            "size_bytes": len(res.audio_bytes),
            "latency_ms": res.latency_ms,
        }
        quality = "measured" if res.duration_sec is not None else "estimated"
        media_usage = MediaAndToolUsage(
            audio_output_seconds=res.duration_sec,
            input_characters=res.chars_input,
            output_bytes=len(res.audio_bytes),
            source=quality,  # type: ignore[arg-type]
        )
        return result_data, [artifact.id], media_usage, quality

    async def process_task(self, task_id: uuid.UUID | str) -> Task | None:
        tid = task_id if isinstance(task_id, uuid.UUID) else uuid.UUID(str(task_id))

        while True:
            async with self.session_factory() as db:
                task = await db.get(Task, tid, populate_existing=True)
                if task is None:
                    logger.warning("Task %s not found; skipping", tid)
                    return None

                if task.status in ("succeeded", "cancelled"):
                    return task
                if task.status == "failed" and task.attempt_count > task.max_retries:
                    return task

                if task.cancel_requested_at is not None:
                    task.status = "cancelled"
                    task.completed_at = task.completed_at or utcnow()
                    await db.commit()
                    await db.refresh(task)
                    return task

                execution_id = uuid.uuid4()
                task.attempt_count += 1
                task.execution_id = execution_id
                task.status = "running"
                task.started_at = task.started_at or utcnow()
                task.progress_pct = 10.0
                task.error_message = None
                await db.commit()

            attempt_start = time.perf_counter()
            model_row: ModelRecordORM | None = None
            task_timeout = 300.0
            try:
                async with self.session_factory() as db:
                    task = await db.get(Task, tid, populate_existing=True)
                    assert task is not None
                    if task.cancel_requested_at is not None:
                        raise asyncio.CancelledError("Cancelled before execution")

                    model_row = await self._resolve_model_for_execution(db, task)
                    task_type = task.task_type
                    task_timeout = float(task.timeout_seconds)
                    payload = dict(task.input_payload or {})
                    endpoint = resolve_media_endpoint(
                        model_row.endpoint, model_row.runtime, self.settings
                    )
                    model_id = model_row.id
                    runtime = model_row.runtime
                    runtime_model_id = model_row.runtime_model_id

                    src_bytes: bytes | None = None
                    src_mime: str | None = None
                    src_filename: str | None = None
                    if task_type == "video_generation" and payload.get("source_file_id"):
                        src_rec, src_bytes = await self.artifact_manager.read_file_bytes(
                            db, task.user_id, uuid.UUID(str(payload["source_file_id"]))
                        )
                        src_mime = src_rec.mime_type
                    elif task_type == "audio_transcription":
                        src_rec, src_bytes = await self.artifact_manager.read_file_bytes(
                            db, task.user_id, uuid.UUID(str(payload["file_id"]))
                        )
                        src_mime = src_rec.mime_type
                        src_filename = src_rec.original_filename

                    task.progress_pct = 20.0
                    await db.commit()

                # Run remote HTTP execution outside any open DB transaction.
                outcome = await asyncio.wait_for(
                    self._prepare_inputs_and_call_adapter(
                        task_id=tid,
                        task_type=task_type,
                        task_timeout=task_timeout,
                        payload=payload,
                        model_id=model_id,
                        runtime=runtime,
                        runtime_model_id=runtime_model_id,
                        endpoint=endpoint,
                        src_bytes=src_bytes,
                        src_mime=src_mime,
                        src_filename=src_filename,
                    ),
                    timeout=task_timeout,
                )

                if await self._is_cancel_requested(tid):
                    raise asyncio.CancelledError("Task cancelled during execution")

                async with self.session_factory() as db:
                    task = await db.get(Task, tid, populate_existing=True)
                    assert task is not None
                    if task.cancel_requested_at is not None or task.status == "cancelled":
                        raise asyncio.CancelledError("Task cancelled during execution")

                    result_data, artifact_ids, media_usage, quality = (
                        await self._persist_execution_outcome(
                            db,
                            task=task,
                            model_id=model_id,
                            execution_id=execution_id,
                            outcome=outcome,
                        )
                    )
                    elapsed_ms = round((time.perf_counter() - attempt_start) * 1000, 2)
                    task.status = "succeeded"
                    task.progress_pct = 100.0
                    task.output_artifact_ids = [str(a) for a in artifact_ids]
                    task.result_payload = result_data
                    task.error_message = None
                    task.completed_at = utcnow()

                    await self._record_attempt_metering(
                        db,
                        task=task,
                        model_row=model_row,
                        execution_id=execution_id,
                        status="succeeded",
                        measurement_quality=quality,
                        media_usage=media_usage,
                        artifact_ids=artifact_ids,
                        latency_ms=elapsed_ms,
                    )
                    await write_audit_log(
                        db,
                        action="task.succeeded",
                        resource_type="task",
                        resource_id=str(task.id),
                        status="success",
                        user_id=task.user_id,
                        details={
                            "task_type": task.task_type,
                            "execution_id": str(execution_id),
                            "attempt_count": task.attempt_count,
                            "artifact_ids": [str(a) for a in artifact_ids],
                        },
                    )
                    await db.commit()
                    await db.refresh(task)
                    return task

            except asyncio.CancelledError:
                elapsed_ms = round((time.perf_counter() - attempt_start) * 1000, 2)
                async with self.session_factory() as db:
                    task = await db.get(Task, tid, populate_existing=True)
                    if task is None:
                        return None
                    task.status = "cancelled"
                    task.completed_at = utcnow()
                    task.error_message = "Task cancelled"
                    await self._record_attempt_metering(
                        db,
                        task=task,
                        model_row=model_row,
                        execution_id=execution_id,
                        status="cancelled",
                        measurement_quality="unavailable",
                        media_usage=MediaAndToolUsage(source="unavailable"),
                        artifact_ids=[],
                        latency_ms=elapsed_ms,
                        error_type="CancelledError",
                        error_detail="Task cancelled",
                    )
                    await db.commit()
                    await db.refresh(task)
                    return task

            except Exception as exc:
                elapsed_ms = round((time.perf_counter() - attempt_start) * 1000, 2)
                is_timeout = isinstance(
                    exc, (TimeoutError, asyncio.TimeoutError, InferenceTimeoutError)
                )
                is_transient = is_timeout or isinstance(
                    exc, (RuntimeUnavailableError, httpx.RequestError, httpx.TimeoutException)
                )
                if isinstance(exc, _NON_RETRYABLE_ERRORS):
                    is_transient = False

                err_msg = (
                    f"Task timed out after {task_timeout}s"
                    if is_timeout
                    else str(exc)[:1000]
                )

                should_retry = False
                async with self.session_factory() as db:
                    task = await db.get(Task, tid, populate_existing=True)
                    if task is None:
                        return None
                    if task.cancel_requested_at is not None:
                        task.status = "cancelled"
                        task.completed_at = utcnow()
                        task.error_message = "Task cancelled"
                        final_status = "cancelled"
                    elif is_transient and task.attempt_count <= task.max_retries:
                        should_retry = True
                        task.status = "queued"
                        task.error_message = err_msg
                        final_status = "failed"
                    else:
                        task.status = "failed"
                        task.completed_at = utcnow()
                        task.error_message = err_msg
                        final_status = "failed"

                    await self._record_attempt_metering(
                        db,
                        task=task,
                        model_row=model_row,
                        execution_id=execution_id,
                        status=final_status,
                        measurement_quality="unavailable",
                        media_usage=MediaAndToolUsage(source="unavailable"),
                        artifact_ids=[],
                        latency_ms=elapsed_ms,
                        error_type=type(exc).__name__,
                        error_detail=err_msg[:500],
                    )
                    if not should_retry:
                        await write_audit_log(
                            db,
                            action=f"task.{final_status}",
                            resource_type="task",
                            resource_id=str(task.id),
                            status="failure",
                            user_id=task.user_id,
                            details={
                                "task_type": task.task_type,
                                "execution_id": str(execution_id),
                                "attempt_count": task.attempt_count,
                                "error_type": type(exc).__name__,
                            },
                        )
                    await db.commit()
                    if not should_retry:
                        await db.refresh(task)
                        return task

                if self.retry_backoff_seconds > 0:
                    await asyncio.sleep(self.retry_backoff_seconds)

    async def run_once(self) -> bool:
        task_id = await self._pop_next_task_id(block_seconds=0)
        if task_id is None:
            return False
        await self.process_task(task_id)
        return True

    async def run_forever(
        self,
        *,
        poll_interval_seconds: float = 1.0,
        stop_event: asyncio.Event | None = None,
    ) -> None:
        stop = stop_event or asyncio.Event()
        logger.info("AsyncMediaWorker started on lane=%s", QueueNamespaces.task_queue("media"))
        while not stop.is_set():
            try:
                processed = await self.run_once()
                if not processed:
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(stop.wait(), timeout=poll_interval_seconds)
            except asyncio.CancelledError:
                break
            except Exception:
                logger.exception("Unhandled error in AsyncMediaWorker loop")
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(stop.wait(), timeout=poll_interval_seconds)
        logger.info("AsyncMediaWorker stopped")


async def _run_worker_cli() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)

    engine, session_factory = create_engine_and_sessionmaker(settings.database_url)
    redis_wrapper = RedisWrapper(settings.redis_url)
    object_store = _build_worker_object_store(settings)
    artifact_manager = ArtifactManager(object_store=object_store)
    adapter_manager = AdapterManager(
        vllm_api_key=settings.vllm_api_key,
        vllm_timeout_seconds=settings.vllm_timeout_seconds,
    )
    ensure_media_adapters_registered(adapter_manager, settings)
    registry = ModelRegistryService(adapter_manager=adapter_manager, settings=settings)
    gateway = SandboxExternalPlatformAdapter()
    metering_service = OperationMeteringService(
        gateway=gateway,
        outbox_dispatcher=OutboxDispatcher(gateway=gateway),
    )

    worker = AsyncMediaWorker(
        session_factory=session_factory,
        registry=registry,
        adapter_manager=adapter_manager,
        artifact_manager=artifact_manager,
        metering_service=metering_service,
        redis_wrapper=redis_wrapper,
        settings=settings,
    )

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop_event.set)

    try:
        await worker.run_forever(stop_event=stop_event)
    finally:
        await adapter_manager.close_all()
        await redis_wrapper.close()
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(_run_worker_cli())
