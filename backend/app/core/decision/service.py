import logging
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.config.settings import Settings
from app.core.decision.base import DecisionEngineAdapter
from app.core.decision.fallback import DecisionFallbackEngine
from app.core.decision.policy_engine import (
    DecisionPolicyEngine,
    complexity_from_score,
    map_intent_to_route,
)
from app.core.decision.schemas import (
    CandidateModelInfo,
    DecisionEngineError,
    DecisionEngineHealth,
    DecisionState,
    FallbackTrace,
    LayaEvaluationResult,
    PolicyDecision,
)
from app.core.decision.taxonomy import (
    build_stage1_questions,
    build_stage2_questions,
    detect_input_language,
    sanitize_decision_text,
)
from app.core.registry.service import ModelRegistryService
from app.core.router.classifier import (
    DeterministicClassifier,
    LLMClassifier,
    _detect_attachment_modalities,
    _has_image_blocks,
)
from app.core.router.context import ConversationContextAnalyzer
from app.core.router.schemas import (
    ConversationContextSummary,
    IntentCategory,
    TaskAnalysis,
)
from app.gateway.auth.dependencies import AuthActor
from app.inference.factory import AdapterManager
from app.inference.schemas import ChatMessage
from app.storage.models import ModelRecordORM

logger = logging.getLogger("nira.decision.service")

_NOUL_THRESHOLDS = {
    "requires_web": 0.65,
    "requires_tools": 0.65,
    "requires_document_generation": 0.65,
    "requires_multimodal": 0.65,
    "requires_prime": 0.65,
}


def _to_candidate_info(row: ModelRecordORM) -> CandidateModelInfo:
    in_mods = list((row.modalities or {}).get("input", ["text"]))
    return CandidateModelInfo(
        model_id=row.id,
        name=row.name,
        runtime=row.runtime,
        runtime_model_id=row.runtime_model_id,
        capabilities=list(row.capabilities or []),
        input_modalities=in_mods,
        estimated_vram_gb=float(row.estimated_vram_gb),
        context_window=int(row.context_window),
        priority=int(row.priority),
        enabled=bool(row.enabled),
        runtime_available=bool(row.runtime_available),
        health_status=str(row.health_status),
        routable=bool(row.enabled and row.runtime_available and row.health_status == "healthy"),
    )


