import re
import uuid
from datetime import timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.context.artifacts import classify_file_type
from app.core.context.schemas import ArtifactReference, StructuredMemory
from app.inference.errors import InvalidInferenceRequestError, ModelNotFoundError
from app.storage.models import (
    Conversation,
    FileRecord,
    Message,
    MessageArtifact,
    ModelRecordORM,
    utcnow,
)

_UNSET: Any = object()

_ES_HINT_RE = re.compile(
    r"\b(hola|gracias|por favor|genera|crea|escribe|resume|c[oó]mo|qu[eé]|"
    r"para|con|una|un|el|la|los|las|lema|eslogan)\b",
    re.IGNORECASE,
)
_EN_HINT_RE = re.compile(
    r"\b(hello|thanks|please|generate|create|write|summarize|what|how|for|with|the|a|an|slogan|logo|matching)\b",
    re.IGNORECASE,
)
_ENTITY_QUOTED_RE = re.compile(r'["\'`]([A-Za-z0-9_.\- ]{2,48})["\'`]')
_ENTITY_CAP_RE = re.compile(r"\b([A-Z][A-Za-z0-9_-]{2,32}(?:\s+[A-Z][A-Za-z0-9_-]{2,32})?)\b")
_STOP_ENTITIES = {
    "New",
    "The",
    "This",
    "That",
    "What",
    "When",
    "Where",
    "How",
    "Why",
    "Generate",
    "Create",
    "Write",
    "Make",
    "Please",
    "Hello",
    "Hola",
    "Genera",
    "Crea",
    "Escribe",
    "NIRA",
}


def _detect_language(texts: list[str]) -> str:
    combined = " ".join(texts)
    if not combined.strip():
        return "unknown"
    es_hits = len(_ES_HINT_RE.findall(combined))
    en_hits = len(_EN_HINT_RE.findall(combined))
    if es_hits > en_hits and es_hits > 0:
        return "es"
    if en_hits > 0:
        return "en"
    return "unknown"


def _extract_entities(texts: list[str], limit: int = 12) -> list[str]:
    seen: set[str] = set()
    entities: list[str] = []
    for text in texts:
        for match in _ENTITY_QUOTED_RE.findall(text):
            val = match.strip()
            if val and val not in seen:
                seen.add(val)
                entities.append(val)
        for match in _ENTITY_CAP_RE.findall(text):
            val = match.strip()
            if val and val not in _STOP_ENTITIES and val not in seen:
                seen.add(val)
                entities.append(val)
    return entities[:limit]


def _file_to_artifact_ref(
    row: FileRecord,
    *,
    role: str = "input",
    inherited: bool = False,
) -> ArtifactReference:
    meta = dict(row.file_metadata or {})
    summary_val = meta.get("summary") or meta.get("caption") or meta.get("description")
    return ArtifactReference(
        file_id=row.id,
        filename=row.original_filename,
        mime_type=row.mime_type,
        file_type=classify_file_type(row.mime_type, row.original_filename),
        artifact_type=row.artifact_type,
        role="output" if role == "output" else "input",
        size_bytes=row.size_bytes,
        source_model_id=row.source_model_id,
        source_execution_id=row.source_execution_id,
        summary=str(summary_val) if summary_val else None,
        metadata=meta,
        created_at=row.created_at,
        inherited=inherited,
    )


