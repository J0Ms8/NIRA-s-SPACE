import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.context.artifacts import ArtifactManager
from app.core.context.conversations import (
    ConversationService,
    MessageService,
    _file_to_artifact_ref,
)
from app.core.context.schemas import (
    ArtifactReference,
    ContextPackage,
    ConversationSummary,
    StructuredMemory,
)
from app.inference.errors import ModelNotFoundError
from app.inference.schemas import ChatMessage
from app.storage.models import Conversation, FileRecord, Message, MessageArtifact


def _extract_message_text(content: str | list[dict[str, Any]]) -> str:
    if isinstance(content, str):
        return content
    parts = [
        b["text"]
        for b in content
        if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str)
    ]
    return "\n".join(parts)


def _estimate_tokens(text: str) -> int:
    if not text:
        return 0
    return max(1, (len(text) + 3) // 4)


def _estimate_message_tokens(msg: ChatMessage) -> int:
    return _estimate_tokens(_extract_message_text(msg.content)) + 6


class ContextManagerService:
    """Assembles owner-isolated server context packages with cross-engine artifact continuity."""

    def __init__(
        self,
        *,
        conversations: ConversationService,
        messages: MessageService,
        artifacts: ArtifactManager,
    ) -> None:
        self.conversations = conversations
        self.messages = messages
        self.artifacts = artifacts

    async def _load_conversation_files(
        self,
        db: AsyncSession,
        *,
        user_id: uuid.UUID,
        conversation_id: uuid.UUID,
        messages: list[Message],
    ) -> list[FileRecord]:
        msg_ids = [m.id for m in messages]
        linked_file_ids: set[uuid.UUID] = set()
        if msg_ids:
            links = (
                await db.scalars(
                    select(MessageArtifact.file_id).where(
                        MessageArtifact.message_id.in_(msg_ids)
                    )
                )
            ).all()
            linked_file_ids.update(links)

        stmt = select(FileRecord).where(
            FileRecord.user_id == user_id,
            FileRecord.deleted_at.is_(None),
        )
        if linked_file_ids:
            stmt = stmt.where(
                (FileRecord.conversation_id == conversation_id)
                | (FileRecord.id.in_(list(linked_file_ids)))
            )
        else:
            stmt = stmt.where(FileRecord.conversation_id == conversation_id)

        stmt = stmt.order_by(FileRecord.created_at.asc())
        return list((await db.scalars(stmt)).all())

    @staticmethod
    def _build_system_context_block(
        *,
        summary: ConversationSummary | None,
        memory: StructuredMemory,
        active_artifacts: list[ArtifactReference],
    ) -> str | None:
        lines: list[str] = []
        if summary and summary.summary_text:
            lines.append(f"Conversation Summary: {summary.summary_text}")
        if memory.active_topic:
            lines.append(f"Active Topic: {memory.active_topic}")
        if memory.preferred_language and memory.preferred_language != "unknown":
            lines.append(f"Preferred Language: {memory.preferred_language}")
        if memory.key_entities:
            lines.append(f"Key Entities: {', '.join(memory.key_entities[:10])}")

        if active_artifacts:
            lines.append("Artifact Continuity Context:")
            for art in active_artifacts:
                origin = "inherited_prior_turn" if art.inherited else "current_turn_attachment"
                desc_parts = [
                    f"artifact_id={art.file_id}",
                    f"filename={art.filename}",
                    f"artifact_type={art.artifact_type}",
                    f"mime_type={art.mime_type}",
                    f"origin={origin}",
                ]
                if art.source_model_id:
                    desc_parts.append(f"source_model_id={art.source_model_id}")
                if art.summary:
                    desc_parts.append(f"description={art.summary}")
                lines.append("- " + " | ".join(desc_parts))

        if not lines:
            return None
        return "[NIRA Server Context]\n" + "\n".join(lines)

    @staticmethod
    def _deduplicate_stored_history(
        stored_msgs: list[Message],
        incoming_non_system: list[ChatMessage],
    ) -> list[ChatMessage]:
        """Avoid re-injecting stored turns when client already echoed them in incoming_messages."""
        stored_chat = [
            ChatMessage(role=m.role, content=m.content)  # type: ignore[arg-type]
            for m in stored_msgs
            if m.role in ("user", "assistant") and m.content
        ]
        if not stored_chat:
            return []

        if len(incoming_non_system) <= 1:
            return stored_chat

        incoming_prior = [
            (m.role, _extract_message_text(m.content).strip())
            for m in incoming_non_system[:-1]
            if m.role in ("user", "assistant")
        ]
        if not incoming_prior:
            return stored_chat

        # Exclude any stored turn already present in incoming_prior (preserving order)
        incoming_set = set(incoming_prior)
        filtered = [
            m
            for m in stored_chat
            if (m.role, _extract_message_text(m.content).strip()) not in incoming_set
        ]
        return filtered

    async def build_context_package(
        self,
        db: AsyncSession,
        *,
        user_id: uuid.UUID,
        conversation_id: uuid.UUID | None,
        incoming_messages: list[ChatMessage],
        explicit_artifact_ids: list[uuid.UUID] | None = None,
        max_context_tokens: int = 4096,
        use_server_context: bool = True,
    ) -> ContextPackage:
        # 1. Always enforce ownership on conversation_id and explicit_artifact_ids (404 anti-enum)
        conv: Conversation | None = None
        if conversation_id is not None:
            conv = await self.conversations.get_conversation(
                db, user_id=user_id, conversation_id=conversation_id
            )
            if conv is None:
                raise ModelNotFoundError("Conversation not found for current user")

        unique_explicit_ids = list(dict.fromkeys(explicit_artifact_ids or []))
        explicit_files: list[FileRecord] = []
        for fid in unique_explicit_ids:
            owned = await self.artifacts.get_owned_file(db, user_id, fid, allow_deleted=False)
            explicit_files.append(owned)

        # 2. Stateless or server-context disabled
        if conv is None or not use_server_context:
            active_refs = [
                _file_to_artifact_ref(f, role="input", inherited=False)
                for f in explicit_files
            ]
            assembled = list(incoming_messages)
            ctx_block = self._build_system_context_block(
                summary=None,
                memory=StructuredMemory(),
                active_artifacts=active_refs,
            )
            if ctx_block and active_refs:
                assembled = [ChatMessage(role="system", content=ctx_block), *assembled]
            est = sum(_estimate_message_tokens(m) for m in assembled)
            meta = {
                "use_server_context": use_server_context,
                "conversation_id": str(conversation_id) if conversation_id else None,
                "has_summary": False,
                "history_messages_included": 0,
                "truncated_history_count": 0,
                "explicit_artifact_ids": [str(fid) for fid in unique_explicit_ids],
                "inherited_artifact_ids": [],
                "estimated_tokens": est,
                "max_context_tokens": max_context_tokens,
            }
            return ContextPackage(
                user_id=user_id,
                conversation_id=conversation_id,
                use_server_context=use_server_context,
                active_artifacts=active_refs,
                explicit_artifact_ids=unique_explicit_ids,
                inherited_artifact_ids=[],
                assembled_messages=assembled,
                estimated_tokens=est,
                max_context_tokens=max_context_tokens,
                context_meta=meta,
            )

        # 3. Server-canonical context assembly
        raw_mem = dict(conv.structured_memory or {})
        structured_memory = StructuredMemory(
            active_topic=raw_mem.get("active_topic"),
            key_entities=list(raw_mem.get("key_entities") or []),
            preferred_language=raw_mem.get("preferred_language"),
            turn_count=int(raw_mem.get("turn_count") or 0),
            recent_artifacts=list(raw_mem.get("recent_artifacts") or []),
            notes=dict(raw_mem.get("notes") or {}),
        )
        summary = ConversationSummary(
            conversation_id=conv.id,
            summary_text=conv.summary_text,
            summary_updated_at=conv.summary_updated_at,
            turn_count=structured_memory.turn_count,
        )

        stored_stmt = (
            select(Message)
            .where(Message.conversation_id == conv.id)
            .order_by(Message.created_at.asc(), Message.id.asc())
        )
        stored_msgs = list((await db.scalars(stored_stmt)).all())

        conv_files = await self._load_conversation_files(
            db,
            user_id=user_id,
            conversation_id=conv.id,
            messages=stored_msgs,
        )
        explicit_set = {f.id for f in explicit_files}
        inherited_files = [f for f in conv_files if f.id not in explicit_set]

        active_artifacts: list[ArtifactReference] = [
            _file_to_artifact_ref(f, role="input", inherited=False) for f in explicit_files
        ] + [
            _file_to_artifact_ref(
                f,
                role="output" if f.kind == "generated_output" else "input",
                inherited=True,
            )
            for f in inherited_files
        ]
        inherited_ids = [f.id for f in inherited_files]

        incoming_system = [m for m in incoming_messages if m.role == "system"]
        incoming_non_system = [m for m in incoming_messages if m.role != "system"]
        candidate_history = self._deduplicate_stored_history(stored_msgs, incoming_non_system)

        ctx_block = self._build_system_context_block(
            summary=summary,
            memory=structured_memory,
            active_artifacts=active_artifacts,
        )
        ctx_msgs = [ChatMessage(role="system", content=ctx_block)] if ctx_block else []

        fixed_tokens = sum(
            _estimate_message_tokens(m) for m in [*ctx_msgs, *incoming_system, *incoming_non_system]
        )
        remaining_budget = max(0, max_context_tokens - fixed_tokens)

        selected_history: list[ChatMessage] = []
        used_hist_tokens = 0
        for hist_msg in reversed(candidate_history):
            tok = _estimate_message_tokens(hist_msg)
            if used_hist_tokens + tok <= remaining_budget:
                selected_history.append(hist_msg)
                used_hist_tokens += tok
            else:
                break
        selected_history.reverse()
        truncated_count = len(candidate_history) - len(selected_history)

        assembled_messages = [
            *ctx_msgs,
            *incoming_system,
            *selected_history,
            *incoming_non_system,
        ]
        total_est = fixed_tokens + used_hist_tokens
        meta = {
            "use_server_context": True,
            "conversation_id": str(conv.id),
            "has_summary": bool(summary.summary_text),
            "history_messages_included": len(selected_history),
            "truncated_history_count": truncated_count,
            "explicit_artifact_ids": [str(fid) for fid in unique_explicit_ids],
            "inherited_artifact_ids": [str(fid) for fid in inherited_ids],
            "estimated_tokens": total_est,
            "max_context_tokens": max_context_tokens,
        }
        return ContextPackage(
            user_id=user_id,
            conversation_id=conv.id,
            use_server_context=True,
            summary=summary,
            structured_memory=structured_memory,
            recent_messages=selected_history,
            active_artifacts=active_artifacts,
            explicit_artifact_ids=unique_explicit_ids,
            inherited_artifact_ids=inherited_ids,
            assembled_messages=assembled_messages,
            estimated_tokens=total_est,
            max_context_tokens=max_context_tokens,
            truncated_history_count=truncated_count,
            context_meta=meta,
        )
