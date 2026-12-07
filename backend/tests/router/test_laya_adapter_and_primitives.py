import math
import time
from typing import Any

import pytest

from app.core.decision.laya_adapter import LayaDecisionAdapter
from app.core.decision.schemas import (
    ChoiceQuestion,
    DecisionState,
    DecisionTimeoutError,
    DecisionUnavailableError,
    InvalidDecisionOutputError,
    NoulQuestion,
    ScoreQuestion,
)
from app.core.decision.taxonomy import sanitize_decision_text


class _FakeLayaAgent:
    def __init__(self, handler) -> None:
        self._handler = handler
        self.version = "0.5.12"
        self.calls = 0

    def predict(
        self,
        state: dict[str, Any] | str,
        questions: dict[str, dict[str, Any]],
        **kwargs: Any,
    ) -> dict[str, Any]:
        self.calls += 1
        return self._handler(state, questions, kwargs)


def test_choice_question_rejects_20_or_more_options() -> None:
    opts = {f"opt_{i}": f"desc {i}" for i in range(20)}
    with pytest.raises(ValueError, match="below 20"):
        ChoiceQuestion(instructions="Pick one", criteria=opts)

    opts_19 = {f"opt_{i}": f"desc {i}" for i in range(19)}
    q = ChoiceQuestion(instructions="Pick one", criteria=opts_19)
    assert len(q.criteria) == 19


def test_input_secret_sanitization_and_length_cap() -> None:
    raw = (
        "Hola Bearer abcdefghijklmnop12345 nira_sk_secret987654 "
        "sk-1234567890abcdefghijklmnop password=supersecret " + ("x" * 100)
    )
    cleaned = sanitize_decision_text(raw, max_chars=90)
    assert "abcdefghijklmnop12345" not in cleaned
    assert "nira_sk_secret987654" not in cleaned
    assert "supersecret" not in cleaned
    assert "[REDACTED]" in cleaned
    assert len(cleaned) <= 90


async def test_laya_adapter_choice_score_noul_primitives() -> None:
    def ok_handler(state, questions, kwargs):
        assert kwargs.get("max_len") == 1024
        return {
            "answers": {
                "intent": {
                    "type": "choice",
                    "choice": "coding",
                    "probabilities": {"general_chat": 0.08, "coding": 0.85, "reasoning": 0.07},
                    "confidence": 0.85,
                    "answer_confidence": 0.85,
                },
                "complexity": {
                    "type": "score",
                    "score": 2.15,
                    "legend": {"0": "trivial", "1": "baja", "2": "media", "3": "alta"},
                    "probabilities": {"0": 0.05, "1": 0.15, "2": 0.45, "3": 0.35},
                    "confidence": 0.45,
                },
                "requires_web": {
                    "type": "noul",
                    "noul": 0.12,
                    "confidence": 0.88,
                },
                "requires_tools": {
                    "type": "noul",
                    "noul": 0.78,
                    "confidence": 0.78,
                },
            },
            "usage": {"state_tokens": 12},
        }

    fake_agent = _FakeLayaAgent(ok_handler)
    adapter = LayaDecisionAdapter(
        enabled=True,
        checkpoint="convaiinnovations/laya-multilingual",
        revision="e4e9ddf21a7b1903b7acffd8814ad4307bf63a67",
        device="cpu",
        agent_factory=lambda **_: fake_agent,
    )

    state = DecisionState(message="Escribe una función FastAPI", language="es")
    questions = {
        "intent": ChoiceQuestion(
            instructions="Classify",
            criteria={"general_chat": "chat", "coding": "code", "reasoning": "math"},
        ),
        "complexity": ScoreQuestion(
            instructions="Rate complexity",
            criteria=["trivial", "baja", "media", "alta"],
        ),
        "requires_web": NoulQuestion(instructions="Needs web?"),
        "requires_tools": NoulQuestion(instructions="Needs tools?"),
    }

    res = await adapter.evaluate(
        state,
        questions,
        noul_thresholds={"requires_web": 0.65, "requires_tools": 0.65},
    )
    assert res.choices["intent"].choice == "coding"
    assert res.choices["intent"].top1_prob == 0.85
    assert res.choices["intent"].margin == 0.77
    assert res.scores["complexity"].rounded_level == 2
    assert res.scores["complexity"].level_label == "media"
    assert res.nouls["requires_web"].decision_bool is False
    assert res.nouls["requires_tools"].decision_bool is True
    assert res.latency_ms.source == "measured"

    health = await adapter.health(run_reference=False)
    assert health.status == "healthy"
    assert health.model_loaded is True
    assert health.device == "cpu"
    assert health.revision == "e4e9ddf21a7b1903b7acffd8814ad4307bf63a67"

    await adapter.close()
    assert adapter.is_loaded is False


async def test_laya_adapter_invalid_outputs_timeout_and_unavailable() -> None:
    def bad_choice_handler(state, questions, kwargs):
        return {
            "answers": {
                "domain": {
                    "type": "choice",
                    "choice": "nonexistent_label",
                    "probabilities": {"a": 0.5, "b": 0.5},
                }
            }
        }

    bad_adapter = LayaDecisionAdapter(
        enabled=True,
        agent_factory=lambda **_: _FakeLayaAgent(bad_choice_handler),
    )
    q = {"domain": ChoiceQuestion(instructions="Pick", criteria={"a": "A", "b": "B"})}
    with pytest.raises(InvalidDecisionOutputError, match="Invalid choice label"):
        await bad_adapter.evaluate("test", q)

    def nan_handler(state, questions, kwargs):
        return {
            "answers": {
                "flag": {"type": "noul", "noul": math.nan},
            }
        }

    nan_adapter = LayaDecisionAdapter(
        enabled=True,
        agent_factory=lambda **_: _FakeLayaAgent(nan_handler),
    )
    with pytest.raises(InvalidDecisionOutputError, match="Non-finite"):
        await nan_adapter.evaluate("test", {"flag": NoulQuestion(instructions="Flag?")})

    def slow_handler(state, questions, kwargs):
        time.sleep(0.35)
        return {"answers": {"flag": {"type": "noul", "noul": 0.5}}}

    slow_adapter = LayaDecisionAdapter(
        enabled=True,
        default_timeout_seconds=0.05,
        agent_factory=lambda **_: _FakeLayaAgent(slow_handler),
    )
    with pytest.raises(DecisionTimeoutError, match="timed out"):
        await slow_adapter.evaluate("test", {"flag": NoulQuestion(instructions="Flag?")})

    def missing_ckpt(**_):
        raise RuntimeError("Checkpoint missing offline")

    down_adapter = LayaDecisionAdapter(enabled=True, agent_factory=missing_ckpt)
    with pytest.raises(DecisionUnavailableError, match="Failed to load"):
        await down_adapter.evaluate("test", q)

    disabled_adapter = LayaDecisionAdapter(enabled=False)
    h = await disabled_adapter.health()
    assert h.status == "disabled"
    with pytest.raises(DecisionUnavailableError, match="disabled"):
        await disabled_adapter.evaluate("test", q)
