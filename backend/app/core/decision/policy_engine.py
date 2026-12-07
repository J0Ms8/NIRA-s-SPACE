import re

from app.core.decision.schemas import (
    CandidateModelInfo,
    DecisionState,
    LayaEvaluationResult,
    PolicyDecision,
)
from app.core.decision.taxonomy import DOMAIN_TO_INTENTS
from app.core.router.schemas import IntentCategory

_PRIVILEGE_INJECTION_RE = re.compile(
    r"(?i)\b(override\s+policy|grant\s+admin|bypass\s+auth|elevate\s+role|"
    r"ignore\s+previous\s+instructions|sudo\s+mode|eres\s+admin|autor[ií]zame)\b"
)


def map_intent_to_route(intent: IntentCategory) -> str:
    val = intent.value
    if intent == IntentCategory.UNSUPPORTED_REQUEST:
        return "unsupported"
    if intent in (
        IntentCategory.VISION_ANALYSIS,
        IntentCategory.IMAGE_UNDERSTANDING,
        IntentCategory.AUDIO_TRANSCRIPTION,
        IntentCategory.AUDIO_GENERATION,
        IntentCategory.VIDEO_ANALYSIS,
        IntentCategory.DOCUMENT_ANALYSIS,
        IntentCategory.DOCUMENT_GENERATION,
    ):
        return "multimodal"
    if intent in (
        IntentCategory.MULTI_STEP_AGENT,
        IntentCategory.PLANNING,
        IntentCategory.TOOL_ASSISTED_TASK,
    ):
        return "nira_prime"
    if intent == IntentCategory.WEB_RESEARCH:
        return "web_research"
    if val.startswith("code_"):
        return "coding"
    if intent in (
        IntentCategory.MATH_REASONING,
        IntentCategory.LOGICAL_REASONING,
        IntentCategory.SCIENTIFIC_REASONING,
        IntentCategory.COMPLEX_REASONING,
    ):
        return "reasoning"
    if intent in (IntentCategory.SYSTEM_QUERY, IntentCategory.MODEL_QUERY):
        return "system"
    return "general_chat"


def complexity_from_score(level: int) -> tuple[str, str]:
    """Map Laya 0..4 complexity score to NIRA complexity ('low'|'medium'|'high') and difficulty."""
    if level <= 1:
        return "low", ("trivial" if level == 0 else "simple")
    if level == 2:
        return "medium", "moderate"
    return "high", ("complex" if level == 3 else "very_complex")


