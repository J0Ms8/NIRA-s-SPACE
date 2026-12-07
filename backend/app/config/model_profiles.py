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
            max_combined_util = float(
                self.hardware_constraints.get("max_combined_gpu_utilization", 0.90)
            )
            for profile_name, profile in self.profiles.items():
                gpu_util_sum: dict[int, float] = {}
                gpu_vram_sum: dict[int, float] = {}
                for model in profile.models:
                    tp = model.gpu_assignment.tensor_parallel_size
                    per_device_need = model.estimated_vram_gb / tp
                    if per_device_need > per_gpu_vram:
                        raise ValueError(
                            f"Model '{model.id}' requires {per_device_need:.1f} GB per GPU, "
                            f"exceeding {per_gpu_vram} GB HBM3e"
                        )
                    util_raw = model.inference_config.get("gpu_memory_utilization")
                    if util_raw is not None:
                        util = float(util_raw)
                        if not (0.0 < util <= 0.95):
                            raise ValueError(
                                f"Model '{model.id}' in '{profile_name}' has invalid "
                                f"gpu_memory_utilization={util}"
                            )
                        weights_per_gpu = model.estimated_size_gb / tp
                        overhead_floor = float(
                            model.inference_config.get("runtime_overhead_gb_per_gpu", 4.0)
                        )
                        reserved_gb = util * per_gpu_vram
                        if reserved_gb < weights_per_gpu + overhead_floor:
                            raise ValueError(
                                f"Model '{model.id}' in '{profile_name}' allocates "
                                f"{reserved_gb:.1f} GB/GPU (util={util}), below weights+overhead "
                                f"floor {weights_per_gpu + overhead_floor:.1f} GB/GPU"
                            )
                        if model.residency_policy == "always_resident":
                            for gpu_id in model.gpu_assignment.device_ids:
                                gpu_util_sum[gpu_id] = gpu_util_sum.get(gpu_id, 0.0) + util
                    if model.residency_policy == "always_resident":
                        for gpu_id in model.gpu_assignment.device_ids:
                            gpu_vram_sum[gpu_id] = (
                                gpu_vram_sum.get(gpu_id, 0.0) + per_device_need
                            )

                for gpu_id, total_util in gpu_util_sum.items():
                    if total_util > max_combined_util + 1e-6:
                        raise ValueError(
                            f"Profile '{profile_name}' oversubscribes GPU {gpu_id} utilization: "
                            f"{total_util:.2f} > {max_combined_util:.2f}"
                        )
                for gpu_id, total_vram in gpu_vram_sum.items():
                    max_budget_gb = per_gpu_vram * max_combined_util + 0.5
                    if total_vram > max_budget_gb:
                        raise ValueError(
                            f"Profile '{profile_name}' oversubscribes GPU {gpu_id} VRAM: "
                            f"{total_vram:.1f} GB > {max_budget_gb:.1f} GB"
                        )
        return self


def load_model_profiles(path: Path) -> ModelProfilesFile:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    return ModelProfilesFile.model_validate(raw)
