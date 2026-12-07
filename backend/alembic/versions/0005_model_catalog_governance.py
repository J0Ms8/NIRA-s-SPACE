"""Add catalog governance columns and nullable context_window to models table.

Revision ID: 0005_model_catalog_governance
Revises: 0004_decision_engine_trace
Create Date: 2026-12-07
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0005_model_catalog_governance"
down_revision: str | Sequence[str] | None = "0004_decision_engine_trace"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("models", sa.Column("model_family", sa.String(length=64), nullable=True))
    op.add_column("models", sa.Column("revision", sa.String(length=64), nullable=True))
    op.add_column("models", sa.Column("source_url", sa.String(length=512), nullable=True))
    op.add_column("models", sa.Column("license", sa.String(length=128), nullable=True))
    op.add_column("models", sa.Column("parameter_count", sa.String(length=128), nullable=True))
    op.add_column("models", sa.Column("precision", sa.String(length=64), nullable=True))
    op.add_column("models", sa.Column("engine_version", sa.String(length=128), nullable=True))
    op.add_column("models", sa.Column("minimum_vram_gb", sa.Float(), nullable=True))
    op.add_column(
        "models",
        sa.Column(
            "supported_profiles",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
    )
    op.add_column(
        "models", sa.Column("maximum_resolution", sa.String(length=128), nullable=True)
    )
    op.add_column(
        "models", sa.Column("maximum_video_duration_sec", sa.Float(), nullable=True)
    )
    op.add_column(
        "models",
        sa.Column(
            "download_status",
            sa.String(length=32),
            nullable=False,
            server_default="not_downloaded",
        ),
    )
    op.add_column(
        "models",
        sa.Column(
            "validation_status",
            sa.String(length=32),
            nullable=False,
            server_default="unvalidated",
        ),
    )
    op.add_column(
        "models",
        sa.Column(
            "availability_status",
            sa.String(length=32),
            nullable=False,
            server_default="catalogued",
        ),
    )
    op.alter_column(
        "models",
        "context_window",
        existing_type=sa.Integer(),
        nullable=True,
    )
    op.create_index(
        "ix_models_governance_routable",
        "models",
        ["enabled", "download_status", "validation_status", "availability_status"],
    )


def downgrade() -> None:
    op.drop_index("ix_models_governance_routable", table_name="models")
    op.execute(sa.text("UPDATE models SET context_window = 4096 WHERE context_window IS NULL"))
    op.alter_column(
        "models",
        "context_window",
        existing_type=sa.Integer(),
        nullable=False,
    )
    op.drop_column("models", "availability_status")
    op.drop_column("models", "validation_status")
    op.drop_column("models", "download_status")
    op.drop_column("models", "maximum_video_duration_sec")
    op.drop_column("models", "maximum_resolution")
    op.drop_column("models", "supported_profiles")
    op.drop_column("models", "minimum_vram_gb")
    op.drop_column("models", "engine_version")
    op.drop_column("models", "precision")
    op.drop_column("models", "parameter_count")
    op.drop_column("models", "license")
    op.drop_column("models", "source_url")
    op.drop_column("models", "revision")
    op.drop_column("models", "model_family")
