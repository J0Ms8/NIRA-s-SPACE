import json
import logging
import re
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.registry.service import ModelRegistryService
from app.core.router.context import ConversationContextAnalyzer, extract_text
from app.core.router.schemas import (
    ComplexityLevel,
    ConversationContextSummary,
    IntentCategory,
    LLMClassificationOutput,
    TaskAnalysis,
)
from app.gateway.auth.dependencies import AuthActor
from app.inference.factory import AdapterManager
from app.inference.schemas import ChatMessage, GenerationRequest, ModelCapabilities

logger = logging.getLogger("nira.router.classifier")

_GREETING_ONLY_RE = re.compile(
    r"^\s*(hola|buenos?\s+d[ií]as|buenas\s+(tardes|noches)|hey|hi|hello|qu[eé]\s+tal|"
    r"c[oó]mo\s+est[aá]s|gracias|thanks|ok|vale)"
    r"([,!?.¡¿\s]*(c[oó]mo\s+est[aá]s|qu[eé]\s+tal|how\s+are\s+you))?\W*$",
    re.IGNORECASE,
)

_IMAGE_EXT_RE = re.compile(r"\.(png|jpe?g|webp|gif|bmp)\b", re.IGNORECASE)
_AUDIO_EXT_RE = re.compile(r"\.(wav|mp3|m4a|ogg|flac)\b", re.IGNORECASE)
_VIDEO_EXT_RE = re.compile(r"\.(mp4|mov|mkv|avi|webm)\b", re.IGNORECASE)
_DOC_EXT_RE = re.compile(r"\.(pdf|docx?|xlsx?|pptx?|csv|txt)\b", re.IGNORECASE)

_CODE_GEN_RE = re.compile(
    r"\b(escribe|crea|genera|implementa|programa|haz|write|create|implement|build|generate)\b"
    r".*\b(c[oó]digo|funci[oó]n|clase|script|m[oó]dulo|api|endpoint|sql|query|python|typescript|"
    r"javascript|rust|go|java|html|css|bash|regex|function|class|method)\b|"
    r"\b(python|typescript|javascript|sql|bash)\s+(function|script|code|c[oó]digo)\b",
    re.IGNORECASE,
)
_CODE_DEBUG_RE = re.compile(
    r"\b(error|bug|falla|traceback|exception|excepci[oó]n|depura|debug|fix|arregla|corrige)\b"
    r".*\b(c[oó]digo|code|python|js|ts|funci[oó]n|script|programa|stack|line|l[ií]nea)\b|"
    r"\b(traceback|syntaxerror|typeerror|keyerror|valueerror|nullpointer)\b",
    re.IGNORECASE,
)
_CODE_REVIEW_RE = re.compile(
    r"\b(revisa|review|audita|refactoriza|refactor|optimiza|code\s+review)\b"
    r".*\b(c[oó]digo|code|pr|pull\s+request|funci[oó]n|clase|implementaci[oó]n)\b",
    re.IGNORECASE,
)
_CODE_EXPLAIN_RE = re.compile(
    r"\b(expl[ií]came|explica|explain|qu[eé]\s+hace|what\s+does)\b"
    r".*\b(c[oó]digo|code|script|funci[oó]n|snippet|algoritmo|regex|clase)\b",
    re.IGNORECASE,
)

