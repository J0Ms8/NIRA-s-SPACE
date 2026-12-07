import logging
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.decision.policy_engine import map_intent_to_route
from app.core.decision.schemas import FallbackTrace, PolicyDecision
from app.core.router.classifier import DeterministicClassifier, LLMClassifier
from app.core.router.schemas import ConversationContextSummary, IntentCategory, TaskAnalysis
from app.inference.schemas import ChatMessage

logger = logging.getLogger("nira.decision.fallback")


class DecisionFallbackEngine:
    """Ordered fallback hierarchy ensuring Laya is never a single point of failure.

    Order:
      1. Laya Decision Engine (validated by Policy Engine)
      2. Deterministic rules classifier
      3. Lightweight alternative LLM classifier (if enabled & needed)
      4. Clarification or explicit unsupported/error trace (never forces NIRA Prime blindly)
    """

    def __init__(
        self,
        *,
        deterministic: DeterministicClassifier,
        llm_classifier: LLMClassifier,
        allow_llm_fallback: bool = True,
    ) -> None:
        self.deterministic = deterministic
        self.llm_classifier = llm_classifier
        self.allow_llm_fallback = allow_llm_fallback

    async def resolve_fallback(
        self,
        db: AsyncSession | None,
        *,
        message: str,
        messages: list[ChatMessage],
        attachments: list[dict[str, Any]],
        stream: bool,
        tools: list[dict[str, Any]] | None,
        response_format: dict[str, Any] | str | None,
        context_summary: ConversationContextSummary,
        reason: str,
        attempted_engines: list[str],
        use_llm_classifier: bool = True,
        thresholds_applied: dict[str, float] | None = None,
    ) -> tuple[TaskAnalysis, PolicyDecision, FallbackTrace]:
        attempts = list(attempted_engines) + ["deterministic"]
        det = self.deterministic.classify(
            message=message,
            messages=messages,
            attachments=attachments,
            stream=stream,
            tools=tools,
            response_format=response_format,
            context_summary=context_summary,
        )
        if (
            context_summary.is_follow_up
            and context_summary.inherited_intent is not None
            and context_summary.inherited_intent.value.startswith("code_")
            and "code" not in det.preferred_capabilities
        ):
            det.preferred_capabilities.append("code")

        # If deterministic matched a clear non-ambiguous intent, stop here safely.
        if not det.ambiguous:
            route = map_intent_to_route(det.intent)
            exec_status = (
                "unsupported" if det.intent == IntentCategory.UNSUPPORTED_REQUEST else "ready"
            )
            policy = PolicyDecision(
                outcome="fallback_deterministic",
                thresholds_applied=thresholds_applied or {},
                confidence_passed=False,
                margin_passed=False,
                selected_route=route,
                rejection_reason=reason,
                notes=[f"Deterministic fallback applied: {reason}"],
            )
            trace = FallbackTrace(
                decision_engine="deterministic",
                decision_method="deterministic",
                fallback_used=bool(attempted_engines),
                fallback_reason=reason if attempted_engines else None,
                selected_route=route,
                execution_status=exec_status,
                attempted_engines=attempts,
            )
            return det, policy, trace

        # Try lightweight LLM classifier only when explicitly enabled and DB session is available
        if self.allow_llm_fallback and use_llm_classifier and db is not None:
            attempts.append("llm_assisted")
            refined = await self.llm_classifier.refine(db, message=message, baseline=det)
            if refined.classification_method == "llm_assisted":
                route = map_intent_to_route(refined.intent)
                policy = PolicyDecision(
                    outcome="fallback_llm",
                    thresholds_applied=thresholds_applied or {},
                    confidence_passed=False,
                    margin_passed=False,
                    selected_route=route,
                    rejection_reason=reason,
                    notes=[f"Lightweight LLM fallback refined ambiguous prompt: {reason}"],
                )
                trace = FallbackTrace(
                    decision_engine="llm_assisted",
                    decision_method="llm_assisted",
                    fallback_used=True,
                    fallback_reason=reason,
                    selected_route=route,
                    execution_status="ready",
                    attempted_engines=attempts,
                )
                return refined, policy, trace

            # LLM failed/timed out -> keep safe hybrid_fallback (never force NIRA Prime)
            logger.warning("Fallback chain reached hybrid_fallback after LLM refusal/timeout")
            policy = PolicyDecision(
                outcome="abstain_clarification",
                thresholds_applied=thresholds_applied or {},
                confidence_passed=False,
                margin_passed=False,
                ambiguity_flagged=True,
                needs_clarification=True,
                selected_route="general_chat",
                rejection_reason=f"{reason}; ambiguous prompt with no high-confidence classifier",
                notes=[refined.reasoning_summary],
            )
            trace = FallbackTrace(
                decision_engine="deterministic",
                decision_method="hybrid_fallback",
                fallback_used=True,
                fallback_reason=f"{reason}; LLM classifier fallback",
                selected_route="general_chat",
                execution_status="clarification_needed",
                attempted_engines=attempts,
            )
            return refined, policy, trace

        # Final deterministic safe state without forcing NIRA Prime
        det.classification_method = "hybrid_fallback" if attempted_engines else "deterministic"
        route = map_intent_to_route(det.intent)
        policy = PolicyDecision(
            outcome="fallback_deterministic",
            thresholds_applied=thresholds_applied or {},
            confidence_passed=False,
            margin_passed=False,
            ambiguity_flagged=det.ambiguous,
            needs_clarification=det.ambiguous,
            selected_route=route,
            rejection_reason=reason if attempted_engines else None,
            notes=[det.reasoning_summary],
        )
        trace = FallbackTrace(
            decision_engine="deterministic",
            decision_method=det.classification_method,
            fallback_used=bool(attempted_engines),
            fallback_reason=reason if attempted_engines else None,
            selected_route=route,
            execution_status="clarification_needed" if det.ambiguous else "ready",
            attempted_engines=attempts,
        )
        return det, policy, trace
