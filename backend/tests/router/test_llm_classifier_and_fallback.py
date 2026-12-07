import json
from pathlib import Path

import httpx

from app.config.model_profiles import GPUAssignment, ModelModalities
from app.config.settings import Settings
from app.core.registry.schemas import ModelRegisterRequest
from app.core.registry.service import ModelRegistryService
from app.core.router.classifier import HybridClassifier
from app.core.router.schemas import IntentCategory
from app.inference.factory import AdapterManager
from app.inference.ollama_adapter import OllamaAdapter
from app.storage.db import Base, create_engine_and_sessionmaker


async def _setup_registry(tmp_path: Path, handler):
    db_file = tmp_path / "llm_clf.db"
    settings = Settings(
        environment="test",
        database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}",
    )
    engine, session_factory = create_engine_and_sessionmaker(settings.database_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    mgr = AdapterManager()
    mgr.register(
        "ollama",
        lambda ep: OllamaAdapter(
            ep,
            client=httpx.AsyncClient(
                base_url=ep, transport=httpx.MockTransport(handler)
            ),
        ),
    )
    registry = ModelRegistryService(mgr, settings)
    async with session_factory() as db:
        await registry.register_model(
            db,
            ModelRegisterRequest(
                model_id="nira-general",
                name="Tiny",
                description="Tiny classifier",
                provider="ollama",
                runtime="ollama",
                model_name="qwen2.5:0.5b",
                endpoint="http://mock-ollama:11434",
                modalities=ModelModalities(input=["text"], output=["text"]),
                capabilities=["text", "chat", "streaming", "json_mode"],
                estimated_size_gb=0.37,
                estimated_vram_gb=0.9,
                quantization="Q4_K_M",
                gpu_assignment=GPUAssignment(
                    device_ids=[0], tensor_parallel_size=1, nvlink_required=False, max_vram_gb=8.0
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
    return engine, session_factory, registry, mgr


async def test_llm_classifier_valid_json_refinement(tmp_path: Path) -> None:
    def ok_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "qwen2.5:0.5b", "details": {}}]})
        if request.url.path == "/api/ps":
            return httpx.Response(200, json={"models": []})
        if request.url.path == "/api/show":
            return httpx.Response(200, json={"capabilities": ["completion"], "details": {}})
        if request.url.path == "/api/chat":
            payload = {
                "intent": "planning",
                "task_type": "roadmap",
                "complexity": "high",
                "requires_tools": False,
                "requires_web": False,
                "requires_reasoning": True,
                "reasoning_summary": "Detected architecture roadmap planning request",
            }
            return httpx.Response(
                200,
                json={
                    "message": {"role": "assistant", "content": json.dumps(payload)},
                    "done": True,
                },
            )
        return httpx.Response(404)

    engine, session_factory, registry, mgr = await _setup_registry(tmp_path, ok_handler)
    try:
        clf = HybridClassifier(registry, mgr)
        async with session_factory() as db:
            # Ambiguous short prompt triggers lightweight LLM refinement
            analysis = await clf.classify(
                db,
                actor=None,
                message="organizar lanzamiento",
                messages=[],
                conversation_id=None,
                attachments=[],
                stream=False,
                tools=None,
                response_format=None,
                use_llm_classifier=True,
            )
            assert analysis.classification_method == "llm_assisted"
            assert analysis.intent == IntentCategory.PLANNING
            assert analysis.complexity == "high"
            assert analysis.classification_confidence is None
    finally:
        await mgr.close_all()
        await engine.dispose()


async def test_llm_classifier_invalid_json_and_timeout_fallback(tmp_path: Path) -> None:
    mode = {"behavior": "bad_json"}

    def err_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "qwen2.5:0.5b", "details": {}}]})
        if request.url.path == "/api/ps":
            return httpx.Response(200, json={"models": []})
        if request.url.path == "/api/show":
            return httpx.Response(200, json={"capabilities": ["completion"], "details": {}})
        if request.url.path == "/api/chat":
            if mode["behavior"] == "bad_json":
                return httpx.Response(
                    200,
                    json={
                        "message": {"role": "assistant", "content": "{not-valid-json"},
                        "done": True,
                    },
                )
            raise httpx.ReadTimeout("classifier timed out", request=request)
        return httpx.Response(404)

    engine, session_factory, registry, mgr = await _setup_registry(tmp_path, err_handler)
    try:
        clf = HybridClassifier(registry, mgr)
        async with session_factory() as db:
            bad = await clf.classify(
                db,
                actor=None,
                message="revisar esto",
                messages=[],
                conversation_id=None,
                attachments=[],
                stream=False,
                tools=None,
                response_format=None,
                use_llm_classifier=True,
            )
            assert bad.classification_method == "hybrid_fallback"
            assert bad.intent == IntentCategory.GENERAL_CHAT

            mode["behavior"] = "timeout"
            timed_out = await clf.classify(
                db,
                actor=None,
                message="revisar esto",
                messages=[],
                conversation_id=None,
                attachments=[],
                stream=False,
                tools=None,
                response_format=None,
                use_llm_classifier=True,
            )
            assert timed_out.classification_method == "hybrid_fallback"
    finally:
        await mgr.close_all()
        await engine.dispose()
