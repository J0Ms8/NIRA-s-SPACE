import ast
import asyncio
import base64
import json
import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.config.settings import Settings
from app.core.tasks.service import AsyncTaskService
from app.core.tasks.worker import AsyncMediaWorker
from app.gateway.auth.security import create_access_token, sha256_hex
from app.gateway.routes.tasks import router as tasks_router
from app.inference.errors import (
    InvalidInferenceRequestError,
    ModelNotFoundInRuntimeError,
    RuntimeUnavailableError,
)
from app.inference.media import (
    DiffusersAdapter,
    QwenASRAdapter,
    QwenTTSAdapter,
    WanVideoAdapter,
)
from app.inference.schemas import GenerationRequest
from app.main import create_app
from app.storage.db import Base
from app.storage.models import (
    ApiKey,
    ExecutionMeteringOutbox,
    FileRecord,
    ModelRecordORM,
    OperationUsageRecord,
    Task,
    User,
)
from app.storage.redis_client import QueueNamespaces


class _FakeRedisClient:
    def __init__(self) -> None:
        self.lists: dict[str, list[str]] = {}

    async def ping(self) -> bool:
        return True

    async def rpush(self, key: str, value: str) -> int:
        bucket = self.lists.setdefault(key, [])
        bucket.append(value)
        return len(bucket)

    async def lpop(self, key: str) -> str | None:
        bucket = self.lists.get(key)
        if not bucket:
            return None
        return bucket.pop(0)

    async def blpop(self, keys: list[str], timeout: int = 0) -> tuple[str, str] | None:
        _ = timeout
        for key in keys:
            val = await self.lpop(key)
            if val is not None:
                return key, val
        return None

    async def llen(self, key: str) -> int:
        return len(self.lists.get(key, []))

    async def aclose(self) -> None:
        return None


class _FakeRedisWrapper:
    def __init__(self) -> None:
        self.redis_url = "redis://fake:6379/0"
        self.client = _FakeRedisClient()

    async def ping(self) -> bool:
        return True

    async def close(self) -> None:
        return None


def _make_model_orm(
    *,
    model_id: str,
    runtime: str,
    runtime_model_id: str,
    endpoint: str,
    input_mods: list[str],
    output_mods: list[str],
    capabilities: list[str],
    routable: bool = True,
    enabled: bool = True,
    download_status: str = "downloaded",
    validation_status: str = "validated",
    availability_status: str = "available",
    runtime_available: bool = True,
    health_status: str = "healthy",
    maximum_video_duration_sec: float | None = None,
) -> ModelRecordORM:
    if not routable:
        enabled = False
        download_status = "not_downloaded"
        validation_status = "unvalidated"
        availability_status = "catalogued"
        runtime_available = False
        health_status = "unknown"
    return ModelRecordORM(
        id=model_id,
        name=model_id,
        description=f"Test model {model_id}",
        provider=runtime,
        runtime=runtime,
        runtime_model_id=runtime_model_id,
        endpoint=endpoint,
        modalities={"input": input_mods, "output": output_mods},
        capabilities=capabilities,
        estimated_size_gb=4.0,
        estimated_vram_gb=6.0,
        quantization="BF16",
        gpu_assignment={
            "device_ids": [0],
            "tensor_parallel_size": 1,
            "nvlink_required": False,
            "max_vram_gb": 8.0,
        },
        residency_policy="always_resident",
        status="available" if routable else "configured",
        enabled=enabled,
        runtime_available=runtime_available,
        is_active=routable,
        health_status=health_status,
        priority=80,
        context_window=None,
        max_concurrency=1,
        experimental_local=False,
        inference_config={},
        maximum_video_duration_sec=maximum_video_duration_sec,
        download_status=download_status,
        validation_status=validation_status,
        availability_status=availability_status,
    )


