import asyncio
import logging
import math
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from app.core.decision.base import DecisionEngineAdapter
from app.core.decision.schemas import (
    ChoiceQuestion,
    ChoiceResult,
    DecisionEngineError,
    DecisionEngineHealth,
    DecisionQuestionSpec,
    DecisionState,
    DecisionTimeoutError,
    DecisionUnavailableError,
    InvalidDecisionOutputError,
    InvalidDecisionQuestionError,
    LayaEvaluationResult,
    NoulQuestion,
    NoulResult,
    ScoreQuestion,
    ScoreResult,
)
from app.observability.schemas import MetricValue

logger = logging.getLogger("nira.decision.laya")


def _finite_float(val: Any, *, field_name: str) -> float:
    try:
        fval = float(val)
    except (TypeError, ValueError) as exc:
        raise InvalidDecisionOutputError(f"Non-numeric output for '{field_name}': {val!r}") from exc
    if not math.isfinite(fval):
        raise InvalidDecisionOutputError(f"Non-finite output for '{field_name}': {val!r}")
    return fval


def _clamp_prob(val: float, *, field_name: str) -> float:
    if val < -1e-4 or val > 1.0 + 1e-4:
        raise InvalidDecisionOutputError(
            f"Probability out of [0, 1] range for '{field_name}': {val}"
        )
    return max(0.0, min(1.0, val))


def _resolve_hf_snapshot_revision(checkpoint: str) -> str | None:
    try:
        from huggingface_hub import try_to_load_from_cache

        cfg_path = try_to_load_from_cache(repo_id=checkpoint, filename="config.json")
        if isinstance(cfg_path, str):
            # Snapshot paths are typically .../<repo>/snapshots/<commit_sha>/config.json
            parts = cfg_path.replace("\\", "/").split("/")
            if "snapshots" in parts:
                idx = parts.index("snapshots")
                if idx + 1 < len(parts):
                    return parts[idx + 1]
    except Exception:
        return None
    return None


