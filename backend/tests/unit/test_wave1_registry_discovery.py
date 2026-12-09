import asyncio
import json
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from app.config.model_profiles import GPUAssignment, ModelModalities
from app.config.settings import Settings
from app.core.registry.discovery import RuntimeModelDiscoveryProvider, normalize_model_slug
from app.core.registry.onboarding import ModelDiscoveryProvider
from app.core.registry.schemas import ModelRegisterRequest
from app.core.registry.service import ModelRegistryService, orm_to_public
from app.core.router.schemas import IntentCategory, TaskAnalysis
from app.core.router.selector import ModelSelector
from app.inference.errors import ModelDisabledError, RuntimeUnavailableError
from app.inference.factory import AdapterManager
from app.inference.ollama_adapter import OllamaAdapter
from app.main import create_app
from app.storage.db import Base, create_engine_and_sessionmaker
from app.storage.models import AuditLog, ModelRecordORM


def _mock_ollama(
    models: list[dict[str, object]],
    *,
    show_map: dict[str, dict[str, object]] | None = None,
    online: bool = True,
) -> OllamaAdapter:
    show_lookup = show_map or {}

    def handler(request: httpx.Request) -> httpx.Response:
        if not online:
            raise httpx.ConnectError("ollama offline", request=request)
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": models})
        if request.url.path == "/api/ps":
            return httpx.Response(200, json={"models": []})
        if request.url.path == "/api/show":
            body = json.loads(request.content.decode("utf-8"))
            name = str(body.get("name", ""))
            if name in show_lookup:
                return httpx.Response(200, json=show_lookup[name])
            return httpx.Response(
                200,
                json={
                    "capabilities": ["completion"],
                    "details": {"quantization_level": "Q4_K_M"},
                    "model_info": {"llama.context_length": 8192},
                },
            )
        return httpx.Response(404)

    client = httpx.AsyncClient(
        base_url="http://127.0.0.1:11434",
        transport=httpx.MockTransport(handler),
    )
    return OllamaAdapter("http://127.0.0.1:11434", client=client)


def _text_analysis() -> TaskAnalysis:
    return TaskAnalysis(
        intent=IntentCategory.GENERAL_CHAT,
        task_type="general",
        modality=["text"],
        complexity="low",
        required_capabilities=["chat"],
    )


