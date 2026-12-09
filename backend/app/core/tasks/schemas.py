import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

TaskStatus = Literal["queued", "running", "succeeded", "failed", "cancelled"]
TaskType = Literal[
    "image_generation",
    "video_generation",
    "audio_transcription",
    "audio_synthesis",
]


class ImageTaskRequest(BaseModel):
    prompt: str = Field(min_length=1, max_length=8000)
    negative_prompt: str | None = Field(default=None, max_length=4000)
    model_id: str | None = Field(default=None, min_length=1, max_length=128)
    width: int = Field(default=1024, ge=64, le=4096)
    height: int = Field(default=1024, ge=64, le=4096)
    steps: int = Field(default=28, ge=1, le=150)
    seed: int | None = Field(default=None, ge=0)
    guidance_scale: float | None = Field(default=None, ge=0.0, le=30.0)
    conversation_id: uuid.UUID | None = None
    idempotency_key: str | None = Field(default=None, max_length=128)
    timeout_seconds: float | None = Field(default=None, gt=0.0, le=3600.0)
    max_retries: int | None = Field(default=None, ge=0, le=5)


class VideoTaskRequest(BaseModel):
    prompt: str = Field(min_length=1, max_length=8000)
    source_file_id: uuid.UUID | None = None
    model_id: str | None = Field(default=None, min_length=1, max_length=128)
    duration_sec: float | None = Field(default=5.0, gt=0.0, le=60.0)
    fps: int | None = Field(default=24, ge=1, le=60)
    resolution: str | None = Field(default="1280x704", max_length=32)
    seed: int | None = Field(default=None, ge=0)
    conversation_id: uuid.UUID | None = None
    idempotency_key: str | None = Field(default=None, max_length=128)
    timeout_seconds: float | None = Field(default=None, gt=0.0, le=3600.0)
    max_retries: int | None = Field(default=None, ge=0, le=5)


class AudioTranscribeTaskRequest(BaseModel):
    file_id: uuid.UUID
    model_id: str | None = Field(default=None, min_length=1, max_length=128)
    language: str | None = Field(default=None, max_length=32)
    timestamps: bool = False
    conversation_id: uuid.UUID | None = None
    idempotency_key: str | None = Field(default=None, max_length=128)
    timeout_seconds: float | None = Field(default=None, gt=0.0, le=3600.0)
    max_retries: int | None = Field(default=None, ge=0, le=5)


class AudioSpeechTaskRequest(BaseModel):
    text: str = Field(min_length=1, max_length=16000)
    model_id: str | None = Field(default=None, min_length=1, max_length=128)
    voice: str = Field(default="default", min_length=1, max_length=64)
    language: str | None = Field(default=None, max_length=32)
    format: Literal["wav", "mp3", "opus", "aac", "flac", "pcm"] = "wav"
    speed: float | None = Field(default=None, ge=0.25, le=4.0)
    conversation_id: uuid.UUID | None = None
    idempotency_key: str | None = Field(default=None, max_length=128)
    timeout_seconds: float | None = Field(default=None, gt=0.0, le=3600.0)
    max_retries: int | None = Field(default=None, ge=0, le=5)


class TaskArtifactSummary(BaseModel):
    artifact_id: uuid.UUID
    filename: str
    mime_type: str
    size_bytes: int
    artifact_type: str
    download_url: str


class TaskResponse(BaseModel):
    task_id: uuid.UUID
    execution_id: uuid.UUID | None = None
    request_id: str | None = None
    conversation_id: uuid.UUID | None = None
    model_id: str | None = None
    engine_id: str | None = None
    task_type: str
    queue_lane: str
    status: str
    progress_pct: float = 0.0
    attempt_count: int = 0
    max_retries: int = 1
    timeout_seconds: float = 300.0
    output_artifact_ids: list[uuid.UUID] = Field(default_factory=list)
    artifacts: list[TaskArtifactSummary] = Field(default_factory=list)
    result_payload: dict[str, Any] | None = None
    error_message: str | None = None
    cancel_requested_at: datetime | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class TaskListResponse(BaseModel):
    items: list[TaskResponse] = Field(default_factory=list)
    total: int
    limit: int
    offset: int
