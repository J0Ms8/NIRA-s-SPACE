import hashlib
import re
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.context.schemas import (
    FileTypeCategory,
    RetentionPolicySpec,
    RetentionResolution,
)
from app.inference.errors import ModelNotFoundError
from app.observability.audit import write_audit_log
from app.storage.models import Conversation, FileRecord, RetentionPolicy, utcnow
from app.storage.object_store import LocalFilesystemObjectStore, ObjectStore

_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg", ".bmp", ".tiff"}
_VIDEO_EXTS = {".mp4", ".webm", ".mov", ".avi", ".mkv"}
_AUDIO_EXTS = {".mp3", ".wav", ".ogg", ".flac", ".m4a", ".aac"}
_ARCHIVE_EXTS = {".zip", ".tar", ".gz", ".tgz", ".7z", ".rar"}
_DOCUMENT_EXTS = {
    ".pdf",
    ".txt",
    ".md",
    ".csv",
    ".json",
    ".yaml",
    ".yml",
    ".doc",
    ".docx",
    ".xls",
    ".xlsx",
    ".ppt",
    ".pptx",
    ".rtf",
}
_DOCUMENT_MIMES = {
    "application/pdf",
    "application/json",
    "application/xml",
    "application/msword",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/vnd.ms-excel",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "application/vnd.ms-powerpoint",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "application/markdown",
}
_ARCHIVE_MIMES = {
    "application/zip",
    "application/x-tar",
    "application/gzip",
    "application/x-gzip",
    "application/x-7z-compressed",
    "application/x-rar-compressed",
}

_SCOPE_PRECEDENCE = ("user", "plan", "artifact_type", "file_type", "global")
_SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._-]+")


class ArtifactGraceExpiredError(Exception):
    """Raised when attempting to restore a soft-deleted file past its grace period."""


def _ensure_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt


def classify_file_type(mime_type: str, filename: str = "") -> FileTypeCategory:
    """Classify a file into canonical retention file_type categories."""
    mime = (mime_type or "").split(";", 1)[0].strip().lower()
    ext = Path(filename or "").suffix.lower()
    if mime.startswith("image/") or ext in _IMAGE_EXTS:
        return "image"
    if mime.startswith("video/") or ext in _VIDEO_EXTS:
        return "video"
    if mime.startswith("audio/") or ext in _AUDIO_EXTS:
        return "audio"
    if mime in _ARCHIVE_MIMES or ext in _ARCHIVE_EXTS:
        return "archive"
    if mime.startswith("text/") or mime in _DOCUMENT_MIMES or ext in _DOCUMENT_EXTS:
        return "document"
    return "other"


def sanitize_filename(filename: str) -> str:
    """Produce a safe basename without path traversal or control chars."""
    base = Path(filename or "").name.strip()
    cleaned = _SAFE_FILENAME_RE.sub("_", base).strip("._")
    if not cleaned:
        return "file.bin"
    return cleaned[:180]