async def test_seed_reconciliation_in_dev_vs_non_promotion_in_prod(tmp_path: Path) -> None:
    dev_db = tmp_path / "dev_seed.db"
    dev_settings = Settings(
        environment="development",
        dev_model_profile="dev-standard",
        database_url=f"sqlite+aiosqlite:///{dev_db.as_posix()}",
        ollama_base_url="http://127.0.0.1:11434",
    )
    dev_engine, dev_sf = create_engine_and_sessionmaker(dev_settings.database_url)
    dev_mgr = AdapterManager()
    dev_mgr.register(
        "ollama",
        lambda _ep: _mock_ollama([{"name": "granite4:7b-a1b-h", "details": {}}]),
    )
    dev_registry = ModelRegistryService(dev_mgr, dev_settings)

    try:
        async with dev_engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        async with dev_sf() as db:
            # Simulate legacy 0005-migrated rows stuck in catalogued/unvalidated/not_downloaded
            for model_id, runtime_id, rt_avail, health in (
                ("nira-general", "granite4:7b-a1b-h", True, "healthy"),
                ("nira-prime", "llama3.1:8b", False, "unknown"),
                ("nira-code", "qwen2.5-coder:3b", False, "unknown"),
            ):
                db.add(
                    ModelRecordORM(
                        id=model_id,
                        name=model_id,
                        description="legacy row",
                        provider="ollama",
                        runtime="ollama",
                        runtime_model_id=runtime_id,
                        endpoint="http://127.0.0.1:11434",
                        modalities={"input": ["text"], "output": ["text"]},
                        capabilities=["text", "chat"],
                        estimated_size_gb=1.0,
                        estimated_vram_gb=1.5,
                        quantization="Q4_K_M",
                        gpu_assignment={
                            "device_ids": [0],
                            "tensor_parallel_size": 1,
                            "nvlink_required": False,
                            "max_vram_gb": 8.0,
                        },
                        residency_policy="resident_on_demand",
                        status="available" if rt_avail else "configured",
                        enabled=True,
                        runtime_available=rt_avail,
                        is_active=False,
                        health_status=health,
                        download_status="not_downloaded",
                        validation_status="unvalidated",
                        availability_status="catalogued",
                    )
                )
            await db.commit()

            changed_count = await dev_registry.seed_from_active_profile(db)
            await db.commit()
            assert changed_count >= 3

            general = await dev_registry.get_model(db, "nira-general")
            assert general.download_status == "downloaded"
            assert general.validation_status == "validated"
            assert general.availability_status == "available"
            assert general.enabled is True
            # Already runtime_available & healthy -> available
            assert general.status == "available"
            assert orm_to_public(general).routable is True

            prime = await dev_registry.get_model(db, "nira-prime")
            assert prime.download_status == "downloaded"
            assert prime.validation_status == "validated"
            assert prime.availability_status == "available"
            assert prime.enabled is True
            # Not verified healthy in runtime yet -> configured
            assert prime.status == "configured"

            # dev-standard nira-code has status="unavailable" -> preserves non-routable state
            code = await dev_registry.get_model(db, "nira-code")
            assert code.enabled is False
            assert code.availability_status in ("catalogued", "unavailable")
            assert code.status != "available"
            assert orm_to_public(code).routable is False

            # Re-seeding is idempotent when nothing changed
            second_count = await dev_registry.seed_from_active_profile(db)
            assert second_count == 0
    finally:
        await dev_mgr.close_all()
        await dev_engine.dispose()

    # Production must NEVER auto-promote existing OR newly seeded rows
    prod_db = tmp_path / "prod_seed.db"
    prod_settings = Settings(
        environment="production",
        database_url="postgresql+asyncpg://nira:prod_secret_123456@postgres:5432/nira_space",
        redis_url="redis://:prod_redis_secret_123456@redis:6379/0",
        minio_root_user="prod_minio_admin",
        minio_root_password="prod_minio_secret_123456",
        allowed_origins="https://nira.internal.local",
        jwt_secret_key="prod_jwt_secret_key_with_sufficient_entropy_64chars_0001",
        vllm_enabled=True,
        vllm_api_key="prod_vllm_secret_key_123456",
        vllm_prime_endpoint="http://vllm-prime:8000/v1",
        vllm_code_endpoint="http://vllm-code:8001/v1",
        vllm_vision_endpoint="http://vllm-vision:8002/v1",
    )
    prod_engine, prod_sf = create_engine_and_sessionmaker(f"sqlite+aiosqlite:///{prod_db.as_posix()}")
    prod_mgr = AdapterManager(vllm_api_key=prod_settings.vllm_api_key)
    prod_registry = ModelRegistryService(prod_mgr, prod_settings)

    try:
        async with prod_engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with prod_sf() as db:
            inserted = await prod_registry.seed_from_active_profile(db)
            await db.commit()
            assert inserted > 0

            prime = await prod_registry.get_model(db, "nira-prime")
            assert prime.enabled is False
            assert prime.download_status == "not_downloaded"
            assert prime.validation_status == "unvalidated"
            assert prime.availability_status == "catalogued"
            assert prime.status == "configured"

            # Re-seed in production keeps governance unpromoted
            await prod_registry.seed_from_active_profile(db)
            await db.commit()
            prime_after = await prod_registry.get_model(db, "nira-prime")
            assert prime_after.enabled is False
            assert prime_after.download_status == "not_downloaded"
            assert prime_after.validation_status == "unvalidated"
            assert prime_after.availability_status == "catalogued"
    finally:
        await prod_mgr.close_all()
        await prod_engine.dispose()


