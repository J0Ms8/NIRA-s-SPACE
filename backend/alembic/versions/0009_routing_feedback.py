"""Add routing_feedback table for user routing feedback governance.

Revision ID: 0009_routing_feedback
Revises: 0008_wave1_async_tasks_rag
Create Date: 2026-12-09
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0009_routing_feedback"
down_revision: str | Sequence[str] | None = "0008_wave1_async_tasks_rag"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    json_type = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")
    op.create_table(
        "routing_feedback",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("conversation_id", sa.Uuid(), nullable=True),
        sa.Column("message_id", sa.Uuid(), nullable=True),
        sa.Column("request_id", sa.String(length=128), nullable=True),
        sa.Column("execution_id", sa.Uuid(), nullable=True),
        sa.Column("idempotency_key", sa.String(length=128), nullable=True),
        sa.Column("model_id", sa.String(length=128), nullable=True),
        sa.Column("engine_id", sa.String(length=64), nullable=True),
        sa.Column("decision_engine_version", sa.String(length=128), nullable=True),
        sa.Column(
            "original_request_analysis",
            json_type,
            nullable=False,
            server_default=sa.text("'{}'"),
        ),
        sa.Column("feedback_category", sa.String(length=64), nullable=False),
        sa.Column(
            "suggested_correction",
            json_type,
            nullable=False,
            server_default=sa.text("'{}'"),
        ),
        sa.Column("user_comment", sa.Text(), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="pending"),
        sa.Column("reviewed_by", sa.Uuid(), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["conversation_id"], ["conversations.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["message_id"], ["messages.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["reviewed_by"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "user_id",
            "idempotency_key",
            name="uq_routing_feedback_user_idempotency",
        ),
    )
    op.create_index("ix_routing_feedback_user_id", "routing_feedback", ["user_id"])
    op.create_index("ix_routing_feedback_conversation_id", "routing_feedback", ["conversation_id"])
    op.create_index("ix_routing_feedback_message_id", "routing_feedback", ["message_id"])
    op.create_index("ix_routing_feedback_status", "routing_feedback", ["status"])
    op.create_index("ix_routing_feedback_created_at", "routing_feedback", ["created_at"])


def downgrade() -> None:
    op.drop_index("ix_routing_feedback_created_at", table_name="routing_feedback")
    op.drop_index("ix_routing_feedback_status", table_name="routing_feedback")
    op.drop_index("ix_routing_feedback_message_id", table_name="routing_feedback")
    op.drop_index("ix_routing_feedback_conversation_id", table_name="routing_feedback")
    op.drop_index("ix_routing_feedback_user_id", table_name="routing_feedback")
    op.drop_table("routing_feedback")