async def _init_media_test_env_async(
    tmp_path: Path,
    *,
    diffusers_handler: Any | None = None,
    wan_handler: Any | None = None,
    asr_handler: Any | None = None,
    tts_handler: Any | None = None,
    video_modality_enabled: bool = True,
) -> dict[str, Any]:
    tmp_path.mkdir(parents=True, exist_ok=True)
    db_file = tmp_path / "wave1_media.db"
    settings = Settings(
        environment="test",
        dev_model_profile="dev-minimal",
        database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}",
        redis_url="redis://:invalid@127.0.0.1:63999/0",
        rate_limit_backend="memory",
        rate_limit_default_rpm=300,
        object_store_backend="local",
        local_storage_path=str(tmp_path / "objects"),
        jwt_secret_key="unit-test-secret-key-minimum-length-64-characters-long-media-001",
        admin_bootstrap_token="unit-test-bootstrap-token-minimum-32-chars",
        laya_enabled=False,
        diffusers_endpoint="http://mock-diffusers:8090",
        wan_endpoint="http://mock-wan:8091",
        asr_endpoint="http://mock-asr:8092",
        tts_endpoint="http://mock-tts:8093",
        media_timeout_seconds=30.0,
        video_modality_enabled=video_modality_enabled,
    )
    app = create_app(settings)
    fake_redis = _FakeRedisWrapper()
    app.state.redis_wrapper = fake_redis

    def default_diffusers(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health":
            return httpx.Response(200, json={"status": "ok", "model": "Qwen/Qwen-Image-2512"})
        if request.url.path == "/v1/images/generations":
            b64 = base64.b64encode(b"\x89PNG\r\n\x1a\nfake-png-bytes").decode("ascii")
            return httpx.Response(
                200,
                json={"data": [{"b64_json": b64, "revised_prompt": "refined prompt"}]},
            )
        return httpx.Response(404)

    def default_wan(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health":
            return httpx.Response(200, json={"status": "ok", "model": "Wan-AI/Wan2.2-TI2V-5B"})
        if request.url.path == "/v1/videos/generations":
            b64 = base64.b64encode(b"ftypmp42fake-video").decode("ascii")
            return httpx.Response(
                200,
                json={
                    "video_base64": b64,
                    "mime_type": "video/mp4",
                    "duration_sec": 5.0,
                    "fps": 24,
                    "frames_generated": 120,
                    "resolution": "1280x704",
                },
            )
        return httpx.Response(404)

    def default_asr(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health":
            return httpx.Response(200, json={"status": "ok", "model": "Qwen/Qwen3-ASR-1.7B"})
        if request.url.path == "/v1/audio/transcriptions":
            return httpx.Response(
                200,
                json={
                    "text": "Hola mundo desde NIRA SPACE",
                    "language": "es",
                    "duration": 4.2,
                    "segments": [{"id": 0, "start": 0.0, "end": 4.2, "text": "Hola mundo"}],
                    "words": [{"word": "Hola", "start": 0.0, "end": 0.5}],
                },
            )
        return httpx.Response(404)

    def default_tts(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health":
            return httpx.Response(
                200,
                json={"status": "ok", "model": "Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice"},
            )
        if request.url.path == "/v1/audio/speech":
            return httpx.Response(
                200,
                content=b"RIFFfakewavbytes",
                headers={"content-type": "audio/wav", "x-audio-duration-sec": "2.5"},
            )
        return httpx.Response(404)

    d_handler = diffusers_handler or default_diffusers
    w_handler = wan_handler or default_wan
    a_handler = asr_handler or default_asr
    t_handler = tts_handler or default_tts

    app.state.adapter_manager.register(
        "diffusers",
        lambda ep: DiffusersAdapter(
            ep,
            client=httpx.AsyncClient(base_url=ep, transport=httpx.MockTransport(d_handler)),
        ),
    )
    app.state.adapter_manager.register(
        "wan2.2-pytorch",
        lambda ep: WanVideoAdapter(
            ep,
            client=httpx.AsyncClient(base_url=ep, transport=httpx.MockTransport(w_handler)),
        ),
    )
    app.state.adapter_manager.register(
        "qwen-asr",
        lambda ep: QwenASRAdapter(
            ep,
            client=httpx.AsyncClient(base_url=ep, transport=httpx.MockTransport(a_handler)),
        ),
    )
    app.state.adapter_manager.register(
        "qwen-tts",
        lambda ep: QwenTTSAdapter(
            ep,
            client=httpx.AsyncClient(base_url=ep, transport=httpx.MockTransport(t_handler)),
        ),
    )

    task_service = AsyncTaskService(
        registry=app.state.model_registry,
        adapter_manager=app.state.adapter_manager,
        artifact_manager=app.state.artifact_manager,
        redis_wrapper=fake_redis,  # type: ignore[arg-type]
        settings=settings,
    )
    app.state.async_task_service = task_service
    app.include_router(tasks_router)

    worker = AsyncMediaWorker(
        session_factory=app.state.session_factory,
        registry=app.state.model_registry,
        adapter_manager=app.state.adapter_manager,
        artifact_manager=app.state.artifact_manager,
        metering_service=app.state.metering_service,
        redis_wrapper=fake_redis,  # type: ignore[arg-type]
        settings=settings,
        retry_backoff_seconds=0.0,
        wan_poll_interval_seconds=0.01,
    )

    async def _seed() -> dict[str, Any]:
        async with app.state.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        async with app.state.session_factory() as db:
            user_a = User(
                id=uuid.uuid4(),
                email="media_a@example.com",
                password_hash="not-used",
                role="user",
                is_active=True,
                external_user_id="ext_media_a",
            )
            user_b = User(
                id=uuid.uuid4(),
                email="media_b@example.com",
                password_hash="not-used",
                role="user",
                is_active=True,
                external_user_id="ext_media_b",
            )
            db.add_all([user_a, user_b])
            await db.flush()

            ro_key = ApiKey(
                id=uuid.uuid4(),
                user_id=user_a.id,
                name="no-file-read-key",
                key_prefix="nira_sk_test",
                key_hash=sha256_hex("nira_sk_media_only"),
                scopes=["media:write"],
                rate_limit_rpm=100,
            )
            db.add(ro_key)

            models = [
                _make_model_orm(
                    model_id="qwen-image-2512",
                    runtime="diffusers",
                    runtime_model_id="Qwen/Qwen-Image-2512",
                    endpoint="http://mock-diffusers:8090",
                    input_mods=["text"],
                    output_mods=["image"],
                    capabilities=["image_generation"],
                ),
                _make_model_orm(
                    model_id="wan2-2-ti2v-5b",
                    runtime="wan2.2-pytorch",
                    runtime_model_id="Wan-AI/Wan2.2-TI2V-5B",
                    endpoint="http://mock-wan:8091",
                    input_mods=["text", "image"],
                    output_mods=["video"],
                    capabilities=["video_generation"],
                    maximum_video_duration_sec=10.0,
                ),
                _make_model_orm(
                    model_id="qwen3-asr-1-7b",
                    runtime="qwen-asr",
                    runtime_model_id="Qwen/Qwen3-ASR-1.7B",
                    endpoint="http://mock-asr:8092",
                    input_mods=["audio"],
                    output_mods=["text"],
                    capabilities=["audio_transcription"],
                ),
                _make_model_orm(
                    model_id="qwen3-tts-customvoice",
                    runtime="qwen-tts",
                    runtime_model_id="Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice",
                    endpoint="http://mock-tts:8093",
                    input_mods=["text"],
                    output_mods=["audio"],
                    capabilities=["audio_synthesis"],
                ),
                _make_model_orm(
                    model_id="unvalidated-image-model",
                    runtime="diffusers",
                    runtime_model_id="black-forest-labs/FLUX.2-dev",
                    endpoint="http://mock-diffusers:8090",
                    input_mods=["text"],
                    output_mods=["image"],
                    capabilities=["image_generation"],
                    routable=False,
                ),
            ]
            db.add_all(models)
            await db.commit()

            token_a, _ = create_access_token(
                user_id=str(user_a.id),
                role=user_a.role,
                settings=settings,
            )
            token_b, _ = create_access_token(
                user_id=str(user_b.id),
                role=user_b.role,
                settings=settings,
            )
            return {
                "user_a": user_a,
                "user_b": user_b,
                "token_a": token_a,
                "token_b": token_b,
                "media_only_key": "nira_sk_media_only",
            }

    seeded = await _seed()
    return {
        "app": app,
        "settings": settings,
        "redis": fake_redis,
        "worker": worker,
        **seeded,
    }


def _init_media_test_env(
    tmp_path: Path,
    *,
    diffusers_handler: Any | None = None,
    wan_handler: Any | None = None,
    asr_handler: Any | None = None,
    tts_handler: Any | None = None,
    video_modality_enabled: bool = True,
) -> dict[str, Any]:
    return asyncio.run(
        _init_media_test_env_async(
            tmp_path,
            diffusers_handler=diffusers_handler,
            wan_handler=wan_handler,
            asr_handler=asr_handler,
            tts_handler=tts_handler,
            video_modality_enabled=video_modality_enabled,
        )
    )


def test_no_forbidden_gpu_imports_in_owned_modules() -> None:
    root = Path(__file__).resolve().parents[2] / "app"
    owned_files = [
        root / "core" / "tasks" / "__init__.py",
        root / "core" / "tasks" / "schemas.py",
        root / "core" / "tasks" / "service.py",
        root / "core" / "tasks" / "worker.py",
        root / "inference" / "media" / "__init__.py",
        root / "inference" / "media" / "diffusers_adapter.py",
        root / "inference" / "media" / "wan_adapter.py",
        root / "inference" / "media" / "audio_adapter.py",
        root / "gateway" / "routes" / "tasks.py",
    ]
    forbidden_roots = {"torch", "diffusers", "wan", "cuda", "flash_attn"}
    for path in owned_files:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".", 1)[0]
                    assert top not in forbidden_roots, f"Forbidden import {alias.name!r} in {path}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                top = node.module.split(".", 1)[0]
                assert top not in forbidden_roots, f"Forbidden import {node.module!r} in {path}"


async def test_media_adapters_http_contracts() -> None:
    # 1. DiffusersAdapter: JSON + /generate fallback + errors + InferenceAdapter interface
    calls: list[str] = []

    def diffusers_handler(request: httpx.Request) -> httpx.Response:
        calls.append(f"{request.method} {request.url.path}")
        if request.url.path == "/health":
            return httpx.Response(200, json={"status": "healthy"})
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "Qwen/Qwen-Image-2512"}]})
        if request.url.path == "/v1/images/generations":
            return httpx.Response(404, json={"detail": "use /generate"})
        if request.url.path == "/generate":
            body = json.loads(request.content.decode("utf-8"))
            if body.get("prompt") == "bad":
                return httpx.Response(400, json={"detail": "invalid prompt"})
            if body.get("prompt") == "oom":
                return httpx.Response(503, json={"detail": "busy"})
            return httpx.Response(
                200,
                content=b"\x89PNG\r\n\x1a\nbinary-img",
                headers={"content-type": "image/png"},
            )
        return httpx.Response(404)

    d_adapter = DiffusersAdapter(
        "http://mock-diffusers:8090/v1",
        client=httpx.AsyncClient(
            base_url="http://mock-diffusers:8090",
            transport=httpx.MockTransport(diffusers_handler),
        ),
    )
    assert d_adapter.endpoint == "http://mock-diffusers:8090"
    assert d_adapter.get_capabilities().runtime == "diffusers"
    health = await d_adapter.health_check()
    assert health.healthy is True
    assert health.available_models == ["Qwen/Qwen-Image-2512"]
    info = await d_adapter.get_model_info("Qwen/Qwen-Image-2512")
    assert info.loaded_in_memory is True
    with pytest.raises(ModelNotFoundInRuntimeError):
        await d_adapter.get_model_info("missing-model")
    with pytest.raises(NotImplementedError):
        await d_adapter.chat(GenerationRequest(model="m", prompt="hi"))

    img_res = await d_adapter.generate_image(model="Qwen/Qwen-Image-2512", prompt="a cat")
    assert img_res.image_bytes == b"\x89PNG\r\n\x1a\nbinary-img"
    assert img_res.mime_type == "image/png"
    assert "POST /generate" in calls

    with pytest.raises(InvalidInferenceRequestError):
        await d_adapter.generate_image(model="Qwen/Qwen-Image-2512", prompt="bad")
    with pytest.raises(RuntimeUnavailableError):
        await d_adapter.generate_image(model="Qwen/Qwen-Image-2512", prompt="oom")
    await d_adapter.close()

    # 2. WanVideoAdapter: async submit -> poll -> result + TI2V + cancel
    poll_count = 0
    captured_wan_payload: dict[str, Any] = {}

    def wan_handler(request: httpx.Request) -> httpx.Response:
        nonlocal poll_count
        if request.url.path == "/health":
            return httpx.Response(200, json={"models": ["Wan-AI/Wan2.2-TI2V-5B"]})
        if request.url.path == "/v1/videos/generations":
            captured_wan_payload.update(json.loads(request.content.decode("utf-8")))
            return httpx.Response(202, json={"job_id": "wan-job-1", "status": "queued"})
        if request.url.path == "/v1/jobs/wan-job-1":
            poll_count += 1
            if poll_count == 1:
                return httpx.Response(200, json={"status": "running", "progress_pct": 55.0})
            return httpx.Response(
                200,
                json={"status": "succeeded", "progress_pct": 100.0, "duration_sec": 5.0, "fps": 24},
            )
        if request.url.path == "/v1/jobs/wan-job-1/result":
            return httpx.Response(200, content=b"mp4-binary", headers={"content-type": "video/mp4"})
        if request.url.path == "/v1/jobs/wan-job-1/cancel":
            return httpx.Response(200, json={"cancelled": True})
        return httpx.Response(404)

    w_adapter = WanVideoAdapter(
        "http://mock-wan:8091",
        client=httpx.AsyncClient(
            base_url="http://mock-wan:8091",
            transport=httpx.MockTransport(wan_handler),
        ),
    )
    progress_seen: list[float] = []
    jobs_seen: list[str] = []

    async def _on_job(jid: str) -> None:
        jobs_seen.append(jid)

    async def _on_prog(pct: float) -> None:
        progress_seen.append(pct)

    vid_res = await w_adapter.generate_video(
        model="Wan-AI/Wan2.2-TI2V-5B",
        prompt="ocean waves",
        source_image_bytes=b"img-seed",
        duration_sec=5.0,
        fps=24,
        poll_interval_seconds=0.01,
        on_job_created=_on_job,
        on_progress=_on_prog,
    )
    assert vid_res.video_bytes == b"mp4-binary"
    assert vid_res.job_id == "wan-job-1"
    assert vid_res.frames_generated == 120
    assert "source_image_base64" in captured_wan_payload
    assert jobs_seen == ["wan-job-1"]
    assert progress_seen == [55.0, 100.0]
    assert await w_adapter.cancel_job("wan-job-1") is True
    await w_adapter.close()

    # 3. QwenASRAdapter & QwenTTSAdapter
    def asr_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/audio/transcriptions":
            raw = request.content.decode("utf-8", errors="ignore")
            assert "verbose_json" in raw
            return httpx.Response(
                200,
                json={"text": "test transcript", "language": "en", "duration": 3.5},
            )
        return httpx.Response(404)

    asr = QwenASRAdapter(
        "http://mock-asr:8092",
        client=httpx.AsyncClient(
            base_url="http://mock-asr:8092",
            transport=httpx.MockTransport(asr_handler),
        ),
    )
    asr_res = await asr.transcribe(
        model="Qwen/Qwen3-ASR-1.7B",
        audio_bytes=b"RIFFwav",
        language="en",
        timestamps=True,
    )
    assert asr_res.text == "test transcript"
    assert asr_res.duration_sec == 3.5

    def tts_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/audio/speech":
            b64 = base64.b64encode(b"mp3-bytes").decode("ascii")
            return httpx.Response(200, json={"audio_base64": b64, "duration_sec": 1.8})
        return httpx.Response(404)

    tts = QwenTTSAdapter(
        "http://mock-tts:8093",
        client=httpx.AsyncClient(
            base_url="http://mock-tts:8093",
            transport=httpx.MockTransport(tts_handler),
        ),
    )
    tts_res = await tts.synthesize_speech(
        model="Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice",
        text="Hola",
        response_format="mp3",
    )
    assert tts_res.audio_bytes == b"mp3-bytes"
    assert tts_res.mime_type == "audio/mpeg"
    assert tts_res.duration_sec == 1.8


