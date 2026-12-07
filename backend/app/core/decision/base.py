from abc import ABC, abstractmethod

from app.core.decision.schemas import (
    DecisionEngineHealth,
    DecisionQuestionSpec,
    DecisionState,
    LayaEvaluationResult,
)


class DecisionEngineAdapter(ABC):
    """Runtime-agnostic contract for non-generative structured decision engines."""

    @abstractmethod
    async def initialize(self) -> None:
        """Load or connect to the underlying decision model on the configured device."""

    @abstractmethod
    async def is_available(self) -> bool:
        """Return whether the decision engine is enabled and ready to evaluate requests."""

    @abstractmethod
    async def health(self, *, run_reference: bool = False) -> DecisionEngineHealth:
        """Report health, loaded checkpoint/revision, device, and measured latency provenance."""

    @abstractmethod
    async def evaluate(
        self,
        state: DecisionState | str,
        questions: dict[str, DecisionQuestionSpec],
        *,
        lang: str | None = None,
        timeout_seconds: float | None = None,
        noul_thresholds: dict[str, float] | None = None,
    ) -> LayaEvaluationResult:
        """Evaluate typed decision primitives (choice, score, noul) without text generation."""

    @abstractmethod
    async def close(self) -> None:
        """Release loaded weights or connections cleanly."""
