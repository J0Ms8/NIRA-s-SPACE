from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.config.settings import Settings
from app.core.registry.service import ModelRegistryService, is_model_governance_routable
from app.core.router.schemas import FallbackRecord, RoutingDecision, TaskAnalysis
from app.storage.models import ModelRecordORM

_ENGINE_CAPABILITIES = {
    "vision",
    "audio_transcription",
    "audio_generation",
    "video_analysis",
    "document_analysis",
    "document_generation",
    "web_research",
}


def _candidate_summary(
    row: ModelRecordORM,
    *,
    eligibility_reasons: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "model_id": row.id,
        "name": row.name,
        "runtime": row.runtime,
        "runtime_model_id": row.runtime_model_id,
        "capabilities": list(row.capabilities or []),
        "input_modalities": list((row.modalities or {}).get("input", ["text"])),
        "estimated_vram_gb": float(row.estimated_vram_gb),
        "enabled": bool(row.enabled),
        "download_status": str(row.download_status),
        "validation_status": str(row.validation_status),
        "availability_status": str(row.availability_status),
        "runtime_available": bool(row.runtime_available),
        "health_status": str(row.health_status),
        "routable": is_model_governance_routable(row),
        "eligibility_reasons": list(eligibility_reasons or []),
    }


def _trace_fields(
    analysis: TaskAnalysis,
    candidates_summary: list[dict[str, Any]],
    *,
    policy_override: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "input_language": analysis.input_language,
        "decision_engine": analysis.decision_engine,
        "laya_decisions": analysis.laya_decisions,
        "policy_outcome": policy_override
        if policy_override is not None
        else analysis.policy_outcome,
        "candidate_models": candidates_summary,
        "selected_route": analysis.selected_route,
        "decision_fallback": analysis.decision_fallback,
        "decision_latency_ms": analysis.decision_latency_ms,
        "decision_latency_source": analysis.decision_latency_source,
    }


