"""Add Block 3 context memory, message artifacts, and retention policies.

Revision ID: 0007_block3_context_artifacts
Revises: 0006_block2_identity_metering
Create Date: 2026-12-08
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0007_block3_context_artifacts"
down_revision: str | Sequence[str] | None = "0006_block2_identity_metering"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("conversations", sa.Column("summary_text", sa.Text(), nullable=True))
    op.add_column(
        "conversations",
        sa.Column("summary_updated_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "conversations",
        sa.Column(
            "structured_memory",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
    )
    op.add_column(
        "conversations",
        sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "conversations",
        sa.Column("last_message_at", sa.DateTime(timezone=True), nullable=True),
    )

    op.add_column("messages", sa.Column("execution_id", sa.Uuid(), nullable=True))
    op.add_column(
        "messages",
        sa.Column(
            "artifact_ids",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
    )
    op.add_column(
        "messages",
        sa.Column(
            "context_meta",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
        ),
    )
    op.create_index("ix_messages_execution_id", "messages", ["execution_id"])

    op.add_column(
        "files",
        sa.Column(
            "artifact_type",
            sa.String(length=32),
            nullable=False,
            server_default="upload",
        ),
    )
    op.add_column(
        "files",
        sa.Column(
            "retention_policy",
            sa.String(length=64),
            nullable=False,
            server_default="default",
        ),
    )
    op.add_column(
        "files",
        sa.Column(
            "retention_source",
            sa.String(length=32),
            nullable=False,
            server_default="system_default",
        ),
    )
    op.add_column(
        "files",
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "files",
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "files",
        sa.Column("source_execution_id", sa.Uuid(), nullable=True),
    )
    op.add_column(
        "files",
        sa.Column("source_model_id", sa.String(length=128), nullable=True),
    )
    op.create_index("ix_files_expires_at", "files", ["expires_at"])
    op.create_index("ix_files_deleted_at", "files", ["deleted_at"])

    op.create_table(
        "message_artifacts",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "message_id",
            sa.Uuid(),
            sa.ForeignKey("messages.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "file_id",
            sa.Uuid(),
            sa.ForeignKey("files.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "role",
            sa.String(length=16),
            nullable=False,
            server_default="input",
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "message_id",
            "file_id",
            "role",
            name="uq_message_artifacts_msg_file_role",
        ),
    )
    op.create_index(
        "ix_message_artifacts_message_id",
        "message_artifacts",
        ["message_id"],
    )
    op.create_index(
        "ix_message_artifacts_file_id",
        "message_artifacts",
        ["file_id"],
    )

    op.create_table(
        "retention_policies",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("scope_type", sa.String(length=32), nullable=False),
        sa.Column("scope_value", sa.String(length=128), nullable=False),
        sa.Column(
            "policy_name",
            sa.String(length=64),
            nullable=False,
            server_default="default",
        ),
        sa.Column("ttl_days", sa.Integer(), nullable=True),
        sa.Column(
            "soft_delete_grace_days",
            sa.Integer(),
            nullable=False,
            server_default="30",
        ),
        sa.Column(
            "auto_purge",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
        sa.Column(
            "is_active",
            sa.Boolean(),
            nullable=False,
            server_default=sa.true(),
        ),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "scope_type",
            "scope_value",
            name="uq_retention_policies_scope",
        ),
    )


def downgrade() -> None:
    op.drop_table("retention_policies")

    op.drop_index("ix_message_artifacts_file_id", table_name="message_artifacts")
    op.drop_index("ix_message_artifacts_message_id", table_name="message_artifacts")
    op.drop_table("message_artifacts")

    op.drop_index("ix_files_deleted_at", table_name="files")
    op.drop_index("ix_files_expires_at", table_name="files")
    op.drop_column("files", "source_model_id")
    op.drop_column("files", "source_execution_id")
    op.drop_column("files", "deleted_at")
    op.drop_column("files", "expires_at")
    op.drop_column("files", "retention_source")
    op.drop_column("files", "retention_policy")
    op.drop_column("files", "artifact_type")

    op.drop_index("ix_messages_execution_id", table_name="messages")
    op.drop_column("messages", "context_meta")
    op.drop_column("messages", "artifact_ids")
    op.drop_column("messages", "execution_id")

    op.drop_column("conversations", "last_message_at")
    op.drop_column("conversations", "archived_at")
    op.drop_column("conversations", "structured_memory")
    op.drop_column("conversations", "summary_updated_at")
    op.drop_column("conversations", "summary_text")