async def test_check_health_never_marks_unapproved_model_available(tmp_path: Path) -> None:
    db_file = tmp_path / "health_status.db"
    settings = Settings(
        environment="test",
        database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}",
    )
    engine, sf = create_engine_and_sessionmaker(settings.database_url)
    mgr = AdapterManager()
    mgr.register("ollama", lambda _ep: _mock_ollama([{"name": "qwen2.5:0.5b", "details": {}}]))
    registry = ModelRegistryService(mgr, settings)

    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with sf() as db:
            await registry.register_model(
                db,
                ModelRegisterRequest(
                    model_id="unapproved-enabled",
                    name="Unapproved Enabled",
                    provider="ollama",
                    runtime="ollama",
                    model_name="qwen2.5:0.5b",
                    endpoint="http://127.0.0.1:11434",
                    modalities=ModelModalities(input=["text"], output=["text"]),
                    capabilities=["text", "chat", "streaming"],
                    estimated_size_gb=0.4,
                    estimated_vram_gb=0.9,
                    gpu_assignment=GPUAssignment(
                        device_ids=[0], tensor_parallel_size=1, max_vram_gb=8.0
                    ),
                    context_window=4096,
                    enabled=True,
                    download_status="downloaded",
                    validation_status="unvalidated",
                    availability_status="catalogued",
                ),
            )
            # Non-chat unregistered adapter should not crash check_health
            await registry.register_model(
                db,
                ModelRegisterRequest(
                    model_id="img-engine",
                    name="Diffusers Engine",
                    provider="huggingface",
                    runtime="diffusers",
                    model_name="Qwen/Qwen-Image-2512",
                    endpoint="http://diffusers:8010",
                    modalities=ModelModalities(input=["text"], output=["image"]),
                    capabilities=["image_generation"],
                    estimated_size_gb=5.0,
                    estimated_vram_gb=6.0,
                    gpu_assignment=GPUAssignment(
                        device_ids=[0], tensor_parallel_size=1, max_vram_gb=8.0
                    ),
                    context_window=None,
                    enabled=False,
                ),
            )
            await registry.check_health(db)
            row = await registry.get_model(db, "unapproved-enabled")
            assert row.runtime_available is True
            assert row.health_status == "healthy"
            # Must stay configured, NEVER misleadingly "available"
            assert row.status == "configured"
            assert orm_to_public(row).routable is False

            # Now approve governance and re-run health check -> status becomes "available"
            await db.execute(
                update(ModelRecordORM)
                .where(ModelRecordORM.id == "unapproved-enabled")
                .values(validation_status="validated", availability_status="available")
            )
            await registry.check_health(db)
            approved = await registry.get_model(db, "unapproved-enabled")
            assert approved.status == "available"
            assert orm_to_public(approved).routable is True
    finally:
        await mgr.close_all()
        await engine.dispose()