class ModelSelector:
    """Resolves TaskAnalysis against ModelRegistryService using real capabilities & health."""

    def __init__(self, registry: ModelRegistryService, settings: Settings) -> None:
        self.registry = registry
        self.settings = settings

    def _is_compatible(
        self,
        row: ModelRecordORM,
        *,
        required_caps: list[str],
        required_mods: list[str],
        max_tokens: int | None,
    ) -> bool:
        eligible, _ = self.registry.evaluate_eligibility(
            row,
            required_capabilities=required_caps,
            required_input_modalities=required_mods,
            max_tokens=max_tokens,
            usage_mode="auto",
        )
        return eligible

    def _matches_spec_only(
        self,
        row: ModelRecordORM,
        *,
        required_caps: list[str],
        required_mods: list[str],
        max_tokens: int | None,
    ) -> bool:
        """Check capability/modality/context fit regardless of runtime/download availability."""
        if (
            max_tokens is not None
            and row.context_window is not None
            and max_tokens > row.context_window
        ):
            return False
        try:
            self.registry.validate_capabilities(
                row,
                required_capabilities=required_caps,
                required_input_modalities=required_mods,
            )
            return True
        except Exception:
            return False

    def _score_candidate(
        self,
        row: ModelRecordORM,
        *,
        analysis: TaskAnalysis,
    ) -> tuple[int, int, float, int]:
        """Higher tuple wins: (preferred_matches, non_agent_bonus, -vram_cost, priority)."""
        caps = {str(c).strip().lower() for c in (row.capabilities or [])}
        pref_matches = sum(1 for p in analysis.preferred_capabilities if p.strip().lower() in caps)
        # Reserve agent-tagged models away from trivial low-complexity general tasks
        # when a lighter non-agent general model is available.
        is_agent_model = "agent" in caps
        needs_agent = analysis.requires_tools or analysis.intent.value in (
            "multi_step_agent",
            "tool_assisted_task",
            "planning",
        )
        if not needs_agent and analysis.complexity == "low" and is_agent_model:
            agent_bonus = 0
        elif needs_agent and is_agent_model:
            agent_bonus = 2
        else:
            agent_bonus = 1

        return (
            pref_matches,
            agent_bonus,
            -float(row.estimated_vram_gb),
            int(row.priority),
        )

    async def select(
        self,
        db: AsyncSession,
        *,
        analysis: TaskAnalysis,
        request_id: str | None = None,
        conversation_id=None,
        message_preview: str = "",
        max_tokens: int | None = None,
    ) -> RoutingDecision:
        all_models = await self.registry.list_models(db)
        routable_models = [m for m in all_models if is_model_governance_routable(m)]

        # On-demand probe only if governed models exist and need runtime health confirmation
        has_governed_candidates = any(
            m.enabled
            and m.download_status == "downloaded"
            and m.validation_status == "validated"
            and m.availability_status == "available"
            for m in all_models
        )
        if has_governed_candidates and not routable_models:
            await self.registry.check_health(db)
            all_models = await self.registry.list_models(db)
            routable_models = [m for m in all_models if is_model_governance_routable(m)]

        input_mods = list(analysis.modality)
        hard_caps = list(analysis.required_capabilities)
        candidates_summary = []
        for m in all_models:
            _, reasons = self.registry.evaluate_eligibility(
                m,
                required_capabilities=hard_caps,
                required_input_modalities=input_mods,
                max_tokens=max_tokens,
                usage_mode="auto",
            )
            candidates_summary.append(_candidate_summary(m, eligibility_reasons=reasons))

        # 1. Check strictly compatible routable & resource-eligible candidates
        compatible = [
            m
            for m in routable_models
            if self._is_compatible(
                m,
                required_caps=hard_caps,
                required_mods=input_mods,
                max_tokens=max_tokens,
            )
        ]

        # 2. If none are compatible, inspect why (missing capability vs runtime offline/disabled)
        if not compatible:
            missing_engines = [c for c in hard_caps if c in _ENGINE_CAPABILITIES]
            if missing_engines:
                reason = (
                    f"No registered healthy model/engine supports required capabilities "
                    f"{missing_engines} for modality {input_mods}"
                )
            elif not all_models:
                reason = "No models registered in NIRA Model Registry"
            elif not routable_models:
                governance_blocked = any(
                    (
                        (m.runtime_available and m.health_status == "healthy")
                        or (m.enabled and m.health_status == "unknown")
                    )
                    and (
                        m.download_status != "downloaded"
                        or m.validation_status != "validated"
                        or m.availability_status != "available"
                    )
                    for m in all_models
                )
                if governance_blocked:
                    reason = (
                        "Registered models are reachable in runtime but blocked by governance "
                        "lifecycle (catalogued/unvalidated/not_downloaded); run onboarding "
                        "validation/approval or check /admin/models"
                    )
                else:
                    reason = "No enabled models are currently healthy/available in runtime"
            else:
                reason = (
                    f"No healthy enabled model satisfies required capabilities={hard_caps} "
                    f"and modalities={input_mods}"
                )

            policy_copy = dict(analysis.policy_outcome) if analysis.policy_outcome else None
            if analysis.recommended_model and policy_copy is not None:
                policy_copy["outcome"] = "rejected_incompatible"
                policy_copy["validated_model"] = None
                policy_copy["rejection_reason"] = reason

            return RoutingDecision(
                request_id=request_id,
                conversation_id=conversation_id,
                message_preview=message_preview[:200],
                intent=analysis.intent,
                task_type=analysis.task_type,
                modality=analysis.modality,
                complexity=analysis.complexity,
                required_capabilities=hard_caps,
                preferred_capabilities=analysis.preferred_capabilities,
                requires_tools=analysis.requires_tools,
                requires_web=analysis.requires_web,
                requires_reasoning=analysis.requires_reasoning,
                requires_streaming=analysis.requires_streaming,
                estimated_task_difficulty=analysis.estimated_task_difficulty,
                selected_model=None,
                selected_runtime_model_id=None,
                runtime=None,
                selection_reason=reason,
                fallback=FallbackRecord(occurred=False),
                fallback_available=False,
                execution_supported=False,
                unsupported_reason=reason,
                routing_mode="auto",
                classification_method=analysis.classification_method,
                classification_confidence=analysis.classification_confidence,
                context_summary=analysis.context_summary,
                **_trace_fields(analysis, candidates_summary, policy_override=policy_copy),
            )

        # 3. Check if an unavailable/unvalidated ideal specialist existed in the full registry
        all_with_pref = [
            m
            for m in all_models
            if analysis.preferred_capabilities
            and self._matches_spec_only(
                m,
                required_caps=hard_caps + analysis.preferred_capabilities,
                required_mods=input_mods,
                max_tokens=max_tokens,
            )
        ]
        routable_with_pref = [
            m
            for m in compatible
            if analysis.preferred_capabilities
            and self._is_compatible(
                m,
                required_caps=hard_caps + analysis.preferred_capabilities,
                required_mods=input_mods,
                max_tokens=max_tokens,
            )
        ]

        # Sort compatible candidates by score
        ranked = sorted(
            compatible,
            key=lambda m: self._score_candidate(m, analysis=analysis),
            reverse=True,
        )
        chosen = ranked[0]
        policy_copy = dict(analysis.policy_outcome) if analysis.policy_outcome else None
        recommended_rejected_msg: str | None = None

        # Honor Laya's candidate_model recommendation ONLY if strictly in `compatible`
        if analysis.recommended_model:
            matched_rec = next((m for m in compatible if m.id == analysis.recommended_model), None)
            if matched_rec is not None:
                chosen = matched_rec
            else:
                recommended_rejected_msg = (
                    f"Laya recommendation '{analysis.recommended_model}' rejected "
                    f"(missing capabilities/modalities or unhealthy); "
                    f"resolved '{chosen.id}' via Registry"
                )
                if policy_copy is not None:
                    policy_copy["outcome"] = "rejected_incompatible"
                    policy_copy["validated_model"] = chosen.id
                    policy_copy["rejection_reason"] = recommended_rejected_msg

        fallback_record = FallbackRecord(occurred=False)
        fallback_available = len(ranked) > 1

        # Case A: Recommended invalid or unavailable ideal specialist existed in Registry
        if all_with_pref and not routable_with_pref:
            unavailable_spec = sorted(all_with_pref, key=lambda m: m.priority, reverse=True)[0]
            fb_reason = (
                f"Preferred specialist '{unavailable_spec.id}' is disabled"
                if not unavailable_spec.enabled
                else f"Preferred specialist '{unavailable_spec.id}' is unavailable "
                f"(download={unavailable_spec.download_status}, "
                f"validation={unavailable_spec.validation_status}, "
                f"availability={unavailable_spec.availability_status}, "
                f"health={unavailable_spec.health_status})"
            )
            fallback_record = FallbackRecord(
                occurred=True,
                original_model_id=unavailable_spec.id,
                fallback_model_id=chosen.id,
                reason=fb_reason,
                verified_capabilities=list(chosen.capabilities or []),
            )
            sel_reason = (
                f"Controlled fallback from '{unavailable_spec.id}' to '{chosen.id}' "
                f"({chosen.runtime_model_id}): {fb_reason}"
            )
        elif recommended_rejected_msg is not None:
            fallback_record = FallbackRecord(
                occurred=True,
                original_model_id=analysis.recommended_model,
                fallback_model_id=chosen.id,
                reason=recommended_rejected_msg,
                verified_capabilities=list(chosen.capabilities or []),
            )
            sel_reason = recommended_rejected_msg
        # Case B: No specialist is registered in current profile, using compatible general model
        elif analysis.preferred_capabilities and not all_with_pref:
            sel_reason = (
                f"Selected '{chosen.id}' ({chosen.runtime_model_id}) from profile "
                f"'{self.settings.dev_model_profile}'; no specialist with "
                f"{analysis.preferred_capabilities} registered in active profile"
            )
        # Case C: Ideal model matched (specialist or general)
        else:
            sel_reason = (
                f"Selected '{chosen.id}' ({chosen.runtime_model_id}) via {chosen.runtime}; "
                f"verified capabilities={hard_caps} and profile='{self.settings.dev_model_profile}'"
            )

        return RoutingDecision(
            request_id=request_id,
            conversation_id=conversation_id,
            message_preview=message_preview[:200],
            intent=analysis.intent,
            task_type=analysis.task_type,
            modality=analysis.modality,
            complexity=analysis.complexity,
            required_capabilities=hard_caps,
            preferred_capabilities=analysis.preferred_capabilities,
            requires_tools=analysis.requires_tools,
            requires_web=analysis.requires_web,
            requires_reasoning=analysis.requires_reasoning,
            requires_streaming=analysis.requires_streaming,
            estimated_task_difficulty=analysis.estimated_task_difficulty,
            selected_model=chosen.id,
            selected_runtime_model_id=chosen.runtime_model_id,
            runtime=chosen.runtime,
            selection_reason=sel_reason,
            fallback=fallback_record,
            fallback_available=fallback_available,
            execution_supported=True,
            unsupported_reason=None,
            routing_mode="auto",
            classification_method=analysis.classification_method,
            classification_confidence=analysis.classification_confidence,
            context_summary=analysis.context_summary,
            **_trace_fields(analysis, candidates_summary, policy_override=policy_copy),
        )
