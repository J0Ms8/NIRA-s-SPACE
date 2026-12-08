import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.inference.schemas import ChatMessage

RetentionScopeType = Literal["global", "file_type", "artifact_type", "plan", "user"]
FileTypeCategory = Literal["image", "video", "audio", "document", "archive", "other"]


class ArtifactReference(BaseModel):
    """Metadata reference for an uploaded or generated artifact."""

    file_id: uuid.UUID
    filename: str
    mime_type: str
    file_type: FileTypeCategory = "other"
    artifact_type: str = "upload"
    role: Literal["input", "output"] = "input"
    size_bytes: int | None = None
    source_model_id: str | None = None
    source_execution_id: uuid.UUID | None = None
    summary: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime | None = None
    inherited: bool = False


class ConversationSummary(BaseModel):
    """Server-side conversation summary snapshot."""

    conversation_id: uuid.UUID
    summary_text: str | None = None
    summary_updated_at: datetime | None = None
    turn_count: int = 0


class StructuredMemory(BaseModel):
    """Deterministic structured memory maintained per conversation."""

    active_topic: str | None = None
    key_entities: list[str] = Field(default_factory=list)
    preferred_language: str | None = None
    turn_count: int = 0
    recent_artifacts: list[dict[str, Any]] = Field(default_factory=list)
    notes: dict[str, Any] = Field(default_factory=dict)


class RetentionPolicySpec(BaseModel):
    """Configurable retention policy rule for admin upsert."""

    scope_type: RetentionScopeType
    scope_value: str = Field(min_length=1, max_length=128)
    policy_name: str = Field(default="default", min_length=1, max_length=64)
    ttl_days: int | None = Field(default=30, ge=0)
    soft_delete_grace_days: int = Field(default=30, ge=0)
    auto_purge: bool = False
    is_active: bool = True
    description: str | None = None


class RetentionResolution(BaseModel):
    """Resolved retention decision applied when storing an artifact."""

    policy_name: str
    retention_source: str
    scope_type: str
    scope_value: str
    ttl_days: int | None = None
    soft_delete_grace_days: int = 30
    auto_purge: bool = False
    expires_at: datetime | None = None


class ContextPackage(BaseModel):
    """Server-assembled context package projected to an inference runtime."""

    user_id: uuid.UUID
    conversation_id: uuid.UUID | None = None
    use_server_context: bool = True
    summary: ConversationSummary | None = None
    structured_memory: StructuredMemory = Field(default_factory=StructuredMemory)
    recent_messages: list[ChatMessage] = Field(default_factory=list)
    active_artifacts: list[ArtifactReference] = Field(default_factory=list)
    explicit_artifact_ids: list[uuid.UUID] = Field(default_factory=list)
    inherited_artifact_ids: list[uuid.UUID] = Field(default_factory=list)
    assembled_messages: list[ChatMessage] = Field(default_factory=list)
    estimated_tokens: int = 0
    max_context_tokens: int = 4096
    truncated_history_count: int = 0
    context_meta: dict[str, Any] = Field(default_factory=dict)
