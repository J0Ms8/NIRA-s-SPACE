import asyncio
import shutil
import subprocess
import time
from datetime import UTC, datetime

import httpx
import psutil
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.config.settings import Settings
from app.observability.schemas import (
    GpuDeviceTelemetry,
    HealthScope,
    MetricProvenance,
    MetricValue,
    QueueLaneInfo,
    ServiceProbeResult,
    ServiceStatus,
    SystemHealthResponse,
)
from app.storage.object_store import ObjectStore
from app.storage.redis_client import QueueNamespaces, RedisWrapper


def parse_nvidia_smi_csv(output: str) -> list[GpuDeviceTelemetry]:
    """Parse `nvidia-smi --query-gpu=... --format=csv,noheader,nounits` into measured telemetry."""
    gpus: list[GpuDeviceTelemetry] = []
    now = datetime.now(UTC)
    for raw_line in output.strip().splitlines():
        line = raw_line.strip()
        if not line:
            continue
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 8:
            continue
        try:
            idx = int(parts[0])
            name = parts[1]
            total = int(float(parts[2]))
            used = int(float(parts[3]))
            free = int(float(parts[4]))
            util = int(float(parts[5])) if parts[5] not in ("N/A", "[N/A]", "") else None
            temp = int(float(parts[6])) if parts[6] not in ("N/A", "[N/A]", "") else None
            driver = parts[7]
        except ValueError:
            continue

        gpus.append(
            GpuDeviceTelemetry(
                index=idx,
                name=name,
                vram_total_mib=MetricValue[int](
                    value=total, unit="MiB", source="measured", observed_at=now
                ),
                vram_used_mib=MetricValue[int](
                    value=used, unit="MiB", source="measured", observed_at=now
                ),
                vram_free_mib=MetricValue[int](
                    value=free, unit="MiB", source="measured", observed_at=now
                ),
                utilization_pct=MetricValue[int](
                    value=util,
                    unit="%",
                    source="measured" if util is not None else "unavailable",
                    observed_at=now,
                ),
                temperature_c=MetricValue[int](
                    value=temp,
                    unit="C",
                    source="measured" if temp is not None else "unavailable",
                    observed_at=now,
                ),
                driver_version=driver,
            )
        )
    return gpus


