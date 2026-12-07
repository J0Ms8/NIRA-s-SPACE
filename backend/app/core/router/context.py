import re
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.router.schemas import ConversationContextSummary, IntentCategory
from app.gateway.auth.dependencies import AuthActor
from app.inference.schemas import ChatMessage
from app.storage.models import Conversation, Message

_TOPIC_SHIFT_RE = re.compile(
    r"\b(cambiando de tema|otro tema|aparte de eso|por otro lado|olvida lo anterior|"
    r"new topic|changing topic|unrelated|forget that|moving on)\b",
    re.IGNORECASE,
)

_FOLLOW_UP_RE = re.compile(
    r"^(\s*(y|e|pero|entonces|además|sobre eso|respecto a eso|en ese caso|"
    r"and|what about|how about|compare|comp[aá]ral[oa]|y c[oó]mo se compara|"
    r"expl[ií]came m[aá]s|profundiza|contin[uú]a|sigue|cu[aá]l es mejor|"
    r"which is better|why|por qu[eé])\b)",
    re.IGNORECASE,
)

_GREETING_RE = re.compile(
    r"^\s*(hola|buenos d[ií]as|buenas tardes|buenas noches|hello|hi|hey|thanks|gracias)\W*$",
    re.IGNORECASE,
)


def extract_text(content: str | list[dict]) -> str:
    if isinstance(content, str):
        return content.strip()
    parts = [
        b["text"].strip()
        for b in content
        if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str)
    ]
    return "\n".join(parts)


class ConversationContextAnalyzer:
    """Analyzes prior conversation messages for follow-ups vs topic shifts."""

    async def load_prior_turns(
        self,
        db: AsyncSession | None,
        *,
        actor: AuthActor | None,
        conversation_id: uuid.UUID | None,
        inline_messages: list[ChatMessage],
        limit: int = 6,
    ) -> list[tuple[str, str]]:
        # Prefer inline messages (excluding the last user message) when supplied
        if len(inline_messages) > 1:
            prior = [
                (m.role, extract_text(m.content))
                for m in inline_messages[:-1]
                if m.role in ("user", "assistant") and extract_text(m.content)
            ]
            return prior[-limit:]

        if db is None or conversation_id is None or actor is None:
            return []

        conv = await db.get(Conversation, conversation_id)
        if not conv or conv.user_id != actor.user_id:
            return []

        stmt = (
            select(Message)
            .where(Message.conversation_id == conversation_id)
            .order_by(Message.created_at.desc())
            .limit(limit)
        )
        rows = list((await db.scalars(stmt)).all())
        rows.reverse()
        return [(r.role, r.content) for r in rows if r.role in ("user", "assistant")]

    def analyze(
        self,
        *,
        current_message: str,
        prior_turns: list[tuple[str, str]],
        prior_intent_infer_fn,
    ) -> ConversationContextSummary:
        if not prior_turns:
            return ConversationContextSummary(
                has_prior_context=False,
                context_note="No prior conversation history",
            )

        msg = current_message.strip()
        if _TOPIC_SHIFT_RE.search(msg) or _GREETING_RE.match(msg):
            return ConversationContextSummary(
                has_prior_context=True,
                is_follow_up=False,
                topic_shifted=True,
                recent_turns_considered=len(prior_turns),
                context_note=(
                    "Explicit topic shift or standalone greeting detected; ignoring prior topic"
                ),
            )

        last_user_text = next(
            (text for role, text in reversed(prior_turns) if role == "user"),
            "",
        )
        if not last_user_text:
            return ConversationContextSummary(
                has_prior_context=True,
                recent_turns_considered=len(prior_turns),
                context_note="No prior user turn available",
            )

        word_count = len(msg.split())
        is_short_follow_up = bool(_FOLLOW_UP_RE.search(msg)) or (
            word_count <= 9
            and any(
                pron in msg.lower()
                for pron in (
                    "eso",
                    "esto",
                    "el mismo",
                    "anterior",
                    "se compara",
                    "diferencia",
                    "it",
                    "that",
                    "them",
                    "same",
                    "above",
                )
            )
        )
        if not is_short_follow_up:
            return ConversationContextSummary(
                has_prior_context=True,
                is_follow_up=False,
                topic_shifted=False,
                recent_turns_considered=len(prior_turns),
                context_note="Self-contained turn evaluated independently",
            )

        prev_intent: IntentCategory = prior_intent_infer_fn(last_user_text)
        return ConversationContextSummary(
            has_prior_context=True,
            is_follow_up=True,
            topic_shifted=False,
            inherited_intent=prev_intent,
            recent_turns_considered=len(prior_turns),
            context_note=(
                f"Follow-up continuation linked to prior user turn (intent={prev_intent.value})"
            ),
        )