_VISION_RE = re.compile(
    r"\b(imagen|foto|fotograf[ií]a|captura|screenshot|diagrama|gr[aá]fica|picture|photo|image|"
    r"ocr)\b",
    re.IGNORECASE,
)
_AUDIO_TRANSCRIBE_RE = re.compile(
    r"\b(transcribe|transcribir|transcripci[oó]n|speech[- ]to[- ]text|stt|voz\s+a\s+texto)\b|"
    r"\b(audio|grabaci[oó]n|nota\s+de\s+voz|podcast)\b.*\b(transcribe|texto|resume|analiza)\b",
    re.IGNORECASE,
)
_AUDIO_GEN_RE = re.compile(
    r"\b(genera\s+(un\s+)?audio|text[- ]to[- ]speech|tts|lee\s+(esto\s+)?en\s+voz\s+alta|"
    r"sintetiza\s+voz|generate\s+audio|speak\s+this)\b",
    re.IGNORECASE,
)
_VIDEO_RE = re.compile(
    r"\b(video|v[ií]deo|clip|pel[ií]cula|metraje|fotogramas)\b"
    r".*\b(analiza|resume|extrae|describe|transcribe|analyze|summarize)\b|"
    r"\b(analiza|resume)\s+(este|el)\s+v[ií]deo\b",
    re.IGNORECASE,
)
_DOC_GEN_RE = re.compile(
    r"\b(genera|crea|exporta|prepara|elabora|generate|create|export|build)\b"
    r".*\b(informe|reporte|documento|presentaci[oó]n|hoja\s+de\s+c[aá]lculo|"
    r"pdf|docx|xlsx|pptx|csv|slides|deck|spreadsheet)\b",
    re.IGNORECASE,
)
_DOC_ANALYZE_RE = re.compile(
    r"\b(resume|analiza|extrae|lee|revisa|summarize|analyze|extract|read)\b"
    r".*\b(pdf|docx|xlsx|pptx|csv|documento|archivo|contrato|manual|cap[ií]tulos)\b",
    re.IGNORECASE,
)

_WEB_RE = re.compile(
    r"\b(busca|buscar|investiga|investigar|encuentra\s+informaci[oó]n|en\s+internet|"
    r"en\s+la\s+web|noticias|recientes|[uú]ltimas\s+novedades|hoy|actualidad|"
    r"search\s+(the\s+)?web|look\s+up|latest\s+news|online|benchmarks)\b",
    re.IGNORECASE,
)
_MULTI_STEP_RE = re.compile(
    r"\b(paso\s+a\s+paso|investiga\s+y|compara\s+.*\s+y\s+(genera|crea|prepara)|"
    r"multi[- ]step|workflow|orquesta|coordina|research\s+and\s+(write|create|generate))\b",
    re.IGNORECASE,
)
_PLANNING_RE = re.compile(
    r"\b(planifica|dise[nñ]a\s+un\s+plan|roadmap|hoja\s+de\s+ruta|plan\s+de\s+acci[oó]n|"
    r"create\s+a\s+plan)\b",
    re.IGNORECASE,
)
_TOOL_ASSISTED_RE = re.compile(
    r"\b(usa\s+(la\s+)?herramienta|ejecuta\s+(el\s+)?c[oó]digo|run\s+code|call\s+tool)\b",
    re.IGNORECASE,
)

_MATH_RE = re.compile(
    r"\b(resuelve|calcula|demuestra|integral|derivada|ecuaci[oó]n|matriz|probabilidad|"
    r"teorema|l[ií]mite|algebra|solve|integral|derivative|equation|calculate|math)\b",
    re.IGNORECASE,
)
_SCIENTIFIC_RE = re.compile(
    r"\b(transformada\s+(z|de\s+fourier|de\s+laplace)|f[ií]sica|qu[ií]mica|biolog[ií]a|"
    r"termodin[aá]mica|cu[aá]ntic[ao]|algoritmo|complejidad\s+computacional|fourier|"
    r"quantum|physics|chemistry|scientific)\b",
    re.IGNORECASE,
)
_LOGICAL_RE = re.compile(
    r"\b(silogismo|deducci[oó]n|l[oó]gica|paradoja|acertijo|logic\s+puzzle|deduce|infer)\b",
    re.IGNORECASE,
)
_COMPARE_RE = re.compile(
    r"\b(compara|comparaci[oó]n|diferencias?\s+entre|ventajas\s+y\s+desventajas|vs\.?|"
    r"versus|compare|comparison|which\s+is\s+better|c[oó]mo\s+se\s+compara)\b",
    re.IGNORECASE,
)

