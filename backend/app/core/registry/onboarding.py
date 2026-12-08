from abc import ABC, abstractmethod
from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, Field

from app.config.model_profiles import GPUAssignment, ModelModalities
from app.core.registry.schemas import (
    AvailabilityStatus,
    SupportedRuntime,
    UsageMode,
)
from app.storage.models import ModelRecordORM


class DetectedModelArtifact(BaseModel):
    """Represents a locally installed/downloaded model artifact discovered on disk or runtime."""

    model_name: str = Field(min_length=1, max_length=255)
    source_path: str = Field(min_length=1, max_length=1024)
    source_kind: Literal["local_dir", "huggingface_cache", "ollama_manifest", "custom"] = (
        "local_dir"
    )
    revision: str | None = Field(default=None, max_length=64)
    architecture: str | None = Field(default=None, max_length=128)
    parameter_count: str | None = Field(default=None, max_length=128)
    quantization: str | None = Field(default=None, max_length=64)
    precision: str | None = Field(default=None, max_length=64)
    artifact_size_gb: float | None = Field(default=None, ge=0.0)
    checksum_sha256: str | None = Field(default=None, max_length=64)
    detected_modalities: ModelModalities | None = None
    manifest_present: bool = False


class ModelManifestSpec(BaseModel):
    """Versioned model manifest contract prepared for future automated catalog ingestion."""

    schema_version: str = Field(default="1.0", max_length=16)
    model_id: str = Field(min_length=2, max_length=128)
    name: str = Field(min_length=2, max_length=255)
    model_family: str = Field(min_length=2, max_length=64)
    provider: str = Field(min_length=2, max_length=64)
    runtime: SupportedRuntime
    runtime_model_id: str = Field(min_length=1, max_length=255)
    revision: str | None = Field(default=None, max_length=64)
    source_url: str | None = Field(default=None, max_length=512)
    license: str | None = Field(default=None, max_length=128)
    modalities: ModelModalities
    capabilities: list[str] = Field(default_factory=list)
    architecture: str | None = Field(default=None, max_length=128)
    parameter_count: str | None = Field(default=None, max_length=128)
    precision: str | None = Field(default=None, max_length=64)
    quantization: str = Field(default="unknown", max_length=64)
    engine_version: str | None = Field(default=None, max_length=128)
    minimum_vram_gb: float | None = Field(default=None, gt=0.0)
    recommended_vram_gb: float = Field(gt=0.0)
    gpu_assignment: GPUAssignment
    supported_profiles: list[str] = Field(default_factory=list)
    context_window: int | None = Field(default=None, gt=0)
    maximum_resolution: str | None = Field(default=None, max_length=128)
    maximum_video_duration_sec: float | None = Field(default=None, gt=0.0)
    max_concurrency: int = Field(default=1, ge=1)
    usage_mode: UsageMode = "both"


class RuntimeCompatibilityResult(BaseModel):
    """Outcome of matching a discovered model architecture/modalities to an execution runtime."""

    runtime: SupportedRuntime
    compatible: bool
    supported_by_active_adapter: bool
    required_engine_version: str | None = None
    reasons: list[str] = Field(default_factory=list)


class DependencyCheckResult(BaseModel):
    """Outcome of verifying isolated worker dependencies without polluting FastAPI core."""

    runtime: SupportedRuntime
    passed: bool
    missing_dependencies: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


class ResourceCheckResult(BaseModel):
    """Outcome of checking target GPU/RAM capacity for the candidate model."""

    passed: bool
    required_vram_gb: float
    available_vram_gb: float | None = None
    target_device_ids: list[int] = Field(default_factory=list)
    reasons: list[str] = Field(default_factory=list)


class ModelValidationReport(BaseModel):
    """Reproducible validation & smoke-test evidence required before promotion to Validated."""

    model_id: str
    revision: str | None = None
    runtime: SupportedRuntime
    load_ok: bool
    inference_ok: bool
    measured_vram_gb: float | None = Field(default=None, ge=0.0)
    ttft_ms: float | None = Field(default=None, ge=0.0)
    verdict: Literal["passed", "failed"]
    diagnostics: dict[str, object] = Field(default_factory=dict)
    failure_reason: str | None = None
    validated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class AdminApprovalRequest(BaseModel):
    """Explicit administrative approval gate required before enabling any validated model."""

    model_id: str
    requested_availability: AvailabilityStatus = "available"
    validation_report: ModelValidationReport
    approved: bool = False
    approved_by_user_id: str | None = None
    reason: str | None = None


class ModelDiscoveryProvider(ABC):
    """Interface for detecting locally installed models and reading their manifests."""

    @abstractmethod
    async def detect_installed_models(self) -> list[DetectedModelArtifact]:
        """Scan configured artifact stores/runtimes and return discovered models."""

    @abstractmethod
    async def read_manifest(self, artifact: DetectedModelArtifact) -> ModelManifestSpec | None:
        """Parse and validate a model manifest if present."""


class ModelCompatibilityChecker(ABC):
    """Interface for mapping model architectures/modalities to runtimes and verifying host fit."""

    @abstractmethod
    def determine_runtime(
        self,
        manifest: ModelManifestSpec,
        artifact: DetectedModelArtifact | None = None,
    ) -> RuntimeCompatibilityResult:
        """Select compatible execution runtime without assuming vLLM for multimodal models."""

    @abstractmethod
    async def check_dependencies(self, runtime: SupportedRuntime) -> DependencyCheckResult:
        """Verify target worker/runtime dependencies are available in the isolated worker."""

    @abstractmethod
    async def check_resources(self, manifest: ModelManifestSpec) -> ResourceCheckResult:
        """Verify GPU count, per-GPU VRAM headroom, and NVLink constraints."""


class ModelValidationRunner(ABC):
    """Interface for load + smoke inference verification producing ModelValidationReport."""

    @abstractmethod
    async def run_validation(
        self,
        manifest: ModelManifestSpec,
        *,
        endpoint: str,
    ) -> ModelValidationReport:
        """Execute reproducible load and smoke inference validation."""


class ModelOnboardingCoordinator(ABC):
    """Coordinates automated onboarding while keeping newly registered models non-routable."""

    @abstractmethod
    async def register_discovered_model(
        self,
        manifest: ModelManifestSpec,
        *,
        downloaded: bool = False,
    ) -> ModelRecordORM:
        """Register discovered model with enabled=False and non-routable lifecycle defaults."""

    @abstractmethod
    async def record_validation_result(
        self,
        model_id: str,
        report: ModelValidationReport,
    ) -> ModelRecordORM:
        """Persist validation_status ('validated' or 'failed') without auto-enabling."""

    @abstractmethod
    async def request_admin_approval(
        self,
        request: AdminApprovalRequest,
    ) -> ModelRecordORM:
        """Require explicit admin approval before transitioning to available + enabled=True."""
