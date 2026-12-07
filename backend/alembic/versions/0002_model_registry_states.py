"""Add explicit operational state columns to models table.

Revision ID: 0002_model_registry_states
Revises: 0001_initial_schema
Create Date: 2026-12-04
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0002_model_registry_states"
down_revision: str | Sequence[str] | None = "0001_initial_schema"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "models",
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
    )
    op.add_column(
        "models",
        sa.Column(
            "runtime_available", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
    )
    op.add_column(
        "models",
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column(
        "models",
        sa.Column(
            "health_status",
            sa.String(length=32),
            nullable=False,
            server_default="unknown",
        ),
    )


def downgrade() -> None:
    op.drop_column("models", "health_status")
    op.drop_column("models", "is_active")
    op.drop_column("models", "runtime_available")
    op.drop_column("models", "enabled")
