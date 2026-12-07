from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field, model_validator


class GPUAssignment(BaseModel):
    device_ids: list[int] = Field(min_length=1)
    tensor_parallel_size: int = Field(ge=1)
    nvlink_required: bool = False
    max_vram_gb: float = Field(gt=0)

    @model_validator(mode="after")
    def validate_tp_matches_devices(self) -> "GPUAssignment":
        if self.tensor_parallel_size > len(self.device_ids):
            raise ValueError("tensor_parallel_size cannot exceed assigned device_ids length")
        if self.tensor_parallel_size > 1 and not self.nvlink_required:
            raise ValueError("Multi-GPU tensor parallelism requires nvlink_required=True")
        return self


class ModelModalities(BaseModel):
    input: list[str]
    output: list[str]


class ModelProfileEntry(BaseModel):
    id: str
    name: str
    description: str
    provider: str
    runtime: Literal["ollama", "vllm", "future"]
    runtime_model_id: str
    endpoint: str
    modalities: ModelModalities
    capabilities: list[str]
    estimated_size_gb: float = Field(gt=0)
    estimated_vram_gb: float = Field(gt=0)
    quantization: str
    gpu_assignment: GPUAssignment
    residency_policy: Literal["always_resident", "resident_on_demand", "cpu_fallback"]
    status: Literal["available", "unavailable", "degraded"]
    priority: int
    context_window: int = Field(gt=0)
    max_concurrency: int = Field(ge=1)
    experimental_local: bool = False
    inference_config: dict[str, Any] = Field(default_factory=dict)


class ModelProfileCollection(BaseModel):
    description: str
    models: list[ModelProfileEntry]


class ModelProfilesFile(BaseModel):
    environment: Literal["development", "production"]
    hardware_constraints: dict[str, Any]
    profiles: dict[str, ModelProfileCollection]

    @model_validator(mode="after")
    def validate_environment_constraints(self) -> "ModelProfilesFile":
        if self.environment == "development":
            max_vram = float(self.hardware_constraints.get("max_vram_gb", 8.0))
            excluded = {
                item["id"]
                for item in self.hardware_constraints.get("excluded_local_models", [])
                if isinstance(item, dict) and "id" in item
            }
            for profile_name, profile in self.profiles.items():
                for model in profile.models:
                    if model.runtime_model_id in excluded:
                        raise ValueError(
                            f"Model '{model.runtime_model_id}' in profile '{profile_name}' "
                            "is explicitly excluded from local dev residency"
                        )
                    if model.estimated_vram_gb > max_vram:
                        raise ValueError(
                            f"Model '{model.id}' estimated_vram_gb={model.estimated_vram_gb} "
                            f"exceeds dev max_vram_gb={max_vram}"
                        )
                    if model.gpu_assignment.tensor_parallel_size != 1:
                        raise ValueError(
                            f"Model '{model.id}' cannot use multi-GPU tensor parallelism in dev"
                        )
        elif self.environment == "production":
            if self.hardware_constraints.get("unified_memory_assumed", True):
                raise ValueError("Production H200 config must keep unified_memory_assumed=false")
            per_gpu_vram = float(self.hardware_constraints.get("vram_per_gpu_gb", 141.0))
            for profile in self.profiles.values():
                for model in profile.models:
                    per_device_need = (
                        model.estimated_vram_gb / model.gpu_assignment.tensor_parallel_size
                    )
                    if per_device_need > per_gpu_vram:
                        raise ValueError(
                            f"Model '{model.id}' requires {per_device_need:.1f} GB per GPU, "
                            f"exceeding {per_gpu_vram} GB HBM3e"
                        )
        return self


def load_model_profiles(path: Path) -> ModelProfilesFile:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    return ModelProfilesFile.model_validate(raw)
