from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from app.observability.schemas import MetricValue


class DecisionEngineError(Exception):
    """Base error raised by the NIRA Decision Engine."""


class DecisionTimeoutError(DecisionEngineError):
    """Raised when a decision model evaluation exceeds its timeout."""


class DecisionUnavailableError(DecisionEngineError):
    """Raised when the configured decision checkpoint or runtime is unavailable."""


class InvalidDecisionQuestionError(DecisionEngineError):
    """Raised when decision question schemas violate bounds or primitive contracts."""


class InvalidDecisionOutputError(DecisionEngineError):
    """Raised when decision engine output fails strict structural validation."""


class ChoiceQuestion(BaseModel):
    """Discrete classification primitive bounded strictly under 20 options."""

    type: Literal["choice"] = "choice"
    instructions: str = Field(min_length=1, max_length=1000)
    criteria: dict[str, str]

    @field_validator("criteria")
    @classmethod
    def _validate_criteria(cls, v: dict[str, str]) -> dict[str, str]:
        if len(v) < 2:
            raise ValueError("choice question requires at least 2 options")
        if len(v) >= 20:
            raise ValueError("choice question must keep options strictly below 20")
        return v

    def to_laya_dict(self) -> dict[str, Any]:
        return {
            "type": "choice",
            "instructions": self.instructions,
            "criteria": dict(self.criteria),
        }


class ScoreQuestion(BaseModel):
    """Ordinal scoring primitive over an ordered rubric."""

    type: Literal["score"] = "score"
    instructions: str = Field(min_length=1, max_length=1000)
    criteria: list[str]

    @field_validator("criteria")
    @classmethod
    def _validate_criteria(cls, v: list[str]) -> list[str]:
        if len(v) < 2 or len(v) > 10:
            raise ValueError("score question requires between 2 and 10 ordinal levels")
        return v

    def to_laya_dict(self) -> dict[str, Any]:
        return {
            "type": "score",
            "instructions": self.instructions,
            "criteria": list(self.criteria),
        }


class NoulQuestion(BaseModel):
    """Boolean proposition primitive producing P(true) in [0, 1]."""

    type: Literal["noul"] = "noul"
    instructions: str = Field(min_length=1, max_length=1000)
    criteria: dict[str, str] | None = None

    def to_laya_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "type": "noul",
            "instructions": self.instructions,
        }
        if self.criteria:
            payload["criteria"] = dict(self.criteria)
        return payload


DecisionQuestionSpec = ChoiceQuestion | ScoreQuestion | NoulQuestion


class ChoiceResult(BaseModel):
    choice: str
    probabilities: dict[str, float]
    confidence: float
    answer_confidence: float | None = None
    top1_prob: float
    top2_prob: float
    margin: float


class ScoreResult(BaseModel):
    score: float
    rounded_level: int
    level_label: str
    legend: dict[str, str]
    probabilities: dict[str, float]
    confidence: float


class NoulResult(BaseModel):
    p_true: float
    threshold: float
    decision_bool: bool
    confidence: float


class DecisionState(BaseModel):
    """Sanitized decision context containing zero secrets or foreign user state."""

    message: str
    language: str = "es"
    available_capabilities: list[str] = Field(default_factory=list)
    has_prior_context: bool = False
    prior_intent: str | None = None
    attachments_modalities: list[str] = Field(default_factory=list)
    explicit_tools_requested: bool = False
    explicit_json_mode: bool = False
    explicit_stream: bool = False

    def to_model_state(self) -> dict[str, Any]:
        state: dict[str, Any] = {
            "message": self.message,
            "language": self.language,
            "available_capabilities": self.available_capabilities,
        }
        if self.has_prior_context:
            state["has_prior_context"] = True
        if self.prior_intent:
            state["prior_intent"] = self.prior_intent
        if self.attachments_modalities:
            state["attachments_modalities"] = self.attachments_modalities
        if self.explicit_tools_requested:
            state["explicit_tools_requested"] = True
        return state


class LayaEvaluationResult(BaseModel):
    checkpoint: str
    revision: str | None = None
    laya_version: str | None = None
    device: str
    latency_ms: MetricValue[float]
    choices: dict[str, ChoiceResult] = Field(default_factory=dict)
    scores: dict[str, ScoreResult] = Field(default_factory=dict)
    nouls: dict[str, NoulResult] = Field(default_factory=dict)
    usage: dict[str, Any] = Field(default_factory=dict)
    raw_valid: bool = True


class CandidateModelInfo(BaseModel):
    model_id: str
    name: str
    runtime: str
    runtime_model_id: str
    capabilities: list[str] = Field(default_factory=list)
    input_modalities: list[str] = Field(default_factory=list)
    estimated_vram_gb: float = 0.0
    context_window: int | None = 4096
    priority: int = 50
    enabled: bool = True
    runtime_available: bool = False
    health_status: str = "unknown"
    routable: bool = False


class PolicyDecision(BaseModel):
    outcome: Literal[
        "accepted",
        "overridden_by_policy",
        "rejected_incompatible",
        "fallback_deterministic",
        "fallback_llm",
        "abstain_clarification",
        "unsupported",
    ]
    thresholds_applied: dict[str, float] = Field(default_factory=dict)
    confidence_passed: bool = True
    margin_passed: bool = True
    ambiguity_flagged: bool = False
    needs_clarification: bool = False
    selected_route: str = "general_chat"
    recommended_model: str | None = None
    validated_model: str | None = None
    rejection_reason: str | None = None
    notes: list[str] = Field(default_factory=list)


class FallbackTrace(BaseModel):
    decision_engine: str
    decision_method: str
    fallback_used: bool = False
    fallback_reason: str | None = None
    selected_route: str
    execution_status: Literal["ready", "clarification_needed", "unsupported", "error"] = "ready"
    attempted_engines: list[str] = Field(default_factory=list)


class DecisionEngineHealth(BaseModel):
    status: Literal["healthy", "degraded", "disabled", "unavailable"]
    decision_engine: str = "laya"
    model_loaded: bool
    checkpoint: str
    revision: str | None = None
    laya_version: str | None = None
    device: str
    reference_latency_ms: MetricValue[float]
    init_time_ms: MetricValue[float]
    fallback_available: bool = True
    fallback_order: list[str] = Field(default_factory=list)
    experimental_mode: bool = True
    detail: str | None = None