async def test_discovery_registers_non_routable_and_blocks_auto_manual_selection(
    tmp_path: Path,
) -> None:
    db_file = tmp_path / "discovery.db"
    settings = Settings(
        environment="test",
        dev_model_profile="dev-minimal",
        database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}",
        ollama_base_url="http://127.0.0.1:11434",
    )
    engine, sf = create_engine_and_sessionmaker(settings.database_url)
    mgr = AdapterManager()
    ollama_models = [
        {"name": "qwen2.5:0.5b", "size": 400_000_000, "details": {"quantization_level": "Q4_K_M"}},
        {"name": "llava:7b", "size": 4_500_000_000, "details": {"quantization_level": "Q4_0"}},
        {"name": "bge-m3:latest", "size": 1_200_000_000, "details": {"quantization_level": "F16"}},
        {"name": "llama3.1:8b", "size": 4_900_000_000, "details": {"quantization_level": "Q4_K_M"}},
    ]
    show_map = {
        "llava:7b": {
            "capabilities": ["completion", "vision"],
            "details": {"quantization_level": "Q4_0", "family": "llama", "parameter_size": "7B"},
            "model_info": {"llama.context_length": 4096},
        },
        "bge-m3:latest": {
            "capabilities": ["embedding"],
            "details": {"quantization_level": "F16", "family": "bert"},
            "model_info": {"bert.context_length": 8192},
        },
        "llama3.1:8b": {
            "capabilities": ["completion", "tools"],
            "details": {"quantization_level": "Q4_K_M", "family": "llama", "parameter_size": "8B"},
            "model_info": {"llama.context_length": 131072},
        },
    }
    mgr.register("ollama", lambda _ep: _mock_ollama(ollama_models, show_map=show_map))
    registry = ModelRegistryService(mgr, settings)
    selector = ModelSelector(registry, settings)

    provider = RuntimeModelDiscoveryProvider(settings, adapter_manager=mgr)
    assert isinstance(provider, ModelDiscoveryProvider)
    artifacts = await provider.detect_installed_models()
    assert len(artifacts) == 4
    assert await provider.read_manifest(artifacts[0]) is None

    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        async with sf() as db:
            # Pre-register qwen2.5:0.5b as nira-general (disabled/unapproved first to test selector)
            await registry.register_model(
                db,
                ModelRegisterRequest(
                    model_id="nira-general",
                    name="NIRA General",
                    provider="ollama",
                    runtime="ollama",
                    model_name="qwen2.5:0.5b",
                    endpoint="http://127.0.0.1:11434",
                    modalities=ModelModalities(input=["text"], output=["text"]),
                    capabilities=["text", "chat", "streaming"],
                    estimated_size_gb=0.37,
                    estimated_vram_gb=0.9,
                    gpu_assignment=GPUAssignment(
                        device_ids=[0], tensor_parallel_size=1, max_vram_gb=8.0
                    ),
                    context_window=4096,
                    enabled=False,
                    download_status="not_downloaded",
                    validation_status="unvalidated",
                    availability_status="catalogued",
                ),
            )
            await db.commit()

            disc = await registry.discover_from_runtimes(db)
            await db.commit()
            assert disc.runtime_reachable is True
            assert disc.discovered_count == 4
            assert disc.registered_new_count == 3
            assert disc.already_registered_count == 1
            assert disc.errors == []

            by_id = {item.model_id: item for item in disc.items}
            assert by_id["nira-general"].registration_status == "already_registered"
            assert normalize_model_slug("llava:7b") in by_id
            assert normalize_model_slug("bge-m3:latest") in by_id
            assert normalize_model_slug("llama3.1:8b") in by_id

            for new_id in ("llava-7b", "bge-m3-latest", "llama3-1-8b"):
                row = await registry.get_model(db, new_id)
                assert row.enabled is False
                assert row.status == "configured"
                assert row.download_status == "downloaded"
                assert row.validation_status == "unvalidated"
                assert row.availability_status == "catalogued"
                assert row.runtime_available is True
                assert row.health_status == "healthy"
                assert orm_to_public(row).routable is False

            llava = await registry.get_model(db, "llava-7b")
            assert llava.modalities == {"input": ["text", "image"], "output": ["text"]}
            assert "vision" in llava.capabilities
            assert llava.context_window == 4096

            bge = await registry.get_model(db, "bge-m3-latest")
            assert bge.modalities == {"input": ["text"], "output": ["embedding"]}
            assert bge.capabilities == ["embedding"]
            assert bge.context_window == 8192

            llama = await registry.get_model(db, "llama3-1-8b")
            assert llama.modalities == {"input": ["text"], "output": ["text"]}
            assert "chat" in llama.capabilities and "tool_calling" in llama.capabilities

            # Discovered unvalidated models MUST NEVER be selectable in Auto or Manual mode
            for disc_id in ("llava-7b", "llama3-1-8b"):
                with pytest.raises((ModelDisabledError, RuntimeUnavailableError)):
                    await registry.resolve_model(
                        db,
                        requested_model=disc_id,
                        required_capabilities=["chat"],
                        required_input_modalities=["text"],
                    )
            with pytest.raises(RuntimeUnavailableError):
                await registry.resolve_model(
                    db,
                    requested_model="nira-auto",
                    required_capabilities=["chat"],
                    required_input_modalities=["text"],
                )

            # ModelSelector must report governance-lifecycle block (NOT "runtime offline")
            dec = await selector.select(db, analysis=_text_analysis(), message_preview="Hola")
            assert dec.execution_supported is False
            assert dec.selected_model is None
            assert "governance lifecycle" in (dec.unsupported_reason or "").lower()

            # Second discovery run is idempotent (no duplicate rows)
            disc2 = await registry.discover_from_runtimes(db)
            assert disc2.registered_new_count == 0
            assert disc2.already_registered_count == 4

            # Promote only llama3-1-8b -> Auto & Manual select ONLY llama3-1-8b (never llava-7b)
            await db.execute(
                update(ModelRecordORM)
                .where(ModelRecordORM.id == "llama3-1-8b")
                .values(
                    enabled=True,
                    validation_status="validated",
                    availability_status="available",
                    status="available",
                )
            )
            await db.commit()

            auto_dec = await selector.select(db, analysis=_text_analysis(), message_preview="Hola")
            assert auto_dec.execution_supported is True
            assert auto_dec.selected_model == "llama3-1-8b"

            manual_row = await registry.resolve_model(
                db,
                requested_model="llama3-1-8b",
                required_capabilities=["chat"],
                required_input_modalities=["text"],
            )
            assert manual_row.id == "llama3-1-8b"
    finally:
        await mgr.close_all()
        await engine.dispose()