class ConversationService:
    """Owner-isolated lifecycle management for conversations and message listing."""

    async def create_conversation(
        self,
        db: AsyncSession,
        *,
        user_id: uuid.UUID,
        title: str | None = None,
        default_mode: str = "AUTO",
        default_model_id: str | None = None,
    ) -> Conversation:
        clean_title = (title or "").strip() or "New Conversation"
        clean_mode = (default_mode or "AUTO").strip() or "AUTO"
        if clean_mode.lower() not in {"auto", "manual", "explicit"}:
            raise InvalidInferenceRequestError(
                f"Unsupported default_mode '{default_mode}' (expected auto, manual, or explicit)"
            )
        clean_model = (
            default_model_id.strip()
            if default_model_id and default_model_id.strip()
            else None
        )
        if clean_model is not None:
            model_row = await db.get(ModelRecordORM, clean_model)
            if model_row is None:
                raise ModelNotFoundError(f"Default model '{clean_model}' not found")

        conv = Conversation(
            user_id=user_id,
            title=clean_title[:255],
            default_mode=clean_mode[:16],
            default_model_id=clean_model,
            structured_memory={},
        )
        db.add(conv)
        await db.flush()
        return conv

    async def list_conversations(
        self,
        db: AsyncSession,
        *,
        user_id: uuid.UUID,
        include_archived: bool = False,
        limit: int = 50,
        offset: int = 0,
    ) -> list[Conversation]:
        stmt = select(Conversation).where(Conversation.user_id == user_id)
        if not include_archived:
            stmt = stmt.where(Conversation.archived_at.is_(None))
        stmt = (
            stmt.order_by(
                func.coalesce(Conversation.last_message_at, Conversation.updated_at).desc(),
                Conversation.created_at.desc(),
            )
            .offset(offset)
            .limit(limit)
        )
        return list((await db.scalars(stmt)).all())

    async def get_conversation(
        self,
        db: AsyncSession,
        *,
        user_id: uuid.UUID,
        conversation_id: uuid.UUID,
    ) -> Conversation | None:
        conv = await db.get(Conversation, conversation_id)
        if conv is None or conv.user_id != user_id:
            return None
        return conv

    async def update_conversation(
        self,
        db: AsyncSession,
        *,
        user_id: uuid.UUID,
        conversation_id: uuid.UUID,
        title: str | None = None,
        default_mode: str | None = None,
        default_model_id: str | None = _UNSET,
        archived: bool | None = None,
    ) -> Conversation | None:
        conv = await self.get_conversation(db, user_id=user_id, conversation_id=conversation_id)
        if conv is None:
            return None

        if title is not None:
            cleaned = title.strip()
            if cleaned:
                conv.title = cleaned[:255]

        if default_mode is not None:
            clean_mode = default_mode.strip()
            if clean_mode.lower() not in {"auto", "manual", "explicit"}:
                raise InvalidInferenceRequestError(
                    f"Unsupported default_mode '{default_mode}'"
                )
            conv.default_mode = clean_mode[:16]

        if default_model_id is not _UNSET:
            if default_model_id is None or not str(default_model_id).strip():
                conv.default_model_id = None
            else:
                clean_model = str(default_model_id).strip()
                model_row = await db.get(ModelRecordORM, clean_model)
                if model_row is None:
                    raise ModelNotFoundError(f"Default model '{clean_model}' not found")
                conv.default_model_id = clean_model

        if archived is not None:
            conv.archived_at = utcnow() if archived else None

        conv.updated_at = utcnow()
        await db.flush()
        return conv

    async def delete_conversation(
        self,
        db: AsyncSession,
        *,
        user_id: uuid.UUID,
        conversation_id: uuid.UUID,
    ) -> bool:
        conv = await self.get_conversation(db, user_id=user_id, conversation_id=conversation_id)
        if conv is None:
            return False
        await db.delete(conv)
        await db.flush()
        return True

    async def count_messages_map(
        self,
        db: AsyncSession,
        conversation_ids: list[uuid.UUID],
    ) -> dict[uuid.UUID, int]:
        if not conversation_ids:
            return {}
        stmt = (
            select(Message.conversation_id, func.count(Message.id))
            .where(Message.conversation_id.in_(conversation_ids))
            .group_by(Message.conversation_id)
        )
        rows = (await db.execute(stmt)).all()
        return {cid: int(cnt) for cid, cnt in rows}

    async def list_messages(
        self,
        db: AsyncSession,
        *,
        user_id: uuid.UUID,
        conversation_id: uuid.UUID,
        limit: int = 200,
        offset: int = 0,
    ) -> list[Message] | None:
        conv = await self.get_conversation(db, user_id=user_id, conversation_id=conversation_id)
        if conv is None:
            return None
        stmt = (
            select(Message)
            .where(Message.conversation_id == conversation_id)
            .order_by(Message.created_at.asc(), Message.id.asc())
            .offset(offset)
            .limit(limit)
        )
        return list((await db.scalars(stmt)).all())

    async def get_message_artifacts_map(
        self,
        db: AsyncSession,
        *,
        user_id: uuid.UUID,
        message_ids: list[uuid.UUID],
    ) -> dict[uuid.UUID, list[ArtifactReference]]:
        if not message_ids:
            return {}
        stmt = (
            select(MessageArtifact, FileRecord)
            .join(FileRecord, MessageArtifact.file_id == FileRecord.id)
            .where(
                MessageArtifact.message_id.in_(message_ids),
                FileRecord.user_id == user_id,
                FileRecord.deleted_at.is_(None),
            )
            .order_by(MessageArtifact.created_at.asc())
        )
        rows = (await db.execute(stmt)).all()
        out: dict[uuid.UUID, list[ArtifactReference]] = {}
        for link, file_row in rows:
            out.setdefault(link.message_id, []).append(
                _file_to_artifact_ref(file_row, role=link.role, inherited=False)
            )
        return out


