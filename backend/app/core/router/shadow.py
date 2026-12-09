import json
import time
import uuid
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.config.settings import Settings
from app.core.registry.discovery import RuntimeModelDiscoveryProvider
from app.core.registry.service import ModelRegistryService
from app.core.router.service import NiraRouterService
from app.inference.factory import AdapterManager
from app.inference.schemas import ChatMessage, GenerationRequest

DEFAULT_SHADOW_CANDIDATE_MODELS: tuple[str, ...] = (
    "gpt-oss:20b",
    "qwen3:14b",
    "qwen3.6:35b",
)

# Reuses NIRA's Spanish routing benchmark prompts across chat, reasoning, coding, tools, & RAG.
SPANISH_SHADOW_BENCHMARK: tuple[dict[str, str], ...] = (
    {
        "case_id": "es-general-saludo",
        "prompt": "Hola, explícame brevemente qué es NIRA SPACE y sus ventajas.",
        "expected_domain": "general",
    },
    {
        "case_id": "es-code-python",
        "prompt": (
            "Escribe una función en Python para validar tokens JWT usando PyJWT "
            "y manejo de errores."
        ),
        "expected_domain": "coding",
    },
    {
        "case_id": "es-math-calculo",
        "prompt": (
            "Demuestra paso a paso la derivada de f(x) = x^3 * sin(x) y "
            "evalúala en x = pi/2."
        ),
        "expected_domain": "math",
    },
    {
        "case_id": "es-web-tools",
        "prompt": "Busca las noticias de hoy sobre precios de NVIDIA H200 y compara fuentes.",
        "expected_domain": "research",
    },
)


class ShadowCandidateInfo(BaseModel):
    runtime_model_id: str
    runtime: str
    installed: bool
    registered_model_id: str | None = None
    routable_in_prod: bool = False
    is_default_target: bool = False


class ShadowPromptInput(BaseModel):
    case_id: str | None = Field(default=None, max_length=64)
    prompt: str = Field(min_length=1, max_length=8000)
    expected_domain: str | None = Field(default=None, max_length=64)


class ShadowEvaluateRequest(BaseModel):
    candidate_models: list[str] = Field(
        default_factory=lambda: list(DEFAULT_SHADOW_CANDIDATE_MODELS)
    )
    prompts: list[ShadowPromptInput] | None = None
    include_laya_baseline: bool = True
    include_vllm: bool = False
    timeout_seconds: float = Field(default=45.0, gt=1.0, le=300.0)


class ShadowCandidateRunResult(BaseModel):
    case_id: str
    prompt: str
    candidate_model: str
    runtime: str | None = None
    status: Literal["executed", "skipped_not_installed", "error"]
    latency_ms: float | None = None
    json_valid: bool = False
    classified_intent: str | None = None
    detected_capabilities: list[str] = Field(default_factory=list)
    required_engines: list[str] = Field(default_factory=list)
    matches_laya_intent: bool | None = None
    parsed_output: dict[str, Any] | None = None
    error: str | None = None


class ShadowBaselineSummary(BaseModel):
    case_id: str
    decision_engine: str
    intent: str
    complexity: str
    required_capabilities: list[str]
    selected_model: str | None
    decision_latency_ms: float | None


class ShadowEvaluationResponse(BaseModel):
    evaluation_id: uuid.UUID
    executed_at: datetime
    shadow_mode_only: Literal[True] = True
    production_routing_modified: Literal[False] = False
    candidates_requested: list[str]
    candidates_installed: list[str]
    candidates_skipped: list[str]
    baselines: list[ShadowBaselineSummary] = Field(default_factory=list)
    results: list[ShadowCandidateRunResult] = Field(default_factory=list)


def _strip_code_fence(text: str) -> str:
    clean = text.strip()
    if clean.startswith("```"):
        lines = clean.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        clean = "\n".join(lines).strip()
    return clean


def _parse_shadow_json(raw_text: str) -> tuple[bool, dict[str, Any] | None]:
    candidate = _strip_code_fence(raw_text)
    try:
        parsed = json.loads(candidate)
        if isinstance(parsed, dict):
            return True, parsed
    except Exception:
        start = candidate.find("{")
        end = candidate.rfind("}")
        if start != -1 and end > start:
            try:
                parsed = json.loads(candidate[start : end + 1])
                if isinstance(parsed, dict):
                    return True, parsed
            except Exception:
                return False, None
    return False, None


async def list_shadow_candidates(
    db: AsyncSession,
    *,
    registry: ModelRegistryService,
    adapter_manager: AdapterManager,
    settings: Settings,
    include_vllm: bool = False,
) -> list[ShadowCandidateInfo]:
    """List installed & named shadow candidates without downloading weights."""
    provider = RuntimeModelDiscoveryProvider(
        settings, adapter_manager=adapter_manager, include_vllm=include_vllm
    )
    discovery = await provider.discover_runtime_models(include_vllm=include_vllm)
    installed_map = {m.runtime_model_id: m for m in discovery.models}
    reg_rows = await registry.list_models(db)
    reg_by_runtime_id = {r.runtime_model_id: r for r in reg_rows}

    seen: set[str] = set()
    items: list[ShadowCandidateInfo] = []

    for model_tag in DEFAULT_SHADOW_CANDIDATE_MODELS:
        seen.add(model_tag)
        inst = installed_map.get(model_tag)
        reg = reg_by_runtime_id.get(model_tag)
        items.append(
            ShadowCandidateInfo(
                runtime_model_id=model_tag,
                runtime=inst.runtime if inst else (reg.runtime if reg else "ollama"),
                installed=inst is not None,
                registered_model_id=reg.id if reg else None,
                routable_in_prod=bool(reg and reg.enabled and reg.validation_status == "validated"),
                is_default_target=True,
            )
        )

    for runtime_id, inst in installed_map.items():
        if runtime_id in seen:
            continue
        seen.add(runtime_id)
        reg = reg_by_runtime_id.get(runtime_id)
        items.append(
            ShadowCandidateInfo(
                runtime_model_id=runtime_id,
                runtime=inst.runtime,
                installed=True,
                registered_model_id=reg.id if reg else None,
                routable_in_prod=bool(reg and reg.enabled and reg.validation_status == "validated"),
                is_default_target=False,
            )
        )
    return items


