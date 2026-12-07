import pytest

from app.core.router.classifier import DeterministicClassifier
from app.core.router.context import ConversationContextAnalyzer
from app.core.router.schemas import ConversationContextSummary, IntentCategory


@pytest.mark.parametrize(
    ("prompt", "expected_intent"),
    [
        ("Hola, ¿cómo estás?", IntentCategory.GENERAL_CHAT),
        ("Explícame qué es una API", IntentCategory.EXPLANATION),
        ("Resuelve esta integral", IntentCategory.MATH_REASONING),
        ("Escribe una función en Python", IntentCategory.CODE_GENERATION),
        ("Encuentra información sobre modelos de IA", IntentCategory.WEB_RESEARCH),
        ("Analiza esta imagen", IntentCategory.VISION_ANALYSIS),
        ("Transcribe este audio", IntentCategory.AUDIO_TRANSCRIPTION),
        ("Resume este PDF", IntentCategory.DOCUMENT_ANALYSIS),
        ("Genera un informe PDF", IntentCategory.DOCUMENT_GENERATION),
        ("Compara estos tres productos", IntentCategory.COMPARATIVE_ANALYSIS),
        ("Investiga y prepara un informe completo", IntentCategory.MULTI_STEP_AGENT),
    ],
)
def test_deterministic_classifier_required_scenarios(
    prompt: str, expected_intent: IntentCategory
) -> None:
    clf = DeterministicClassifier()
    analysis = clf.classify(
        message=prompt,
        messages=[],
        attachments=[],
        stream=False,
        tools=None,
        response_format=None,
        context_summary=ConversationContextSummary(),
    )
    assert analysis.intent == expected_intent
    assert analysis.classification_method == "deterministic"


def test_task_analysis_complexity_and_capabilities_examples() -> None:
    clf = DeterministicClassifier()
    ctx = ConversationContextSummary()

    low = clf.classify(
        message="Hola, ¿cómo estás?",
        messages=[],
        attachments=[],
        stream=False,
        tools=None,
        response_format=None,
        context_summary=ctx,
    )
    assert low.complexity == "low"
    assert low.modality == ["text"]

    z = clf.classify(
        message="Explícame cómo funciona una transformada Z.",
        messages=[],
        attachments=[],
        stream=False,
        tools=None,
        response_format=None,
        context_summary=ctx,
    )
    assert z.intent == IntentCategory.SCIENTIFIC_REASONING
    assert z.complexity == "medium"
    assert z.requires_reasoning is True
    assert "reasoning" in z.preferred_capabilities

    multi = clf.classify(
        message=(
            "Compara tres modelos de lenguaje, investiga sus benchmarks y genera un documento."
        ),
        messages=[],
        attachments=[],
        stream=False,
        tools=None,
        response_format=None,
        context_summary=ctx,
    )
    assert multi.intent == IntentCategory.MULTI_STEP_AGENT
    assert multi.complexity == "high"
    assert multi.requires_web is True
    assert multi.requires_tools is True
    assert "web_research" in multi.required_capabilities
    assert "document_generation" in multi.required_capabilities


def test_conversation_continuation_topic_shift_and_ambiguous() -> None:
    clf = DeterministicClassifier()
    ctx_analyzer = ConversationContextAnalyzer()

    # Continuation: Ryzen comparison follow-up
    ctx_follow = ctx_analyzer.analyze(
        current_message="¿Y cómo se compara con el 7945HX?",
        prior_turns=[("user", "Háblame del Ryzen 9 8945HX")],
        prior_intent_infer_fn=clf.infer_basic_intent,
    )
    assert ctx_follow.is_follow_up is True
    assert ctx_follow.topic_shifted is False
    a_follow = clf.classify(
        message="¿Y cómo se compara con el 7945HX?",
        messages=[],
        attachments=[],
        stream=False,
        tools=None,
        response_format=None,
        context_summary=ctx_follow,
    )
    assert a_follow.intent == IntentCategory.COMPARATIVE_ANALYSIS

    # Explicit topic shift drops prior code/comparison context
    ctx_shift = ctx_analyzer.analyze(
        current_message="Cambiando de tema, ¿qué es la fotosíntesis?",
        prior_turns=[("user", "Escribe una función en Python")],
        prior_intent_infer_fn=clf.infer_basic_intent,
    )
    assert ctx_shift.topic_shifted is True
    assert ctx_shift.is_follow_up is False
    assert ctx_shift.inherited_intent is None

    # Insufficient context / short ambiguous prompt flagged ambiguous=True
    a_ambig = clf.classify(
        message="ayuda con esto",
        messages=[],
        attachments=[],
        stream=False,
        tools=None,
        response_format=None,
        context_summary=ConversationContextSummary(),
    )
    assert a_ambig.ambiguous is True
