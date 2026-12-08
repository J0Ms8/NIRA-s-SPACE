from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from app.core.metering.schemas import OperationMeteringEvent


@dataclass
class ExternalReportResult:
    accepted: bool
    external_operation_id: str | None
    status: str
    error: str | None = None
    sandbox: bool = False


@runtime_checkable
class ExternalPlatformGateway(Protocol):
    """Port abstracting external platform operation reporting (zero invented external URLs)."""

    async def report_operation(self, event: OperationMeteringEvent) -> ExternalReportResult:
        ...

    async def health(self) -> dict[str, Any]:
        ...


class SandboxExternalPlatformAdapter:
    """Deterministic local/sandbox adapter returning idempotent sandbox operation IDs."""

    async def report_operation(self, event: OperationMeteringEvent) -> ExternalReportResult:
        return ExternalReportResult(
            accepted=True,
            external_operation_id=f"sandbox_{event.execution_id}",
            status="delivered",
            error=None,
            sandbox=True,
        )

    async def health(self) -> dict[str, Any]:
        return {
            "mode": "sandbox",
            "healthy": True,
            "adapter": "SandboxExternalPlatformAdapter",
            "detail": (
                "Sandbox external platform adapter active; "
                "operations acknowledged locally with deterministic IDs"
            ),
        }