async def run_shadow_evaluation(
    db: AsyncSession,
    *,
    payload: ShadowEvaluateRequest,
    router_service: NiraRouterService,
    adapter_manager: AdapterManager,
    settings: Settings,
) -> ShadowEvaluationResponse:
    """Explicit opt-in comparison of installed shadow models vs Laya baseline."""
    provider = RuntimeModelDiscoveryProvider(
        settings, adapter_manager=adapter_manager, include_vllm=payload.include_vllm
    )
    discovery = await provider.discover_runtime_models(include_vllm=payload.include_vllm)
    installed_map = {m.runtime_model_id: m for m in discovery.models}

    cases = (
        [
            {
                "case_id": item.case_id or f"custom-{idx + 1}",
                "prompt": item.prompt,
                "expected_domain": item.expected_domain or "custom",
            }
            for idx, item in enumerate(payload.prompts)
        ]
        if payload.prompts
        else list(SPANISH_SHADOW_BENCHMARK)
    )

    baselines: dict[str, ShadowBaselineSummary] = {}
    if payload.include_laya_baseline:
        for case in cases:
            analysis = await router_service.classify(
                db,
                actor=None,
                message=case["prompt"],
                use_llm_classifier=False,
            )
            baselines[case["case_id"]] = ShadowBaselineSummary(
                case_id=case["case_id"],
                decision_engine=analysis.decision_engine,
                intent=str(analysis.intent),
                complexity=analysis.complexity,
                required_capabilities=list(analysis.required_capabilities),
                selected_model=analysis.recommended_model,
                decision_latency_ms=analysis.decision_latency_ms,
            )

    requested = list(dict.fromkeys(m.strip() for m in payload.candidate_models if m.strip()))
    installed_names: list[str] = []
    skipped_names: list[str] = []
    results: list[ShadowCandidateRunResult] = []

    for model_tag in requested:
        found = installed_map.get(model_tag)
        if found is None:
            skipped_names.append(model_tag)
            for case in cases:
                results.append(
                    ShadowCandidateRunResult(
                        case_id=case["case_id"],
                        prompt=case["prompt"],
                        candidate_model=model_tag,
                        status="skipped_not_installed",
                        error=f"Model '{model_tag}' is not installed in reachable runtimes",
                    )
                )
            continue

        installed_names.append(model_tag)
        adapter = adapter_manager.get_adapter(found.runtime, found.endpoint)
        for case in cases:
            system_prompt = (
                "Respond ONLY with valid JSON containing keys: "
                "intent (string), capabilities (list of strings), "
                "required_engines (list of strings), complexity (low|medium|high)."
            )
            req = GenerationRequest(
                model=model_tag,
                messages=[
                    ChatMessage(role="system", content=system_prompt),
                    ChatMessage(role="user", content=case["prompt"]),
                ],
                temperature=0.0,
                max_tokens=256,
                stream=False,
                response_format="json",
                timeout_seconds=payload.timeout_seconds,
            )
            t0 = time.perf_counter()
            try:
                gen = await adapter.chat(req)
                latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                json_valid, parsed = _parse_shadow_json(gen.content)
                intent_out = (
                    str(parsed.get("intent")).strip()
                    if parsed and parsed.get("intent") is not None
                    else None
                )
                caps_out = (
                    [str(c) for c in parsed.get("capabilities", [])]
                    if parsed and isinstance(parsed.get("capabilities"), list)
                    else []
                )
                eng_out = (
                    [str(e) for e in parsed.get("required_engines", [])]
                    if parsed and isinstance(parsed.get("required_engines"), list)
                    else []
                )
                base = baselines.get(case["case_id"])
                matches_intent = (
                    (intent_out.lower() == base.intent.lower())
                    if (base is not None and intent_out is not None)
                    else None
                )
                results.append(
                    ShadowCandidateRunResult(
                        case_id=case["case_id"],
                        prompt=case["prompt"],
                        candidate_model=model_tag,
                        runtime=found.runtime,
                        status="executed",
                        latency_ms=latency_ms,
                        json_valid=json_valid,
                        classified_intent=intent_out,
                        detected_capabilities=caps_out,
                        required_engines=eng_out,
                        matches_laya_intent=matches_intent,
                        parsed_output=parsed,
                    )
                )
            except Exception as exc:
                latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                results.append(
                    ShadowCandidateRunResult(
                        case_id=case["case_id"],
                        prompt=case["prompt"],
                        candidate_model=model_tag,
                        runtime=found.runtime,
                        status="error",
                        latency_ms=latency_ms,
                        error=type(exc).__name__,
                    )
                )

    return ShadowEvaluationResponse(
        evaluation_id=uuid.uuid4(),
        executed_at=datetime.now(UTC),
        candidates_requested=requested,
        candidates_installed=installed_names,
        candidates_skipped=skipped_names,
        baselines=list(baselines.values()),
        results=results,
    )
