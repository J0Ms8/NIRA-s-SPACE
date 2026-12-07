"""Add Phase 3 Decision Engine trace fields to routing_logs table.

Revision ID: 0004_decision_engine_trace_fields
Revises: 0003_routing_logs_trace_fields
Create Date: 2026-12-04
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0004_decision_engine_trace"
down_revision: str | Sequence[str] | None = "0003_routing_logs_trace_fields"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "routing_logs",
        sa.Column("input_language", sa.String(length=16), nullable=False, server_default="unknown"),
    )
    op.add_column(
        "routing_logs",
        sa.Column(
            "decision_engine",
            sa.String(length=32),
            nullable=False,
            server_default="deterministic",
        ),
    )
    op.add_column(
        "routing_logs",
        sa.Column("decision_checkpoint", sa.String(length=128), nullable=True),
    )
    op.add_column(
        "routing_logs",
        sa.Column("policy_outcome", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "routing_logs",
        sa.Column("selected_route", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "routing_logs",
        sa.Column("decision_trace", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("routing_logs", "decision_trace")
    op.drop_column("routing_logs", "selected_route")
    op.drop_column("routing_logs", "policy_outcome")
    op.drop_column("routing_logs", "decision_checkpoint")
    op.drop_column("routing_logs", "decision_engine")
    op.drop_column("routing_logs", "input_language")