def test_task_submission_idempotency_isolation_and_governance(tmp_path: Path) -> None:
    env = _init_media_test_env(tmp_path)
    app = env["app"]
    redis_fake: _FakeRedisWrapper = env["redis"]
    headers_a = {"Authorization": f"Bearer {env['token_a']}"}
    headers_b = {"Authorization": f"Bearer {env['token_b']}"}

    with TestClient(app) as client:
        # Upload an audio file as user A for transcription
        up_resp = client.post(
            "/api/v1/files",
            files={"file": ("voice.wav", b"RIFFfakeaudio", "audio/wav")},
            headers=headers_a,
        )
        assert up_resp.status_code == 201
        audio_file_id = up_resp.json()["id"]

        # 1. Governance blocks unroutable model
        blocked_resp = client.post(
            "/api/v1/tasks/media/image",
            json={"prompt": "mountain", "model_id": "unvalidated-image-model"},
            headers=headers_a,
        )
        assert blocked_resp.status_code in (403, 422, 503)

        # 2. Runtime mismatch rejected with 422
        mismatch_resp = client.post(
            "/api/v1/tasks/media/video",
            json={"prompt": "mountain", "model_id": "qwen-image-2512"},
            headers=headers_a,
        )
        assert mismatch_resp.status_code == 422

        # 3. Idempotent submission for image task
        idem_payload = {
            "prompt": "A serene futuristic studio",
            "width": 1024,
            "height": 1024,
            "steps": 20,
            "idempotency_key": "img-idem-001",
        }
        r1 = client.post("/api/v1/tasks/media/image", json=idem_payload, headers=headers_a)
        assert r1.status_code == 202
        d1 = r1.json()
        assert d1["status"] == "queued"
        assert d1["queue_lane"] == "media"
        assert d1["model_id"] == "qwen-image-2512"
        assert d1["engine_id"] == "image_diffusers"

        r2 = client.post("/api/v1/tasks/media/image", json=idem_payload, headers=headers_a)
        assert r2.status_code == 202
        assert r2.json()["task_id"] == d1["task_id"]

        # Only 1 item pushed to Redis media queue
        media_queue = redis_fake.client.lists.get(QueueNamespaces.task_queue("media"), [])
        assert len(media_queue) == 1
        assert media_queue[0] == d1["task_id"]

        # 4. Cross-user 404 anti-enumeration on get/cancel/list and file ownership
        assert client.get(f"/api/v1/tasks/{d1['task_id']}", headers=headers_b).status_code == 404
        assert (
            client.post(f"/api/v1/tasks/{d1['task_id']}/cancel", headers=headers_b).status_code
            == 404
        )
        assert client.get("/api/v1/tasks", headers=headers_b).json()["total"] == 0

        # User B cannot transcribe User A's file
        cross_transcribe = client.post(
            "/api/v1/tasks/audio/transcribe",
            json={"file_id": audio_file_id},
            headers=headers_b,
        )
        assert cross_transcribe.status_code == 404

        # API key without files:read is rejected on /audio/transcribe
        no_scope_resp = client.post(
            "/api/v1/tasks/audio/transcribe",
            json={"file_id": audio_file_id},
            headers={"X-API-Key": env["media_only_key"]},
        )
        assert no_scope_resp.status_code == 403

        # Valid transcribe & speech tasks
        tr_resp = client.post(
            "/api/v1/tasks/audio/transcribe",
            json={"file_id": audio_file_id, "language": "es", "timestamps": True},
            headers=headers_a,
        )
        assert tr_resp.status_code == 202
        assert tr_resp.json()["task_type"] == "audio_transcription"

        sp_resp = client.post(
            "/api/v1/tasks/audio/speech",
            json={"text": "Bienvenidos a NIRA SPACE", "voice": "serena", "format": "wav"},
            headers=headers_a,
        )
        assert sp_resp.status_code == 202
        assert sp_resp.json()["task_type"] == "audio_synthesis"

        list_a = client.get("/api/v1/tasks?limit=10&offset=0", headers=headers_a)
        assert list_a.status_code == 200
        assert list_a.json()["total"] == 3


