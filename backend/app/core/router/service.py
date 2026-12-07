import json
import logging
import time
import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.config.settings import Settings
from app.core.decision.base import DecisionEngineAdapter
from app.core.decision.laya_adapter import LayaDecisionAdapter
from app.core.decision.schemas import DecisionEngineHealth
from app.core.decision.service import DecisionService
from app.core.registry.service import ModelRegistryService
from app.core.router.classifier import HybridClassifier
from app.core.router.schemas import RoutingDecision, TaskAnalysis
from app.core.router.selector import ModelSelector
from app.gateway.auth.dependencies import AuthActor
from app.inference.factory import AdapterManager
from app.inference.schemas import ChatMessage
from app.observability.logging import request_id_ctx
from app.storage.models import RoutingLog

logger = logging.getLogger("nira.router.service")


class NiraRouterService:
    """Hybrid NIRA Router orchestrating Laya Decision Engine, Policy, Model Registry, and traces."""

    def __init__(
        self,
        *,
        registry: ModelRegistryService,
        adapter_manager: AdapterManager,
        settings: Settings,
        decision_adapter: DecisionEngineAdapter | None = None,
    ) -> None:
        self.registry = registry
        self.settings = settings
        self.classifier = HybridClassifier(registry, adapter_manager)
        self.selector = ModelSelector(registry, settings)
        self.decision_adapter: DecisionEngineAdapter = decision_adapter or LayaDecisionAdapter(
            enabled=settings.laya_effective_enabled,
            checkpoint=settings.laya_checkpoint,
            revision=settings.laya_revision,
            device=settings.laya_device,
            default_timeout_seconds=settings.laya_timeout_seconds,
            max_len=settings.laya_max_len,
            default_noul_threshold=settings.laya_noul_default_threshold,
            experimental_mode=settings.laya_experimental_mode,
        )
        self.decision_service = DecisionService(
            adapter=self.decision_adapter,
            registry=registry,
            adapter_manager=adapter_manager,
            settings=settings,
        )

    async def warmup(self) -> None:
        await self.decision_service.warmup()

    async def close(self) -> None:
        await self.decision_service.close()

    async def health(self, *, run_reference: bool = False) -> DecisionEngineHealth:
        return await self.decision_service.health(run_reference=run_reference)

    async def classify(
        self,
        db: AsyncSession | None,
        *,
        actor: AuthActor | None,
        message: str,
        messages: list[ChatMessage] | None = None,
        conversation_id: uuid.UUID | None = None,
        attachments: list[dict[str, Any]] | None = None,
        stream: bool = False,
        tools: list[dict[str, Any]] | None = None,
        response_format: dict[str, Any] | str | None = None,
        use_llm_classifier: bool = True,
    ) -> TaskAnalysis:
        analysis, _, _ = await self.decision_service.evaluate_request(
            db,
            actor=actor,
            message=message,
            messages=messages or [],
            conversation_id=conversation_id,
            attachments=attachments or [],
            stream=stream,
            tools=tools,
            response_format=response_format,
            use_llm_classifier=use_llm_classifier,
        )
        return analysis

    async def resolve(
        self,
        db: AsyncSession,
        *,
        analysis: TaskAnalysis,
        actor: AuthActor | None = None,
        conversation_id: uuid.UUID | None = None,
        message_preview: str = "",
        max_tokens: int | None = None,
        persist_log: bool = True,
    ) -> RoutingDecision:
        start = time.perf_counter()
        req_id = request_id_ctx.get() or str(uuid.uuid4())
        decision = await self.selector.select(
            db,
            analysis=analysis,
            request_id=req_id,
            conversation_id=conversation_id,
            message_preview=message_preview,
            max_tokens=max_tokens,
        )
        elapsed_ms = round((time.perf_counter() - start) * 1000, 3)
        if persist_log:
            await self._persist_trace(
                db,
                decision=decision,
                actor=actor,
                latency_ms=elapsed_ms,
            )
        return decision

    async def route(
        self,
        db: AsyncSession,
        *,
        actor: AuthActor | None,
        message: str,
        messages: list[ChatMessage] | None = None,
        conversation_id: uuid.UUID | None = None,
        attachments: list[dict[str, Any]] | None = None,
        stream: bool = False,
        tools: list[dict[str, Any]] | None = None,
        response_format: dict[str, Any] | str | None = None,
        max_tokens: int | None = None,
        use_llm_classifier: bool = True,
        persist_log: bool = True,
    ) -> RoutingDecision:
        start = time.perf_counter()
        req_id = request_id_ctx.get() or str(uuid.uuid4())
        analysis = await self.classify(
            db,
            actor=actor,
            message=message,
            messages=messages,
            conversation_id=conversation_id,
            attachments=attachments,
            stream=stream,
            tools=tools,
            response_format=response_format,
            use_llm_classifier=use_llm_classifier,
        )
        decision = await self.selector.select(
            db,
            analysis=analysis,
            request_id=req_id,
            conversation_id=conversation_id,
            message_preview=message,
            max_tokens=max_tokens,
        )
        elapsed_ms = round((time.perf_counter() - start) * 1000, 3)
        if persist_log:
            await self._persist_trace(
                db,
                decision=decision,
                actor=actor,
                latency_ms=elapsed_ms,
            )
        return decision

    async def _persist_trace(
        self,
        db: AsyncSession,
        *,
        decision: RoutingDecision,
        actor: AuthActor | None,
        latency_ms: float,
    ) -> None:
        laya_meta = decision.laya_decisions or {}
        policy_meta = decision.policy_outcome or {}
        checkpoint = laya_meta.get("checkpoint") if isinstance(laya_meta, dict) else None
        policy_name = policy_meta.get("outcome") if isinstance(policy_meta, dict) else None

        logger.info(
            json.dumps(
                {
                    "event": "router.decision",
                    "request_id": decision.request_id,
                    "user_id": str(actor.user_id) if actor else None,
                    "conversation_id": (
                        str(decision.conversation_id) if decision.conversation_id else None
                    ),
                    "input_language": decision.input_language,
                    "decision_engine": decision.decision_engine,
                    "decision_checkpoint": checkpoint,
                    "policy_outcome": policy_name,
                    "selected_route": decision.selected_route,
                    "intent": decision.intent.value,
                    "task_type": decision.task_type,
                    "modality": decision.modality,
                    "complexity": decision.complexity,
                    "required_capabilities": decision.required_capabilities,
                    "selected_model": decision.selected_model,
                    "selected_runtime": decision.runtime,
                    "selection_reason": decision.selection_reason,
                    "fallback_occurred": decision.fallback.occurred,
                    "fallback_reason": decision.fallback.reason,
                    "classification_method": decision.classification_method,
                    "execution_supported": decision.execution_supported,
                    "decision_latency_ms": decision.decision_latency_ms,
                    "decision_latency_source": decision.decision_latency_source,
                    "latency_ms": latency_ms,
                }
            )
        )
        decision_trace = {
            "choices": laya_meta.get("choices") if isinstance(laya_meta, dict) else None,
            "scores": laya_meta.get("scores") if isinstance(laya_meta, dict) else None,
            "nouls": laya_meta.get("nouls") if isinstance(laya_meta, dict) else None,
            "policy": policy_meta or None,
            "fallback": decision.decision_fallback,
            "decision_latency_ms": decision.decision_latency_ms,
            "decision_latency_source": decision.decision_latency_source,
        }
        log_row = RoutingLog(
            request_id=decision.request_id or "unknown",
            user_id=actor.user_id if actor else None,
            conversation_id=decision.conversation_id,
            mode=decision.routing_mode,
            input_language=decision.input_language,
            decision_engine=decision.decision_engine,
            decision_checkpoint=checkpoint,
            policy_outcome=policy_name,
            selected_route=decision.selected_route,
            intent=decision.intent.value,
            task_type=decision.task_type,
            modality=",".join(decision.modality),
            complexity=decision.complexity,
            required_capabilities=list(decision.required_capabilities),
            selected_model_id=decision.selected_model,
            selected_runtime=decision.runtime,
            selection_reason=decision.selection_reason,
            fallback_model_id=(
                decision.fallback.fallback_model_id
                if decision.fallback.occurred
                else None
            ),
            fallback_reason=decision.fallback.reason,
            used_fallback=decision.fallback.occurred,
            classification_method=decision.classification_method,
            classification_confidence=decision.classification_confidence,
            execution_supported=decision.execution_supported,
            decision_trace=decision_trace,
            latency_ms=latency_ms,
        )
        db.add(log_row)
        await db.flush()
