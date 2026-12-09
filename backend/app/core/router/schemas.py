import uuid
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.inference.schemas import ChatMessage


class IntentCategory(StrEnum):
    # Conversation & Knowledge
    GENERAL_CHAT = "general_chat"
    FACTUAL_QUESTION = "factual_question"
    EXPLANATION = "explanation"
    SUMMARIZATION = "summarization"
    TRANSLATION = "translation"
    # Reasoning
    MATH_REASONING = "math_reasoning"
    LOGICAL_REASONING = "logical_reasoning"
    SCIENTIFIC_REASONING = "scientific_reasoning"
    COMPLEX_REASONING = "complex_reasoning"
    # Programming
    CODE_GENERATION = "code_generation"
    CODE_EXPLANATION = "code_explanation"
    CODE_DEBUGGING = "code_debugging"
    CODE_REVIEW = "code_review"
    # Research
    WEB_RESEARCH = "web_research"
    INFORMATION_RETRIEVAL = "information_retrieval"
    COMPARATIVE_ANALYSIS = "comparative_analysis"
    # Multimodality
    VISION_ANALYSIS = "vision_analysis"
    IMAGE_UNDERSTANDING = "image_understanding"
    AUDIO_TRANSCRIPTION = "audio_transcription"
    AUDIO_GENERATION = "audio_generation"
    VIDEO_ANALYSIS = "video_analysis"
    DOCUMENT_ANALYSIS = "document_analysis"
    DOCUMENT_GENERATION = "document_generation"
    # Agents
    MULTI_STEP_AGENT = "multi_step_agent"
    TOOL_ASSISTED_TASK = "tool_assisted_task"
    PLANNING = "planning"
    # Administration
    SYSTEM_QUERY = "system_query"
    MODEL_QUERY = "model_query"
    UNSUPPORTED_REQUEST = "unsupported_request"


ComplexityLevel = Literal["low", "medium", "high"]
ClassificationMethod = Literal[
    "laya",
    "laya_hybrid",
    "deterministic",
    "llm_assisted",
    "hybrid_fallback",
]
LatencySource = Literal["measured", "estimated", "unavailable"]


class ConversationContextSummary(BaseModel):
    has_prior_context: bool = False
    is_follow_up: bool = False
    topic_shifted: bool = False
    inherited_intent: IntentCategory | None = None
    context_note: str = ""
    recent_turns_considered: int = 0


class TaskAnalysis(BaseModel):
    intent: IntentCategory
    task_type: str
    modality: list[str] = Field(default_factory=lambda: ["text"])
    complexity: ComplexityLevel = "low"
    required_capabilities: list[str] = Field(default_factory=lambda: ["chat"])
    preferred_capabilities: list[str] = Field(default_factory=list)
    requires_tools: bool = False
    requires_web: bool = False
    requires_reasoning: bool = False
    requires_streaming: bool = False
    estimated_task_difficulty: str = "trivial"
    classification_method: ClassificationMethod = "deterministic"
    classification_confidence: float | None = None
    ambiguous: bool = False
    reasoning_summary: str = ""
    context_summary: ConversationContextSummary = Field(
        default_factory=ConversationContextSummary
    )
    input_language: str = "es"
    decision_engine: str = "deterministic"
    laya_decisions: dict[str, Any] | None = None
    policy_outcome: dict[str, Any] | None = None
    selected_route: str | None = None
    recommended_model: str | None = None
    decision_fallback: dict[str, Any] | None = None
    decision_latency_ms: float | None = None
    decision_latency_source: LatencySource = "unavailable"


class FallbackRecord(BaseModel):
    occurred: bool = False
    original_model_id: str | None = None
    fallback_model_id: str | None = None
    reason: str | None = None
    verified_capabilities: list[str] = Field(default_factory=list)


class RequestAnalysisDetail(BaseModel):
    """Structured capabilities and engines estimated from the incoming user request."""

    capabilities: dict[str, float] = Field(default_factory=dict)
    provenance: Literal["estimated_from_request"] = "estimated_from_request"
    input_modalities: list[str] = Field(default_factory=lambda: ["text"])
    output_modalities: list[str] = Field(default_factory=lambda: ["text"])
    required_engines: list[str] = Field(default_factory=lambda: ["language"])
    complexity: ComplexityLevel = "low"
    required_tools: list[str] = Field(default_factory=list)
    decision_engine: str = "deterministic"
    decision_engine_version: str = "deterministic-rules-v1"


class RejectedCandidateSummary(BaseModel):
    model_id: str
    reason: str


class SelectionRationale(BaseModel):
    """Verified capability match, rejection evidence, and runtime constraints applied."""

    summary: str
    matched_verified_capabilities: list[str] = Field(default_factory=list)
    rejected_candidates: list[RejectedCandidateSummary] = Field(default_factory=list)
    runtime_status: str = "unknown"
    hardware_constraints_applied: str = ""
    fallback_occurred: bool = False
    fallback_reason: str | None = None


class RoutingDecision(BaseModel):
    request_id: str | None = None
    conversation_id: uuid.UUID | None = None
    message_preview: str = ""
    intent: IntentCategory
    task_type: str
    modality: list[str]
    complexity: ComplexityLevel
    required_capabilities: list[str]
    preferred_capabilities: list[str] = Field(default_factory=list)
    requires_tools: bool = False
    requires_web: bool = False
    requires_reasoning: bool = False
    requires_streaming: bool = False
    estimated_task_difficulty: str = "trivial"
    selected_model: str | None = None
    selected_runtime_model_id: str | None = None
    runtime: str | None = None
    selection_reason: str
    fallback: FallbackRecord = Field(default_factory=FallbackRecord)
    fallback_available: bool = False
    execution_supported: bool = True
    unsupported_reason: str | None = None
    routing_mode: Literal["auto", "manual"] = "auto"
    classification_method: ClassificationMethod = "deterministic"
    classification_confidence: float | None = None
    context_summary: ConversationContextSummary = Field(
        default_factory=ConversationContextSummary
    )
    input_language: str = "es"
    decision_engine: str = "deterministic"
    laya_decisions: dict[str, Any] | None = None
    policy_outcome: dict[str, Any] | None = None
    candidate_models: list[dict[str, Any]] = Field(default_factory=list)
    selected_route: str | None = None
    decision_fallback: dict[str, Any] | None = None
    decision_latency_ms: float | None = None
    decision_latency_source: LatencySource = "unavailable"
    request_analysis: RequestAnalysisDetail | None = None
    selection_rationale: SelectionRationale | None = None
    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))


class LLMClassificationOutput(BaseModel):
    intent: IntentCategory
    task_type: str = "general"
    complexity: ComplexityLevel = "medium"
    requires_tools: bool = False
    requires_web: bool = False
    requires_reasoning: bool = False
    reasoning_summary: str = ""


class RouterClassifyRequest(BaseModel):
    message: str = Field(min_length=1, max_length=32000)
    messages: list[ChatMessage] = Field(default_factory=list)
    conversation_id: uuid.UUID | None = None
    attachments: list[dict[str, Any]] = Field(default_factory=list)
    stream: bool = False
    tools: list[dict[str, Any]] | None = None
    response_format: dict[str, Any] | Literal["json"] | None = None
    use_llm_classifier: bool = True


class RouterPreviewRequest(RouterClassifyRequest):
    max_tokens: int | None = Field(default=None, ge=1, le=262144)


class RouterResolveRequest(BaseModel):
    analysis: TaskAnalysis
    conversation_id: uuid.UUID | None = None
    max_tokens: int | None = Field(default=None, ge=1, le=262144)
    message_preview: str = ""
