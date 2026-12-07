"""Add Phase 3 routing trace columns to routing_logs table.

Revision ID: 0003_routing_logs_trace_fields
Revises: 0002_model_registry_states
Create Date: 2026-12-04
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0003_routing_logs_trace_fields"
down_revision: str | Sequence[str] | None = "0002_model_registry_states"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "routing_logs",
        sa.Column(
            "conversation_id",
            sa.Uuid(),
            sa.ForeignKey("conversations.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.add_column(
        "routing_logs",
        sa.Column("task_type", sa.String(length=64), nullable=False, server_default="general"),
    )
    op.add_column(
        "routing_logs",
        sa.Column(
            "required_capabilities",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
    )
    op.add_column(
        "routing_logs",
        sa.Column("selected_runtime", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "routing_logs",
        sa.Column("selection_reason", sa.Text(), nullable=False, server_default=""),
    )
    op.add_column(
        "routing_logs",
        sa.Column("fallback_reason", sa.Text(), nullable=True),
    )
    op.add_column(
        "routing_logs",
        sa.Column(
            "classification_method",
            sa.String(length=32),
            nullable=False,
            server_default="deterministic",
        ),
    )
    op.add_column(
        "routing_logs",
        sa.Column("classification_confidence", sa.Float(), nullable=True),
    )
    op.add_column(
        "routing_logs",
        sa.Column(
            "execution_supported",
            sa.Boolean(),
            nullable=False,
            server_default=sa.true(),
        ),
    )


def downgrade() -> None:
    op.drop_column("routing_logs", "execution_supported")
    op.drop_column("routing_logs", "classification_confidence")
    op.drop_column("routing_logs", "classification_method")
    op.drop_column("routing_logs", "fallback_reason")
    op.drop_column("routing_logs", "selection_reason")
    op.drop_column("routing_logs", "selected_runtime")
    op.drop_column("routing_logs", "required_capabilities")
    op.drop_column("routing_logs", "task_type")
    op.drop_column("routing_logs", "conversation_id")