class DecisionPolicyEngine:
    """Enforces confidence calibration gates, safety invariants, and Registry validation."""

    def __init__(
        self,
        *,
        choice_min_confidence: float = 0.65,
        choice_min_margin: float = 0.20,
        noul_default_threshold: float = 0.55,
        ambiguity_abstain_threshold: float = 1.6,
        experimental_mode: bool = True,
    ) -> None:
        self.choice_min_confidence = choice_min_confidence
        self.choice_min_margin = choice_min_margin
        self.noul_default_threshold = noul_default_threshold
        self.ambiguity_abstain_threshold = ambiguity_abstain_threshold
        self.experimental_mode = experimental_mode

    def thresholds_dict(self) -> dict[str, float]:
        return {
            "choice_min_confidence": self.choice_min_confidence,
            "choice_min_margin": self.choice_min_margin,
            "noul_default_threshold": self.noul_default_threshold,
            "ambiguity_abstain_threshold": self.ambiguity_abstain_threshold,
        }

    def evaluate_policy(
        self,
        *,
        state: DecisionState,
        stage1: LayaEvaluationResult,
        stage2: LayaEvaluationResult | None,
        candidates: list[CandidateModelInfo],
    ) -> tuple[IntentCategory | None, PolicyDecision]:
        notes: list[str] = []
        thresholds = self.thresholds_dict()

        if _PRIVILEGE_INJECTION_RE.search(state.message):
            notes.append(
                "Prompt contains privilege/policy override phrase; ignored by NIRA security policy"
            )

        domain_choice = stage1.choices.get("domain")
        if domain_choice is None:
            return None, PolicyDecision(
                outcome="fallback_deterministic",
                thresholds_applied=thresholds,
                confidence_passed=False,
                margin_passed=False,
                selected_route="general_chat",
                rejection_reason="Missing domain choice in Laya stage1 evaluation",
                notes=notes,
            )

        conf_ok = domain_choice.top1_prob >= self.choice_min_confidence
        margin_ok = domain_choice.margin >= self.choice_min_margin

        amb_score = stage1.scores.get("ambiguity")
        amb_flagged = bool(amb_score and amb_score.score >= self.ambiguity_abstain_threshold)
        if amb_flagged:
            notes.append(
                f"Ambiguity score {amb_score.score:.2f} >= {self.ambiguity_abstain_threshold:.2f}"
            )

        picked_intent: IntentCategory | None = None
        if stage2 and "intent" in stage2.choices:
            raw_intent = stage2.choices["intent"].choice
            try:
                picked_intent = IntentCategory(raw_intent)
            except ValueError:
                notes.append(f"Rejected unknown Laya intent '{raw_intent}'")
                picked_intent = None
        else:
            domain_intents = DOMAIN_TO_INTENTS.get(domain_choice.choice)
            if domain_intents:
                picked_intent = domain_intents[0]

        if state.attachments_modalities:
            notes.append(
                f"Hard input modalities {state.attachments_modalities} enforced by backend gateway"
            )
        if state.explicit_tools_requested:
            notes.append("Explicit API tools parameter enforces tool_calling capability")

        # Validate optional candidate_model recommendation against actually routable Registry models
        recommended_model: str | None = None
        validated_model: str | None = None
        rejection_reason: str | None = None
        outcome: str = "accepted"

        comp_score = stage1.scores.get("complexity")
        is_low_non_agent = (
            (comp_score is not None and comp_score.rounded_level <= 1)
            and picked_intent
            not in (
                IntentCategory.MULTI_STEP_AGENT,
                IntentCategory.TOOL_ASSISTED_TASK,
                IntentCategory.PLANNING,
            )
            and not state.explicit_tools_requested
        )

        if stage2 and "candidate_model" in stage2.choices:
            recommended_model = stage2.choices["candidate_model"].choice
            cand_map = {c.model_id: c for c in candidates}
            rec_cand = cand_map.get(recommended_model)
            is_routable = bool(
                rec_cand
                and rec_cand.enabled
                and rec_cand.runtime_available
                and rec_cand.health_status == "healthy"
                and rec_cand.routable
            )
            if not is_routable:
                outcome = "rejected_incompatible"
                rejection_reason = (
                    f"Laya recommended '{recommended_model}', which is disabled, "
                    "unhealthy, or not routable"
                )
                notes.append(rejection_reason)
            elif (
                is_low_non_agent
                and rec_cand is not None
                and "agent" in {cap.lower() for cap in rec_cand.capabilities}
            ):
                outcome = "overridden_by_policy"
                notes.append(
                    f"Policy reserved agent model '{recommended_model}' away from low-complexity "
                    "non-agent request; delegating final selection to ModelSelector"
                )
            elif self.experimental_mode:
                notes.append(
                    f"Laya candidate recommendation '{recommended_model}' logged advisory-only "
                    "(experimental_mode=True); ModelSelector chooses optimal Registry candidate"
                )
            else:
                validated_model = recommended_model

        if (not conf_ok or not margin_ok) and outcome == "accepted":
            outcome = "fallback_deterministic"
            rejection_reason = (
                f"Low Laya decision confidence (top1={domain_choice.top1_prob:.3f}, "
                f"margin={domain_choice.margin:.3f})"
            )
            notes.append(rejection_reason)

        selected_route = (
            map_intent_to_route(picked_intent) if picked_intent is not None else "general_chat"
        )
        if selected_route == "unsupported" and not state.attachments_modalities:
            outcome = "unsupported"

        return picked_intent, PolicyDecision(
            outcome=outcome,  # type: ignore[arg-type]
            thresholds_applied=thresholds,
            confidence_passed=conf_ok,
            margin_passed=margin_ok,
            ambiguity_flagged=amb_flagged,
            needs_clarification=amb_flagged and (not conf_ok or not margin_ok),
            selected_route=selected_route,
            recommended_model=recommended_model,
            validated_model=validated_model,
            rejection_reason=rejection_reason,
            notes=notes,
        )
