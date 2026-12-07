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
    MetricProvenance,
    MetricValue,
    QueueLaneInfo,
    ServiceProbeResult,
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
            )
        return ServiceProbeResult(
            name="redis",
            status="unavailable",
            source="unavailable",
            latency_ms=MetricValue[float](value=elapsed, unit="ms", source="measured"),
            detail="Redis PING returned false",
        )
    except Exception as exc:
        elapsed = round((time.perf_counter() - start) * 1000, 2)
        return ServiceProbeResult(
            name="redis",
            status="unavailable",
            source="unavailable",
            latency_ms=MetricValue[float](value=elapsed, unit="ms", source="measured"),
            detail=f"Redis probe failed: {exc}",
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
        )


async def probe_ollama(ollama_base_url: str) -> ServiceProbeResult:
    if not ollama_base_url:
        return ServiceProbeResult(
            name="ollama",
            status="unavailable",
            source="unavailable",
            latency_ms=MetricValue[float](value=None, unit="ms", source="unavailable"),
            detail="OLLAMA_BASE_URL not configured",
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
            metadata={"path": ffmpeg_path},
        )
    return ServiceProbeResult(
        name="ffmpeg",
        status="unavailable",
        source="unavailable",
        latency_ms=MetricValue[float](value=None, unit="ms", source="unavailable"),
        detail="ffmpeg binary not installed in current host/container",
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


async def build_system_health(
    settings: Settings,
    engine: AsyncEngine,
    redis_wrapper: RedisWrapper,
    object_store: ObjectStore,
) -> SystemHealthResponse:
    pg_res, redis_res, obj_res, ollama_res, queue_lanes = await asyncio.gather(
        probe_postgres(engine),
        probe_redis(redis_wrapper),
        probe_object_store(object_store),
        probe_ollama(settings.ollama_base_url),
        collect_queue_lanes(redis_wrapper),
    )
    ffmpeg_res = probe_ffmpeg()
    gpus, gpu_status, gpu_note = probe_local_gpus()

    core_infra = (pg_res.status, redis_res.status, obj_res.status)
    if all(s == "healthy" for s in core_infra):
        overall = "healthy" if ollama_res.status == "healthy" else "degraded"
    elif any(s == "healthy" for s in core_infra):
        overall = "degraded"
    else:
        overall = "unavailable"

    return SystemHealthResponse(
        status=overall,
        environment=settings.environment,
        active_model_profile=settings.dev_model_profile,
        app_version=settings.app_version,
        host_resources=collect_host_resources(),
        gpus=gpus,
        gpu_probe_status=gpu_status,
        gpu_probe_note=gpu_note,
        services={
            "postgresql": pg_res,
            "redis": redis_res,
            "object_storage": obj_res,
            "ollama": ollama_res,
            "ffmpeg": ffmpeg_res,
        },
        queue_lanes=queue_lanes,
    )