def test_worker_executes_all_4_modalities_artifacts_and_metering(tmp_path: Path) -> None:
    env = _init_media_test_env(tmp_path)
    app = env["app"]
    worker: AsyncMediaWorker = env["worker"]
    headers_a = {"Authorization": f"Bearer {env['token_a']}"}

    with TestClient(app) as client:
        # Upload seed image for TI2V and audio for ASR
        img_up = client.post(
            "/api/v1/files",
            files={"file": ("seed.png", b"\x89PNGseed", "image/png")},
            headers=headers_a,
        )
        assert img_up.status_code == 201
        seed_img_id = img_up.json()["id"]

        aud_up = client.post(
            "/api/v1/files",
            files={"file": ("clip.wav", b"RIFFclip", "audio/wav")},
            headers=headers_a,
        )
        assert aud_up.status_code == 201
        audio_id = aud_up.json()["id"]

        t_img = client.post(
            "/api/v1/tasks/media/image",
            json={"prompt": "cyberpunk observatory"},
            headers=headers_a,
        ).json()["task_id"]
        t_vid = client.post(
            "/api/v1/tasks/media/video",
            json={"prompt": "camera pan", "source_file_id": seed_img_id},
            headers=headers_a,
        ).json()["task_id"]
        t_asr = client.post(
            "/api/v1/tasks/audio/transcribe",
            json={"file_id": audio_id, "language": "es", "timestamps": True},
            headers=headers_a,
        ).json()["task_id"]
        t_tts = client.post(
            "/api/v1/tasks/audio/speech",
            json={"text": "Sistema operativo listo", "format": "wav"},
            headers=headers_a,
        ).json()["task_id"]

        # Drain all 4 queued jobs via worker.run_once()
        async def _drain() -> int:
            count = 0
            while await worker.run_once():
                count += 1
            return count

        processed = asyncio.run(_drain())
        assert processed == 4

        for tid, expected_mime, expected_art_type in (
            (t_img, "image/png", "generated_image"),
            (t_vid, "video/mp4", "generated_video"),
            (t_asr, "application/json", "audio_transcript"),
            (t_tts, "audio/wav", "generated_audio"),
        ):
            res = client.get(f"/api/v1/tasks/{tid}", headers=headers_a)
            assert res.status_code == 200
            body = res.json()
            assert body["status"] == "succeeded"
            assert body["progress_pct"] == 100.0
            assert body["attempt_count"] == 1
            assert body["execution_id"] is not None
            assert len(body["output_artifact_ids"]) == 1
            assert body["artifacts"][0]["mime_type"] == expected_mime
            assert body["artifacts"][0]["artifact_type"] == expected_art_type

            # Verify generated artifact is downloadable by owner via /api/v1/files/{id}/download
            aid = body["output_artifact_ids"][0]
            dl = client.get(f"/api/v1/files/{aid}/download", headers=headers_a)
            assert dl.status_code == 200
            assert len(dl.content) > 0

        # Verify metering records & outbox
        async def _check_metering() -> None:
            async with app.state.session_factory() as db:
                usage_rows = list((await db.scalars(select(OperationUsageRecord))).all())
                outbox_rows = list((await db.scalars(select(ExecutionMeteringOutbox))).all())
                assert len(usage_rows) == 4
                assert len(outbox_rows) == 4
                by_op = {u.operation_type: u for u in usage_rows}
                assert by_op["image_generation"].media_usage["images_generated_count"] == 1
                assert by_op["video_generation"].media_usage["video_output_seconds"] == 5.0
                assert by_op["video_generation"].media_usage["seed_image_used"] is True
                assert by_op["audio_transcription"].media_usage["audio_input_seconds"] == 4.2
                assert by_op["audio_generation"].media_usage["audio_output_seconds"] == 2.5

                file_rows = list((await db.scalars(select(FileRecord))).all())
                gen_files = [f for f in file_rows if f.kind == "generated_output"]
                assert len(gen_files) == 4
                for gf in gen_files:
                    assert gf.source_execution_id is not None
                    assert gf.source_model_id is not None

        asyncio.run(_check_metering())