_TRANSLATE_RE = re.compile(
    r"\b(traduce|traducir|traducci[oó]n|translate|translation)\b", re.IGNORECASE
)
_SUMMARIZE_RE = re.compile(
    r"\b(resume|resumen|sintetiza|summarize|summary|tldr)\b", re.IGNORECASE
)
_EXPLAIN_RE = re.compile(
    r"\b(expl[ií]came|explica|qu[eé]\s+es|c[oó]mo\s+funciona|por\s+qu[eé]|explain|"
    r"what\s+is|how\s+does)\b",
    re.IGNORECASE,
)
_SYSTEM_QUERY_RE = re.compile(
    r"\b(estado\s+del\s+sistema|system\s+health|gpu|vram|latencia|logs|colas|queues)\b",
    re.IGNORECASE,
)
_MODEL_QUERY_RE = re.compile(
    r"\b(qu[eé]\s+modelos|modelos\s+disponibles|model\s+registry|qu[eé]\s+modelo\s+eres|"
    r"list\s+models)\b",
    re.IGNORECASE,
)
_FACTUAL_RE = re.compile(
    r"\b(qui[eé]n|cu[aá]ndo|d[oó]nde|cu[aá]nt[oa]s?|capital\s+de|who\s+is|when\s+did|"
    r"where\s+is|define)\b",
    re.IGNORECASE,
)


def _has_image_blocks(messages: list[ChatMessage]) -> bool:
    for msg in messages:
        if isinstance(msg.content, list):
            for block in msg.content:
                if isinstance(block, dict) and block.get("type") in (
                    "image_url",
                    "image_base64",
                ):
                    return True
    return False


def _detect_attachment_modalities(attachments: list[dict[str, Any]]) -> set[str]:
    mods: set[str] = set()
    for att in attachments:
        mime = str(att.get("mime_type") or "").lower()
        name = str(att.get("filename") or att.get("name") or "")
        kind = str(att.get("kind") or "").lower()
        if mime.startswith("image/") or kind == "image" or _IMAGE_EXT_RE.search(name):
            mods.add("image")
        elif mime.startswith("audio/") or kind == "audio" or _AUDIO_EXT_RE.search(name):
            mods.add("audio")
        elif mime.startswith("video/") or kind == "video" or _VIDEO_EXT_RE.search(name):
            mods.add("video")
        elif (
            "pdf" in mime
            or "document" in mime
            or "spreadsheet" in mime
            or "presentation" in mime
            or kind == "document"
            or _DOC_EXT_RE.search(name)
        ):
            mods.add("document")
    return mods


