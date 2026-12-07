import re

from app.core.decision.schemas import (
    CandidateModelInfo,
    ChoiceQuestion,
    DecisionQuestionSpec,
    NoulQuestion,
    ScoreQuestion,
)
from app.core.router.schemas import IntentCategory

_SECRET_PATTERNS = [
    re.compile(r"\bnira_sk_[A-Za-z0-9_\-]{8,}\b"),
    re.compile(r"\bBearer\s+[A-Za-z0-9._\-]{12,}\b", re.IGNORECASE),
    re.compile(r"\bsk-[A-Za-z0-9]{16,}\b"),
    re.compile(r"(?i)\b(password|contrase[nñ]a|api[_-]?key|secret|token)\s*[:=]\s*\S+"),
]

_SPANISH_MARKERS = re.compile(
    r"[áéíóúñ¿¡]|\b(el|la|los|las|un|una|de|del|que|por|para|con|como|qué|cómo|"
    r"explica|resuelve|investiga|crea|genera|analiza|código|error|hola|buenos)\b",
    re.IGNORECASE,
)
_ENGLISH_MARKERS = re.compile(
    r"\b(the|what|how|why|explain|write|create|build|debug|compare|research|"
    r"please|hello|code|summary|translate)\b",
    re.IGNORECASE,
)

# Domain grouping ensures every Laya choice question stays strictly below 20 options.
DOMAIN_ORDER = [
    "conversation",
    "reasoning",
    "coding",
    "research",
    "multimodal",
    "agent",
    "system",
]

DOMAIN_TO_INTENTS: dict[str, list[IntentCategory]] = {
    "conversation": [
        IntentCategory.GENERAL_CHAT,
        IntentCategory.FACTUAL_QUESTION,
        IntentCategory.EXPLANATION,
        IntentCategory.SUMMARIZATION,
        IntentCategory.TRANSLATION,
    ],
    "reasoning": [
        IntentCategory.MATH_REASONING,
        IntentCategory.LOGICAL_REASONING,
        IntentCategory.SCIENTIFIC_REASONING,
        IntentCategory.COMPLEX_REASONING,
    ],
    "coding": [
        IntentCategory.CODE_GENERATION,
        IntentCategory.CODE_EXPLANATION,
        IntentCategory.CODE_DEBUGGING,
        IntentCategory.CODE_REVIEW,
    ],
    "research": [
        IntentCategory.WEB_RESEARCH,
        IntentCategory.INFORMATION_RETRIEVAL,
        IntentCategory.COMPARATIVE_ANALYSIS,
    ],
    "multimodal": [
        IntentCategory.VISION_ANALYSIS,
        IntentCategory.IMAGE_UNDERSTANDING,
        IntentCategory.AUDIO_TRANSCRIPTION,
        IntentCategory.AUDIO_GENERATION,
        IntentCategory.VIDEO_ANALYSIS,
        IntentCategory.DOCUMENT_ANALYSIS,
        IntentCategory.DOCUMENT_GENERATION,
    ],
    "agent": [
        IntentCategory.MULTI_STEP_AGENT,
        IntentCategory.TOOL_ASSISTED_TASK,
        IntentCategory.PLANNING,
    ],
    "system": [
        IntentCategory.SYSTEM_QUERY,
        IntentCategory.MODEL_QUERY,
    ],
}

INTENT_TO_DOMAIN: dict[IntentCategory, str] = {
    intent: domain for domain, intents in DOMAIN_TO_INTENTS.items() for intent in intents
}

