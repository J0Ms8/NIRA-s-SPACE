"""Add external_user_id to users and operation metering + outbox tables.

Revision ID: 0006_block2_identity_metering
Revises: 0005_model_catalog_governance
Create Date: 2026-12-08
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0006_block2_identity_metering"
down_revision: str | Sequence[str] | None = "0005_model_catalog_governance"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("external_user_id", sa.String(length=128), nullable=True),
    )
    op.create_index(
        "ix_users_external_user_id",
        "users",
        ["external_user_id"],
        unique=True,
    )

    op.create_table(
        "operation_usage_records",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("execution_id", sa.Uuid(), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=True),
        sa.Column(
            "user_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("external_user_id", sa.String(length=128), nullable=True),
        sa.Column(
            "conversation_id",
            sa.Uuid(),
            sa.ForeignKey("conversations.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("message_id", sa.Uuid(), nullable=True),
        sa.Column("request_id", sa.String(length=64), nullable=False),
        sa.Column("model_id", sa.String(length=128), nullable=True),
        sa.Column("engine_id", sa.String(length=64), nullable=True),
        sa.Column("operation_type", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column(
            "measurement_quality",
            sa.String(length=32),
            nullable=False,
            server_default="unavailable",
        ),
        sa.Column(
            "token_usage",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "media_usage",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "artifact_ids",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("latency_ms", sa.Float(), nullable=True),
        sa.Column("external_operation_id", sa.String(length=128), nullable=True),
        sa.Column("error_type", sa.String(length=128), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "user_id",
            "idempotency_key",
            name="uq_operation_usage_user_idempotency",
        ),
    )
    op.create_index(
        "ix_operation_usage_records_execution_id",
        "operation_usage_records",
        ["execution_id"],
        unique=True,
    )
    op.create_index(
        "ix_operation_usage_records_user_id",
        "operation_usage_records",
        ["user_id"],
    )
    op.create_index(
        "ix_operation_usage_records_external_user_id",
        "operation_usage_records",
        ["external_user_id"],
    )
    op.create_index(
        "ix_operation_usage_records_conversation_id",
        "operation_usage_records",
        ["conversation_id"],
    )
    op.create_index(
        "ix_operation_usage_records_message_id",
        "operation_usage_records",
        ["message_id"],
    )
    op.create_index(
        "ix_operation_usage_records_request_id",
        "operation_usage_records",
        ["request_id"],
    )
    op.create_index(
        "ix_operation_usage_records_model_id",
        "operation_usage_records",
        ["model_id"],
    )
    op.create_index(
        "ix_operation_usage_records_external_operation_id",
        "operation_usage_records",
        ["external_operation_id"],
    )
    op.create_index(
        "ix_operation_usage_records_created_at",
        "operation_usage_records",
        ["created_at"],
    )

    op.create_table(
        "execution_metering_outbox",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("execution_id", sa.Uuid(), nullable=False),
        sa.Column(
            "event_type",
            sa.String(length=64),
            nullable=False,
            server_default="operation.completed",
        ),
        sa.Column(
            "payload",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "status",
            sa.String(length=32),
            nullable=False,
            server_default="pending",
        ),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("external_operation_id", sa.String(length=128), nullable=True),
        sa.Column("next_retry_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "ix_execution_metering_outbox_execution_id",
        "execution_metering_outbox",
        ["execution_id"],
        unique=True,
    )
    op.create_index(
        "ix_execution_metering_outbox_status",
        "execution_metering_outbox",
        ["status"],
    )
    op.create_index(
        "ix_execution_metering_outbox_created_at",
        "execution_metering_outbox",
        ["created_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_execution_metering_outbox_created_at", table_name="execution_metering_outbox")
    op.drop_index("ix_execution_metering_outbox_status", table_name="execution_metering_outbox")
    op.drop_index(
        "ix_execution_metering_outbox_execution_id",
        table_name="execution_metering_outbox",
    )
    op.drop_table("execution_metering_outbox")

    op.drop_index("ix_operation_usage_records_created_at", table_name="operation_usage_records")
    op.drop_index(
        "ix_operation_usage_records_external_operation_id",
        table_name="operation_usage_records",
    )
    op.drop_index("ix_operation_usage_records_model_id", table_name="operation_usage_records")
    op.drop_index("ix_operation_usage_records_request_id", table_name="operation_usage_records")
    op.drop_index("ix_operation_usage_records_message_id", table_name="operation_usage_records")
    op.drop_index(
        "ix_operation_usage_records_conversation_id",
        table_name="operation_usage_records",
    )
    op.drop_index(
        "ix_operation_usage_records_external_user_id",
        table_name="operation_usage_records",
    )
    op.drop_index("ix_operation_usage_records_user_id", table_name="operation_usage_records")
    op.drop_index("ix_operation_usage_records_execution_id", table_name="operation_usage_records")
    op.drop_table("operation_usage_records")

    op.drop_index("ix_users_external_user_id", table_name="users")
    op.drop_column("users", "external_user_id")