class DeterministicClassifier:
    """Fast, reproducible rule-based classifier producing TaskAnalysis without LLM calls."""

    def infer_basic_intent(self, text: str) -> IntentCategory:
        msg = text.strip()
        if _COMPARE_RE.search(msg):
            return IntentCategory.COMPARATIVE_ANALYSIS
        if _CODE_DEBUG_RE.search(msg):
            return IntentCategory.CODE_DEBUGGING
        if _CODE_GEN_RE.search(msg):
            return IntentCategory.CODE_GENERATION
        if _MATH_RE.search(msg):
            return IntentCategory.MATH_REASONING
        if _SCIENTIFIC_RE.search(msg):
            return IntentCategory.SCIENTIFIC_REASONING
        if _WEB_RE.search(msg):
            return IntentCategory.WEB_RESEARCH
        if _EXPLAIN_RE.search(msg):
            return IntentCategory.EXPLANATION
        if _FACTUAL_RE.search(msg):
            return IntentCategory.FACTUAL_QUESTION
        return IntentCategory.GENERAL_CHAT

    def classify(
        self,
        *,
        message: str,
        messages: list[ChatMessage],
        attachments: list[dict[str, Any]],
        stream: bool,
        tools: list[dict[str, Any]] | None,
        response_format: dict[str, Any] | str | None,
        context_summary: ConversationContextSummary,
    ) -> TaskAnalysis:
        msg = message.strip()
        att_mods = _detect_attachment_modalities(attachments)
        has_img = _has_image_blocks(messages) or "image" in att_mods

        required_caps: list[str] = ["chat"]
        preferred_caps: list[str] = []
        if stream:
            required_caps.append("streaming")
        if tools:
            required_caps.append("tool_calling")
        if response_format is not None:
            required_caps.append("json_mode")

        intent = IntentCategory.GENERAL_CHAT
        task_type = "conversation"
        modality: list[str] = ["text"]
        complexity: ComplexityLevel = "low"
        requires_tools = bool(tools)
        requires_web = False
        requires_reasoning = False
        difficulty = "trivial"
        ambiguous = False
        reason = "Matched deterministic rules"

        # 1. Explicit multimodal attachments or explicit multimodal intents
        if has_img or _VISION_RE.search(msg):
            intent = (
                IntentCategory.IMAGE_UNDERSTANDING
                if "diagrama" in msg.lower() or "diagram" in msg.lower()
                else IntentCategory.VISION_ANALYSIS
            )
            task_type = "vision"
            modality = ["text", "image"]
            complexity = "medium"
            difficulty = "moderate"
            required_caps.append("vision")
            reason = "Visual input or image analysis request detected"

        elif "video" in att_mods or _VIDEO_RE.search(msg):
            intent = IntentCategory.VIDEO_ANALYSIS
            task_type = "video"
            modality = ["video"]
            complexity = "high"
            difficulty = "complex"
            required_caps.append("video_analysis")
            reason = "Video analysis request detected"

        elif "audio" in att_mods or _AUDIO_TRANSCRIBE_RE.search(msg):
            intent = IntentCategory.AUDIO_TRANSCRIPTION
            task_type = "audio_stt"
            modality = ["audio"]
            complexity = "medium"
            difficulty = "moderate"
            required_caps.append("audio_transcription")
            reason = "Audio transcription request detected"

        elif _AUDIO_GEN_RE.search(msg):
            intent = IntentCategory.AUDIO_GENERATION
            task_type = "audio_tts"
            modality = ["text", "audio"]
            complexity = "medium"
            difficulty = "moderate"
            required_caps.append("audio_generation")
            reason = "Audio synthesis/TTS request detected"

        elif _DOC_GEN_RE.search(msg) and (_MULTI_STEP_RE.search(msg) or _WEB_RE.search(msg)):
            intent = IntentCategory.MULTI_STEP_AGENT
            task_type = "agent_orchestration"
            modality = ["text"]
            complexity = "high"
            difficulty = "complex"
            requires_web = True
            requires_tools = True
            requires_reasoning = True
            required_caps.extend(["web_research", "document_generation"])
            preferred_caps.extend(["agent", "tool_calling", "reasoning"])
            reason = "Multi-step web research and document generation request detected"

        elif _DOC_GEN_RE.search(msg):
            intent = IntentCategory.DOCUMENT_GENERATION
            task_type = "document_factory"
            modality = ["text"]
            complexity = "medium"
            difficulty = "moderate"
            required_caps.append("document_generation")
            reason = "Downloadable document generation request detected"

        elif "document" in att_mods or _DOC_ANALYZE_RE.search(msg):
            intent = IntentCategory.DOCUMENT_ANALYSIS
            task_type = "document_processing"
            modality = ["document"]
            complexity = "medium"
            difficulty = "moderate"
            required_caps.append("document_analysis")
            reason = "Document parsing/summarization request detected"

        # 2. Agent / web research
        elif _MULTI_STEP_RE.search(msg):
            intent = IntentCategory.MULTI_STEP_AGENT
            task_type = "agent_orchestration"
            complexity = "high"
            difficulty = "complex"
            requires_tools = True
            requires_reasoning = True
            requires_web = bool(_WEB_RE.search(msg))
            if requires_web:
                required_caps.append("web_research")
            required_caps.append("tool_calling")
            preferred_caps.extend(["agent", "reasoning"])
            reason = "Multi-step coordinated task detected"

        elif _WEB_RE.search(msg):
            intent = IntentCategory.WEB_RESEARCH
            task_type = "web_search"
            complexity = "medium"
            difficulty = "moderate"
            requires_web = True
            requires_tools = True
            required_caps.append("web_research")
            preferred_caps.extend(["tool_calling", "agent"])
            reason = "External web information retrieval request detected"

        elif _TOOL_ASSISTED_RE.search(msg):
            intent = IntentCategory.TOOL_ASSISTED_TASK
            task_type = "tool_execution"
            complexity = "high"
            difficulty = "complex"
            requires_tools = True
            required_caps.append("tool_calling")
            preferred_caps.append("agent")
            reason = "Tool-assisted execution requested"

        elif _PLANNING_RE.search(msg):
            intent = IntentCategory.PLANNING
            task_type = "planning"
            complexity = "high"
            difficulty = "complex"
            requires_reasoning = True
            preferred_caps.extend(["reasoning", "agent"])
            reason = "Structured planning task detected"

        # 3. Programming
        elif _CODE_DEBUG_RE.search(msg):
            intent = IntentCategory.CODE_DEBUGGING
            task_type = "coding"
            complexity = "medium"
            difficulty = "moderate"
            requires_reasoning = True
            preferred_caps.extend(["code", "reasoning"])
            reason = "Code debugging / error analysis request detected"

        elif _CODE_REVIEW_RE.search(msg):
            intent = IntentCategory.CODE_REVIEW
            task_type = "coding"
            complexity = "medium"
            difficulty = "moderate"
            requires_reasoning = True
            preferred_caps.extend(["code", "reasoning"])
            reason = "Code review / refactoring request detected"

        elif _CODE_EXPLAIN_RE.search(msg):
            intent = IntentCategory.CODE_EXPLANATION
            task_type = "coding"
            complexity = "medium"
            difficulty = "moderate"
            preferred_caps.append("code")
            reason = "Code explanation request detected"

        elif _CODE_GEN_RE.search(msg):
            intent = IntentCategory.CODE_GENERATION
            task_type = "coding"
            complexity = "medium"
            difficulty = "moderate"
            preferred_caps.append("code")
            reason = "Code generation request detected"

        # 4. Reasoning
        elif _MATH_RE.search(msg):
            intent = IntentCategory.MATH_REASONING
            task_type = "reasoning"
            complexity = "high" if len(msg) > 120 else "medium"
            difficulty = "complex" if complexity == "high" else "moderate"
            requires_reasoning = True
            preferred_caps.append("reasoning")
            reason = "Mathematical reasoning request detected"

        elif _SCIENTIFIC_RE.search(msg):
            intent = IntentCategory.SCIENTIFIC_REASONING
            task_type = "reasoning"
            complexity = "medium"
            difficulty = "moderate"
            requires_reasoning = True
            preferred_caps.append("reasoning")
            reason = "Scientific/technical reasoning request detected"

        elif _LOGICAL_RE.search(msg):
            intent = IntentCategory.LOGICAL_REASONING
            task_type = "reasoning"
            complexity = "medium"
            difficulty = "moderate"
            requires_reasoning = True
            preferred_caps.append("reasoning")
            reason = "Logical deduction request detected"

        # 5. Comparative & knowledge tasks
        elif _COMPARE_RE.search(msg):
            intent = IntentCategory.COMPARATIVE_ANALYSIS
            task_type = "analysis"
            complexity = "medium"
            difficulty = "moderate"
            requires_reasoning = True
            preferred_caps.append("reasoning")
            reason = "Comparative analysis request detected"

        elif _TRANSLATE_RE.search(msg):
            intent = IntentCategory.TRANSLATION
            task_type = "translation"
            complexity = "low"
            difficulty = "simple"
            reason = "Translation request detected"

        elif _SUMMARIZE_RE.search(msg):
            intent = IntentCategory.SUMMARIZATION
            task_type = "summarization"
            complexity = "low" if len(msg) < 400 else "medium"
            difficulty = "simple" if complexity == "low" else "moderate"
            reason = "Text summarization request detected"

        elif _SYSTEM_QUERY_RE.search(msg):
            intent = IntentCategory.SYSTEM_QUERY
            task_type = "administration"
            complexity = "low"
            difficulty = "simple"
            reason = "System status/observability query detected"

        elif _MODEL_QUERY_RE.search(msg):
            intent = IntentCategory.MODEL_QUERY
            task_type = "administration"
            complexity = "low"
            difficulty = "simple"
            reason = "Model registry query detected"

        elif _EXPLAIN_RE.search(msg):
            intent = IntentCategory.EXPLANATION
            task_type = "knowledge"
            complexity = "low" if len(msg.split()) <= 12 else "medium"
            difficulty = "simple" if complexity == "low" else "moderate"
            reason = "Conceptual explanation request detected"

        elif _FACTUAL_RE.search(msg):
            intent = IntentCategory.FACTUAL_QUESTION
            task_type = "knowledge"
            complexity = "low"
            difficulty = "simple"
            reason = "Direct factual question detected"

        elif _GREETING_ONLY_RE.match(msg):
            intent = IntentCategory.GENERAL_CHAT
            task_type = "conversation"
            complexity = "low"
            difficulty = "trivial"
            reason = "Simple greeting or conversational turn"

        else:
            # Follow-up continuation check
            if context_summary.is_follow_up and context_summary.inherited_intent is not None:
                intent = context_summary.inherited_intent
                task_type = "follow_up"
                complexity = "medium"
                difficulty = "moderate"
                reason = context_summary.context_note
            elif len(msg.split()) <= 4 or "?" not in msg and len(msg.split()) >= 5:
                ambiguous = True
                intent = IntentCategory.GENERAL_CHAT
                task_type = "ambiguous"
                complexity = "medium"
                difficulty = "moderate"
                reason = "Ambiguous request eligible for lightweight LLM classification"
            else:
                intent = IntentCategory.GENERAL_CHAT
                task_type = "conversation"
                complexity = "low"
                difficulty = "simple"
                reason = "General conversational request"

        # Deduplicate preserving order
        req_dedup = list(dict.fromkeys(required_caps))
        pref_dedup = [c for c in dict.fromkeys(preferred_caps) if c not in req_dedup]

        return TaskAnalysis(
            intent=intent,
            task_type=task_type,
            modality=modality,
            complexity=complexity,
            required_capabilities=req_dedup,
            preferred_capabilities=pref_dedup,
            requires_tools=requires_tools,
            requires_web=requires_web,
            requires_reasoning=requires_reasoning,
            requires_streaming=stream,
            estimated_task_difficulty=difficulty,
            classification_method="deterministic",
            classification_confidence=None,
            ambiguous=ambiguous,
            reasoning_summary=reason,
            context_summary=context_summary,
        )


