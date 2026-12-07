from pathlib import Path

import httpx
import pytest

from app.config.model_profiles import ModelProfilesFile, load_model_profiles
from app.config.settings import BACKEND_ROOT, Settings
from app.observability import telemetry
from app.storage.db import create_engine_and_sessionmaker
from app.storage.object_store import LocalFilesystemObjectStore
from app.storage.redis_client import RedisWrapper


def test_production_h200_profiles_respect_per_gpu_budgets() -> None:
    prod_path = Path(BACKEND_ROOT / "config" / "models.production.h200.yaml")
    profiles = load_model_profiles(prod_path)

    assert "prod-h200-dual" in profiles.profiles
    assert "prod-h200-bf16-sequential" in profiles.profiles

    dual_models = {m.id: m for m in profiles.profiles["prod-h200-dual"].models}
    assert dual_models["nira-prime"].quantization == "FP8"
    assert dual_models["nira-code"].quantization == "FP8"
    assert dual_models["nira-vision"].quantization == "FP8"

    # GPU 0: 0.48 + 0.38 = 0.86 <= 0.90; GPU 1: 0.48 + 0.38 = 0.86 <= 0.90
    gpu0_util = (
        dual_models["nira-prime"].inference_config["gpu_memory_utilization"]
        + dual_models["nira-code"].inference_config["gpu_memory_utilization"]
    )
    gpu1_util = (
        dual_models["nira-prime"].inference_config["gpu_memory_utilization"]
        + dual_models["nira-vision"].inference_config["gpu_memory_utilization"]
    )
    assert gpu0_util == pytest.approx(0.86)
    assert gpu1_util == pytest.approx(0.86)

    bf16_models = {m.id: m for m in profiles.profiles["prod-h200-bf16-sequential"].models}
    assert bf16_models["nira-prime"].quantization == "BF16"
    assert bf16_models["nira-code"].residency_policy == "resident_on_demand"
    assert bf16_models["nira-vision"].residency_policy == "resident_on_demand"


def test_production_profile_validator_rejects_oom_and_oversubscription() -> None:
    oom_payload = {
        "environment": "production",
        "hardware_constraints": {
            "gpu_name": "NVIDIA H200",
            "gpu_count": 2,
            "vram_per_gpu_gb": 141.0,
            "nvlink_interconnect": True,
            "unified_memory_assumed": False,
            "max_combined_gpu_utilization": 0.90,
        },
        "profiles": {
            "bad-oom": {
                "description": "Invalid OOM util < weights",
                "models": [
                    {
                        "id": "nira-code-bad",
                        "name": "Bad Code",
                        "description": "65GB weights inside 0.30 (42.3GB) util",
                        "provider": "vllm",
                        "runtime": "vllm",
                        "runtime_model_id": "Qwen/Qwen2.5-Coder-32B-Instruct",
                        "endpoint": "http://vllm-code:8001/v1",
                        "modalities": {"input": ["text"], "output": ["text"]},
                        "capabilities": ["text", "code"],
                        "estimated_size_gb": 65.0,
                        "estimated_vram_gb": 78.0,
                        "quantization": "BF16",
                        "gpu_assignment": {
                            "device_ids": [0],
                            "tensor_parallel_size": 1,
                            "nvlink_required": False,
                            "max_vram_gb": 141.0,
                        },
                        "residency_policy": "always_resident",
                        "status": "unavailable",
                        "priority": 80,
                        "context_window": 32768,
                        "max_concurrency": 8,
                        "inference_config": {"gpu_memory_utilization": 0.30},
                    }
                ],
            }
        },
    }
    with pytest.raises(ValueError, match="below weights\\+overhead floor"):
        ModelProfilesFile.model_validate(oom_payload)