class LayaDecisionAdapter(DecisionEngineAdapter):
    """CPU-first adapter around Convai Innovations Laya structured decision models."""

    def __init__(
        self,
        *,
        enabled: bool = True,
        checkpoint: str = "convaiinnovations/laya-multilingual",
        revision: str | None = None,
        device: str = "cpu",
        default_timeout_seconds: float = 10.0,
        max_len: int = 1024,
        default_noul_threshold: float = 0.55,
        experimental_mode: bool = True,
        fallback_order: list[str] | None = None,
        agent_factory: Callable[..., Any] | None = None,
    ) -> None:
        self.enabled = enabled
        self.checkpoint = checkpoint
        self.requested_revision = revision
        self.resolved_revision: str | None = revision
        self.device = device
        self.default_timeout_seconds = default_timeout_seconds
        self.max_len = max_len
        self.default_noul_threshold = default_noul_threshold
        self.experimental_mode = experimental_mode
        self.fallback_order = fallback_order or [
            "laya",
            "deterministic",
            "llm_assisted",
            "clarification_or_error",
        ]
        self._agent_factory = agent_factory

        self._agent: Any | None = None
        self._laya_version: str | None = None
        self._init_lock = asyncio.Lock()
        self._init_error: str | None = None
        self._init_time_ms: float | None = None
        self._reference_latency_ms: float | None = None
        self._last_measured_at: datetime | None = None

    @property
    def is_loaded(self) -> bool:
        return self._agent is not None

    def _load_sync(self) -> tuple[Any, str | None, str | None]:
        if self._agent_factory is not None:
            agent = self._agent_factory(
                checkpoint=self.checkpoint,
                revision=self.requested_revision,
                device=self.device,
            )
            return agent, getattr(agent, "version", "mock"), self.requested_revision

        try:
            import laya
            import torch
        except ImportError as exc:
            raise DecisionUnavailableError(
                "Laya package is not installed; install extra 'decision' to enable Laya"
            ) from exc

        if self.device == "cuda" and not torch.cuda.is_available():
            raise DecisionUnavailableError(
                "LAYA_DEVICE=cuda requested, but CUDA is unavailable in the PyTorch runtime"
            )

        load_kwargs: dict[str, Any] = {
            "model_id_or_path": self.checkpoint,
            "device": self.device,
            "vegaml": False,
        }
        if self.requested_revision:
            load_kwargs["revision"] = self.requested_revision

        agent = laya.load(**load_kwargs)
        version = getattr(laya, "__version__", None)
        rev = self.requested_revision or _resolve_hf_snapshot_revision(self.checkpoint)
        if not rev:
            try:
                from laya.revisions import PINNED_REVISIONS

                rev = PINNED_REVISIONS.get(self.checkpoint)
            except Exception:
                rev = None
        return agent, version, rev

    async def initialize(self) -> None:
        if not self.enabled:
            return
        if self._agent is not None:
            return

        async with self._init_lock:
            if self._agent is not None:
                return
            start = time.perf_counter()
            try:
                agent, version, rev = await asyncio.to_thread(self._load_sync)
            except DecisionUnavailableError as exc:
                self._init_error = str(exc)
                raise
            except Exception as exc:
                self._init_error = f"{type(exc).__name__}: {exc}"
                raise DecisionUnavailableError(
                    f"Failed to load Laya checkpoint '{self.checkpoint}': {exc}"
                ) from exc

            self._agent = agent
            self._laya_version = version
            self.resolved_revision = rev
            self._init_error = None
            self._init_time_ms = round((time.perf_counter() - start) * 1000, 3)
            logger.info(
                "Initialized LayaDecisionAdapter checkpoint=%s revision=%s device=%s init_ms=%.2f",
                self.checkpoint,
                self.resolved_revision or "unknown",
                self.device,
                self._init_time_ms,
            )

    async def is_available(self) -> bool:
        if not self.enabled:
            return False
        if self._agent is not None:
            return True
        if self._agent_factory is not None:
            try:
                await self.initialize()
                return True
            except DecisionEngineError:
                return False
        try:
            import importlib.util

            return importlib.util.find_spec("laya") is not None
        except Exception:
            return False

    async def health(self, *, run_reference: bool = False) -> DecisionEngineHealth:
        if not self.enabled:
            return DecisionEngineHealth(
                status="disabled",
                model_loaded=False,
                checkpoint=self.checkpoint,
                revision=self.resolved_revision,
                laya_version=self._laya_version,
                device=self.device,
                reference_latency_ms=MetricValue(
                    value=None,
                    unit="ms",
                    source="unavailable",
                    note="Laya disabled by configuration",
                ),
                init_time_ms=MetricValue(
                    value=None, unit="ms", source="unavailable", note="Laya disabled"
                ),
                fallback_available=True,
                fallback_order=self.fallback_order,
                experimental_mode=self.experimental_mode,
                detail="Laya Decision Engine disabled; deterministic/hybrid fallback active.",
            )

        if run_reference:
            try:
                await self.evaluate(
                    DecisionState(message="Hola, ¿puedes resumir un texto corto?", language="es"),
                    {
                        "probe_choice": ChoiceQuestion(
                            instructions="Classify probe intent.",
                            criteria={"chat": "general chat", "summary": "summarize text"},
                        )
                    },
                    lang="es",
                )
            except DecisionEngineError as exc:
                self._init_error = str(exc)

        init_metric = (
            MetricValue(
                value=self._init_time_ms,
                unit="ms",
                source="measured",
                note="Measured checkpoint initialization latency",
            )
            if self._init_time_ms is not None
            else MetricValue(
                value=None,
                unit="ms",
                source="unavailable",
                note="Checkpoint loaded lazily on first evaluation",
            )
        )
        ref_metric = (
            MetricValue(
                value=self._reference_latency_ms,
                unit="ms",
                source="measured",
                observed_at=self._last_measured_at or datetime.now(UTC),
                note="Measured single-pass decision evaluation latency",
            )
            if self._reference_latency_ms is not None
            else MetricValue(
                value=None,
                unit="ms",
                source="unavailable",
                note="No Laya evaluation measured yet",
            )
        )

        pkg_available = await self.is_available()
        if self._init_error:
            status = "unavailable" if not self.is_loaded else "degraded"
            detail = self._init_error
        elif not pkg_available:
            status = "unavailable"
            detail = "Laya package unavailable; deterministic/hybrid fallback active."
        elif self.is_loaded:
            status = "healthy"
            detail = f"Checkpoint '{self.checkpoint}' ready on {self.device}."
        else:
            status = "healthy"
            detail = f"Checkpoint '{self.checkpoint}' configured on {self.device} (lazy load)."

        return DecisionEngineHealth(
            status=status,
            model_loaded=self.is_loaded,
            checkpoint=self.checkpoint,
            revision=self.resolved_revision,
            laya_version=self._laya_version,
            device=self.device,
            reference_latency_ms=ref_metric,
            init_time_ms=init_metric,
            fallback_available=True,
            fallback_order=self.fallback_order,
            experimental_mode=self.experimental_mode,
            detail=detail,
        )

    def _predict_sync(
        self,
        agent: Any,
        state_payload: dict[str, Any] | str,
        laya_questions: dict[str, dict[str, Any]],
        lang: str | None,
    ) -> dict[str, Any]:
        kwargs: dict[str, Any] = {"max_len": self.max_len}
        if lang:
            kwargs["lang"] = lang
        return agent.predict(state_payload, laya_questions, **kwargs)

    def _parse_and_validate_outputs(
        self,
        raw: Any,
        questions: dict[str, DecisionQuestionSpec],
        noul_thresholds: dict[str, float],
    ) -> tuple[
        dict[str, ChoiceResult], dict[str, ScoreResult], dict[str, NoulResult], dict[str, Any]
    ]:
        if not isinstance(raw, dict):
            raise InvalidDecisionOutputError(
                f"Expected dict from Laya predict(), got {type(raw).__name__}"
            )
        answers = raw.get("answers")
        if not isinstance(answers, dict):
            raise InvalidDecisionOutputError(
                "Missing or non-dict 'answers' in Laya predict() output"
            )

        choices: dict[str, ChoiceResult] = {}
        scores: dict[str, ScoreResult] = {}
        nouls: dict[str, NoulResult] = {}

        for qid, spec in questions.items():
            if qid not in answers or not isinstance(answers[qid], dict):
                raise InvalidDecisionOutputError(f"Missing answer for question '{qid}'")
            ans = answers[qid]

            if isinstance(spec, ChoiceQuestion):
                picked = ans.get("choice")
                if not isinstance(picked, str) or picked not in spec.criteria:
                    raise InvalidDecisionOutputError(
                        f"Invalid choice label {picked!r} for '{qid}'; "
                        f"allowed={list(spec.criteria)}"
                    )
                raw_probs = ans.get("probabilities")
                if not isinstance(raw_probs, dict):
                    raise InvalidDecisionOutputError(f"Missing probabilities dict for '{qid}'")
                probs: dict[str, float] = {}
                for opt in spec.criteria:
                    if opt not in raw_probs:
                        raise InvalidDecisionOutputError(
                            f"Missing option probability '{opt}' for '{qid}'"
                        )
                    probs[opt] = _clamp_prob(
                        _finite_float(raw_probs[opt], field_name=f"{qid}.probabilities.{opt}"),
                        field_name=f"{qid}.probabilities.{opt}",
                    )
                sorted_probs = sorted(probs.values(), reverse=True)
                top1 = sorted_probs[0]
                top2 = sorted_probs[1] if len(sorted_probs) > 1 else 0.0
                conf = _clamp_prob(
                    _finite_float(ans.get("confidence", top1), field_name=f"{qid}.confidence"),
                    field_name=f"{qid}.confidence",
                )
                ans_conf_raw = ans.get("answer_confidence")
                ans_conf = (
                    _clamp_prob(
                        _finite_float(ans_conf_raw, field_name=f"{qid}.answer_confidence"),
                        field_name=f"{qid}.answer_confidence",
                    )
                    if ans_conf_raw is not None
                    else None
                )
                choices[qid] = ChoiceResult(
                    choice=picked,
                    probabilities=probs,
                    confidence=conf,
                    answer_confidence=ans_conf,
                    top1_prob=round(top1, 4),
                    top2_prob=round(top2, 4),
                    margin=round(top1 - top2, 4),
                )

            elif isinstance(spec, ScoreQuestion):
                k = len(spec.criteria)
                raw_score = _finite_float(ans.get("score"), field_name=f"{qid}.score")
                if raw_score < -0.05 or raw_score > (k - 1) + 0.05:
                    raise InvalidDecisionOutputError(
                        f"Score {raw_score} out of expected ordinal range [0, {k - 1}] for '{qid}'"
                    )
                raw_probs = ans.get("probabilities")
                if not isinstance(raw_probs, dict):
                    raise InvalidDecisionOutputError(f"Missing score probabilities for '{qid}'")
                probs_s: dict[str, float] = {}
                for idx in range(k):
                    key = str(idx)
                    if key not in raw_probs:
                        raise InvalidDecisionOutputError(f"Missing score level '{key}' for '{qid}'")
                    probs_s[key] = _clamp_prob(
                        _finite_float(raw_probs[key], field_name=f"{qid}.probabilities.{key}"),
                        field_name=f"{qid}.probabilities.{key}",
                    )
                rounded = max(0, min(k - 1, round(raw_score)))
                legend = (
                    {str(k_l): str(v_l) for k_l, v_l in ans["legend"].items()}
                    if isinstance(ans.get("legend"), dict)
                    else {str(i): lvl for i, lvl in enumerate(spec.criteria)}
                )
                conf_s = _clamp_prob(
                    _finite_float(
                        ans.get("confidence", max(probs_s.values())),
                        field_name=f"{qid}.confidence",
                    ),
                    field_name=f"{qid}.confidence",
                )
                scores[qid] = ScoreResult(
                    score=round(raw_score, 4),
                    rounded_level=rounded,
                    level_label=spec.criteria[rounded],
                    legend=legend,
                    probabilities=probs_s,
                    confidence=conf_s,
                )

            elif isinstance(spec, NoulQuestion):
                p_true = _clamp_prob(
                    _finite_float(ans.get("noul"), field_name=f"{qid}.noul"),
                    field_name=f"{qid}.noul",
                )
                thresh = noul_thresholds.get(qid, self.default_noul_threshold)
                conf_n = _clamp_prob(
                    _finite_float(
                        ans.get("confidence", max(p_true, 1.0 - p_true)),
                        field_name=f"{qid}.confidence",
                    ),
                    field_name=f"{qid}.confidence",
                )
                nouls[qid] = NoulResult(
                    p_true=round(p_true, 4),
                    threshold=thresh,
                    decision_bool=p_true >= thresh,
                    confidence=conf_n,
                )

        usage = raw.get("usage") if isinstance(raw.get("usage"), dict) else {}
        return choices, scores, nouls, usage

    async def evaluate(
        self,
        state: DecisionState | str,
        questions: dict[str, DecisionQuestionSpec],
        *,
        lang: str | None = None,
        timeout_seconds: float | None = None,
        noul_thresholds: dict[str, float] | None = None,
    ) -> LayaEvaluationResult:
        if not self.enabled:
            raise DecisionUnavailableError("LayaDecisionAdapter is disabled")
        if not questions:
            raise InvalidDecisionQuestionError("At least one question is required for evaluation")

        for qid, q in questions.items():
            if not qid.strip():
                raise InvalidDecisionQuestionError("Question id cannot be empty")
            if isinstance(q, ChoiceQuestion) and len(q.criteria) >= 20:
                raise InvalidDecisionQuestionError(
                    f"Choice question '{qid}' exceeds limit of < 20 options"
                )

        await self.initialize()
        if self._agent is None:
            raise DecisionUnavailableError("Laya agent unavailable after initialization")

        laya_questions = {qid: q.to_laya_dict() for qid, q in questions.items()}
        state_payload: dict[str, Any] | str = (
            state.to_model_state() if isinstance(state, DecisionState) else state
        )
        effective_lang = lang or (state.language if isinstance(state, DecisionState) else None)
        timeout = timeout_seconds or self.default_timeout_seconds

        start = time.perf_counter()
        try:
            raw = await asyncio.wait_for(
                asyncio.to_thread(
                    self._predict_sync,
                    self._agent,
                    state_payload,
                    laya_questions,
                    effective_lang,
                ),
                timeout=timeout,
            )
        except TimeoutError as exc:
            raise DecisionTimeoutError(f"Laya evaluation timed out after {timeout:.2f}s") from exc
        except DecisionEngineError:
            raise
        except Exception as exc:
            raise DecisionEngineError(f"Laya evaluation error: {exc}") from exc

        elapsed_ms = round((time.perf_counter() - start) * 1000, 3)
        choices, scores, nouls, usage = self._parse_and_validate_outputs(
            raw, questions, noul_thresholds or {}
        )
        self._reference_latency_ms = elapsed_ms
        self._last_measured_at = datetime.now(UTC)

        return LayaEvaluationResult(
            checkpoint=self.checkpoint,
            revision=self.resolved_revision,
            laya_version=self._laya_version,
            device=self.device,
            latency_ms=MetricValue(
                value=elapsed_ms,
                unit="ms",
                source="measured",
                note="Single-pass Laya evaluation latency",
            ),
            choices=choices,
            scores=scores,
            nouls=nouls,
            usage=usage,
            raw_valid=True,
        )

    async def close(self) -> None:
        self._agent = None
