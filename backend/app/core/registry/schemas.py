from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

from app.config.model_profiles import GPUAssignment, ModelModalities
from app.inference.schemas import ModelCapabilities
from app.observability.schemas import MetricValue


class ModelRegisterRequest(BaseModel):
    model_id: str = Field(min_length=2, max_length=128)
    name: str = Field(min_length=2, max_length=255)
    description: str = ""
    provider: str = Field(min_length=2, max_length=64)
    runtime: Literal["ollama", "vllm", "future"]
    model_name: str = Field(min_length=1, max_length=255)
    endpoint: str = Field(min_length=4, max_length=512)
    modalities: ModelModalities
    capabilities: list[str] = Field(default_factory=lambda: ["text", "chat", "streaming"])
    estimated_size_gb: float = Field(gt=0)
    estimated_vram_gb: float = Field(gt=0)
    quantization: str = "unknown"
    gpu_assignment: GPUAssignment
    residency_policy: Literal["always_resident", "resident_on_demand", "cpu_fallback"] = (
        "resident_on_demand"
    )
    priority: int = 50
    context_window: int = Field(default=4096, gt=0)
    max_concurrency: int = Field(default=1, ge=1)
    enabled: bool = True
    experimental_local: bool = False
    inference_config: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_vram_limit(self) -> "ModelRegisterRequest":
        max_budget = (
            self.gpu_assignment.max_vram_gb * self.gpu_assignment.tensor_parallel_size
        )
        if self.estimated_vram_gb > max_budget:
            raise ValueError("estimated_vram_gb exceeds assigned GPU max_vram_gb budget")
        return self


class ModelUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=255)
    description: str | None = None
    endpoint: str | None = Field(default=None, min_length=4, max_length=512)
    modalities: ModelModalities | None = None
    capabilities: list[str] | None = None
    estimated_vram_gb: float | None = Field(default=None, gt=0)
    quantization: str | None = None
    gpu_assignment: GPUAssignment | None = None
    residency_policy: Literal["always_resident", "resident_on_demand", "cpu_fallback"] | None = (
        None
    )
    priority: int | None = None
    context_window: int | None = Field(default=None, gt=0)
    max_concurrency: int | None = Field(default=None, ge=1)
    enabled: bool | None = None
    inference_config: dict[str, Any] | None = None


class ModelPublicResponse(BaseModel):
    """Public/API representation — intentionally hides raw internal runtime endpoint URLs."""

    model_id: str
    name: str
    description: str
    provider: str
    runtime: str
    model_name: str
    modalities: ModelModalities
    capabilities: list[str]
    capability_flags: ModelCapabilities
    estimated_size_gb: float
    estimated_vram_gb: float
    quantization: str
    gpu_assignment: GPUAssignment
    tensor_parallel_size: int
    residency_policy: str
    context_window: int
    max_concurrency: int
    priority: int
    enabled: bool
    runtime_available: bool
    is_active: bool
    health_status: str
    routable: bool
    status: str
    experimental_local: bool
    inference_config: dict[str, Any]
    last_health_check_at: datetime | None
    updated_at: datetime


class RuntimeHealthSummary(BaseModel):
    runtime: str
    healthy: bool
    status: str
    source: str
    latency_ms: MetricValue[float]
    available_models: list[str]
    active_models: list[str]
    detail: str


class ModelsHealthResponse(BaseModel):
    checked_at: datetime
    runtimes: list[RuntimeHealthSummary]
    models: list[ModelPublicResponse]