class MessageService:
    """Turn persistence, MessageArtifact linking, and deterministic summary/memory refresh."""

    async def persist_turn(
        self,
        db: AsyncSession,
        *,
        user_id: uuid.UUID,
        conversation_id: uuid.UUID,
        user_content: str,
        assistant_content: str,
        model_id: str | None = None,
        execution_id: uuid.UUID | None = None,
        routing_decision: dict[str, Any] | None = None,
        token_usage: dict[str, Any] | None = None,
        latency_ms: float | None = None,
        input_artifact_ids: list[uuid.UUID] | None = None,
        output_artifact_ids: list[uuid.UUID] | None = None,
        context_meta: dict[str, Any] | None = None,
        user_attachments: list[dict[str, Any]] | None = None,
        refresh_memory: bool = True,
    ) -> tuple[Message, Message]:
        conv = await db.get(Conversation, conversation_id)
        if conv is None or conv.user_id != user_id:
            raise ModelNotFoundError("Conversation not found for current user")

        unique_inputs = list(dict.fromkeys(input_artifact_ids or []))
        unique_outputs = list(dict.fromkeys(output_artifact_ids or []))

        user_ts = utcnow()
        assistant_ts = user_ts + timedelta(microseconds=1)

        user_msg = Message(
            conversation_id=conversation_id,
            role="user",
            content=user_content,
            attachments=list(user_attachments or []),
            execution_id=execution_id,
            artifact_ids=[str(aid) for aid in unique_inputs],
            created_at=user_ts,
        )
        assistant_msg = Message(
            conversation_id=conversation_id,
            role="assistant",
            content=assistant_content,
            model_used_id=model_id,
            routing_decision=routing_decision,
            token_usage=token_usage,
            latency_ms=latency_ms,
            execution_id=execution_id,
            artifact_ids=[str(aid) for aid in unique_outputs],
            context_meta=context_meta,
            created_at=assistant_ts,
        )
        db.add(user_msg)
        db.add(assistant_msg)
        await db.flush()

        # Link input & output MessageArtifact rows for owned non-deleted FileRecords
        all_link_ids = list(dict.fromkeys(unique_inputs + unique_outputs))
        if all_link_ids:
            owned_files = list(
                (
                    await db.scalars(
                        select(FileRecord).where(
                            FileRecord.id.in_(all_link_ids),
                            FileRecord.user_id == user_id,
                            FileRecord.deleted_at.is_(None),
                        )
                    )
                ).all()
            )
            owned_by_id = {f.id: f for f in owned_files}
            for aid in unique_inputs:
                if aid in owned_by_id:
                    db.add(
                        MessageArtifact(
                            message_id=user_msg.id,
                            file_id=aid,
                            role="input",
                        )
                    )
            for aid in unique_outputs:
                if aid in owned_by_id:
                    db.add(
                        MessageArtifact(
                            message_id=assistant_msg.id,
                            file_id=aid,
                            role="output",
                        )
                    )
            await db.flush()

        conv.last_message_at = assistant_ts
        conv.updated_at = assistant_ts
        if refresh_memory:
            await self.refresh_summary_and_memory(db, conv)
        await db.flush()
        return user_msg, assistant_msg

    async def refresh_summary_and_memory(
        self,
        db: AsyncSession,
        conversation: Conversation,
    ) -> None:
        """Deterministically update summary_text and structured_memory without blocking."""
        msg_stmt = (
            select(Message)
            .where(Message.conversation_id == conversation.id)
            .order_by(Message.created_at.asc(), Message.id.asc())
        )
        msgs = list((await db.scalars(msg_stmt)).all())
        user_texts = [m.content.strip() for m in msgs if m.role == "user" and m.content.strip()]
        turn_count = sum(1 for m in msgs if m.role == "user")
        active_topic = user_texts[-1][:120] if user_texts else None
        preferred_language = _detect_language(user_texts[-5:])
        key_entities = _extract_entities(user_texts[-8:])

        # Collect conversation-scoped & message-linked non-deleted artifacts
        msg_ids = [m.id for m in msgs]
        linked_file_ids: set[uuid.UUID] = set()
        if msg_ids:
            link_rows = (
                await db.scalars(
                    select(MessageArtifact.file_id).where(
                        MessageArtifact.message_id.in_(msg_ids)
                    )
                )
            ).all()
            linked_file_ids.update(link_rows)

        file_stmt = select(FileRecord).where(
            FileRecord.user_id == conversation.user_id,
            FileRecord.deleted_at.is_(None),
        )
        if linked_file_ids:
            file_stmt = file_stmt.where(
                (FileRecord.conversation_id == conversation.id)
                | (FileRecord.id.in_(list(linked_file_ids)))
            )
        else:
            file_stmt = file_stmt.where(FileRecord.conversation_id == conversation.id)

        file_stmt = file_stmt.order_by(FileRecord.created_at.desc()).limit(10)
        recent_files = list((await db.scalars(file_stmt)).all())

        recent_artifacts: list[dict[str, Any]] = []
        for f in recent_files:
            meta = dict(f.file_metadata or {})
            recent_artifacts.append(
                {
                    "file_id": str(f.id),
                    "filename": f.original_filename,
                    "mime_type": f.mime_type,
                    "artifact_type": f.artifact_type,
                    "source_model_id": f.source_model_id,
                    "summary": (
                        meta.get("summary")
                        or meta.get("caption")
                        or meta.get("description")
                    ),
                    "created_at": f.created_at.isoformat() if f.created_at else None,
                }
            )

        memory = StructuredMemory(
            active_topic=active_topic,
            key_entities=key_entities,
            preferred_language=preferred_language,
            turn_count=turn_count,
            recent_artifacts=recent_artifacts,
            notes=dict((conversation.structured_memory or {}).get("notes") or {}),
        )

        summary_parts: list[str] = []
        if active_topic:
            summary_parts.append(f"Topic: {active_topic}")
        summary_parts.append(f"Turns: {turn_count}")
        if preferred_language != "unknown":
            summary_parts.append(f"Language: {preferred_language}")
        if key_entities:
            summary_parts.append(f"Entities: {', '.join(key_entities[:8])}")
        if recent_artifacts:
            art_desc = "; ".join(
                f"{a['filename']} ({a['artifact_type']})" for a in recent_artifacts[:5]
            )
            summary_parts.append(f"Artifacts: {art_desc}")
        if msgs:
            recent_snippets = [
                f"{m.role}: {m.content.strip()[:140]}"
                for m in msgs[-4:]
                if m.content and m.content.strip()
            ]
            if recent_snippets:
                summary_parts.append("Recent: " + " | ".join(recent_snippets))

        now = utcnow()
        conversation.structured_memory = memory.model_dump(mode="json")
        conversation.summary_text = " — ".join(summary_parts)[:1200] if summary_parts else None
        conversation.summary_updated_at = now
