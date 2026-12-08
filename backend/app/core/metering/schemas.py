import uuid
from datetime import UTC, datetime

from pydantic import BaseModel, Field

from app.observability.schemas import MetricProvenance


class CorrelationContext(BaseModel):
    """Canonical correlation IDs across Gateway, Router, Engine, and External Platform."""

    user_id: uuid.UUID
    external_user_id: str | None = None
    conversation_id: uuid.UUID | None = None
    message_id: uuid.UUID | None = None
    request_id: str
    execution_id: uuid.UUID = Field(default_factory=uuid.uuid4)
    model_id: str | None = None
    engine_id: str | None = None
    artifact_ids: list[uuid.UUID] = Field(default_factory=list)
    external_operation_id: str | None = None
    api_key_id: uuid.UUID | None = None
    idempotency_key: str | None = None
    runtime: str | None = None
    runtime_model_id: str | None = None


class TokenUsageDetail(BaseModel):
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None
    cached_tokens: int | None = None
    reasoning_tokens: int | None = None
    source: MetricProvenance = "unavailable"


class MediaAndToolUsage(BaseModel):
    images_processed_count: int = 0
    images_generated_count: int = 0
    width: int | None = None
    height: int | None = None
    steps: int | None = None
    seed_image_used: bool = False
    audio_input_seconds: float | None = None
    audio_output_seconds: float | None = None
    input_characters: int | None = None
    output_characters: int | None = None
    video_input_seconds: float | None = None
    video_output_seconds: float | None = None
    frames_processed: int | None = None
    frames_generated: int | None = None
    fps: float | None = None
    chunks_count: int | None = None
    documents_ranked: int | None = None
    query_count: int | None = None
    tool_name: str | None = None
    tool_invocations: int = 0
    cpu_seconds: float | None = None
    output_bytes: int | None = None
    chars_generated: int | None = None
    source: MetricProvenance = "unavailable"


class OperationMeteringEvent(BaseModel):
    execution_id: uuid.UUID
    event_type: str = "operation.completed"
    correlation: CorrelationContext
    operation_type: str
    status: str
    measurement_quality: MetricProvenance = "unavailable"
    token_usage: TokenUsageDetail = Field(default_factory=TokenUsageDetail)
    media_usage: MediaAndToolUsage = Field(default_factory=MediaAndToolUsage)
    latency_ms: float | None = None
    ttft_ms: float | None = None
    error_type: str | None = None
    error_detail: str | None = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
