from typing import Literal

import pytest
import yaml
from pydantic import BaseModel, Field

from app.config.model_profiles import load_model_profiles
from app.config.settings import BACKEND_ROOT

REPO_ROOT = BACKEND_ROOT.parent
CATALOG_PATH = REPO_ROOT / "config" / "models" / "h200_catalog.yaml"
PROD_PROFILES_PATH = BACKEND_ROOT / "config" / "models.production.h200.yaml"

EXPECTED_MODEL_IDS = {
    "qwen3-6-35b-a3b-fp8",
    "qwen3-6-35b-a3b-bf16",
    "qwen-image-2512",
    "wan2-2-ti2v-5b",
    "wan2-2-t2v-a14b",
    "wan2-2-i2v-a14b",
    "qwen3-asr-1-7b",
    "qwen3-tts-12hz-1-7b-customvoice",
    "qwen3-embedding-0-6b",
    "qwen3-reranker-8b",
}


class CatalogHardwareConstraints(BaseModel):
    gpu_name: str
    gpu_count: int = Field(ge=1)
    vram_per_gpu_gb: float = Field(gt=0)
    nvlink_interconnect: bool
    unified_memory_assumed: bool
    max_combined_gpu_utilization: float = Field(gt=0, le=1.0)
    safety_headroom_gb_per_gpu: float = Field(ge=0)


class CatalogModelEntry(BaseModel):
    model_id: str
    model_name: str
    model_family: str
    provider: str
    revision: str
    source_url: str
    license: str
    modalities_input: list[str] = Field(min_length=1)
    modalities_output: list[str] = Field(min_length=1)
    parameter_count: str
    precision: str
    quantization: str
    artifact_size: float = Field(gt=0)
    artifact_size_source: str
    inference_engine: str
    engine_version: str
    minimum_vram: float | None
    vram_minimum_source: Literal["documented", "pending"]
    recommended_vram: float = Field(gt=0)
    vram_recommendation_source: Literal["estimated", "documented_no_offload"]
    recommended_gpu: list[int] = Field(min_length=1)
    supported_profiles: list[str] = Field(min_length=1)
    maximum_context: int | None
    maximum_resolution: str | None
    maximum_video_duration: float | None
    concurrency_limit: int = Field(ge=1)
    download_status: Literal["not_downloaded", "downloading", "downloaded", "failed"]
    validation_status: Literal["unvalidated", "validating", "validated", "failed"]
    availability_status: Literal[
        "catalogued", "downloaded", "validated", "available", "disabled"
    ]
    routable: bool


class H200CatalogManifest(BaseModel):
    catalog_version: str
    verified_at: str
    verification_method: str
    target_hardware: CatalogHardwareConstraints
    models: list[CatalogModelEntry]


def test_h200_catalog_manifest_schema_and_lifecycle_invariants() -> None:
    assert CATALOG_PATH.exists(), f"Missing catalog manifest at {CATALOG_PATH}"
    raw = yaml.safe_load(CATALOG_PATH.read_text(encoding="utf-8"))
    manifest = H200CatalogManifest.model_validate(raw)

    assert manifest.target_hardware.gpu_name == "NVIDIA H200"
    assert manifest.target_hardware.gpu_count == 2
    assert manifest.target_hardware.vram_per_gpu_gb == pytest.approx(141.0)
    assert manifest.target_hardware.unified_memory_assumed is False
    assert manifest.target_hardware.nvlink_interconnect is True

    by_id = {entry.model_id: entry for entry in manifest.models}
    assert set(by_id.keys()) == EXPECTED_MODEL_IDS
    assert len(manifest.models) == len(EXPECTED_MODEL_IDS)

    for entry in manifest.models:
        # Catalogued readiness invariant: nothing is downloaded, validated, or routable yet.
        assert entry.download_status == "not_downloaded"
        assert entry.validation_status == "unvalidated"
        assert entry.availability_status == "catalogued"
        assert entry.routable is False
        assert entry.source_url.startswith("https://huggingface.co/")
        assert all(
            0 <= gpu_id < manifest.target_hardware.gpu_count for gpu_id in entry.recommended_gpu
        )

        if entry.vram_minimum_source == "documented":
            assert entry.minimum_vram is not None and entry.minimum_vram > 0
        else:
            assert entry.minimum_vram is None


def test_existing_production_profiles_remain_untouched() -> None:
    profiles = load_model_profiles(PROD_PROFILES_PATH)
    assert "prod-h200-dual" in profiles.profiles
    assert "prod-h200-bf16-sequential" in profiles.profiles
    dual = {m.id: m for m in profiles.profiles["prod-h200-dual"].models}
    assert dual["nira-prime"].runtime_model_id == "Qwen/Qwen2.5-72B-Instruct"
    assert dual["nira-code"].runtime_model_id == "Qwen/Qwen2.5-Coder-32B-Instruct"
    assert dual["nira-vision"].runtime_model_id == "Qwen/Qwen2.5-VL-32B-Instruct"
