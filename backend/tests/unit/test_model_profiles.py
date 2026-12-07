from pathlib import Path

import pytest

from app.config.model_profiles import ModelProfilesFile, load_model_profiles
from app.config.settings import BACKEND_ROOT


def test_development_profiles_enforce_8gb_vram_and_exclude_gemma4_12b() -> None:
    dev_path = BACKEND_ROOT / "config" / "models.development.yaml"
    profiles = load_model_profiles(dev_path)

    assert profiles.environment == "development"
    assert profiles.hardware_constraints["max_vram_gb"] == 8.0
    assert profiles.hardware_constraints["max_concurrent_medium_models_on_gpu"] == 1
    assert "dev-minimal" in profiles.profiles
    assert "dev-standard" in profiles.profiles

    for profile in profiles.profiles.values():
        for model in profile.models:
            assert model.estimated_vram_gb <= 8.0
            assert model.runtime_model_id != "gemma4:12b"
            assert model.gpu_assignment.tensor_parallel_size == 1

    prime_minimal = next(
        m for m in profiles.profiles["dev-minimal"].models if m.id == "nira-prime"
    )
    prime_std = next(
        m for m in profiles.profiles["dev-standard"].models if m.id == "nira-prime"
    )
    assert prime_minimal.experimental_local is True
    assert prime_std.experimental_local is True


def test_development_profile_rejects_oversized_vram_model() -> None:
    bad_payload = {
        "environment": "development",
        "hardware_constraints": {
            "max_vram_gb": 8.0,
            "excluded_local_models": [{"id": "gemma4:12b", "reason": "too big"}],
        },
        "profiles": {
            "dev-bad": {
                "description": "Invalid",
                "models": [
                    {
                        "id": "too-large",
                        "name": "Too Large",
                        "description": "Exceeds 8GB",
                        "provider": "ollama",
                        "runtime": "ollama",
                        "runtime_model_id": "some-14b:latest",
                        "endpoint": "http://127.0.0.1:11434",
                        "modalities": {"input": ["text"], "output": ["text"]},
                        "capabilities": ["text"],
                        "estimated_size_gb": 8.5,
                        "estimated_vram_gb": 10.2,
                        "quantization": "Q4_K_M",
                        "gpu_assignment": {
                            "device_ids": [0],
                            "tensor_parallel_size": 1,
                            "nvlink_required": False,
                            "max_vram_gb": 8.0,
                        },
                        "residency_policy": "resident_on_demand",
                        "status": "available",
                        "priority": 10,
                        "context_window": 4096,
                        "max_concurrency": 1,
                    }
                ],
            }
        },
    }
    with pytest.raises(ValueError, match="exceeds dev max_vram_gb"):
        ModelProfilesFile.model_validate(bad_payload)


def test_production_h200_profile_preserves_non_unified_and_nvlink_tp() -> None:
    prod_path = Path(BACKEND_ROOT / "config" / "models.production.h200.yaml")
    profiles = load_model_profiles(prod_path)

    assert profiles.environment == "production"
    assert profiles.hardware_constraints["unified_memory_assumed"] is False
    assert profiles.hardware_constraints["gpu_count"] == 2
    assert profiles.hardware_constraints["vram_per_gpu_gb"] == 141.0

    models = {m.id: m for m in profiles.profiles["prod-h200-dual"].models}
    assert models["nira-prime"].gpu_assignment.device_ids == [0, 1]
    assert models["nira-prime"].gpu_assignment.tensor_parallel_size == 2
    assert models["nira-prime"].gpu_assignment.nvlink_required is True
    assert models["nira-code"].gpu_assignment.device_ids == [0]
    assert models["nira-code"].gpu_assignment.tensor_parallel_size == 1
    assert models["nira-vision"].gpu_assignment.device_ids == [1]
    assert models["nira-vision"].gpu_assignment.tensor_parallel_size == 1
