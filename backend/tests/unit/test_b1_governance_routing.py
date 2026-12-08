import json
import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import update

from app.config.model_profiles import GPUAssignment, ModelModalities
from app.config.settings import Settings
from app.core.inference_service import CoreInferenceService
from app.core.registry.onboarding import (
    AdminApprovalRequest,
    DependencyCheckResult,
    DetectedModelArtifact,
    ModelManifestSpec,
    ModelValidationReport,
    ResourceCheckResult,
    RuntimeCompatibilityResult,
)
from app.core.registry.schemas import (
    AvailabilityStatus,
    DownloadStatus,
    ModelRegisterRequest,
    ModelUpdateRequest,
    ValidationStatus,
)
from app.core.registry.service import ModelRegistryService, orm_to_public
from app.core.router.schemas import IntentCategory, TaskAnalysis
from app.core.router.selector import ModelSelector
from app.core.router.service import NiraRouterService
from app.gateway.auth.dependencies import AuthActor
from app.inference.errors import (
    CapabilityMismatchError,
    ModelDisabledError,
    RuntimeUnavailableError,
)
from app.inference.factory import AdapterManager
from app.inference.ollama_adapter import OllamaAdapter
from app.inference.schemas import ChatMessage
from app.storage.db import Base, create_engine_and_sessionmaker
from app.storage.models import ModelRecordORM


def _mock_ollama_with_counter(
    available_models: list[str],
    call_counter: list[str] | None = None,
) -> OllamaAdapter:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            return httpx.Response(
                200,
                json={"models": [{"name": m, "details": {}} for m in available_models]},
            )
        if request.url.path == "/api/ps":
            return httpx.Response(
                200,
                json={"models": [{"name": m} for m in available_models]},
            )
        if request.url.path == "/api/show":
            return httpx.Response(
                200,
                json={
                    "capabilities": ["completion", "tools"],
                    "details": {"quantization_level": "Q4_K_M"},
                    "model_info": {"qwen2.context_length": 8192},
                },
            )
        if request.url.path == "/api/chat":
            body = json.loads(request.content.decode("utf-8"))
            if call_counter is not None:
                call_counter.append(str(body.get("model")))
            if body.get("stream"):
                ndjson = (
                    json.dumps({"message": {"content": "ok"}, "done": False})
                    + "\n"
                    + json.dumps(
                        {
                            "message": {"content": ""},
                            "done": True,
                            "prompt_eval_count": 3,
                            "eval_count": 1,
                        }
                    )
                    + "\n"
                )
                return httpx.Response(200, text=ndjson)
            return httpx.Response(
                200,
                json={
                    "message": {"role": "assistant", "content": "ok"},
                    "done": True,
                    "prompt_eval_count": 4,
                    "eval_count": 2,
                },
            )
        return httpx.Response(404)

    client = httpx.AsyncClient(
        base_url="http://mock-ollama:11434",
        transport=httpx.MockTransport(handler),
    )
    return OllamaAdapter("http://mock-ollama:11434", client=client)


def _req(
    model_id: str,
    *,
    runtime: str = "ollama",
    model_name: str = "qwen2.5:0.5b",
    endpoint: str = "http://mock-ollama:11434",
    input_mods: list[str] | None = None,
    output_mods: list[str] | None = None,
    caps: list[str] | None = None,
    vram: float = 1.0,
    max_vram: float = 8.0,
    context_window: int | None = 4096,
    enabled: bool = False,
    download_status: DownloadStatus = "not_downloaded",
    validation_status: ValidationStatus = "unvalidated",
    availability_status: AvailabilityStatus = "catalogued",
    priority: int = 50,
    inference_config: dict[str, Any] | None = None,
) -> ModelRegisterRequest:
    return ModelRegisterRequest(
        model_id=model_id,
        name=f"Model {model_id}",
        description="B1 governance test model",
        provider="test",
        runtime=runtime,  # type: ignore[arg-type]
        model_name=model_name,
        endpoint=endpoint,
        modalities=ModelModalities(
            input=input_mods or ["text"],
            output=output_mods or ["text"],
        ),
        capabilities=caps or ["text", "chat", "streaming"],
        estimated_size_gb=0.5,
        estimated_vram_gb=vram,
        quantization="Q4_K_M",
        gpu_assignment=GPUAssignment(
            device_ids=[0],
            tensor_parallel_size=1,
            nvlink_required=False,
            max_vram_gb=max_vram,
        ),
        residency_policy="resident_on_demand",
        priority=priority,
        context_window=context_window,
        max_concurrency=2,
        enabled=enabled,
        download_status=download_status,
        validation_status=validation_status,
        availability_status=availability_status,
        inference_config=inference_config or {},
    )