def probe_local_gpus() -> tuple[list[GpuDeviceTelemetry], MetricProvenance, str | None]:
    """Probe physical GPUs via nvidia-smi. Never fabricates H200 or mock GPUs."""
    smi_bin = shutil.which("nvidia-smi")
    if not smi_bin:
        return [], "unavailable", "nvidia-smi binary not found in current runtime"
    try:
        proc = subprocess.run(
            [
                smi_bin,
                "--query-gpu=index,name,memory.total,memory.used,memory.free,"
                "utilization.gpu,temperature.gpu,driver_version",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        if proc.returncode != 0:
            return [], "unavailable", proc.stderr.strip() or f"nvidia-smi exited {proc.returncode}"
        gpus = parse_nvidia_smi_csv(proc.stdout)
        if not gpus:
            return [], "unavailable", "nvidia-smi returned no GPU rows"
        return gpus, "measured", None
    except Exception as exc:
        return [], "unavailable", f"nvidia-smi probe error: {exc}"


def collect_host_resources() -> dict[str, MetricValue[float | int]]:
    now = datetime.now(UTC)
    mem = psutil.virtual_memory()
    cpu_pct = psutil.cpu_percent(interval=None)
    return {
        "cpu_cores_logical": MetricValue[float | int](
            value=psutil.cpu_count(logical=True) or 0,
            unit="cores",
            source="measured",
            observed_at=now,
        ),
        "cpu_utilization_pct": MetricValue[float | int](
            value=round(cpu_pct, 1),
            unit="%",
            source="measured",
            observed_at=now,
        ),
        "ram_total_gb": MetricValue[float | int](
            value=round(mem.total / (1024**3), 2),
            unit="GB",
            source="measured",
            observed_at=now,
        ),
        "ram_available_gb": MetricValue[float | int](
            value=round(mem.available / (1024**3), 2),
            unit="GB",
            source="measured",
            observed_at=now,
        ),
    }


async def probe_postgres(engine: AsyncEngine) -> ServiceProbeResult:
    start = time.perf_counter()
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
            dialect = engine.dialect.name
            has_pgvector = False
            if dialect == "postgresql":
                res = await conn.execute(
                    text("SELECT 1 FROM pg_extension WHERE extname = 'vector'")
                )
                has_pgvector = res.scalar_one_or_none() is not None
        elapsed = round((time.perf_counter() - start) * 1000, 2)
        return ServiceProbeResult(
            name="postgresql",
            status="healthy",
            source="measured",
            latency_ms=MetricValue[float](value=elapsed, unit="ms", source="measured"),
            detail="Database connection verified",
            required=True,
            category="core_infra",
            metadata={"dialect": engine.dialect.name, "pgvector_enabled": has_pgvector},
        )
    except Exception as exc:
        elapsed = round((time.perf_counter() - start) * 1000, 2)
        return ServiceProbeResult(
            name="postgresql",
            status="unavailable",
            source="unavailable",
            latency_ms=MetricValue[float](value=elapsed, unit="ms", source="measured"),
            detail=f"PostgreSQL probe failed: {exc}",
            required=True,
            category="core_infra",
        )


async def probe_redis(redis_wrapper: RedisWrapper) -> ServiceProbeResult:
    start = time.perf_counter()
    try:
        ok = await redis_wrapper.ping()
        elapsed = round((time.perf_counter() - start) * 1000, 2)
        if ok:
            return ServiceProbeResult(
                name="redis",
                status="healthy",
                source="measured",
                latency_ms=MetricValue[float](value=elapsed, unit="ms", source="measured"),
                detail="Redis PING succeeded",
                required=True,
                category="core_infra",
            )
        return ServiceProbeResult(
            name="redis",
            status="unavailable",
            source="unavailable",
            latency_ms=MetricValue[float](value=elapsed, unit="ms", source="measured"),
            detail="Redis PING returned false",
            required=True,
            category="core_infra",
        )
    except Exception as exc:
        elapsed = round((time.perf_counter() - start) * 1000, 2)
        return ServiceProbeResult(
            name="redis",
            status="unavailable",
            source="unavailable",
            latency_ms=MetricValue[float](value=elapsed, unit="ms", source="measured"),
            detail=f"Redis probe failed: {exc}",
            required=True,
            category="core_infra",
        )


async def probe_object_store(object_store: ObjectStore) -> ServiceProbeResult:
    start = time.perf_counter()
    try:
        info = await object_store.health()
        elapsed = round((time.perf_counter() - start) * 1000, 2)
        return ServiceProbeResult(
            name="object_storage",
            status="healthy" if info.get("healthy") else "unavailable",
            source="measured" if info.get("healthy") else "unavailable",
            latency_ms=MetricValue[float](value=elapsed, unit="ms", source="measured"),
            detail=str(info.get("detail", "Object store probe")),
            required=True,
            category="core_infra",
            metadata={k: v for k, v in info.items() if k not in ("healthy", "detail")},
        )
    except Exception as exc:
        elapsed = round((time.perf_counter() - start) * 1000, 2)
        return ServiceProbeResult(
            name="object_storage",
            status="unavailable",
            source="unavailable",
            latency_ms=MetricValue[float](value=elapsed, unit="ms", source="measured"),
            detail=f"Object storage probe failed: {exc}",
            required=True,
            category="core_infra",
        )


async def probe_ollama(ollama_base_url: str, *, required: bool = True) -> ServiceProbeResult:
    if not ollama_base_url:
        return ServiceProbeResult(
            name="ollama",
            status="unavailable",
            source="unavailable",
            latency_ms=MetricValue[float](value=None, unit="ms", source="unavailable"),
            detail=(
                "Ollama not configured (optional for active vLLM profile)"
                if not required
                else "OLLAMA_BASE_URL not configured"
            ),
            required=required,
            category="inference_provider",
        )
    start = time.perf_counter()
    try:
        async with httpx.AsyncClient(timeout=2.0) as client:
            resp = await client.get(f"{ollama_base_url.rstrip('/')}/api/tags")
            elapsed = round((time.perf_counter() - start) * 1000, 2)
            resp.raise_for_status()
            models = [m.get("name", "") for m in resp.json().get("models", [])]
            return ServiceProbeResult(
                name="ollama",
                status="healthy" if models else "degraded",
                source="measured",
                latency_ms=MetricValue[float](value=elapsed, unit="ms", source="measured"),
                detail=(
                    f"Ollama reachable ({len(models)} local models)"
                    if models
                    else "Ollama reachable with 0 downloaded models"
                ),
                required=required,
                category="inference_provider",
                metadata={"model_count": len(models), "models": models[:25]},
            )
    except Exception as exc:
        elapsed = round((time.perf_counter() - start) * 1000, 2)
        return ServiceProbeResult(
            name="ollama",
            status="unavailable",
            source="unavailable",
            latency_ms=MetricValue[float](value=elapsed, unit="ms", source="measured"),
            detail=f"Ollama unreachable at {ollama_base_url}: {exc}",
            required=required,
            category="inference_provider",
        )


async def probe_vllm_endpoint(
    name: str,
    endpoint: str,
    *,
    api_key: str | None = None,
    required: bool = True,
) -> ServiceProbeResult:
    base = endpoint.strip().rstrip("/")
    if base.endswith("/v1"):
        base = base[:-3]
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    start = time.perf_counter()
    try:
        async with httpx.AsyncClient(base_url=base, headers=headers, timeout=2.5) as client:
            health_resp = await client.get("/health")
            elapsed = round((time.perf_counter() - start) * 1000, 2)
            if health_resp.status_code >= 400:
                return ServiceProbeResult(
                    name=name,
                    status="unavailable",
                    source="measured",
                    latency_ms=MetricValue[float](value=elapsed, unit="ms", source="measured"),
                    detail=f"vLLM /health returned HTTP {health_resp.status_code}",
                    required=required,
                    category="inference_provider",
                )
            models_resp = await client.get("/v1/models")
            if models_resp.status_code in (401, 403):
                return ServiceProbeResult(
                    name=name,
                    status="unavailable",
                    source="measured",
                    latency_ms=MetricValue[float](value=elapsed, unit="ms", source="measured"),
                    detail=(
                        "vLLM authentication failed on /v1/models "
                        f"(HTTP {models_resp.status_code})"
                    ),
                    required=required,
                    category="inference_provider",
                )
            models: list[str] = []
            if models_resp.status_code == 200:
                raw_data = models_resp.json().get("data", [])
                models = [m.get("id", "") for m in raw_data if m.get("id")]
            return ServiceProbeResult(
                name=name,
                status="healthy" if models else "degraded",
                source="measured",
                latency_ms=MetricValue[float](value=elapsed, unit="ms", source="measured"),
                detail=(
                    f"vLLM reachable ({len(models)} served models)"
                    if models
                    else "vLLM /health OK with 0 served models"
                ),
                required=required,
                category="inference_provider",
                metadata={"model_count": len(models), "models": models[:25]},
            )
    except Exception as exc:
        elapsed = round((time.perf_counter() - start) * 1000, 2)
        return ServiceProbeResult(
            name=name,
            status="unavailable",
            source="unavailable",
            latency_ms=MetricValue[float](value=elapsed, unit="ms", source="measured"),
            detail=f"vLLM unreachable: {exc}",
            required=required,
            category="inference_provider",
        )


def probe_ffmpeg() -> ServiceProbeResult:
    ffmpeg_path = shutil.which("ffmpeg")
    if ffmpeg_path:
        return ServiceProbeResult(
            name="ffmpeg",
            status="healthy",
            source="measured",
            latency_ms=MetricValue[float](value=0.0, unit="ms", source="measured"),
            detail="ffmpeg binary available",
            required=False,
            category="runtime_tool",
            metadata={"path": ffmpeg_path},
        )
    return ServiceProbeResult(
        name="ffmpeg",
        status="unavailable",
        source="unavailable",
        latency_ms=MetricValue[float](value=None, unit="ms", source="unavailable"),
        detail="ffmpeg binary not installed in current host/container",
        required=False,
        category="runtime_tool",
    )


async def collect_queue_lanes(redis_wrapper: RedisWrapper) -> list[QueueLaneInfo]:
    depths = await redis_wrapper.get_queue_depths()
    return [
        QueueLaneInfo(
            lane_type="inference",
            key_pattern=QueueNamespaces.INFERENCE_PATTERN,
            purpose="Interactive LLM/VLM/embedding requests gated by VRAM & KV-cache budgets",
            depth=depths["inference_total"],
        ),
        QueueLaneInfo(
            lane_type="async_task",
            key_pattern=QueueNamespaces.task_queue("prime"),
            purpose="Long-running bounded NIRA Prime agent executions",
            depth=depths["tasks_prime"],
        ),
        QueueLaneInfo(
            lane_type="async_task",
            key_pattern=QueueNamespaces.task_queue("media"),
            purpose="Long-running audio transcription & FFmpeg video analysis jobs",
            depth=depths["tasks_media"],
        ),
        QueueLaneInfo(
            lane_type="async_task",
            key_pattern=QueueNamespaces.task_queue("documents"),
            purpose="Document ingestion, chunk embedding & Document Factory file builds",
            depth=depths["tasks_documents"],
        ),
    ]


def _summarize_overall_health(
    services: dict[str, ServiceProbeResult],
) -> tuple[ServiceStatus, HealthScope]:
    required = [svc for svc in services.values() if svc.required]
    core_infra = [svc for svc in required if svc.category == "core_infra"]
    providers = [svc for svc in required if svc.category == "inference_provider"]

    if core_infra and all(svc.status == "unavailable" for svc in core_infra):
        return "unavailable", "system_unavailable"
    if any(svc.status != "healthy" for svc in core_infra):
        return "degraded", "infra_degraded"
    if any(svc.status != "healthy" for svc in providers):
        return "degraded", "provider_degraded"
    return "healthy", "healthy"


async def build_system_health(
    settings: Settings,
    engine: AsyncEngine,
    redis_wrapper: RedisWrapper,
    object_store: ObjectStore,
) -> SystemHealthResponse:
    ollama_required = not settings.vllm_enabled
    vllm_targets = settings.vllm_endpoints if settings.vllm_enabled else {}

    vllm_coros = [
        probe_vllm_endpoint(
            name,
            endpoint,
            api_key=settings.vllm_api_key,
            required=True,
        )
        for name, endpoint in vllm_targets.items()
    ]

    pg_res, redis_res, obj_res, ollama_res, queue_lanes, *vllm_results = await asyncio.gather(
        probe_postgres(engine),
        probe_redis(redis_wrapper),
        probe_object_store(object_store),
        probe_ollama(settings.ollama_base_url, required=ollama_required),
        collect_queue_lanes(redis_wrapper),
        *vllm_coros,
    )
    ffmpeg_res = probe_ffmpeg()
    gpus, gpu_status, gpu_note = probe_local_gpus()

    services: dict[str, ServiceProbeResult] = {
        "postgresql": pg_res,
        "redis": redis_res,
        "object_storage": obj_res,
        "ollama": ollama_res,
        "ffmpeg": ffmpeg_res,
    }
    if settings.vllm_enabled:
        if vllm_results:
            for probe in vllm_results:
                services[probe.name] = probe
        else:
            services["vllm"] = ServiceProbeResult(
                name="vllm",
                status="unavailable",
                source="unavailable",
                latency_ms=MetricValue[float](value=None, unit="ms", source="unavailable"),
                detail="VLLM_ENABLED=true but no VLLM_*_ENDPOINT configured",
                required=True,
                category="inference_provider",
            )

    overall, scope = _summarize_overall_health(services)
    required_services = [name for name, svc in services.items() if svc.required]
    optional_services = [name for name, svc in services.items() if not svc.required]

    return SystemHealthResponse(
        status=overall,
        health_scope=scope,
        environment=settings.environment,
        active_model_profile=settings.active_model_profile,
        app_version=settings.app_version,
        required_services=required_services,
        optional_services=optional_services,
        host_resources=collect_host_resources(),
        gpus=gpus,
        gpu_probe_status=gpu_status,
        gpu_probe_note=gpu_note,
        services=services,
        queue_lanes=queue_lanes,
    )