_CLASSIFIER_SYSTEM_PROMPT = (
    "You are an intent classifier for NIRA SPACE. "
    "Return ONLY valid JSON with keys: "
    '"intent", "task_type", "complexity", "requires_tools", "requires_web", '
    '"requires_reasoning", "reasoning_summary". '
    "Allowed intent values: general_chat, factual_question, explanation, summarization, "
    "translation, math_reasoning, logical_reasoning, scientific_reasoning, complex_reasoning, "
    "code_generation, code_explanation, code_debugging, code_review, web_research, "
    "information_retrieval, comparative_analysis, planning, multi_step_agent, "
    "tool_assisted_task. Allowed complexity values: low, medium, high."
)


def _strip_json_fences(raw: str) -> str:
    txt = raw.strip()
    if txt.startswith("```"):
        lines = txt.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        txt = "\n".join(lines).strip()
    return txt


class LLMClassifier:
    """Optional lightweight LLM fallback classifier used ONLY for ambiguous prompts."""

    def __init__(self, registry: ModelRegistryService, adapter_manager: AdapterManager) -> None:
        self.registry = registry
        self.adapter_manager = adapter_manager

    async def refine(
        self,
        db: AsyncSession,
        *,
        message: str,
        baseline: TaskAnalysis,
        timeout_seconds: float = 5.0,
    ) -> TaskAnalysis:
        # Pick the lightest healthy, enabled chat model dynamically from Model Registry
        candidates = await self.registry.list_models(db, routable_only=True)
        chat_candidates = [
            m
            for m in candidates
            if ModelCapabilities.from_list(list(m.capabilities or [])).chat
            and "text" in (m.modalities or {}).get("input", [])
        ]
        if not chat_candidates:
            updated = baseline.model_copy(deep=True)
            updated.classification_method = "hybrid_fallback"
            updated.reasoning_summary = (
                f"{baseline.reasoning_summary}; no healthy chat model for LLM refinement"
            )
            return updated

        classifier_model = min(
            chat_candidates, key=lambda m: (m.estimated_vram_gb, -m.priority)
        )
        adapter = self.adapter_manager.get_adapter(
            classifier_model.runtime, classifier_model.endpoint
        )
        req = GenerationRequest(
            model=classifier_model.runtime_model_id,
            messages=[
                ChatMessage(role="system", content=_CLASSIFIER_SYSTEM_PROMPT),
                ChatMessage(role="user", content=f"Classify this request:\n{message[:1500]}"),
            ],
            temperature=0.0,
            max_tokens=160,
            response_format="json",
            timeout_seconds=timeout_seconds,
        )
        try:
            resp = await adapter.chat(req)
            parsed = LLMClassificationOutput.model_validate(
                json.loads(_strip_json_fences(resp.content))
            )
        except Exception as exc:
            logger.warning("LLM classifier fallback triggered: %s", exc)
            updated = baseline.model_copy(deep=True)
            updated.classification_method = "hybrid_fallback"
            updated.reasoning_summary = (
                f"{baseline.reasoning_summary}; LLM classifier fallback ({type(exc).__name__})"
            )
            return updated

        preferred = list(baseline.preferred_capabilities)
        if parsed.intent.value.startswith("code_") and "code" not in preferred:
            preferred.append("code")
        if parsed.requires_reasoning and "reasoning" not in preferred:
            preferred.append("reasoning")

        return TaskAnalysis(
            intent=parsed.intent,
            task_type=parsed.task_type,
            modality=baseline.modality,
            complexity=parsed.complexity,
            required_capabilities=baseline.required_capabilities,
            preferred_capabilities=[
                c for c in dict.fromkeys(preferred) if c not in baseline.required_capabilities
            ],
            requires_tools=baseline.requires_tools or parsed.requires_tools,
            requires_web=baseline.requires_web or parsed.requires_web,
            requires_reasoning=baseline.requires_reasoning or parsed.requires_reasoning,
            requires_streaming=baseline.requires_streaming,
            estimated_task_difficulty=(
                "complex"
                if parsed.complexity == "high"
                else ("moderate" if parsed.complexity == "medium" else "simple")
            ),
            classification_method="llm_assisted",
            classification_confidence=None,
            ambiguous=False,
            reasoning_summary=parsed.reasoning_summary or "Refined by lightweight LLM classifier",
            context_summary=baseline.context_summary,
        )