async def test_selector_preserves_runtime_offline_message_when_governed_models_offline(
    tmp_path: Path,
) -> None:
    db_file = tmp_path / "offline_selector.db"
    settings = Settings(
        environment="test",
        database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}",
    )
    engine, sf = create_engine_and_sessionmaker(settings.database_url)
    mgr = AdapterManager()
    mgr.register("ollama", lambda _ep: _mock_ollama([], online=False))
    registry = ModelRegistryService(mgr, settings)
    selector = ModelSelector(registry, settings)

    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with sf() as db:
            await registry.register_model(
                db,
                ModelRegisterRequest(
                    model_id="ready-but-offline",
                    name="Ready Offline",
                    provider="ollama",
                    runtime="ollama",
                    model_name="qwen2.5:0.5b",
                    endpoint="http://127.0.0.1:11434",
                    modalities=ModelModalities(input=["text"], output=["text"]),
                    capabilities=["text", "chat", "streaming"],
                    estimated_size_gb=0.37,
                    estimated_vram_gb=0.9,
                    gpu_assignment=GPUAssignment(
                        device_ids=[0], tensor_parallel_size=1, max_vram_gb=8.0
                    ),
                    context_window=4096,
                    enabled=True,
                    download_status="downloaded",
                    validation_status="validated",
                    availability_status="available",
                ),
            )
            await registry.check_health(db)
            await db.commit()

            dec = await selector.select(db, analysis=_text_analysis(), message_preview="Hola")
            assert dec.execution_supported is False
            assert (
                dec.unsupported_reason
                == "No enabled models are currently healthy/available in runtime"
            )
    finally:
        await mgr.close_all()
        await engine.dispose()