_DOMAIN_CRITERIA: dict[str, dict[str, dict[str, str]]] = {
    "en": {
        "conversation": (
            "greetings, thanks, chitchat, creative ideas, general encyclopedic trivia "
            "(capital, who wrote, what year), explaining concepts, summaries, or translations"
        ),
        "reasoning": (
            "mathematics, integrals, derivatives, equations, matrices, probability, "
            "syllogisms, physics, chemistry, deep analytical reasoning"
        ),
        "coding": (
            "programming, Python, TypeScript, SQL queries, debugging stack traces/errors, "
            "code review, explaining a code snippet"
        ),
        "research": (
            "explicitly asking to search the internet or web now for latest news, live data, "
            "recent releases, or comparing products/technologies"
        ),
        "multimodal": (
            "analyzing or generating images, photos, screenshots, diagrams, audio speech or "
            "transcription, video clips, or reading/creating PDF, DOCX, XLSX, PPTX files"
        ),
        "agent": (
            "multi-step workflow combining web research plus creating a report, "
            "designing a phased roadmap plan, or calling sandbox execution tools"
        ),
        "system": (
            "NIRA platform health, GPU VRAM status, queue metrics, or listing available models"
        ),
    },
    "es": {
        "conversation": (
            "saludos, agradecimientos, charla casual, preguntas de cultura general, "
            "explicar conceptos, resumir textos o traducir idiomas"
        ),
        "reasoning": (
            "matemáticas, ecuaciones, integrales, matrices, deducción lógica, física, "
            "química o razonamiento complejo"
        ),
        "coding": (
            "programación, escribir código o SQL, depurar errores o stack traces, "
            "revisar o explicar código"
        ),
        "research": (
            "buscar explícitamente en internet noticias recientes, datos actuales en la web "
            "o comparar alternativas"
        ),
        "multimodal": (
            "imágenes, fotos, capturas, diagramas, audio voz/transcripción, video, "
            "analizar o generar documentos PDF, DOCX, XLSX, PPTX"
        ),
        "agent": (
            "tareas de varios pasos combinando investigación y reporte, planes por fases "
            "o ejecución de herramientas"
        ),
        "system": (
            "estado del sistema NIRA, GPU VRAM, latencias, colas o modelos disponibles"
        ),
    },
}

_INTENT_CRITERIA: dict[str, dict[str, str]] = {
    "general_chat": (
        "greetings, chitchat, casual conversation without specific factual or coding needs"
    ),
    "factual_question": (
        "direct factual question asking who, when, where, capital, or quick definition"
    ),
    "explanation": "explain a concept, why something happens, or how something works",
    "summarization": "summarize, condense, or give a TL;DR of provided text",
    "translation": "translate text from one language to another",
    "math_reasoning": (
        "solve equations, integrals, derivatives, probability, algebra, or numerical proofs"
    ),
    "logical_reasoning": "syllogisms, logic puzzles, deductive or formal logical inference",
    "scientific_reasoning": (
        "physics, chemistry, biology, transforms, thermodynamics, or computational complexity"
    ),
    "complex_reasoning": "open-ended multi-constraint trade-off or deep analytical reasoning",
    "code_generation": "write, create, or implement functions, classes, APIs, SQL, or scripts",
    "code_explanation": "explain what a piece of code, algorithm, or regex does",
    "code_debugging": "fix a bug, traceback, syntax/runtime exception, or failing snippet",
    "code_review": "review, audit, refactor, or optimize existing code",
    "web_research": (
        "search the web, find latest news, current events, online docs, or live benchmarks"
    ),
    "information_retrieval": "look up specific reference data or retrieve structured information",
    "comparative_analysis": "compare options, pros and cons, vs, or evaluate alternatives",
    "vision_analysis": "inspect an attached photo, screenshot, or image, OCR",
    "image_understanding": "interpret charts, diagrams, or visual architecture figures",
    "audio_transcription": "transcribe speech, audio recordings, podcasts, or voice notes to text",
    "audio_generation": "synthesize speech or generate audio (text-to-speech)",
    "video_analysis": "analyze, summarize, or extract scenes/audio from video files",
    "document_analysis": (
        "read, summarize, or extract data from PDF, DOCX, XLSX, PPTX, or contracts"
    ),
    "document_generation": "generate or export downloadable PDF, DOCX, XLSX, PPTX, or CSV reports",
    "multi_step_agent": (
        "multi-step research + synthesis + report creation or workflow coordination"
    ),
    "tool_assisted_task": "explicitly invoke tools or execute code to accomplish a task",
    "planning": "design a project roadmap, action plan, or phased engineering strategy",
    "system_query": "query GPU, VRAM, latency, logs, queues, or system health",
    "model_query": "query which AI models are registered or available in NIRA SPACE",
    "unsupported_request": "impossible, unsafe, or non-executable request",
}


def sanitize_decision_text(text: str, *, max_chars: int = 4000) -> str:
    """Strip credentials/secrets and bound text length before sending to Decision Engine."""
    cleaned = text.strip()
    for pat in _SECRET_PATTERNS:
        cleaned = pat.sub("[REDACTED]", cleaned)
    if len(cleaned) > max_chars:
        cleaned = cleaned[:max_chars]
    return cleaned


