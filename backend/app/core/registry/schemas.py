from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

from app.config.model_profiles import GPUAssignment, ModelModalities
from app.inference.schemas import ModelCapabilities
from app.observability.schemas import MetricValue

SupportedRuntime = Literal[
    "ollama",
    "vllm",
    "diffusers",
    "wan2.2-pytorch",
    "qwen-asr",
    "qwen-tts",
    "tei",
    "sentence-transformers",
    "future",
]
DownloadStatus = Literal["not_downloaded", "downloading", "downloaded", "failed"]
ValidationStatus = Literal["unvalidated", "validating", "validated", "failed"]
AvailabilityStatus = Literal[
    "catalogued",
    "downloaded",
    "validated",
    "available",
    "unavailable",
    "failed",
    "disabled",
]
UsageMode = Literal["both", "auto", "manual"]


class ModelRegisterRequest(BaseModel):
    model_id: str = Field(min_length=2, max_length=128)
    name: str = Field(min_length=2, max_length=255)
    description: str = ""
    provider: str = Field(min_length=2, max_length=64)
    runtime: SupportedRuntime
    model_name: str = Field(min_length=1, max_length=255)
    endpoint: str = Field(default="", max_length=512)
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
    context_window: int | None = Field(default=None, gt=0)
    max_concurrency: int = Field(default=1, ge=1)
    enabled: bool = False
    experimental_local: bool = False
    inference_config: dict[str, Any] = Field(default_factory=dict)
    model_family: str | None = Field(default=None, max_length=64)
    revision: str | None = Field(default=None, max_length=64)
    source_url: str | None = Field(default=None, max_length=512)
    license: str | None = Field(default=None, max_length=128)
    parameter_count: str | None = Field(default=None, max_length=128)
    precision: str | None = Field(default=None, max_length=64)
    engine_version: str | None = Field(default=None, max_length=128)
    minimum_vram_gb: float | None = Field(default=None, gt=0)
    supported_profiles: list[str] = Field(default_factory=list)
    maximum_resolution: str | None = Field(default=None, max_length=128)
    maximum_video_duration_sec: float | None = Field(default=None, gt=0)
    download_status: DownloadStatus = "not_downloaded"
    validation_status: ValidationStatus = "unvalidated"
    availability_status: AvailabilityStatus = "catalogued"

    @model_validator(mode="after")
    def validate_vram_limit(self) -> "ModelRegisterRequest":
        max_budget = (
            self.gpu_assignment.max_vram_gb * self.gpu_assignment.tensor_parallel_size
        )
        if self.estimated_vram_gb > max_budget:
            raise ValueError("estimated_vram_gb exceeds assigned GPU max_vram_gb budget")
        if self.minimum_vram_gb is not None and self.minimum_vram_gb > max_budget:
            raise ValueError("minimum_vram_gb exceeds assigned GPU max_vram_gb budget")
        return self


class ModelUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=255)
    description: str | None = None
    endpoint: str | None = Field(default=None, max_length=512)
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
    model_family: str | None = Field(default=None, max_length=64)
    revision: str | None = Field(default=None, max_length=64)
    source_url: str | None = Field(default=None, max_length=512)
    license: str | None = Field(default=None, max_length=128)
    parameter_count: str | None = Field(default=None, max_length=128)
    precision: str | None = Field(default=None, max_length=64)
    engine_version: str | None = Field(default=None, max_length=128)
    minimum_vram_gb: float | None = Field(default=None, gt=0)
    supported_profiles: list[str] | None = None
    maximum_resolution: str | None = Field(default=None, max_length=128)
    maximum_video_duration_sec: float | None = Field(default=None, gt=0)
    download_status: DownloadStatus | None = None
    validation_status: ValidationStatus | None = None
    availability_status: AvailabilityStatus | None = None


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
    context_window: int | None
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
    model_family: str | None = None
    revision: str | None = None
    source_url: str | None = None
    license: str | None = None
    parameter_count: str | None = None
    precision: str | None = None
    engine_version: str | None = None
    minimum_vram_gb: float | None = None
    supported_profiles: list[str] = Field(default_factory=list)
    maximum_resolution: str | None = None
    maximum_video_duration_sec: float | None = None
    download_status: str = "not_downloaded"
    validation_status: str = "unvalidated"
    availability_status: str = "catalogued"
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


class ModelDiscoverRequest(BaseModel):
    include_vllm: bool = False
    register_new: bool = True


class ModelDiscoverOnboardRequest(BaseModel):
    runtime: Literal["ollama", "vllm"]
    runtime_model_id: str = Field(min_length=1, max_length=256)
    name: str | None = Field(default=None, max_length=128)


class RuntimeDiscoveryStatus(BaseModel):
    runtime: str
    configured_targets: int = 0
    reachable: bool = False
    discovered_count: int = 0
    detail: str = ""


class DiscoveredModelItem(BaseModel):
    model_id: str
    name: str
    runtime: str
    runtime_model_id: str
    registration_status: Literal["registered", "already_registered", "discovered_unregistered"]
    enabled: bool
    routable: bool
    status: str
    download_status: str
    validation_status: str
    availability_status: str
    modalities: ModelModalities
    capabilities: list[str]
    capability_provenance: dict[str, list[str]] = Field(
        default_factory=lambda: {"declared": [], "inferred": [], "verified": []}
    )
    context_window: int | None = None
    quantization: str = "unknown"
    size_bytes: int | None = None
    parameter_size: str | None = None
    family: str | None = None


class ModelDiscoveryResponse(BaseModel):
    checked_at: datetime | None = None
    runtime_reachable: bool
    discovered_count: int
    registered_new_count: int
    already_registered_count: int
    runtimes: list[RuntimeDiscoveryStatus] = Field(default_factory=list)
    items: list[DiscoveredModelItem] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
