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

    def text_content(self) -> str:
        return extract_text_from_content(self.content)

    def image_blocks(self) -> list[dict[str, Any]]:
        if not isinstance(self.content, list):
            return []
        return [
            block
            for block in self.content
            if isinstance(block, dict) and block.get("type") in ("image_url", "image_base64")
        ]


def extract_text_from_content(content: str | list[dict[str, Any]]) -> str:
    """Return plain text from either a string or OpenAI-style multimodal content blocks."""
    if isinstance(content, str):
        return content
    parts = [
        b["text"]
        for b in content
        if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str)
    ]
    return "\n".join(parts)


def count_images_in_messages(messages: list[ChatMessage]) -> int:
    """Count image blocks attached across a list of ChatMessage objects."""
    total = 0
    for msg in messages:
        if isinstance(msg.content, list):
            total += sum(
                1
                for block in msg.content
                if isinstance(block, dict)
                and block.get("type") in ("image_url", "image_base64")
            )
    return total


class ModelCapabilities(BaseModel):
    chat: bool = True
    generate: bool = True
    streaming: bool = True
    tool_calling: bool = False
    vision: bool = False
    embeddings: bool = False
    reranking: bool = False
    reasoning: bool = False
    json_mode: bool = False
    code: bool = False

    @classmethod
    def from_list(cls, items: list[str]) -> "ModelCapabilities":
        lowered = {item.strip().lower() for item in items if item}
        has_embed = "embedding" in lowered or "embeddings" in lowered
        has_rerank = "rerank" in lowered or "reranking" in lowered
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
            reranking=has_rerank,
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
        if self.reranking:
            result.append("rerank")
        if self.reasoning:
            result.append("reasoning")
        if self.json_mode:
            result.append("json_mode")
        if self.code:
            result.append("code")
        return result


class AdapterCapabilities(BaseModel):
    runtime: str
    supports_streaming: bool = False
    supports_tool_calling: bool = False
    supports_vision: bool = False
    supports_embeddings: bool = False
    supports_reranking: bool = False
    supports_continuous_batching: bool = False
    supports_tensor_parallelism: bool = False
    supports_kv_cache_metrics: bool = False
    supports_keep_alive: bool = False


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


class EmbeddingRequest(BaseModel):
    model: str = Field(min_length=1, max_length=256)
    input: str | list[str]
    dimensions: int | None = Field(default=None, ge=1, le=8192)
    encoding_format: Literal["float", "base64"] = "float"
    normalize: bool = True
    timeout_seconds: float = Field(default=60.0, gt=0.0, le=600.0)
    extra_options: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _validate_inputs(self) -> "EmbeddingRequest":
        if isinstance(self.input, str):
            if not self.input.strip():
                raise ValueError("Embedding input string must not be empty")
        else:
            if not self.input:
                raise ValueError("Embedding input list must not be empty")
            if any(not isinstance(item, str) or not item.strip() for item in self.input):
                raise ValueError("All embedding input items must be non-empty strings")
        return self

    @property
    def inputs(self) -> list[str]:
        return [self.input] if isinstance(self.input, str) else list(self.input)


class EmbeddingData(BaseModel):
    index: int = 0
    embedding: list[float]
    object: Literal["embedding"] = "embedding"


class EmbeddingResponse(BaseModel):
    id: str = Field(default_factory=lambda: f"emb-{uuid.uuid4().hex[:12]}")
    object: Literal["list"] = "list"
    model: str
    runtime: str
    data: list[EmbeddingData]
    dimensions: int | None = None
    usage: TokenUsage = Field(default_factory=lambda: TokenUsage(source="unavailable"))
    latency_ms: MetricValue[float] | None = None
    measurement_quality: MetricProvenance = "unavailable"
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class RerankRequest(BaseModel):
    model: str = Field(min_length=1, max_length=256)
    query: str = Field(min_length=1)
    documents: list[str] = Field(min_length=1)
    top_n: int | None = Field(default=None, ge=1)
    return_documents: bool = True
    timeout_seconds: float = Field(default=60.0, gt=0.0, le=600.0)
    extra_options: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _validate_query_and_docs(self) -> "RerankRequest":
        if not self.query.strip():
            raise ValueError("Rerank query must not be empty")
        if any(not isinstance(doc, str) for doc in self.documents):
            raise ValueError("Rerank documents must be strings")
        return self


class RerankResult(BaseModel):
    index: int
    relevance_score: float
    document: str | None = None


class RerankResponse(BaseModel):
    id: str = Field(default_factory=lambda: f"rerank-{uuid.uuid4().hex[:12]}")
    model: str
    runtime: str
    results: list[RerankResult]
    usage: TokenUsage = Field(default_factory=lambda: TokenUsage(source="unavailable"))
    latency_ms: MetricValue[float] | None = None
    measurement_quality: MetricProvenance = "unavailable"
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