def detect_input_language(text: str) -> str:
    es_hits = len(_SPANISH_MARKERS.findall(text))
    en_hits = len(_ENGLISH_MARKERS.findall(text))
    if es_hits >= en_hits and es_hits > 0:
        return "es"
    if en_hits > es_hits and en_hits > 0:
        return "en"
    return "es"


def build_stage1_questions(
    *,
    criteria_lang: str = "en",
) -> dict[str, DecisionQuestionSpec]:
    """Single forward-pass questions covering domain (<20 opts), score, and 5 noul flags."""
    lang_key = "es" if criteria_lang == "es" else "en"
    domain_criteria = _DOMAIN_CRITERIA[lang_key]
    if lang_key == "es":
        complexity_levels = ["trivial", "baja", "media", "alta", "muy alta"]
        ambiguity_levels = ["clara", "moderada", "alta"]
        instr = {
            "domain": "Clasifica el dominio principal de la solicitud del usuario en NIRA SPACE.",
            "complexity": "Evalúa la complejidad técnica de la tarea de trivial a muy alta.",
            "ambiguity": "¿Qué tan ambigua o incompleta es la solicitud del usuario?",
            "requires_web": (
                "¿La solicitud requiere buscar información actualizada o externa en internet?"
            ),
            "requires_tools": (
                "¿La solicitud requiere ejecutar herramientas externas o sandbox?"
            ),
            "requires_document_generation": (
                "¿El usuario pide generar o exportar un archivo (PDF, DOCX, XLSX, PPTX, CSV)?"
            ),
            "requires_multimodal": (
                "¿La solicitud involucra imágenes, audio, video o documentos adjuntos?"
            ),
            "requires_prime": (
                "¿La tarea requiere coordinación autónoma multi-paso con NIRA Prime?"
            ),
        }
    else:
        complexity_levels = ["trivial", "low", "medium", "high", "very high"]
        ambiguity_levels = ["clear", "moderate", "high"]
        instr = {
            "domain": "Classify the primary domain of the user request in NIRA SPACE.",
            "complexity": "Rate the technical complexity of the task from trivial to very high.",
            "ambiguity": "How ambiguous or underspecified is the user request?",
            "requires_web": (
                "Does this request require live web research or current online information?"
            ),
            "requires_tools": "Does this request require invoking external tools or execution?",
            "requires_document_generation": (
                "Does the user ask to generate a downloadable file (PDF, DOCX, XLSX, PPTX, CSV)?"
            ),
            "requires_multimodal": (
                "Does this request involve images, audio, video, or binary documents?"
            ),
            "requires_prime": (
                "Does this task require multi-step autonomous orchestration via NIRA Prime?"
            ),
        }

    return {
        "domain": ChoiceQuestion(instructions=instr["domain"], criteria=domain_criteria),
        "complexity": ScoreQuestion(instructions=instr["complexity"], criteria=complexity_levels),
        "ambiguity": ScoreQuestion(instructions=instr["ambiguity"], criteria=ambiguity_levels),
        "requires_web": NoulQuestion(instructions=instr["requires_web"]),
        "requires_tools": NoulQuestion(instructions=instr["requires_tools"]),
        "requires_document_generation": NoulQuestion(
            instructions=instr["requires_document_generation"]
        ),
        "requires_multimodal": NoulQuestion(instructions=instr["requires_multimodal"]),
        "requires_prime": NoulQuestion(instructions=instr["requires_prime"]),
    }


def build_stage2_questions(
    *,
    domain: str,
    candidates: list[CandidateModelInfo] | None = None,
) -> dict[str, DecisionQuestionSpec]:
    """Refine fine-grained intent within winning domain (max 7 options) and optional model."""
    questions: dict[str, DecisionQuestionSpec] = {}
    intents = DOMAIN_TO_INTENTS.get(domain, DOMAIN_TO_INTENTS["conversation"])
    if len(intents) >= 2:
        criteria = {it.value: _INTENT_CRITERIA[it.value] for it in intents}
        questions["intent"] = ChoiceQuestion(
            instructions=f"Select the exact intent within the '{domain}' domain.",
            criteria=criteria,
        )

    if candidates and 2 <= len(candidates) < 20:
        model_criteria = {
            c.model_id: (
                f"{c.name} ({c.runtime_model_id}): caps={','.join(c.capabilities)}, "
                f"vram={c.estimated_vram_gb}GB"
            )
            for c in candidates
        }
        questions["candidate_model"] = ChoiceQuestion(
            instructions="Which eligible registered model best fits the request requirements?",
            criteria=model_criteria,
        )
    return questions