class HybridClassifier:
    """Combines DeterministicClassifier + ContextAnalyzer + optional LLMClassifier."""

    def __init__(
        self,
        registry: ModelRegistryService,
        adapter_manager: AdapterManager,
    ) -> None:
        self.context_analyzer = ConversationContextAnalyzer()
        self.deterministic = DeterministicClassifier()
        self.llm = LLMClassifier(registry, adapter_manager)

    async def classify(
        self,
        db: AsyncSession | None,
        *,
        actor: AuthActor | None,
        message: str,
        messages: list[ChatMessage],
        conversation_id: Any | None,
        attachments: list[dict[str, Any]],
        stream: bool,
        tools: list[dict[str, Any]] | None,
        response_format: dict[str, Any] | str | None,
        use_llm_classifier: bool = True,
    ) -> TaskAnalysis:
        prior_turns = await self.context_analyzer.load_prior_turns(
            db,
            actor=actor,
            conversation_id=conversation_id,
            inline_messages=messages,
        )
        ctx_summary = self.context_analyzer.analyze(
            current_message=message,
            prior_turns=prior_turns,
            prior_intent_infer_fn=self.deterministic.infer_basic_intent,
        )
        analysis = self.deterministic.classify(
            message=message,
            messages=messages,
            attachments=attachments,
            stream=stream,
            tools=tools,
            response_format=response_format,
            context_summary=ctx_summary,
        )
        # If deterministic found a follow-up continuation, enrich preferred capabilities
        if (
            ctx_summary.is_follow_up
            and ctx_summary.inherited_intent is not None
            and ctx_summary.inherited_intent.value.startswith("code_")
            and "code" not in analysis.preferred_capabilities
        ):
            analysis.preferred_capabilities.append("code")

        if analysis.ambiguous and use_llm_classifier and db is not None:
            analysis = await self.llm.refine(db, message=message, baseline=analysis)
        return analysis


def extract_latest_user_message(messages: list[ChatMessage]) -> str:
    last_user = next((m for m in reversed(messages) if m.role == "user"), None)
    if not last_user:
        return ""
    return extract_text(last_user.content)