def test_worker_retries_with_fresh_execution_id_and_handles_timeout(tmp_path: Path) -> None:
    attempts = 0

    def flaky_diffusers(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        if request.url.path == "/health":
            return httpx.Response(200, json={"status": "ok"})
        if request.url.path == "/v1/images/generations":
            attempts += 1
            if attempts == 1:
                return httpx.Response(503, json={"detail": "transient gpu busy"})
            b64 = base64.b64encode(b"\x89PNG\r\n\x1a\nretry-ok").decode("ascii")
            return httpx.Response(200, json={"data": [{"b64_json": b64}]})
        return httpx.Response(404)

    env = _init_media_test_env(tmp_path, diffusers_handler=flaky_diffusers)
    app = env["app"]
    worker: AsyncMediaWorker = env["worker"]
    headers_a = {"Authorization": f"Bearer {env['token_a']}"}

    with TestClient(app) as client:
        r = client.post(
            "/api/v1/tasks/media/image",
            json={"prompt": "retry test", "max_retries": 1},
            headers=headers_a,
        )
        assert r.status_code == 202
        tid = uuid.UUID(r.json()["task_id"])

        async def _run_retry() -> None:
            task = await worker.process_task(tid)
            assert task is not None
            assert task.status == "succeeded"
            assert task.attempt_count == 2
            async with app.state.session_factory() as db:
                usages = list(
                    (
                        await db.scalars(
                            select(OperationUsageRecord).order_by(
                                OperationUsageRecord.created_at.asc()
                            )
                        )
                    ).all()
                )
                assert len(usages) == 2
                assert usages[0].status == "failed"
                assert usages[1].status == "succeeded"
                # Critical invariant: fresh execution_id per retry attempt
                assert usages[0].execution_id != usages[1].execution_id
                assert task.execution_id == usages[1].execution_id

        asyncio.run(_run_retry())

    # Now test timeout failure when max_retries=0
    async def slow_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/images/generations":
            await asyncio.sleep(0.25)
            return httpx.Response(200, json={"data": [{"b64_json": "YQ=="}]})
        return httpx.Response(200, json={"status": "ok"})

    env_to = _init_media_test_env(tmp_path / "to", diffusers_handler=slow_handler)
    with TestClient(env_to["app"]) as client_to:
        h_to = {"Authorization": f"Bearer {env_to['token_a']}"}
        resp_to = client_to.post(
            "/api/v1/tasks/media/image",
            json={"prompt": "slow job", "timeout_seconds": 0.05, "max_retries": 0},
            headers=h_to,
        )
        assert resp_to.status_code == 202
        tid_to = uuid.UUID(resp_to.json()["task_id"])

        done_task = asyncio.run(env_to["worker"].process_task(tid_to))
        assert done_task is not None
        assert done_task.status == "failed"
        assert done_task.error_message is not None
        assert "timed out" in done_task.error_message.lower()


async def test_task_cancellation_queued_and_running(tmp_path: Path) -> None:
    remote_cancelled: list[str] = []

    def wan_cancellable(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health":
            return httpx.Response(200, json={"status": "ok"})
        if request.url.path == "/v1/videos/generations":
            return httpx.Response(202, json={"job_id": "wan-cancel-99", "status": "queued"})
        if request.url.path == "/v1/jobs/wan-cancel-99":
            return httpx.Response(200, json={"status": "running", "progress_pct": 35.0})
        if request.url.path == "/v1/jobs/wan-cancel-99/cancel":
            remote_cancelled.append("wan-cancel-99")
            return httpx.Response(200, json={"status": "cancelled"})
        return httpx.Response(404)

    env = await _init_media_test_env_async(tmp_path, wan_handler=wan_cancellable)
    app = env["app"]
    worker: AsyncMediaWorker = env["worker"]
    worker.wan_poll_interval_seconds = 0.05
    headers_a = {"Authorization": f"Bearer {env['token_a']}"}

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        # 1. Cancel queued task immediately
        r_queued = await client.post(
            "/api/v1/tasks/media/image",
            json={"prompt": "cancel me while queued"},
            headers=headers_a,
        )
        tid_q = r_queued.json()["task_id"]
        c_q = await client.post(f"/api/v1/tasks/{tid_q}/cancel", headers=headers_a)
        assert c_q.status_code == 200
        assert c_q.json()["status"] == "cancelled"
        assert c_q.json()["cancel_requested_at"] is not None

        # Cancelling again is idempotent
        assert (
            await client.post(f"/api/v1/tasks/{tid_q}/cancel", headers=headers_a)
        ).status_code == 200

        # 2. Cancel running video task -> sets cancel_requested_at + signals remote engine
        r_vid = await client.post(
            "/api/v1/tasks/media/video",
            json={"prompt": "long video"},
            headers=headers_a,
        )
        tid_v = uuid.UUID(r_vid.json()["task_id"])

        worker_task = asyncio.create_task(worker.process_task(tid_v))
        # Wait until worker records remote_job_id
        for _ in range(50):
            await asyncio.sleep(0.02)
            async with app.state.session_factory() as db:
                row = await db.get(Task, tid_v, populate_existing=True)
                if (
                    row is not None
                    and row.status == "running"
                    and isinstance(row.result_payload, dict)
                    and row.result_payload.get("remote_job_id")
                ):
                    break
        cancel_resp = await client.post(f"/api/v1/tasks/{tid_v}/cancel", headers=headers_a)
        assert cancel_resp.status_code == 200
        assert cancel_resp.json()["cancel_requested_at"] is not None
        finished = await worker_task
        assert finished is not None
        assert finished.status == "cancelled"

        # 3. Cancelling a terminal succeeded task returns 409 Conflict
        r_img_ok = await client.post(
            "/api/v1/tasks/media/image",
            json={"prompt": "done before cancel"},
            headers=headers_a,
        )
        tid_ok = uuid.UUID(r_img_ok.json()["task_id"])
        done_task = await worker.process_task(tid_ok)
        assert done_task is not None and done_task.status == "succeeded"
        c_term = await client.post(f"/api/v1/tasks/{tid_ok}/cancel", headers=headers_a)
        assert c_term.status_code == 409

    await app.state.adapter_manager.close_all()
    await app.state.engine.dispose()
    assert "wan-cancel-99" in remote_cancelled


def test_v1_scope_defers_video_tasks_by_default_while_allowing_image_and_audio(
    tmp_path: Path,
) -> None:
    assert Settings(environment="test").video_modality_enabled is False

    env = _init_media_test_env(tmp_path, video_modality_enabled=False)
    app = env["app"]
    headers_a = {"Authorization": f"Bearer {env['token_a']}"}

    try:
        with TestClient(app) as client:
            vid_resp = client.post(
                "/api/v1/tasks/media/video",
                json={"prompt": "defer this video job"},
                headers=headers_a,
            )
            assert vid_resp.status_code == 503
            assert "deferred in Launch v1" in vid_resp.json()["detail"]

            img_resp = client.post(
                "/api/v1/tasks/media/image",
                json={"prompt": "logo NIRA dorada"},
                headers=headers_a,
            )
            assert img_resp.status_code == 202

            tts_resp = client.post(
                "/api/v1/tasks/audio/speech",
                json={"text": "Hola desde NIRA SPACE"},
                headers=headers_a,
            )
            assert tts_resp.status_code == 202
    finally:
        asyncio.run(app.state.adapter_manager.close_all())
        asyncio.run(app.state.engine.dispose())