def test_production_settings_rejects_dev_secrets_and_missing_vllm_config() -> None:
    with pytest.raises(ValueError, match="Invalid production configuration"):
        Settings(environment="production")

    with pytest.raises(ValueError, match="VLLM_API_KEY"):
        Settings(
            environment="production",
            jwt_secret_key="prod_jwt_secret_key_with_sufficient_entropy_64chars_0001",
            database_url="postgresql+asyncpg://nira_prod:strong_pg_pass@postgres:5432/nira_space",
            redis_url="redis://:strong_redis_pass_123@redis:6379/0",
            minio_root_user="nira_prod_minio",
            minio_root_password="strong_minio_pass_123",
            allowed_origins="https://nira.internal.local",
            vllm_enabled=True,
            vllm_api_key="short",
            vllm_prime_endpoint="http://vllm-prime:8000/v1",
        )

    valid_prod = Settings(
        environment="production",
        jwt_secret_key="prod_jwt_secret_key_with_sufficient_entropy_64chars_0001",
        database_url="postgresql+asyncpg://nira_prod:strong_pg_pass@postgres:5432/nira_space",
        redis_url="redis://:strong_redis_pass_123@redis:6379/0",
        minio_root_user="nira_prod_minio",
        minio_root_password="strong_minio_pass_123",
        allowed_origins="https://nira.internal.local",
        vllm_enabled=True,
        vllm_api_key="prod_vllm_api_secret_123456",
        vllm_prime_endpoint="http://vllm-prime:8000/v1",
    )
    assert valid_prod.active_model_profile == "prod-h200-dual"
    assert valid_prod.public_registration_enabled is False
    assert valid_prod.api_docs_enabled is False


async def test_telemetry_healthy_in_production_vllm_without_ollama(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    db_file = tmp_path / "telemetry_prod.db"
    settings = Settings(
        environment="production",
        jwt_secret_key="prod_jwt_secret_key_with_sufficient_entropy_64chars_0001",
        database_url="postgresql+asyncpg://nira_prod:strong_pg_pass@postgres:5432/nira_space",
        redis_url="redis://:strong_redis_pass_123@redis:6379/0",
        minio_root_user="nira_prod_minio",
        minio_root_password="strong_minio_pass_123",
        allowed_origins="https://nira.internal.local",
        object_store_backend="local",
        local_storage_path=str(tmp_path / "obj"),
        ollama_base_url="",
        vllm_enabled=True,
        vllm_api_key="prod_vllm_api_secret_123456",
        vllm_prime_endpoint="http://vllm-prime:8000/v1",
    )

    class _FakeRedisWrapper(RedisWrapper):
        def __init__(self) -> None:
            pass

        async def ping(self) -> bool:
            return True

        async def get_queue_depths(self):
            from app.observability.schemas import MetricValue

            return {
                k: MetricValue[int](value=0, unit="jobs", source="measured")
                for k in ("inference_total", "tasks_prime", "tasks_media", "tasks_documents")
            }

    async def _fake_probe_vllm(name, endpoint, *, api_key=None, required=True):
        _ = (endpoint, api_key)
        return telemetry.ServiceProbeResult(
            name=name,
            status="healthy",
            source="measured",
            latency_ms=telemetry.MetricValue[float](value=4.2, unit="ms", source="measured"),
            detail="vLLM reachable (1 served models)",
            required=required,
            category="inference_provider",
        )

    monkeypatch.setattr(telemetry, "probe_vllm_endpoint", _fake_probe_vllm)
    monkeypatch.setattr(telemetry, "probe_local_gpus", lambda: ([], "unavailable", "no gpu"))

    engine, _ = create_engine_and_sessionmaker(f"sqlite+aiosqlite:///{db_file.as_posix()}")
    try:
        health = await telemetry.build_system_health(
            settings=settings,
            engine=engine,
            redis_wrapper=_FakeRedisWrapper(),
            object_store=LocalFilesystemObjectStore(tmp_path / "obj"),
        )
        assert health.status == "healthy"
        assert health.health_scope == "healthy"
        assert health.active_model_profile == "prod-h200-dual"
        assert health.services["ollama"].status == "unavailable"
        assert health.services["ollama"].required is False
        assert "ollama" in health.optional_services
        assert "vllm_prime" in health.required_services
    finally:
        await engine.dispose()


async def test_probe_vllm_endpoint_distinguishes_auth_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health":
            return httpx.Response(200)
        return httpx.Response(401)

    orig_client = httpx.AsyncClient

    def _patched_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(_handler)
        return orig_client(*args, **kwargs)

    monkeypatch.setattr(telemetry.httpx, "AsyncClient", _patched_client)
    res = await telemetry.probe_vllm_endpoint(
        "vllm_prime", "http://vllm-prime:8000/v1", api_key="bad-key"
    )
    assert res.status == "unavailable"
    assert "authentication failed" in res.detail.lower()
