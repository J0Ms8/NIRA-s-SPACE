from pathlib import Path

import httpx
import pytest

from app.config.model_profiles import GPUAssignment, ModelModalities
from app.config.settings import Settings
from app.core.registry.schemas import ModelRegisterRequest, ModelUpdateRequest
from app.core.registry.service import ModelRegistryService
from app.inference.errors import (
    CapabilityMismatchError,
    InvalidInferenceRequestError,
    ModelDisabledError,
    RuntimeUnavailableError,
)
from app.inference.factory import AdapterManager
from app.inference.ollama_adapter import OllamaAdapter
from app.storage.db import Base, create_engine_and_sessionmaker


def _mock_ollama_adapter(available: list[str], active: list[str] | None = None) -> OllamaAdapter:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            return httpx.Response(
                200, json={"models": [{"name": m, "details": {}} for m in available]}
            )
        if request.url.path == "/api/ps":
            return httpx.Response(
                200, json={"models": [{"name": m} for m in (active or [])]}
            )
        if request.url.path == "/api/show":
            return httpx.Response(
                200,
                json={
                    "capabilities": ["completion"],
                    "details": {"quantization_level": "Q4_K_M"},
                    "model_info": {"qwen2.context_length": 4096},
                },
            )
        return httpx.Response(404)

    client = httpx.AsyncClient(
        base_url="http://mock-ollama:11434",
        transport=httpx.MockTransport(handler),
    )
    return OllamaAdapter("http://mock-ollama:11434", client=client)


def _sample_register(model_id: str = "tiny-test", vram: float = 1.0) -> ModelRegisterRequest:
    return ModelRegisterRequest(
        model_id=model_id,
        name="Tiny Test",
        description="Unit test model",
        provider="ollama",
        runtime="ollama",
        model_name="qwen2.5:0.5b",
        endpoint="http://mock-ollama:11434",
        modalities=ModelModalities(input=["text"], output=["text"]),
        capabilities=["text", "chat", "streaming"],
        estimated_size_gb=0.37,
        estimated_vram_gb=vram,
        quantization="Q4_K_M",
        gpu_assignment=GPUAssignment(
            device_ids=[0],
            tensor_parallel_size=1,
            nvlink_required=False,
            max_vram_gb=max(8.0, vram),
        ),
        residency_policy="resident_on_demand",
        priority=50,
        context_window=4096,
        max_concurrency=2,
        enabled=True,
        download_status="downloaded",
        validation_status="validated",
        availability_status="available",
    )


async def test_registry_crud_5_states_vram_and_capability_rejection(tmp_path: Path) -> None:
    db_file = tmp_path / "registry.db"
    settings = Settings(
        environment="development",
        database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}",
        local_gpu_max_vram_gb=8.0,
    )
    engine, session_factory = create_engine_and_sessionmaker(settings.database_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    mgr = AdapterManager()
    mgr.register(
        "ollama",
        lambda _ep: _mock_ollama_adapter(["qwen2.5:0.5b"], active=["qwen2.5:0.5b"]),
    )
    registry = ModelRegistryService(mgr, settings)

    try:
        async with session_factory() as db:
            # 1. Register -> initially configured, NOT runtime_available until health probe
            rec = await registry.register_model(db, _sample_register("tiny-a"))
            assert rec.status == "configured"
            assert rec.enabled is True
            assert rec.runtime_available is False
            assert rec.health_status == "unknown"

            # 2. Enforce 8 GB VRAM dev cap
            with pytest.raises(InvalidInferenceRequestError, match="local_gpu_max_vram_gb"):
                await registry.register_model(db, _sample_register("huge-b", vram=10.5))

            # 3. Health check marks runtime_available=True & is_active=True
            health = await registry.check_health(db)
            assert len(health.runtimes) == 1
            assert health.runtimes[0].healthy is True
            refreshed = await registry.get_model(db, "tiny-a")
            assert refreshed.runtime_available is True
            assert refreshed.is_active is True
            assert refreshed.health_status == "healthy"

            # 4. Capability mismatch rejected (vision requested on text-only model)
            with pytest.raises(CapabilityMismatchError):
                await registry.resolve_model(
                    db,
                    requested_model="tiny-a",
                    required_capabilities=["chat", "vision"],
                    required_input_modalities=["text", "image"],
                )
            with pytest.raises(RuntimeUnavailableError):
                await registry.resolve_model(
                    db,
                    requested_model="nira-auto",
                    required_capabilities=["chat", "vision"],
                    required_input_modalities=["text", "image"],
                )

            # 5. Update + soft disable + delete
            updated = await registry.update_model(
                db, "tiny-a", ModelUpdateRequest(priority=99, quantization="Q8_0")
            )
            assert updated.priority == 99
            assert updated.quantization == "Q8_0"

            action = await registry.disable_or_delete_model(db, "tiny-a", hard_delete=False)
            assert action == "disabled"
            with pytest.raises(ModelDisabledError):
                await registry.resolve_model(
                    db,
                    requested_model="tiny-a",
                    required_capabilities=["chat"],
                    required_input_modalities=["text"],
                )

            del_action = await registry.disable_or_delete_model(db, "tiny-a", hard_delete=True)
            assert del_action == "deleted"
            await db.commit()
    finally:
        await mgr.close_all()
        await engine.dispose()
