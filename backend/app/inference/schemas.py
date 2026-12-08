import uuid
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

from app.observability.schemas import MetricProvenance, MetricValue


class ChatMessage(BaseModel):
    role: Literal["system", "user", "assistant", "tool"]
    content: str | list[dict[str, Any]]
    name: str | None = None
    tool_calls: list[dict[str, Any]] | None = None
    tool_call_id: str | None = None


class ModelCapabilities(BaseModel):
    chat: bool = True
    generate: bool = True
    streaming: bool = True
    tool_calling: bool = False
    vision: bool = False
    embeddings: bool = False
    reasoning: bool = False
    json_mode: bool = False
    code: bool = False

    @classmethod
    def from_list(cls, items: list[str]) -> "ModelCapabilities":
        lowered = {item.strip().lower() for item in items if item}
        has_embed = "embedding" in lowered or "embeddings" in lowered
        is_text_or_chat = bool(
            {"text", "chat", "completion", "streaming", "code", "reasoning", "agent"} & lowered
        )
        return cls(
            chat=is_text_or_chat or ("chat" in lowered),
            generate=is_text_or_chat or ("generate" in lowered) or ("completion" in lowered),
            streaming=("streaming" in lowered) or is_text_or_chat,
            tool_calling=("tool_calling" in lowered) or ("tools" in lowered),
            vision=("vision" in lowered) or ("ocr" in lowered),
            embeddings=has_embed,
            reasoning=("reasoning" in lowered) or ("thinking" in lowered) or ("math" in lowered),
            json_mode="json_mode" in lowered,
            code="code" in lowered,
        )

    def to_list(self) -> list[str]:
        result: list[str] = []
        if self.chat:
            result.append("text")
            result.append("chat")
        if self.streaming:
            result.append("streaming")
        if self.tool_calling:
            result.append("tool_calling")
        if self.vision:
            result.append("vision")
        if self.embeddings:
            result.append("embedding")
        if self.reasoning:
            result.append("reasoning")
        if self.json_mode:
            result.append("json_mode")
        if self.code:
            result.append("code")
        return result


class AdapterCapabilities(BaseModel):
    runtime: str
    supports_streaming: bool
    supports_tool_calling: bool
    supports_vision: bool
    supports_embeddings: bool
    supports_continuous_batching: bool
    supports_tensor_parallelism: bool
    supports_kv_cache_metrics: bool
    supports_keep_alive: bool


class GenerationRequest(BaseModel):
    model: str
    prompt: str | None = None
    messages: list[ChatMessage] = Field(default_factory=list)
    system: str | None = None
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    top_p: float | None = Field(default=None, gt=0.0, le=1.0)
    max_tokens: int | None = Field(default=None, ge=1)
    stop: list[str] | None = None
    tools: list[dict[str, Any]] | None = None
    response_format: dict[str, Any] | Literal["json"] | None = None
    keep_alive: str | int | None = None
    timeout_seconds: float = Field(default=60.0, gt=0.0, le=600.0)
    extra_options: dict[str, Any] = Field(default_factory=dict)


class TokenUsage(BaseModel):
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None
    cached_tokens: int | None = None
    reasoning_tokens: int | None = None
    source: MetricProvenance = "unavailable"


class InferenceMetrics(BaseModel):
    total_latency_ms: MetricValue[float]
    ttft_ms: MetricValue[float]
    usage: TokenUsage
    cached_tokens: int | None = None
    reasoning_tokens: int | None = None
    measurement_quality: MetricProvenance = "unavailable"

    @model_validator(mode="after")
    def _sync_usage_fields(self) -> "InferenceMetrics":
        if self.cached_tokens is None and self.usage.cached_tokens is not None:
            self.cached_tokens = self.usage.cached_tokens
        elif self.usage.cached_tokens is None and self.cached_tokens is not None:
            self.usage.cached_tokens = self.cached_tokens

        if self.reasoning_tokens is None and self.usage.reasoning_tokens is not None:
            self.reasoning_tokens = self.usage.reasoning_tokens
        elif self.usage.reasoning_tokens is None and self.reasoning_tokens is not None:
            self.usage.reasoning_tokens = self.reasoning_tokens

        if self.measurement_quality == "unavailable" and self.usage.source != "unavailable":
            self.measurement_quality = self.usage.source
        return self


class GenerationResponse(BaseModel):
    id: str
    model: str
    runtime: str
    content: str
    finish_reason: str | None = "stop"
    tool_calls: list[dict[str, Any]] | None = None
    metrics: InferenceMetrics
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    execution_id: uuid.UUID | None = None
    request_id: str | None = None
    message_id: uuid.UUID | None = None
    external_operation_id: str | None = None
    measurement_quality: MetricProvenance = "unavailable"
    context_meta: dict[str, Any] | None = None


class StreamChunk(BaseModel):
    id: str
    model: str
    runtime: str
    delta: str = ""
    done: bool = False
    finish_reason: str | None = None
    tool_calls: list[dict[str, Any]] | None = None
    metrics: InferenceMetrics | None = None
    error: str | None = None
    execution_id: uuid.UUID | None = None
    request_id: str | None = None
    message_id: uuid.UUID | None = None
    external_operation_id: str | None = None
    measurement_quality: MetricProvenance | None = None
    context_meta: dict[str, Any] | None = None


class ModelInfo(BaseModel):
    runtime_model_id: str
    runtime: str
    size_bytes: int | None = None
    quantization: str | None = None
    parameter_size: str | None = None
    family: str | None = None
    context_window: int | None = None
    capabilities: ModelCapabilities
    capabilities_source: MetricProvenance = "unavailable"
    loaded_in_memory: bool = False
    raw_metadata: dict[str, Any] = Field(default_factory=dict)


class RuntimeHealth(BaseModel):
    runtime: str
    endpoint: str
    healthy: bool
    status: Literal["healthy", "degraded", "unavailable"]
    source: MetricProvenance
    latency_ms: MetricValue[float]
    available_models: list[str] = Field(default_factory=list)
    active_models: list[str] = Field(default_factory=list)
    detail: str