class DecisionService:
    """Orchestrates NIRA Decision Engine: Laya Adapter + Policy Engine + Fallback Engine."""

    def __init__(
        self,
        *,
        adapter: DecisionEngineAdapter,
        registry: ModelRegistryService,
        adapter_manager: AdapterManager,
        settings: Settings,
    ) -> None:
        self.adapter = adapter
        self.registry = registry
        self.settings = settings
        self.context_analyzer = ConversationContextAnalyzer()
        self.deterministic = DeterministicClassifier()
        self.llm_classifier = LLMClassifier(registry, adapter_manager)
        self.policy_engine = DecisionPolicyEngine(
            choice_min_confidence=settings.laya_choice_min_confidence,
            choice_min_margin=settings.laya_choice_min_margin,
            noul_default_threshold=settings.laya_noul_default_threshold,
            ambiguity_abstain_threshold=settings.laya_ambiguity_abstain_threshold,
            experimental_mode=settings.laya_experimental_mode,
        )
        self.fallback_engine = DecisionFallbackEngine(
            deterministic=self.deterministic,
            llm_classifier=self.llm_classifier,
            allow_llm_fallback=settings.laya_allow_llm_fallback,
        )

    async def warmup(self) -> None:
        if self.settings.laya_effective_enabled and self.settings.laya_preload_on_startup:
            await self.adapter.initialize()

    async def close(self) -> None:
        await self.adapter.close()

    async def health(self, *, run_reference: bool = False) -> DecisionEngineHealth:
        return await self.adapter.health(run_reference=run_reference)

    def _build_laya_trace_dict(
        self,
        *,
        stage1: LayaEvaluationResult,
        stage2: LayaEvaluationResult | None,
        total_latency_ms: float,
    ) -> dict[str, Any]:
        choices = {k: v.model_dump() for k, v in stage1.choices.items()}
        if stage2:
            choices.update({k: v.model_dump() for k, v in stage2.choices.items()})
        return {
            "checkpoint": stage1.checkpoint,
            "revision": stage1.revision,
            "laya_version": stage1.laya_version,
            "device": stage1.device,
            "decision_latency_ms": round(total_latency_ms, 3),
            "latency_source": "measured",
            "choices": choices,
            "scores": {k: v.model_dump() for k, v in stage1.scores.items()},
            "nouls": {k: v.model_dump() for k, v in stage1.nouls.items()},
        }

    def _merge_analysis_with_laya(
        self,
        *,
        laya_intent: IntentCategory,
        stage1: LayaEvaluationResult,
        stage2: LayaEvaluationResult | None,
        det_baseline: TaskAnalysis,
        policy: PolicyDecision,
        state: DecisionState,
        context_summary: ConversationContextSummary,
        stream: bool,
        tools: list[dict[str, Any]] | None,
        response_format: dict[str, Any] | str | None,
    ) -> TaskAnalysis:
        # Preserve hard explicit attachment/image-block invariants detected by the backend gateway.
        if state.attachments_modalities:
            final_intent = det_baseline.intent
            modality = list(det_baseline.modality)
            req_caps = list(det_baseline.required_capabilities)
        else:
            final_intent = laya_intent
            modality = ["text"]
            req_caps = ["chat"]

        if stream and "streaming" not in req_caps:
            req_caps.append("streaming")
        if tools and "tool_calling" not in req_caps:
            req_caps.append("tool_calling")
        if response_format is not None and "json_mode" not in req_caps:
            req_caps.append("json_mode")

        pref_caps = list(det_baseline.preferred_capabilities)
        comp_score = stage1.scores.get("complexity")
        if comp_score is not None:
            complexity, difficulty = complexity_from_score(comp_score.rounded_level)
        else:
            complexity, difficulty = det_baseline.complexity, det_baseline.estimated_task_difficulty

        nouls = stage1.nouls
        requires_web = det_baseline.requires_web or (
            nouls["requires_web"].decision_bool if "requires_web" in nouls else False
        )
        requires_tools = det_baseline.requires_tools or (
            nouls["requires_tools"].decision_bool if "requires_tools" in nouls else False
        )
        req_doc_gen = (
            nouls["requires_document_generation"].decision_bool
            if "requires_document_generation" in nouls
            else False
        )
        requires_reasoning = det_baseline.requires_reasoning or final_intent in (
            IntentCategory.MATH_REASONING,
            IntentCategory.LOGICAL_REASONING,
            IntentCategory.SCIENTIFIC_REASONING,
            IntentCategory.COMPLEX_REASONING,
            IntentCategory.CODE_DEBUGGING,
            IntentCategory.CODE_REVIEW,
            IntentCategory.PLANNING,
        )

        # Map intent-specific capabilities cleanly without silently losing hard requirements
        if (
            final_intent == IntentCategory.VISION_ANALYSIS
            or final_intent == IntentCategory.IMAGE_UNDERSTANDING
        ):
            modality = ["text", "image"]
            if "vision" not in req_caps:
                req_caps.append("vision")
        elif final_intent == IntentCategory.AUDIO_TRANSCRIPTION:
            modality = ["audio"]
            if "audio_transcription" not in req_caps:
                req_caps.append("audio_transcription")
        elif final_intent == IntentCategory.AUDIO_GENERATION:
            modality = ["text", "audio"]
            if "audio_generation" not in req_caps:
                req_caps.append("audio_generation")
        elif final_intent == IntentCategory.VIDEO_ANALYSIS:
            modality = ["video"]
            if "video_analysis" not in req_caps:
                req_caps.append("video_analysis")
        elif final_intent == IntentCategory.DOCUMENT_ANALYSIS:
            modality = ["document"]
            if "document_analysis" not in req_caps:
                req_caps.append("document_analysis")
        elif final_intent == IntentCategory.DOCUMENT_GENERATION or req_doc_gen:
            if "document_generation" not in req_caps:
                req_caps.append("document_generation")
        elif final_intent == IntentCategory.WEB_RESEARCH or requires_web:
            if "web_research" not in req_caps:
                req_caps.append("web_research")
            if "tool_calling" not in req_caps:
                req_caps.append("tool_calling")
        elif final_intent in (IntentCategory.MULTI_STEP_AGENT, IntentCategory.TOOL_ASSISTED_TASK):
            requires_tools = True
            if "tool_calling" not in req_caps:
                req_caps.append("tool_calling")
            if "agent" not in pref_caps:
                pref_caps.append("agent")

        if final_intent.value.startswith("code_") and "code" not in pref_caps:
            pref_caps.append("code")
        if requires_reasoning and "reasoning" not in pref_caps:
            pref_caps.append("reasoning")

        domain_choice = stage1.choices.get("domain")
        intent_choice = stage2.choices.get("intent") if stage2 else None
        conf = (
            intent_choice.top1_prob
            if intent_choice
            else (domain_choice.top1_prob if domain_choice else None)
        )

        task_type = map_intent_to_route(final_intent)
        total_lat = stage1.latency_ms.value or 0.0
        if stage2 and stage2.latency_ms.value:
            total_lat += stage2.latency_ms.value

        req_dedup = list(dict.fromkeys(req_caps))
        pref_dedup = [c for c in dict.fromkeys(pref_caps) if c not in req_dedup]

        return TaskAnalysis(
            intent=final_intent,
            task_type=task_type,
            modality=modality,
            complexity=complexity,  # type: ignore[arg-type]
            required_capabilities=req_dedup,
            preferred_capabilities=pref_dedup,
            requires_tools=requires_tools,
            requires_web=requires_web,
            requires_reasoning=requires_reasoning,
            requires_streaming=stream,
            estimated_task_difficulty=difficulty,
            classification_method="laya",
            classification_confidence=conf,
            ambiguous=policy.ambiguity_flagged,
            reasoning_summary=(
                f"Evaluated by Laya ({stage1.checkpoint}, "
                f"domain={domain_choice.choice if domain_choice else '?'})"
            ),
            context_summary=context_summary,
            input_language=state.language,
            decision_engine="laya",
            laya_decisions=self._build_laya_trace_dict(
                stage1=stage1, stage2=stage2, total_latency_ms=total_lat
            ),
            policy_outcome=policy.model_dump(),
            selected_route=policy.selected_route,
            recommended_model=policy.validated_model,
            decision_latency_ms=round(total_lat, 3),
            decision_latency_source="measured",
        )

    async def evaluate_request(
        self,
        db: AsyncSession | None,
        *,
        actor: AuthActor | None,
        message: str,
        messages: list[ChatMessage] | None = None,
        conversation_id: Any | None = None,
        attachments: list[dict[str, Any]] | None = None,
        stream: bool = False,
        tools: list[dict[str, Any]] | None = None,
        response_format: dict[str, Any] | str | None = None,
        use_llm_classifier: bool = True,
    ) -> tuple[TaskAnalysis, list[CandidateModelInfo], FallbackTrace]:
        msg_list = messages or []
        att_list = attachments or []
        sanitized_msg = sanitize_decision_text(
            message, max_chars=self.settings.laya_max_input_chars
        )
        lang = detect_input_language(sanitized_msg)

        prior_turns = await self.context_analyzer.load_prior_turns(
            db,
            actor=actor,
            conversation_id=conversation_id,
            inline_messages=msg_list,
        )
        ctx_summary = self.context_analyzer.analyze(
            current_message=sanitized_msg,
            prior_turns=prior_turns,
            prior_intent_infer_fn=self.deterministic.infer_basic_intent,
        )
        det_baseline = self.deterministic.classify(
            message=sanitized_msg,
            messages=msg_list,
            attachments=att_list,
            stream=stream,
            tools=tools,
            response_format=response_format,
            context_summary=ctx_summary,
        )

        # Load registry candidates (never inventing models outside registry)
        candidate_infos: list[CandidateModelInfo] = []
        avail_caps: set[str] = set()
        if db is not None:
            all_rows = await self.registry.list_models(db)
            candidate_infos = [_to_candidate_info(r) for r in all_rows]
            for c in candidate_infos:
                if c.routable:
                    avail_caps.update(c.capabilities)

        att_mods = sorted(_detect_attachment_modalities(att_list))
        if _has_image_blocks(msg_list) and "image" not in att_mods:
            att_mods.append("image")

        state = DecisionState(
            message=sanitized_msg,
            language=lang,
            available_capabilities=sorted(avail_caps) or ["chat"],
            has_prior_context=ctx_summary.has_prior_context,
            prior_intent=(
                ctx_summary.inherited_intent.value if ctx_summary.inherited_intent else None
            ),
            attachments_modalities=att_mods,
            explicit_tools_requested=bool(tools),
            explicit_json_mode=response_format is not None,
            explicit_stream=stream,
        )

        # Preserve explicit attachment / follow-up determinism unless Laya adds context
        if ctx_summary.is_follow_up and ctx_summary.inherited_intent is not None:
            route = map_intent_to_route(ctx_summary.inherited_intent)
            det_baseline.input_language = lang
            det_baseline.decision_engine = "deterministic"
            det_baseline.selected_route = route
            policy = PolicyDecision(
                outcome="accepted",
                thresholds_applied=self.policy_engine.thresholds_dict(),
                selected_route=route,
                notes=["Follow-up turn inherited verified prior context intent"],
            )
            trace = FallbackTrace(
                decision_engine="deterministic",
                decision_method="deterministic",
                fallback_used=False,
                selected_route=route,
                execution_status="ready",
                attempted_engines=["deterministic"],
            )
            det_baseline.policy_outcome = policy.model_dump()
            det_baseline.decision_fallback = trace.model_dump()
            return det_baseline, candidate_infos, trace

        attempted: list[str] = []
        if await self.adapter.is_available():
            attempted.append("laya")
            try:
                stage1_q = build_stage1_questions(criteria_lang=self.settings.laya_criteria_lang)
                stage1_res = await self.adapter.evaluate(
                    state,
                    stage1_q,
                    lang=lang,
                    noul_thresholds=_NOUL_THRESHOLDS,
                )
                picked_domain = stage1_res.choices["domain"].choice
                routable_candidates = [c for c in candidate_infos if c.routable]
                stage2_q = build_stage2_questions(
                    domain=picked_domain,
                    candidates=routable_candidates if len(routable_candidates) >= 2 else None,
                )
                stage2_res: LayaEvaluationResult | None = None
                if stage2_q:
                    stage2_res = await self.adapter.evaluate(
                        state,
                        stage2_q,
                        lang=lang,
                        noul_thresholds=_NOUL_THRESHOLDS,
                    )

                laya_intent, policy = self.policy_engine.evaluate_policy(
                    state=state,
                    stage1=stage1_res,
                    stage2=stage2_res,
                    candidates=candidate_infos,
                )
                # Experimental policy guard: preserve high-precision deterministic intent when
                # explicit domain/multimodal regex rules matched cleanly and route disagrees.
                if (
                    self.settings.laya_experimental_mode
                    and not det_baseline.ambiguous
                    and det_baseline.intent != IntentCategory.GENERAL_CHAT
                    and laya_intent is not None
                    and map_intent_to_route(laya_intent)
                    != map_intent_to_route(det_baseline.intent)
                ):
                    det_route = map_intent_to_route(det_baseline.intent)
                    policy.outcome = "overridden_by_policy"
                    policy.selected_route = det_route
                    policy.notes.append(
                        f"Experimental Laya intent '{laya_intent.value}' overridden by "
                        f"deterministic rule '{det_baseline.intent.value}'"
                    )
                    total_lat = (stage1_res.latency_ms.value or 0.0) + (
                        stage2_res.latency_ms.value or 0.0 if stage2_res else 0.0
                    )
                    det_baseline.input_language = lang
                    det_baseline.decision_engine = "laya"
                    det_baseline.classification_method = "laya_hybrid"
                    det_baseline.laya_decisions = self._build_laya_trace_dict(
                        stage1=stage1_res, stage2=stage2_res, total_latency_ms=total_lat
                    )
                    det_baseline.policy_outcome = policy.model_dump()
                    det_baseline.selected_route = det_route
                    det_baseline.decision_latency_ms = round(total_lat, 3)
                    det_baseline.decision_latency_source = "measured"
                    trace = FallbackTrace(
                        decision_engine="laya",
                        decision_method="laya_hybrid",
                        fallback_used=True,
                        fallback_reason=policy.notes[-1],
                        selected_route=det_route,
                        execution_status="ready",
                        attempted_engines=attempted + ["deterministic"],
                    )
                    det_baseline.decision_fallback = trace.model_dump()
                    return det_baseline, candidate_infos, trace

                if laya_intent is not None and policy.outcome in (
                    "accepted",
                    "overridden_by_policy",
                    "unsupported",
                ):
                    analysis = self._merge_analysis_with_laya(
                        laya_intent=laya_intent,
                        stage1=stage1_res,
                        stage2=stage2_res,
                        det_baseline=det_baseline,
                        policy=policy,
                        state=state,
                        context_summary=ctx_summary,
                        stream=stream,
                        tools=tools,
                        response_format=response_format,
                    )
                    trace = FallbackTrace(
                        decision_engine="laya",
                        decision_method="laya",
                        fallback_used=False,
                        selected_route=policy.selected_route,
                        execution_status=(
                            "unsupported"
                            if laya_intent == IntentCategory.UNSUPPORTED_REQUEST
                            else "ready"
                        ),
                        attempted_engines=attempted,
                    )
                    analysis.decision_fallback = trace.model_dump()
                    return analysis, candidate_infos, trace

                fb_reason = policy.rejection_reason or "Decision rejected by Decision Policy Engine"
                fb_analysis, fb_policy, fb_trace = await self.fallback_engine.resolve_fallback(
                    db,
                    message=sanitized_msg,
                    messages=msg_list,
                    attachments=att_list,
                    stream=stream,
                    tools=tools,
                    response_format=response_format,
                    context_summary=ctx_summary,
                    reason=fb_reason,
                    attempted_engines=attempted,
                    use_llm_classifier=use_llm_classifier,
                    thresholds_applied=policy.thresholds_applied,
                )
                # Preserve Laya raw measurements for audit & Decision Monitor inspection
                total_lat = (stage1_res.latency_ms.value or 0.0) + (
                    stage2_res.latency_ms.value or 0.0 if stage2_res else 0.0
                )
                fb_analysis.input_language = lang
                fb_analysis.laya_decisions = self._build_laya_trace_dict(
                    stage1=stage1_res, stage2=stage2_res, total_latency_ms=total_lat
                )
                fb_analysis.policy_outcome = fb_policy.model_dump()
                fb_analysis.decision_fallback = fb_trace.model_dump()
                fb_analysis.selected_route = fb_policy.selected_route
                fb_analysis.decision_engine = fb_trace.decision_engine
                fb_analysis.decision_latency_ms = round(total_lat, 3)
                fb_analysis.decision_latency_source = "measured"
                if fb_analysis.classification_method == "deterministic" and attempted:
                    fb_analysis.classification_method = "laya_hybrid"
                return fb_analysis, candidate_infos, fb_trace

            except DecisionEngineError as exc:
                logger.warning("Laya decision failed (%s); activating fallback chain", exc)
                fallback_reason = f"{type(exc).__name__}: {exc}"
        else:
            if getattr(self.adapter, "enabled", False):
                attempted.append("laya")
                fallback_reason = "Laya Decision Engine enabled but unavailable"
            else:
                fallback_reason = "Laya Decision Engine disabled"

        fb_analysis, fb_policy, fb_trace = await self.fallback_engine.resolve_fallback(
            db,
            message=sanitized_msg,
            messages=msg_list,
            attachments=att_list,
            stream=stream,
            tools=tools,
            response_format=response_format,
            context_summary=ctx_summary,
            reason=fallback_reason,
            attempted_engines=attempted,
            use_llm_classifier=use_llm_classifier,
            thresholds_applied=self.policy_engine.thresholds_dict(),
        )
        fb_analysis.input_language = lang
        fb_analysis.decision_engine = fb_trace.decision_engine
        fb_analysis.policy_outcome = fb_policy.model_dump()
        fb_analysis.decision_fallback = fb_trace.model_dump()
        fb_analysis.selected_route = fb_policy.selected_route
        return fb_analysis, candidate_infos, fb_trace