async def _setup_env(
    tmp_path: Path,
    *,
    available_models: list[str] | None = None,
    call_counter: list[str] | None = None,
    local_gpu_max_vram_gb: float = 8.0,
):
    db_file = tmp_path / "b1_gov.db"
    settings = Settings(
        environment="test",
        database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}",
        local_gpu_max_vram_gb=local_gpu_max_vram_gb,
        rate_limit_backend="memory",
        object_store_backend="local",
        local_storage_path=str(tmp_path / "obj"),
        laya_enabled=False,
    )
    engine, session_factory = create_engine_and_sessionmaker(settings.database_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    mgr = AdapterManager()
    mgr.register(
        "ollama",
        lambda _ep: _mock_ollama_with_counter(
            available_models or ["qwen2.5:0.5b"], call_counter
        ),
    )
    registry = ModelRegistryService(mgr, settings)
    selector = ModelSelector(registry, settings)
    router = NiraRouterService(registry=registry, adapter_manager=mgr, settings=settings)
    core = CoreInferenceService(
        registry=registry,
        adapter_manager=mgr,
        router=router,
        session_factory=session_factory,
    )
    return engine, session_factory, mgr, registry, selector, core


def _text_analysis(preferred: list[str] | None = None) -> TaskAnalysis:
    return TaskAnalysis(
        intent=IntentCategory.GENERAL_CHAT,
        task_type="general",
        modality=["text"],
        complexity="low",
        required_capabilities=["chat"],
        preferred_capabilities=preferred or [],
    )


async def test_governance_lifecycle_states_enforce_non_routable_invariants(tmp_path: Path) -> None:
    calls: list[str] = []
    engine, sf, mgr, registry, selector, _core = await _setup_env(
        tmp_path, available_models=["qwen2.5:0.5b"], call_counter=calls
    )
    try:
        async with sf() as db:
            # 1. Default catalogued model (even if enabled=True and runtime healthy): NOT routable
            await registry.register_model(
                db, _req("cat-only", enabled=True, availability_status="catalogued")
            )
            # 2. Not downloaded (even if validated + available + enabled=True): NOT routable
            await registry.register_model(
                db,
                _req(
                    "not-dl",
                    enabled=True,
                    download_status="not_downloaded",
                    validation_status="validated",
                    availability_status="available",
                ),
            )
            # 3. Downloaded but unvalidated: NOT routable
            await registry.register_model(
                db,
                _req(
                    "dl-unval",
                    enabled=True,
                    download_status="downloaded",
                    validation_status="unvalidated",
                    availability_status="available",
                ),
            )
            # 4. Validated but not promoted to availability_status="available": NOT routable
            await registry.register_model(
                db,
                _req(
                    "val-unavail",
                    enabled=True,
                    download_status="downloaded",
                    validation_status="validated",
                    availability_status="validated",
                ),
            )
            # 5. Nullable context_window on non-LLM catalogued entry (diffusers image gen)
            await registry.register_model(
                db,
                _req(
                    "qwen-image-2512",
                    runtime="diffusers",
                    model_name="Qwen/Qwen-Image-2512",
                    endpoint="",
                    input_mods=["text"],
                    output_mods=["image"],
                    caps=["image_generation"],
                    context_window=None,
                ),
            )
            # check_health detects Ollama has qwen2.5:0.5b, but must NEVER auto-promote governance
            await registry.check_health(db)
            await db.commit()

            routable_rows = await registry.list_models(db, routable_only=True)
            assert routable_rows == []

            for bad_id in ("cat-only", "not-dl", "dl-unval", "val-unavail", "qwen-image-2512"):
                pub = orm_to_public(await registry.get_model(db, bad_id))
                assert pub.routable is False
                with pytest.raises((RuntimeUnavailableError, ModelDisabledError)):
                    await registry.resolve_model(
                        db,
                        requested_model=bad_id,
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

            dec = await selector.select(db, analysis=_text_analysis(), message_preview="Hola")
            assert dec.execution_supported is False
            assert dec.selected_model is None
            assert calls == []

            # 6. Fully downloaded, validated, available, enabled, and healthy -> routable=True
            await registry.register_model(
                db,
                _req(
                    "fully-ready",
                    enabled=True,
                    download_status="downloaded",
                    validation_status="validated",
                    availability_status="available",
                ),
            )
            await registry.check_health(db)
            await db.commit()

            ready_pub = orm_to_public(await registry.get_model(db, "fully-ready"))
            assert ready_pub.routable is True

            routable_after = await registry.list_models(db, routable_only=True)
            assert [r.id for r in routable_after] == ["fully-ready"]

            resolved = await registry.resolve_model(
                db,
                requested_model="nira-auto",
                required_capabilities=["chat"],
                required_input_modalities=["text"],
            )
            assert resolved.id == "fully-ready"
    finally:
        await mgr.close_all()
        await engine.dispose()


async def test_modality_resource_restriction_and_deterministic_fallback(tmp_path: Path) -> None:
    engine, sf, mgr, registry, selector, _core = await _setup_env(
        tmp_path, available_models=["qwen2.5:0.5b"], local_gpu_max_vram_gb=8.0
    )
    try:
        async with sf() as db:
            # Eligible general model
            await registry.register_model(
                db,
                _req(
                    "general-ok",
                    vram=1.5,
                    priority=40,
                    enabled=True,
                    download_status="downloaded",
                    validation_status="validated",
                    availability_status="available",
                ),
            )
            # Unvalidated specialist must NOT win; fallback triggers
            await registry.register_model(
                db,
                _req(
                    "code-catalogued",
                    caps=["text", "chat", "streaming", "code"],
                    vram=2.0,
                    priority=95,
                    enabled=True,
                    download_status="downloaded",
                    validation_status="unvalidated",
                    availability_status="available",
                ),
            )
            # Model exceeding GPU budget after DB update (simulated insufficient resources)
            await registry.register_model(
                db,
                _req(
                    "over-vram",
                    vram=4.0,
                    max_vram=8.0,
                    priority=90,
                    enabled=True,
                    download_status="downloaded",
                    validation_status="validated",
                    availability_status="available",
                ),
            )
            # Restricted model (license/policy flag)
            await registry.register_model(
                db,
                _req(
                    "restricted-ok",
                    vram=1.0,
                    priority=99,
                    enabled=True,
                    download_status="downloaded",
                    validation_status="validated",
                    availability_status="available",
                    inference_config={"execution_restricted": True, "restricted_reason": "license"},
                ),
            )
            await registry.check_health(db)
            # Simulate insufficient resources by raising estimated_vram_gb above dev cap
            await db.execute(
                update(ModelRecordORM)
                .where(ModelRecordORM.id == "over-vram")
                .values(estimated_vram_gb=12.0)
            )
            await db.commit()

            # Check modality mismatch (vision requested on text-only general-ok)
            with pytest.raises(CapabilityMismatchError):
                await registry.resolve_model(
                    db,
                    requested_model="general-ok",
                    required_capabilities=["chat", "vision"],
                    required_input_modalities=["text", "image"],
                )

            # Insufficient resources blocked
            with pytest.raises(RuntimeUnavailableError, match="local_gpu_max_vram_gb"):
                await registry.resolve_model(
                    db,
                    requested_model="over-vram",
                    required_capabilities=["chat"],
                    required_input_modalities=["text"],
                )

            # Restricted model blocked
            with pytest.raises(RuntimeUnavailableError, match="license"):
                await registry.resolve_model(
                    db,
                    requested_model="restricted-ok",
                    required_capabilities=["chat"],
                    required_input_modalities=["text"],
                )

            # Selector falls back deterministically to general-ok
            dec = await selector.select(
                db,
                analysis=_text_analysis(preferred=["code"]),
                message_preview="Escribe código Python",
            )
            assert dec.execution_supported is True
            assert dec.selected_model == "general-ok"
            assert dec.fallback.occurred is True
            assert dec.fallback.original_model_id == "code-catalogued"
    finally:
        await mgr.close_all()
        await engine.dispose()


async def test_post_selection_state_change_race_blocks_execution(tmp_path: Path) -> None:
    calls: list[str] = []
    engine, sf, mgr, registry, _selector, core = await _setup_env(
        tmp_path, available_models=["qwen2.5:0.5b"], call_counter=calls
    )
    actor = AuthActor(
        user_id=uuid.uuid4(),
        email="race@example.com",
        role="user",
        auth_type="jwt",
        api_key_id=None,
        scopes=["*"],
        rate_limit_rpm=60,
    )
    try:
        async with sf() as db:
            await registry.register_model(
                db,
                _req(
                    "race-model",
                    enabled=True,
                    download_status="downloaded",
                    validation_status="validated",
                    availability_status="available",
                ),
            )
            await registry.check_health(db)
            await db.commit()

        # Simulate admin invalidating the model right after prepare_execution()
        original_prepare = core.prepare_execution

        async def _prepare_then_demote(*args: Any, **kwargs: Any):
            res = await original_prepare(*args, **kwargs)
            async with sf() as admin_db:
                await registry.update_model(
                    admin_db,
                    "race-model",
                    ModelUpdateRequest(validation_status="unvalidated"),
                )
                await admin_db.commit()
            return res

        core.prepare_execution = _prepare_then_demote  # type: ignore[method-assign]

        async with sf() as req_db:
            with pytest.raises(RuntimeUnavailableError, match="validation_status"):
                await core.chat_completion(
                    req_db,
                    actor=actor,
                    requested_model="race-model",
                    messages=[ChatMessage(role="user", content="Hola")],
                )
        assert calls == []

        # Restore validated state, then race via disabled=True before chat_stream()
        async with sf() as restore_db:
            await registry.update_model(
                restore_db,
                "race-model",
                ModelUpdateRequest(validation_status="validated"),
            )
            await restore_db.commit()

        async def _prepare_then_disable(*args: Any, **kwargs: Any):
            res = await original_prepare(*args, **kwargs)
            async with sf() as admin_db:
                await registry.disable_or_delete_model(admin_db, "race-model", hard_delete=False)
                await admin_db.commit()
            return res

        core.prepare_execution = _prepare_then_disable  # type: ignore[method-assign]

        async with sf() as req_db:
            with pytest.raises(ModelDisabledError):
                await core.chat_stream(
                    req_db,
                    actor=actor,
                    requested_model="race-model",
                    messages=[ChatMessage(role="user", content="Hola stream")],
                )
        assert calls == []
    finally:
        await mgr.close_all()
        await engine.dispose()


async def test_usage_mode_invalid_config_unsupported_runtime_and_zero_fallback(
    tmp_path: Path,
) -> None:
    calls: list[str] = []
    engine, sf, mgr, registry, selector, core = await _setup_env(
        tmp_path, available_models=["qwen2.5:0.5b"], call_counter=calls
    )
    actor = AuthActor(
        user_id=uuid.uuid4(),
        email="modes@example.com",
        role="user",
        auth_type="jwt",
        api_key_id=None,
        scopes=["*"],
        rate_limit_rpm=60,
    )
    try:
        async with sf() as db:
            await registry.register_model(
                db,
                _req(
                    "auto-only",
                    priority=95,
                    enabled=True,
                    download_status="downloaded",
                    validation_status="validated",
                    availability_status="available",
                    inference_config={"usage_mode": "auto"},
                ),
            )
            await registry.register_model(
                db,
                _req(
                    "manual-only",
                    priority=99,
                    enabled=True,
                    download_status="downloaded",
                    validation_status="validated",
                    availability_status="available",
                    inference_config={"usage_mode": "manual"},
                ),
            )
            await registry.register_model(
                db,
                _req(
                    "bad-cfg",
                    priority=98,
                    enabled=True,
                    download_status="downloaded",
                    validation_status="validated",
                    availability_status="available",
                    inference_config={"usage_mode": "broken_value"},
                ),
            )
            await registry.register_model(
                db,
                _req(
                    "unsupported-diffusers",
                    runtime="diffusers",
                    model_name="Qwen/Qwen-Image-2512",
                    endpoint="http://diffusers:8010",
                    input_mods=["text"],
                    output_mods=["image"],
                    caps=["text", "chat", "image_generation"],
                    context_window=None,
                    enabled=True,
                    download_status="downloaded",
                    validation_status="validated",
                    availability_status="available",
                ),
            )
            await registry.register_model(
                db,
                _req(
                    "failed-state",
                    enabled=True,
                    download_status="failed",
                    validation_status="failed",
                    availability_status="failed",
                ),
            )
            await registry.register_model(
                db,
                _req(
                    "unavailable-state",
                    enabled=True,
                    download_status="downloaded",
                    validation_status="validated",
                    availability_status="unavailable",
                ),
            )
            await registry.check_health(db)
            # Mark unsupported-diffusers healthy in DB to isolate adapter runtime check
            await db.execute(
                update(ModelRecordORM)
                .where(ModelRecordORM.id == "unsupported-diffusers")
                .values(runtime_available=True, health_status="healthy")
            )
            await db.commit()

            # Automatic routing picks auto-only and skips manual-only (even with priority=99)
            dec = await selector.select(db, analysis=_text_analysis(), message_preview="Hola")
            assert dec.execution_supported is True
            assert dec.selected_model == "auto-only"

            # Manual selection rejects auto-only, bad-cfg, unsupported-diffusers, failed/unavail
            with pytest.raises(RuntimeUnavailableError, match="does not permit 'manual'"):
                await registry.resolve_model(
                    db,
                    requested_model="auto-only",
                    required_capabilities=["chat"],
                    required_input_modalities=["text"],
                )
            with pytest.raises(RuntimeUnavailableError, match="invalid execution usage_mode"):
                await registry.resolve_model(
                    db,
                    requested_model="bad-cfg",
                    required_capabilities=["chat"],
                    required_input_modalities=["text"],
                )
            with pytest.raises(RuntimeUnavailableError, match="unsupported runtime"):
                await registry.resolve_model(
                    db,
                    requested_model="unsupported-diffusers",
                    required_capabilities=["chat"],
                    required_input_modalities=["text"],
                )
            for state_id in ("failed-state", "unavailable-state"):
                with pytest.raises(RuntimeUnavailableError):
                    await registry.resolve_model(
                        db,
                        requested_model=state_id,
                        required_capabilities=["chat"],
                        required_input_modalities=["text"],
                    )

            # Manual selection succeeds on manual-only
            _row, resp, _routing = await core.chat_completion(
                db,
                actor=actor,
                requested_model="manual-only",
                messages=[ChatMessage(role="user", content="Hola manual")],
            )
            assert resp.content == "ok"
            assert calls == ["qwen2.5:0.5b"]

            # Disabling auto-only leaves zero auto-eligible candidates -> deterministic unsupported
            await registry.disable_or_delete_model(db, "auto-only")
            await db.commit()
            zero_dec = await selector.select(db, analysis=_text_analysis(), message_preview="Hola")
            assert zero_dec.execution_supported is False
            assert zero_dec.selected_model is None
            assert zero_dec.fallback.occurred is False
    finally:
        await mgr.close_all()
        await engine.dispose()


def test_onboarding_contracts_cover_multimodal_families() -> None:
    for rt, model_id, in_mods, out_mods, ctx in (
        ("diffusers", "qwen-image-2512", ["text"], ["image"], None),
        ("wan2.2-pytorch", "wan2-2-ti2v-5b", ["text", "image"], ["video"], None),
        ("qwen-asr", "qwen3-asr-1-7b", ["audio"], ["text"], None),
        ("sentence-transformers", "qwen3-reranker-8b", ["text"], ["ranking"], 32768),
    ):
        artifact = DetectedModelArtifact(
            model_name=model_id,
            source_path=f"/models/{model_id}",
            quantization="BF16",
            artifact_size_gb=12.0,
            manifest_present=True,
        )
        manifest = ModelManifestSpec(
            model_id=model_id,
            name=f"Model {model_id}",
            model_family="multimodal",
            provider="huggingface",
            runtime=rt,  # type: ignore[arg-type]
            runtime_model_id=f"org/{model_id}",
            modalities=ModelModalities(input=in_mods, output=out_mods),
            recommended_vram_gb=24.0,
            gpu_assignment=GPUAssignment(device_ids=[1], tensor_parallel_size=1, max_vram_gb=141.0),
            context_window=ctx,
        )
        compat = RuntimeCompatibilityResult(
            runtime=rt,  # type: ignore[arg-type]
            compatible=True,
            supported_by_active_adapter=False,
        )
        deps = DependencyCheckResult(runtime=rt, passed=True)  # type: ignore[arg-type]
        res = ResourceCheckResult(
            passed=True, required_vram_gb=24.0, available_vram_gb=126.9, target_device_ids=[1]
        )
        report = ModelValidationReport(
            model_id=model_id,
            runtime=rt,  # type: ignore[arg-type]
            load_ok=True,
            inference_ok=True,
            measured_vram_gb=22.5,
            verdict="passed",
        )
        approval = AdminApprovalRequest(model_id=model_id, validation_report=report)

        assert artifact.manifest_present is True
        assert manifest.usage_mode == "both"
        assert compat.compatible is True
        assert deps.passed is True
        assert res.passed is True
        assert approval.approved is False
