"""Add Wave 1 async media task fields, BigInteger file size, and pgvector HNSW index.

Revision ID: 0008_wave1_async_tasks_rag
Revises: 0007_block3_context_artifacts
Create Date: 2026-12-08
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0008_wave1_async_tasks_rag"
down_revision: str | Sequence[str] | None = "0007_block3_context_artifacts"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("tasks", sa.Column("execution_id", sa.Uuid(), nullable=True))
    op.add_column("tasks", sa.Column("request_id", sa.String(length=128), nullable=True))
    op.add_column("tasks", sa.Column("engine_id", sa.String(length=64), nullable=True))
    op.add_column("tasks", sa.Column("idempotency_key", sa.String(length=128), nullable=True))
    op.add_column(
        "tasks",
        sa.Column("progress_pct", sa.Float(), nullable=False, server_default="0.0"),
    )
    op.add_column(
        "tasks",
        sa.Column("attempt_count", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column(
        "tasks",
        sa.Column("max_retries", sa.Integer(), nullable=False, server_default="1"),
    )
    op.add_column(
        "tasks",
        sa.Column("timeout_seconds", sa.Float(), nullable=False, server_default="300.0"),
    )
    op.add_column(
        "tasks",
        sa.Column(
            "output_artifact_ids",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
    )
    op.add_column(
        "tasks",
        sa.Column("cancel_requested_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "tasks",
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
    )
    op.create_index("ix_tasks_execution_id", "tasks", ["execution_id"])
    op.create_unique_constraint(
        "uq_tasks_user_idempotency", "tasks", ["user_id", "idempotency_key"]
    )

    op.alter_column(
        "files",
        "size_bytes",
        existing_type=sa.Integer(),
        type_=sa.BigInteger(),
        existing_nullable=False,
    )

    op.execute(
        sa.text(
            "CREATE INDEX IF NOT EXISTS ix_document_chunks_embedding_hnsw "
            "ON document_chunks USING hnsw (embedding vector_cosine_ops)"
        )
    )


def downgrade() -> None:
    op.execute(sa.text("DROP INDEX IF EXISTS ix_document_chunks_embedding_hnsw"))
    op.alter_column(
        "files",
        "size_bytes",
        existing_type=sa.BigInteger(),
        type_=sa.Integer(),
        existing_nullable=False,
    )
    op.drop_constraint("uq_tasks_user_idempotency", "tasks", type_="unique")
    op.drop_index("ix_tasks_execution_id", table_name="tasks")
    op.drop_column("tasks", "updated_at")
    op.drop_column("tasks", "cancel_requested_at")
    op.drop_column("tasks", "output_artifact_ids")
    op.drop_column("tasks", "timeout_seconds")
    op.drop_column("tasks", "max_retries")
    op.drop_column("tasks", "attempt_count")
    op.drop_column("tasks", "progress_pct")
    op.drop_column("tasks", "idempotency_key")
    op.drop_column("tasks", "engine_id")
    op.drop_column("tasks", "request_id")
    op.drop_column("tasks", "execution_id")