def test_discover_endpoint_rbac_audit_and_unreachable_graceful(tmp_path: Path) -> None:
    db_file = tmp_path / "api_discover.db"
    settings = Settings(
        environment="test",
        dev_model_profile="dev-minimal",
        database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}",
        redis_url="redis://:invalid@127.0.0.1:63999/0",
        rate_limit_backend="memory",
        object_store_backend="local",
        local_storage_path=str(tmp_path / "obj"),
        ollama_base_url="http://127.0.0.1:11434",
        jwt_secret_key="unit-test-secret-key-minimum-length-64-characters-long-00099",
        admin_bootstrap_token="unit-test-bootstrap-token-minimum-32-chars",
    )
    app = create_app(settings)
    online_flag = {"online": True}
    app.state.adapter_manager.register(
        "ollama",
        lambda _ep: _mock_ollama(
            [
                {"name": "qwen2.5:0.5b", "size": 400_000_000, "details": {}},
                {"name": "mistral:7b", "size": 4_100_000_000, "details": {}},
            ],
            online=online_flag["online"],
        ),
    )

    async def _init() -> None:
        async with app.state.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    asyncio.run(_init())

    with TestClient(app) as client:
        # Unauthenticated rejected
        assert client.post("/api/v1/models/discover").status_code == 401

        admin_res = client.post(
            "/api/v1/auth/bootstrap-admin",
            headers={"X-Bootstrap-Token": "unit-test-bootstrap-token-minimum-32-chars"},
            json={"email": "admin-disc@example.com", "password": "StrongPassword123!"},
        )
        assert admin_res.status_code == 201
        admin_headers = {"Authorization": f"Bearer {admin_res.json()['access_token']}"}

        user_res = client.post(
            "/api/v1/auth/register",
            json={"email": "user-disc@example.com", "password": "StrongPassword123!"},
        )
        assert user_res.status_code == 201
        user_headers = {"Authorization": f"Bearer {user_res.json()['access_token']}"}

        # Non-admin rejected with 403
        assert client.post("/api/v1/models/discover", headers=user_headers).status_code == 403

        # Admin discovery succeeds and registers mistral-7b non-routably
        disc_res = client.post("/api/v1/models/discover", headers=admin_headers)
        assert disc_res.status_code == 200, disc_res.text
        body = disc_res.json()
        assert body["runtime_reachable"] is True
        assert body["discovered_count"] == 2
        assert body["registered_new_count"] == 1
        assert body["already_registered_count"] == 1

        mistral_item = next(i for i in body["items"] if i["model_id"] == "mistral-7b")
        assert mistral_item["enabled"] is False
        assert mistral_item["routable"] is False
        assert mistral_item["download_status"] == "downloaded"
        assert mistral_item["validation_status"] == "unvalidated"
        assert mistral_item["availability_status"] == "catalogued"

        # Verify audit log recorded
        async def _check_audit() -> list[AuditLog]:
            async with app.state.session_factory() as db:
                rows = (
                    await db.scalars(
                        select(AuditLog).where(AuditLog.action == "models.discover")
                    )
                ).all()
                return list(rows)

        audits = asyncio.run(_check_audit())
        assert len(audits) == 1
        assert audits[0].status == "success"
        assert audits[0].details["registered_new_count"] == 1

        # Graceful handling when Ollama is unreachable
        online_flag["online"] = False
        app.state.adapter_manager._instances.clear()
        offline_res = client.post("/api/v1/models/discover", headers=admin_headers)
        assert offline_res.status_code == 200
        off_body = offline_res.json()
        assert off_body["runtime_reachable"] is False
        assert off_body["discovered_count"] == 0
        assert off_body["registered_new_count"] == 0
        assert len(off_body["errors"]) == 1
        assert "11434" not in off_body["errors"][0]


async def test_discovery_include_vllm_without_inventing_endpoints(tmp_path: Path) -> None:
    from app.inference.vllm_adapter import VLLMAdapter

    db_file = tmp_path / "vllm_disc.db"
    settings = Settings(
        environment="test",
        database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}",
        ollama_base_url="",
        vllm_enabled=True,
        vllm_prime_endpoint="http://vllm-prime:8000/v1",
    )
    engine, sf = create_engine_and_sessionmaker(settings.database_url)

    def vllm_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/models":
            return httpx.Response(
                200,
                json={"data": [{"id": "Qwen/Qwen2.5-VL-32B-Instruct", "max_model_len": 32768}]},
            )
        return httpx.Response(404)

    mgr = AdapterManager()
    mgr.register(
        "vllm",
        lambda ep: VLLMAdapter(
            ep,
            client=httpx.AsyncClient(
                base_url="http://vllm-prime:8000",
                transport=httpx.MockTransport(vllm_handler),
            ),
        ),
    )
    registry = ModelRegistryService(mgr, settings)

    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with sf() as db:
            # Without include_vllm, configured vLLM endpoint is not queried
            skip_res = await registry.discover_from_runtimes(db, include_vllm=False)
            assert skip_res.discovered_count == 0
            assert skip_res.runtime_reachable is False

            # With include_vllm=True, only configured non-empty vLLM endpoints are queried
            vllm_res = await registry.discover_from_runtimes(db, include_vllm=True)
            await db.commit()
            assert vllm_res.runtime_reachable is True
            assert vllm_res.discovered_count == 1
            assert vllm_res.registered_new_count == 1
            item = vllm_res.items[0]
            assert item.runtime == "vllm"
            assert item.enabled is False
            assert item.routable is False
            assert item.validation_status == "unvalidated"
            assert item.availability_status == "catalogued"
            assert item.modalities.input == ["text", "image"]
            assert "vision" in item.capabilities
            assert item.context_window == 32768
    finally:
        await mgr.close_all()
        await engine.dispose()