class ArtifactManager:
    """Manages multimodal file/artifact storage, ownership, retention, and soft-delete."""

    def __init__(self, object_store: ObjectStore) -> None:
        self.object_store = object_store

    def build_storage_key(
        self,
        *,
        user_id: uuid.UUID,
        conversation_id: uuid.UUID | None,
        file_id: uuid.UUID,
        filename: str,
    ) -> str:
        conv_segment = str(conversation_id) if conversation_id is not None else "shared"
        safe_name = sanitize_filename(filename)
        return f"users/{user_id}/conversations/{conv_segment}/{file_id}/{safe_name}"

    def _backend_name(self) -> str:
        if isinstance(self.object_store, LocalFilesystemObjectStore):
            return "local"
        return "minio"

    async def resolve_retention(
        self,
        db: AsyncSession,
        *,
        user_id: uuid.UUID,
        file_type: FileTypeCategory,
        artifact_type: str,
        plan: str | None = None,
        now: datetime | None = None,
    ) -> RetentionResolution:
        """Resolve retention: user > plan > artifact_type > file_type > global > default."""
        ref_now = _ensure_utc(now) or utcnow()
        stmt = select(RetentionPolicy).where(RetentionPolicy.is_active.is_(True))
        active_policies = list((await db.scalars(stmt)).all())

        by_scope: dict[tuple[str, str], RetentionPolicy] = {}
        for pol in active_policies:
            by_scope[(pol.scope_type.strip().lower(), pol.scope_value.strip().lower())] = pol

        plan_val = plan.strip().lower() if plan and plan.strip() else None
        candidates: list[tuple[str, str]] = [
            ("user", str(user_id).lower()),
        ]
        if plan_val:
            candidates.append(("plan", plan_val))
        candidates.extend(
            [
                ("artifact_type", (artifact_type or "upload").strip().lower()),
                ("file_type", file_type.strip().lower()),
                ("global", "*"),
            ]
        )

        matched: RetentionPolicy | None = None
        matched_scope: tuple[str, str] | None = None
        for key in candidates:
            if key in by_scope:
                matched = by_scope[key]
                matched_scope = key
                break
        if matched is None:
            # Fallback to any active global policy even if scope_value != "*"
            for (st, sv), pol in by_scope.items():
                if st == "global":
                    matched = pol
                    matched_scope = (st, sv)
                    break

        if matched is not None and matched_scope is not None:
            expires_at = (
                ref_now + timedelta(days=matched.ttl_days)
                if matched.ttl_days is not None
                else None
            )
            return RetentionResolution(
                policy_name=matched.policy_name,
                retention_source=matched_scope[0],
                scope_type=matched_scope[0],
                scope_value=matched.scope_value,
                ttl_days=matched.ttl_days,
                soft_delete_grace_days=matched.soft_delete_grace_days,
                auto_purge=matched.auto_purge,
                expires_at=expires_at,
            )

        return RetentionResolution(
            policy_name="default",
            retention_source="system_default",
            scope_type="system_default",
            scope_value="*",
            ttl_days=30,
            soft_delete_grace_days=30,
            auto_purge=False,
            expires_at=ref_now + timedelta(days=30),
        )

    async def _assert_owned_conversation(
        self,
        db: AsyncSession,
        user_id: uuid.UUID,
        conversation_id: uuid.UUID | None,
    ) -> None:
        if conversation_id is None:
            return
        conv = await db.get(Conversation, conversation_id)
        if not conv or conv.user_id != user_id:
            raise ModelNotFoundError("Conversation not found for current user")

    async def upload_file(
        self,
        db: AsyncSession,
        *,
        user_id: uuid.UUID,
        filename: str,
        mime_type: str,
        data: bytes,
        conversation_id: uuid.UUID | None = None,
        artifact_type: str = "upload",
        plan: str | None = None,
        kind: str = "upload",
        metadata: dict[str, Any] | None = None,
        api_key_id: uuid.UUID | None = None,
        ip_address: str | None = None,
    ) -> FileRecord:
        await self._assert_owned_conversation(db, user_id, conversation_id)

        file_id = uuid.uuid4()
        clean_mime = (mime_type or "application/octet-stream").strip() or "application/octet-stream"
        clean_name = Path(filename or "file.bin").name.strip() or "file.bin"
        clean_artifact_type = (artifact_type or "upload").strip()[:32] or "upload"
        file_type = classify_file_type(clean_mime, clean_name)

        merged_meta: dict[str, Any] = dict(metadata or {})
        effective_plan = plan or (
            str(merged_meta["plan"]) if merged_meta.get("plan") is not None else None
        )
        now = utcnow()
        retention = await self.resolve_retention(
            db,
            user_id=user_id,
            file_type=file_type,
            artifact_type=clean_artifact_type,
            plan=effective_plan,
            now=now,
        )

        merged_meta["file_type"] = file_type
        merged_meta["soft_delete_grace_days"] = retention.soft_delete_grace_days
        if effective_plan:
            merged_meta["plan"] = effective_plan

        storage_key = self.build_storage_key(
            user_id=user_id,
            conversation_id=conversation_id,
            file_id=file_id,
            filename=clean_name,
        )
        sha256 = hashlib.sha256(data).hexdigest()
        await self.object_store.put_bytes(storage_key, data, clean_mime)

        record = FileRecord(
            id=file_id,
            user_id=user_id,
            conversation_id=conversation_id,
            original_filename=clean_name[:255],
            mime_type=clean_mime[:128],
            size_bytes=len(data),
            sha256=sha256,
            storage_backend=self._backend_name(),
            storage_key=storage_key,
            kind=kind,
            file_metadata=merged_meta,
            artifact_type=clean_artifact_type,
            retention_policy=retention.policy_name,
            retention_source=retention.retention_source,
            expires_at=retention.expires_at,
            deleted_at=None,
            created_at=now,
        )
        db.add(record)
        await db.flush()

        await write_audit_log(
            db,
            action="file.upload",
            resource_type="file",
            resource_id=str(record.id),
            status="success",
            user_id=user_id,
            api_key_id=api_key_id,
            ip_address=ip_address,
            details={
                "filename": record.original_filename,
                "mime_type": record.mime_type,
                "size_bytes": record.size_bytes,
                "artifact_type": record.artifact_type,
                "retention_policy": record.retention_policy,
                "retention_source": record.retention_source,
                "conversation_id": str(conversation_id) if conversation_id else None,
            },
        )
        return record

    async def register_generated_artifact(
        self,
        db: AsyncSession,
        *,
        user_id: uuid.UUID,
        filename: str,
        mime_type: str,
        data: bytes,
        source_execution_id: uuid.UUID,
        source_model_id: str,
        conversation_id: uuid.UUID | None = None,
        artifact_type: str = "generated_output",
        plan: str | None = None,
        summary: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> FileRecord:
        await self._assert_owned_conversation(db, user_id, conversation_id)

        file_id = uuid.uuid4()
        clean_mime = (mime_type or "application/octet-stream").strip() or "application/octet-stream"
        clean_name = Path(filename or "artifact.bin").name.strip() or "artifact.bin"
        clean_artifact_type = (artifact_type or "generated_output").strip()[:32]
        file_type = classify_file_type(clean_mime, clean_name)

        merged_meta: dict[str, Any] = dict(metadata or {})
        if summary:
            merged_meta.setdefault("summary", summary)
        effective_plan = plan or (
            str(merged_meta["plan"]) if merged_meta.get("plan") is not None else None
        )
        now = utcnow()
        retention = await self.resolve_retention(
            db,
            user_id=user_id,
            file_type=file_type,
            artifact_type=clean_artifact_type,
            plan=effective_plan,
            now=now,
        )
        merged_meta["file_type"] = file_type
        merged_meta["soft_delete_grace_days"] = retention.soft_delete_grace_days
        if effective_plan:
            merged_meta["plan"] = effective_plan

        storage_key = self.build_storage_key(
            user_id=user_id,
            conversation_id=conversation_id,
            file_id=file_id,
            filename=clean_name,
        )
        sha256 = hashlib.sha256(data).hexdigest()
        await self.object_store.put_bytes(storage_key, data, clean_mime)

        record = FileRecord(
            id=file_id,
            user_id=user_id,
            conversation_id=conversation_id,
            original_filename=clean_name[:255],
            mime_type=clean_mime[:128],
            size_bytes=len(data),
            sha256=sha256,
            storage_backend=self._backend_name(),
            storage_key=storage_key,
            kind="generated_output",
            file_metadata=merged_meta,
            artifact_type=clean_artifact_type,
            retention_policy=retention.policy_name,
            retention_source=retention.retention_source,
            expires_at=retention.expires_at,
            deleted_at=None,
            source_execution_id=source_execution_id,
            source_model_id=source_model_id,
            created_at=now,
        )
        db.add(record)
        await db.flush()

        await write_audit_log(
            db,
            action="artifact.generated",
            resource_type="file",
            resource_id=str(record.id),
            status="success",
            user_id=user_id,
            details={
                "filename": record.original_filename,
                "artifact_type": record.artifact_type,
                "source_model_id": source_model_id,
                "source_execution_id": str(source_execution_id),
                "retention_policy": record.retention_policy,
                "retention_source": record.retention_source,
            },
        )
        return record

    async def list_files(
        self,
        db: AsyncSession,
        user_id: uuid.UUID,
        *,
        include_deleted: bool = False,
        conversation_id: uuid.UUID | None = None,
        artifact_type: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[FileRecord]:
        stmt = select(FileRecord).where(FileRecord.user_id == user_id)
        if not include_deleted:
            stmt = stmt.where(FileRecord.deleted_at.is_(None))
        if conversation_id is not None:
            stmt = stmt.where(FileRecord.conversation_id == conversation_id)
        if artifact_type is not None and artifact_type.strip():
            stmt = stmt.where(FileRecord.artifact_type == artifact_type.strip())
        stmt = stmt.order_by(FileRecord.created_at.desc()).offset(offset).limit(limit)
        return list((await db.scalars(stmt)).all())

    async def get_owned_file(
        self,
        db: AsyncSession,
        user_id: uuid.UUID,
        file_id: uuid.UUID,
        *,
        allow_deleted: bool = False,
    ) -> FileRecord:
        row = await db.get(FileRecord, file_id)
        if row is None or row.user_id != user_id:
            raise ModelNotFoundError("File not found for current user")
        if not allow_deleted and row.deleted_at is not None:
            raise ModelNotFoundError("File not found for current user")
        return row

    async def read_file_bytes(
        self,
        db: AsyncSession,
        user_id: uuid.UUID,
        file_id: uuid.UUID,
    ) -> tuple[FileRecord, bytes]:
        row = await self.get_owned_file(db, user_id, file_id, allow_deleted=False)
        data = await self.object_store.get_bytes(row.storage_key)
        return row, data

    async def soft_delete_file(
        self,
        db: AsyncSession,
        user_id: uuid.UUID,
        file_id: uuid.UUID,
        *,
        api_key_id: uuid.UUID | None = None,
        ip_address: str | None = None,
    ) -> FileRecord:
        row = await self.get_owned_file(db, user_id, file_id, allow_deleted=False)
        row.deleted_at = utcnow()
        await db.flush()
        await write_audit_log(
            db,
            action="file.soft_delete",
            resource_type="file",
            resource_id=str(row.id),
            status="success",
            user_id=user_id,
            api_key_id=api_key_id,
            ip_address=ip_address,
            details={"filename": row.original_filename},
        )
        return row

    async def restore_file(
        self,
        db: AsyncSession,
        user_id: uuid.UUID,
        file_id: uuid.UUID,
        *,
        api_key_id: uuid.UUID | None = None,
        ip_address: str | None = None,
    ) -> FileRecord:
        row = await self.get_owned_file(db, user_id, file_id, allow_deleted=True)
        if row.deleted_at is None:
            return row

        meta = row.file_metadata or {}
        grace_days = meta.get("soft_delete_grace_days")
        if grace_days is None:
            file_type = classify_file_type(row.mime_type, row.original_filename)
            plan_val = str(meta["plan"]) if meta.get("plan") is not None else None
            resolved = await self.resolve_retention(
                db,
                user_id=user_id,
                file_type=file_type,
                artifact_type=row.artifact_type,
                plan=plan_val,
            )
            grace_days = resolved.soft_delete_grace_days

        deleted_at_utc = _ensure_utc(row.deleted_at)
        assert deleted_at_utc is not None
        deadline = deleted_at_utc + timedelta(days=int(grace_days))
        if utcnow() > deadline:
            raise ArtifactGraceExpiredError(
                "File soft-delete grace period has expired and cannot be restored"
            )

        row.deleted_at = None
        await db.flush()
        await write_audit_log(
            db,
            action="file.restore",
            resource_type="file",
            resource_id=str(row.id),
            status="success",
            user_id=user_id,
            api_key_id=api_key_id,
            ip_address=ip_address,
            details={"filename": row.original_filename},
        )
        return row

    async def list_policies(self, db: AsyncSession) -> list[RetentionPolicy]:
        stmt = select(RetentionPolicy).order_by(
            RetentionPolicy.scope_type.asc(), RetentionPolicy.scope_value.asc()
        )
        return list((await db.scalars(stmt)).all())

    async def upsert_policies(
        self,
        db: AsyncSession,
        specs: list[RetentionPolicySpec],
        *,
        actor_user_id: uuid.UUID | None = None,
        api_key_id: uuid.UUID | None = None,
        ip_address: str | None = None,
    ) -> list[RetentionPolicy]:
        updated: list[RetentionPolicy] = []
        for spec in specs:
            scope_type = spec.scope_type.strip().lower()
            if scope_type not in _SCOPE_PRECEDENCE:
                raise ValueError(f"Unsupported scope_type: {scope_type}")
            scope_value = spec.scope_value.strip()
            existing = await db.scalar(
                select(RetentionPolicy).where(
                    RetentionPolicy.scope_type == scope_type,
                    RetentionPolicy.scope_value == scope_value,
                )
            )
            if existing is None:
                row = RetentionPolicy(
                    scope_type=scope_type,
                    scope_value=scope_value,
                    policy_name=spec.policy_name.strip(),
                    ttl_days=spec.ttl_days,
                    soft_delete_grace_days=spec.soft_delete_grace_days,
                    auto_purge=spec.auto_purge,
                    is_active=spec.is_active,
                    description=spec.description,
                )
                db.add(row)
                updated.append(row)
            else:
                existing.policy_name = spec.policy_name.strip()
                existing.ttl_days = spec.ttl_days
                existing.soft_delete_grace_days = spec.soft_delete_grace_days
                existing.auto_purge = spec.auto_purge
                existing.is_active = spec.is_active
                existing.description = spec.description
                existing.updated_at = utcnow()
                updated.append(existing)

        await db.flush()
        if actor_user_id is not None:
            await write_audit_log(
                db,
                action="admin.retention_policy.upsert",
                resource_type="retention_policy",
                status="success",
                user_id=actor_user_id,
                api_key_id=api_key_id,
                ip_address=ip_address,
                details={
                    "count": len(updated),
                    "scopes": [f"{p.scope_type}:{p.scope_value}" for p in updated],
                },
            )
        return updated
