from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, Field

MetricProvenance = Literal["measured", "estimated", "unavailable"]
ServiceStatus = Literal["healthy", "degraded", "unavailable"]


class MetricValue[T](BaseModel):
    value: T | None = None
    unit: str | None = None
    source: MetricProvenance
    observed_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    note: str | None = None


class GpuDeviceTelemetry(BaseModel):
    index: int
    name: str
    vram_total_mib: MetricValue[int]
    vram_used_mib: MetricValue[int]
    vram_free_mib: MetricValue[int]
    utilization_pct: MetricValue[int]
    temperature_c: MetricValue[int]
    driver_version: str | None = None


class ServiceProbeResult(BaseModel):
    name: str
    status: ServiceStatus
    source: MetricProvenance
    latency_ms: MetricValue[float]
    detail: str
    metadata: dict[str, str | int | float | bool | list[str]] = Field(default_factory=dict)


class QueueLaneInfo(BaseModel):
    lane_type: Literal["inference", "async_task"]
    key_pattern: str
    purpose: str
    depth: MetricValue[int]


class SystemHealthResponse(BaseModel):
    status: ServiceStatus
    environment: str
    active_model_profile: str
    app_version: str
    observed_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    host_resources: dict[str, MetricValue[float | int]]
    gpus: list[GpuDeviceTelemetry]
    gpu_probe_status: MetricProvenance
    gpu_probe_note: str | None = None
    services: dict[str, ServiceProbeResult]
    queue_lanes: list[QueueLaneInfo]
