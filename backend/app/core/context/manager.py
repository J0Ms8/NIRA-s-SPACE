import base64
import uuid
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.context.artifacts import ArtifactManager, classify_file_type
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
from app.inference.errors import InvalidInferenceRequestError, ModelNotFoundError
from app.inference.schemas import ChatMessage, count_images_in_messages, extract_text_from_content
from app.storage.models import Conversation, FileRecord, Message, MessageArtifact

DEFAULT_MAX_IMAGE_BYTES = 20 * 1024 * 1024
_IMAGE_EXT_MIME_MAP = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".bmp": "image/bmp",
    ".tiff": "image/tiff",
}


def _extract_message_text(content: str | list[dict[str, Any]]) -> str:
    return extract_text_from_content(content)


def _estimate_tokens(text: str) -> int:
    if not text:
        return 0
    return max(1, (len(text) + 3) // 4)


def _estimate_message_tokens(msg: ChatMessage) -> int:
    img_overhead = 256 * len(msg.image_blocks())
    return _estimate_tokens(_extract_message_text(msg.content)) + img_overhead + 6


def _is_image_record(file_row: FileRecord) -> bool:
    mime = (file_row.mime_type or "").split(";", 1)[0].strip().lower()
    if mime.startswith("image/"):
        return True
    return classify_file_type(file_row.mime_type, file_row.original_filename) == "image"


def _resolve_image_mime(file_row: FileRecord) -> str:
    mime = (file_row.mime_type or "").split(";", 1)[0].strip().lower()
    if mime.startswith("image/") and mime != "image/*":
        return mime
    ext = Path(file_row.original_filename or "").suffix.lower()
    return _IMAGE_EXT_MIME_MAP.get(ext, "image/png")


def _attach_image_blocks_to_message(
    msg: ChatMessage, image_blocks: list[dict[str, Any]]
) -> ChatMessage:
    if not image_blocks:
        return msg
    if isinstance(msg.content, str):
        blocks: list[dict[str, Any]] = []
        if msg.content:
            blocks.append({"type": "text", "text": msg.content})
        blocks.extend(image_blocks)
    else:
        existing_urls = {
            (b.get("image_url") or {}).get("url")
            for b in msg.content
            if isinstance(b, dict)
            and b.get("type") == "image_url"
            and isinstance(b.get("image_url"), dict)
        }
        blocks = [dict(b) for b in msg.content if isinstance(b, dict)]
        for img_block in image_blocks:
            url = (img_block.get("image_url") or {}).get("url")
            if url not in existing_urls:
                blocks.append(img_block)
                existing_urls.add(url)
    return ChatMessage(
        role=msg.role,
        content=blocks,
        name=msg.name,
        tool_calls=msg.tool_calls,
        tool_call_id=msg.tool_call_id,
    )


def _attach_images_to_latest_user_message(
    messages: list[ChatMessage], image_blocks: list[dict[str, Any]]
) -> list[ChatMessage]:
    if not image_blocks:
        return list(messages)
    out = list(messages)
    for idx in range(len(out) - 1, -1, -1):
        if out[idx].role == "user":
            out[idx] = _attach_image_blocks_to_message(out[idx], image_blocks)
            return out
    out.append(ChatMessage(role="user", content=list(image_blocks)))
    return out


class ContextManagerService:
    """Assembles owner-isolated server context packages with cross-engine artifact continuity."""

    def __init__(
        self,
        *,
        conversations: ConversationService,
        messages: MessageService,
        artifacts: ArtifactManager,
        max_image_bytes: int = DEFAULT_MAX_IMAGE_BYTES,
    ) -> None:
        self.conversations = conversations
        self.messages = messages
        self.artifacts = artifacts
        self.max_image_bytes = max_image_bytes

    async def _load_image_block(
        self,
        db: AsyncSession,
        *,
        user_id: uuid.UUID,
        file_row: FileRecord,
        max_image_bytes: int,
    ) -> dict[str, Any]:
        if file_row.size_bytes > max_image_bytes:
            raise InvalidInferenceRequestError(
                f"Image artifact '{file_row.original_filename}' ({file_row.size_bytes} bytes) "
                f"exceeds maximum allowed image size ({max_image_bytes} bytes)"
            )
        try:
            _, raw_bytes = await self.artifacts.read_file_bytes(db, user_id, file_row.id)
        except FileNotFoundError as exc:
            raise ModelNotFoundError(
                f"Image artifact '{file_row.id}' bytes were not found in object storage"
            ) from exc

        if not raw_bytes:
            raise InvalidInferenceRequestError(
                f"Image artifact '{file_row.original_filename}' is empty"
            )
        if len(raw_bytes) > max_image_bytes:
            raise InvalidInferenceRequestError(
                f"Image artifact '{file_row.original_filename}' ({len(raw_bytes)} bytes) "
                f"exceeds maximum allowed image size ({max_image_bytes} bytes)"
            )

        mime = _resolve_image_mime(file_row)
        b64 = base64.b64encode(raw_bytes).decode("ascii")
        return {
            "type": "image_url",
            "image_url": {"url": f"data:{mime};base64,{b64}"},
        }

    async def _load_explicit_image_blocks(
        self,
        db: AsyncSession,
        *,
        user_id: uuid.UUID,
        explicit_files: list[FileRecord],
        max_image_bytes: int,
    ) -> list[dict[str, Any]]:
        blocks: list[dict[str, Any]] = []
        for f in explicit_files:
            if _is_image_record(f):
                blocks.append(
                    await self._load_image_block(
                        db,
                        user_id=user_id,
                        file_row=f,
                        max_image_bytes=max_image_bytes,
                    )
                )
        return blocks

    async def _attach_persisted_message_images(
        self,
        db: AsyncSession,
        *,
        user_id: uuid.UUID,
        stored_pairs: list[tuple[Message, ChatMessage]],
        max_image_bytes: int,
    ) -> list[ChatMessage]:
        if not stored_pairs:
            return []
        msg_ids = [orm_msg.id for orm_msg, _ in stored_pairs]
        stmt = (
            select(MessageArtifact, FileRecord)
            .join(FileRecord, MessageArtifact.file_id == FileRecord.id)
            .where(
                MessageArtifact.message_id.in_(msg_ids),
                FileRecord.user_id == user_id,
                FileRecord.deleted_at.is_(None),
            )
            .order_by(MessageArtifact.created_at.asc())
        )
        rows = (await db.execute(stmt)).all()
        files_by_msg: dict[uuid.UUID, list[FileRecord]] = {}
        for link, file_row in rows:
            if _is_image_record(file_row):
                files_by_msg.setdefault(link.message_id, []).append(file_row)

        enriched: list[ChatMessage] = []
        for orm_msg, chat_msg in stored_pairs:
            img_files = files_by_msg.get(orm_msg.id)
            if not img_files:
                enriched.append(chat_msg)
                continue
            blocks = [
                await self._load_image_block(
                    db,
                    user_id=user_id,
                    file_row=f,
                    max_image_bytes=max_image_bytes,
                )
                for f in img_files
            ]
            enriched.append(_attach_image_blocks_to_message(chat_msg, blocks))
        return enriched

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
        return [
            chat_msg
            for _orm_msg, chat_msg in ContextManagerService._deduplicate_stored_history_pairs(
                stored_msgs, incoming_non_system
            )
        ]

    @staticmethod
    def _deduplicate_stored_history_pairs(
        stored_msgs: list[Message],
        incoming_non_system: list[ChatMessage],
    ) -> list[tuple[Message, ChatMessage]]:
        """Avoid re-injecting stored turns when client already echoed them in incoming_messages."""
        stored_pairs = [
            (m, ChatMessage(role=m.role, content=m.content))  # type: ignore[arg-type]
            for m in stored_msgs
            if m.role in ("user", "assistant") and m.content
        ]
        if not stored_pairs:
            return []

        if len(incoming_non_system) <= 1:
            return stored_pairs

        incoming_prior = [
            (m.role, _extract_message_text(m.content).strip())
            for m in incoming_non_system[:-1]
            if m.role in ("user", "assistant")
        ]
        if not incoming_prior:
            return stored_pairs

        # Exclude any stored turn already present in incoming_prior (preserving order)
        incoming_set = set(incoming_prior)
        filtered = [
            (orm_m, chat_m)
            for orm_m, chat_m in stored_pairs
            if (chat_m.role, _extract_message_text(chat_m.content).strip()) not in incoming_set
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
        max_image_bytes: int | None = None,
        attach_explicit_images: bool = True,
        attach_persisted_history_images: bool = False,
    ) -> ContextPackage:
        img_limit = max_image_bytes if max_image_bytes is not None else self.max_image_bytes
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

        explicit_image_blocks = (
            await self._load_explicit_image_blocks(
                db,
                user_id=user_id,
                explicit_files=explicit_files,
                max_image_bytes=img_limit,
            )
            if attach_explicit_images and explicit_files
            else []
        )

        # 2. Stateless or server-context disabled
        if conv is None or not use_server_context:
            active_refs = [
                _file_to_artifact_ref(f, role="input", inherited=False)
                for f in explicit_files
            ]
            assembled = _attach_images_to_latest_user_message(
                list(incoming_messages), explicit_image_blocks
            )
            ctx_block = self._build_system_context_block(
                summary=None,
                memory=StructuredMemory(),
                active_artifacts=active_refs,
            )
            if ctx_block and active_refs:
                assembled = [ChatMessage(role="system", content=ctx_block), *assembled]
            est = sum(_estimate_message_tokens(m) for m in assembled)
            attached_img_count = count_images_in_messages(assembled)
            meta = {
                "use_server_context": use_server_context,
                "conversation_id": str(conversation_id) if conversation_id else None,
                "has_summary": False,
                "history_messages_included": 0,
                "truncated_history_count": 0,
                "explicit_artifact_ids": [str(fid) for fid in unique_explicit_ids],
                "inherited_artifact_ids": [],
                "attached_image_count": attached_img_count,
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
        incoming_non_system = _attach_images_to_latest_user_message(
            [m for m in incoming_messages if m.role != "system"],
            explicit_image_blocks,
        )
        candidate_pairs = self._deduplicate_stored_history_pairs(
            stored_msgs, incoming_non_system
        )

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

        selected_pairs: list[tuple[Message, ChatMessage]] = []
        used_hist_tokens = 0
        for orm_m, hist_msg in reversed(candidate_pairs):
            tok = _estimate_message_tokens(hist_msg)
            if used_hist_tokens + tok <= remaining_budget:
                selected_pairs.append((orm_m, hist_msg))
                used_hist_tokens += tok
            else:
                break
        selected_pairs.reverse()
        truncated_count = len(candidate_pairs) - len(selected_pairs)

        if attach_persisted_history_images and selected_pairs:
            selected_history = await self._attach_persisted_message_images(
                db,
                user_id=user_id,
                stored_pairs=selected_pairs,
                max_image_bytes=img_limit,
            )
        else:
            selected_history = [chat_m for _orm_m, chat_m in selected_pairs]

        assembled_messages = [
            *ctx_msgs,
            *incoming_system,
            *selected_history,
            *incoming_non_system,
        ]
        total_est = fixed_tokens + used_hist_tokens
        attached_img_count = count_images_in_messages(assembled_messages)
        meta = {
            "use_server_context": True,
            "conversation_id": str(conv.id),
            "has_summary": bool(summary.summary_text),
            "history_messages_included": len(selected_history),
            "truncated_history_count": truncated_count,
            "explicit_artifact_ids": [str(fid) for fid in unique_explicit_ids],
            "inherited_artifact_ids": [str(fid) for fid in inherited_ids],
            "attached_image_count": attached_img_count,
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
