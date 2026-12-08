import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.metering.schemas import OperationMeteringEvent
from app.integrations.external_platform.gateway import (
    ExternalPlatformGateway,
    ExternalReportResult,
)
from app.storage.models import ExecutionMeteringOutbox, OperationUsageRecord

logger = logging.getLogger("nira.metering.outbox")


class OutboxDispatcher:
    """Dispatches pending/failed metering outbox events with exponential retry backoff."""

    def __init__(
        self,
        gateway: ExternalPlatformGateway,
        *,
        max_attempts: int = 5,
        base_backoff_seconds: float = 5.0,
    ) -> None:
        self.gateway = gateway
        self.max_attempts = max(1, max_attempts)
        self.base_backoff_seconds = max(0.1, base_backoff_seconds)

    async def dispatch_item(
        self,
        db: AsyncSession,
        outbox_row: ExecutionMeteringOutbox,
        *,
        usage_row: OperationUsageRecord | None = None,
    ) -> ExternalReportResult:
        now = datetime.now(UTC)
        outbox_row.attempts += 1
        try:
            event = OperationMeteringEvent.model_validate(outbox_row.payload)
            result = await self.gateway.report_operation(event)
        except Exception as exc:
            logger.warning(
                "External platform delivery raised error (execution_id=%s, attempt=%s): %s",
                outbox_row.execution_id,
                outbox_row.attempts,
                exc,
            )
            result = ExternalReportResult(
                accepted=False,
                external_operation_id=None,
                status="failed",
                error=str(exc),
                sandbox=False,
            )

        if result.accepted:
            outbox_row.status = "delivered"
            outbox_row.external_operation_id = result.external_operation_id
            outbox_row.delivered_at = now
            outbox_row.last_error = None
            outbox_row.next_retry_at = None

            target_usage = usage_row
            if target_usage is None:
                target_usage = await db.scalar(
                    select(OperationUsageRecord).where(
                        OperationUsageRecord.execution_id == outbox_row.execution_id
                    )
                )
            if target_usage is not None and result.external_operation_id is not None:
                target_usage.external_operation_id = result.external_operation_id
        else:
            outbox_row.last_error = (result.error or "External platform rejected event")[:1000]
            if outbox_row.attempts >= self.max_attempts:
                outbox_row.status = "dead_letter"
                outbox_row.next_retry_at = None
            else:
                outbox_row.status = "failed"
                delay = self.base_backoff_seconds * (2 ** max(0, outbox_row.attempts - 1))
                outbox_row.next_retry_at = now + timedelta(seconds=delay)

        await db.flush()
        return result

    async def flush_pending(
        self,
        db: AsyncSession,
        *,
        limit: int = 50,
        ignore_backoff: bool = False,
    ) -> dict[str, int]:
        now = datetime.now(UTC)
        stmt = select(ExecutionMeteringOutbox).where(
            ExecutionMeteringOutbox.status.in_(["pending", "failed"])
        )
        if not ignore_backoff:
            stmt = stmt.where(
                or_(
                    ExecutionMeteringOutbox.next_retry_at.is_(None),
                    ExecutionMeteringOutbox.next_retry_at <= now,
                )
            )
        stmt = stmt.order_by(ExecutionMeteringOutbox.created_at.asc()).limit(limit)
        rows = (await db.scalars(stmt)).all()

        summary = {
            "processed": 0,
            "delivered": 0,
            "failed": 0,
            "dead_letter": 0,
        }
        for row in rows:
            summary["processed"] += 1
            await self.dispatch_item(db, row)
            if row.status == "delivered":
                summary["delivered"] += 1
            elif row.status == "dead_letter":
                summary["dead_letter"] += 1
            else:
                summary["failed"] += 1

        if db.in_transaction():
            await db.commit()
        return summary
