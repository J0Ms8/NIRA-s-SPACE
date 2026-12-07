import logging
import os
import re
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config.model_profiles import GPUAssignment, ModelModalities, load_model_profiles
from app.config.settings import Settings
from app.core.registry.schemas import (
    ModelPublicResponse,
    ModelRegisterRequest,
    ModelsHealthResponse,
    ModelUpdateRequest,
    RuntimeHealthSummary,
)
from app.inference.errors import (
    CapabilityMismatchError,
    InvalidInferenceRequestError,
    ModelDisabledError,
    ModelNotFoundError,
    RuntimeUnavailableError,
)
from app.inference.factory import AdapterManager
from app.inference.schemas import ModelCapabilities, RuntimeHealth
from app.storage.models import ModelRecordORM

logger = logging.getLogger("nira.registry")


def _resolve_endpoint_placeholders(raw: str, settings: Settings) -> str:
    resolved = raw.replace("${OLLAMA_BASE_URL}", settings.ollama_base_url)
    explicit_map = {
        "VLLM_PRIME_ENDPOINT": (
            settings.vllm_prime_endpoint or os.getenv("VLLM_PRIME_ENDPOINT", "")
        ),
        "VLLM_CODE_ENDPOINT": (
            settings.vllm_code_endpoint or os.getenv("VLLM_CODE_ENDPOINT", "")
        ),
        "VLLM_VISION_ENDPOINT": (
            settings.vllm_vision_endpoint or os.getenv("VLLM_VISION_ENDPOINT", "")
        ),
    }
    for key, val in explicit_map.items():
        placeholder = f"${{{key}}}"
        if placeholder in resolved:
            resolved = resolved.replace(placeholder, val)
    return re.sub(
        r"\$\{(VLLM_[A-Z0-9_]+)\}",
        lambda match: os.getenv(match.group(1), ""),
        resolved,
    )


def orm_to_public(row: ModelRecordORM) -> ModelPublicResponse:
    caps_list = list(row.capabilities or [])
    gpu_assign = GPUAssignment.model_validate(row.gpu_assignment)
    routable = bool(row.enabled and row.runtime_available and row.health_status == "healthy")
    return ModelPublicResponse(
        model_id=row.id,
        name=row.name,
        description=row.description,
        provider=row.provider,
        runtime=row.runtime,
        model_name=row.runtime_model_id,
        modalities=ModelModalities.model_validate(row.modalities),
        capabilities=caps_list,
        capability_flags=ModelCapabilities.from_list(caps_list),
        estimated_size_gb=row.estimated_size_gb,
        estimated_vram_gb=row.estimated_vram_gb,
        quantization=row.quantization,
        gpu_assignment=gpu_assign,
        tensor_parallel_size=gpu_assign.tensor_parallel_size,
        residency_policy=row.residency_policy,
        context_window=row.context_window,
        max_concurrency=row.max_concurrency,
        priority=row.priority,
        enabled=row.enabled,
        runtime_available=row.runtime_available,
        is_active=row.is_active,
        health_status=row.health_status,
        routable=routable,
        status=row.status,
        experimental_local=row.experimental_local,
        inference_config=dict(row.inference_config or {}),
        last_health_check_at=row.last_health_check_at,
        updated_at=row.updated_at,
    )


class ModelRegistryService:
    """Dynamic NIRA Model Registry backed by PostgreSQL/SQLAlchemy and AdapterManager."""

    def __init__(self, adapter_manager: AdapterManager, settings: Settings) -> None:
        self.adapter_manager = adapter_manager
        self.settings = settings

    def _validate_dev_constraints(
        self,
        *,
        model_name: str,
        estimated_vram_gb: float,
        tensor_parallel_size: int,
    ) -> None:
        if self.settings.environment in ("development", "test"):
            if estimated_vram_gb > self.settings.local_gpu_max_vram_gb:
                raise InvalidInferenceRequestError(
                    f"estimated_vram_gb={estimated_vram_gb} exceeds local_gpu_max_vram_gb="
                    f"{self.settings.local_gpu_max_vram_gb}"
                )
            if tensor_parallel_size != 1:
                raise InvalidInferenceRequestError(
                    "Multi-GPU tensor parallelism is not permitted in local development"
                )
            if model_name.strip() == "gemma4:12b":
                raise InvalidInferenceRequestError(
                    "Model 'gemma4:12b' is explicitly excluded from local dev residency"
                )

    async def seed_from_active_profile(self, db: AsyncSession) -> int:
        config_path = self.settings.active_models_config_path
        if not config_path.exists():
            return 0
        profiles_file = load_model_profiles(config_path)
        profile_name = self.settings.active_model_profile
        profile = profiles_file.profiles.get(profile_name)
        if not profile and self.settings.environment == "production":
            profile_name = next(iter(profiles_file.profiles.keys()), "")
            profile = profiles_file.profiles.get(profile_name)
        if not profile:
            return 0

        inserted = 0
        for entry in profile.models:
            endpoint = _resolve_endpoint_placeholders(entry.endpoint, self.settings)
            existing = await db.get(ModelRecordORM, entry.id)
            if existing is not None:
                existing.name = entry.name
                existing.description = entry.description
                existing.provider = entry.provider
                existing.runtime = entry.runtime
                existing.runtime_model_id = entry.runtime_model_id
                existing.endpoint = endpoint
                existing.modalities = entry.modalities.model_dump()
                existing.capabilities = list(entry.capabilities)
                existing.estimated_size_gb = entry.estimated_size_gb
                existing.estimated_vram_gb = entry.estimated_vram_gb
                existing.quantization = entry.quantization
                existing.gpu_assignment = entry.gpu_assignment.model_dump()
                existing.residency_policy = entry.residency_policy
                existing.priority = entry.priority
                existing.context_window = entry.context_window
                existing.max_concurrency = entry.max_concurrency
                existing.experimental_local = entry.experimental_local
                existing.inference_config = dict(entry.inference_config)
                continue
            row = ModelRecordORM(
                id=entry.id,
                name=entry.name,
                description=entry.description,
                provider=entry.provider,
                runtime=entry.runtime,
                runtime_model_id=entry.runtime_model_id,
                endpoint=endpoint,
                modalities=entry.modalities.model_dump(),
                capabilities=list(entry.capabilities),
                estimated_size_gb=entry.estimated_size_gb,
                estimated_vram_gb=entry.estimated_vram_gb,
                quantization=entry.quantization,
                gpu_assignment=entry.gpu_assignment.model_dump(),
                residency_policy=entry.residency_policy,
                # Configured != available until runtime probe verifies it
                status="configured",
                enabled=True,
                runtime_available=False,
                is_active=False,
                health_status="unknown",
                priority=entry.priority,
                context_window=entry.context_window,
                max_concurrency=entry.max_concurrency,
                experimental_local=entry.experimental_local,
                inference_config=dict(entry.inference_config),
            )
            db.add(row)
            inserted += 1
        await db.flush()
        return inserted

    async def list_models(
        self,
        db: AsyncSession,
        *,
        enabled_only: bool = False,
        routable_only: bool = False,
    ) -> list[ModelRecordORM]:
        stmt = select(ModelRecordORM).order_by(
            ModelRecordORM.priority.desc(), ModelRecordORM.id.asc()
        )
        if enabled_only or routable_only:
            stmt = stmt.where(ModelRecordORM.enabled.is_(True))
        if routable_only:
            stmt = stmt.where(
                ModelRecordORM.runtime_available.is_(True),
                ModelRecordORM.health_status == "healthy",
            )
        return list((await db.scalars(stmt)).all())

    async def get_model(self, db: AsyncSession, model_id: str) -> ModelRecordORM:
        row = await db.get(ModelRecordORM, model_id)
        if not row:
            raise ModelNotFoundError(f"Model '{model_id}' is not registered")
        return row

    async def register_model(
        self, db: AsyncSession, payload: ModelRegisterRequest
    ) -> ModelRecordORM:
        existing = await db.get(ModelRecordORM, payload.model_id)
        if existing is not None:
            raise InvalidInferenceRequestError(
                f"Model '{payload.model_id}' is already registered"
            )
        self._validate_dev_constraints(
            model_name=payload.model_name,
            estimated_vram_gb=payload.estimated_vram_gb,
            tensor_parallel_size=payload.gpu_assignment.tensor_parallel_size,
        )
        row = ModelRecordORM(
            id=payload.model_id.strip(),
            name=payload.name.strip(),
            description=payload.description,
            provider=payload.provider.strip(),
            runtime=payload.runtime,
            runtime_model_id=payload.model_name.strip(),
            endpoint=payload.endpoint.strip(),
            modalities=payload.modalities.model_dump(),
            capabilities=list(payload.capabilities),
            estimated_size_gb=payload.estimated_size_gb,
            estimated_vram_gb=payload.estimated_vram_gb,
            quantization=payload.quantization,
            gpu_assignment=payload.gpu_assignment.model_dump(),
            residency_policy=payload.residency_policy,
            status="configured" if payload.enabled else "disabled",
            enabled=payload.enabled,
            runtime_available=False,
            is_active=False,
            health_status="unknown",
            priority=payload.priority,
            context_window=payload.context_window,
            max_concurrency=payload.max_concurrency,
            experimental_local=payload.experimental_local,
            inference_config=dict(payload.inference_config),
        )
        db.add(row)
        await db.flush()
        return row

    async def update_model(
        self, db: AsyncSession, model_id: str, patch: ModelUpdateRequest
    ) -> ModelRecordORM:
        row = await self.get_model(db, model_id)
        data = patch.model_dump(exclude_unset=True)

        next_vram = data.get("estimated_vram_gb", row.estimated_vram_gb)
        next_gpu = data.get("gpu_assignment") or row.gpu_assignment
        next_tp = (
            next_gpu["tensor_parallel_size"]
            if isinstance(next_gpu, dict)
            else next_gpu.tensor_parallel_size
        )
        self._validate_dev_constraints(
            model_name=row.runtime_model_id,
            estimated_vram_gb=next_vram,
            tensor_parallel_size=next_tp,
        )

        if "modalities" in data and data["modalities"] is not None:
            row.modalities = data["modalities"]
        if "gpu_assignment" in data and data["gpu_assignment"] is not None:
            row.gpu_assignment = data["gpu_assignment"]

        for field in (
            "name",
            "description",
            "endpoint",
            "capabilities",
            "estimated_vram_gb",
            "quantization",
            "residency_policy",
            "priority",
            "context_window",
            "max_concurrency",
            "enabled",
            "inference_config",
        ):
            if field in data and data[field] is not None:
                setattr(row, field, data[field])

        if "enabled" in data:
            if not row.enabled:
                row.status = "disabled"
            elif row.runtime_available:
                row.status = "available"
            else:
                row.status = "configured"
        await db.flush()
        return row

    async def disable_or_delete_model(
        self, db: AsyncSession, model_id: str, *, hard_delete: bool = False
    ) -> str:
        """Disable a model or remove its registry entry without touching runtime weights."""
        row = await self.get_model(db, model_id)
        if hard_delete:
            await db.delete(row)
            await db.flush()
            return "deleted"
        row.enabled = False
        row.status = "disabled"
        await db.flush()
        return "disabled"

    async def check_health(self, db: AsyncSession) -> ModelsHealthResponse:
        rows = await self.list_models(db)
        now = datetime.now(UTC)

        # Probe each unique (runtime, endpoint) once
        endpoint_probes: dict[tuple[str, str], RuntimeHealth] = {}
        for row in rows:
            key = (row.runtime, row.endpoint.strip().rstrip("/"))
            if key in endpoint_probes:
                continue
            if not row.endpoint:
                endpoint_probes[key] = RuntimeHealth(
                    runtime=row.runtime,
                    endpoint="",
                    healthy=False,
                    status="unavailable",
                    source="unavailable",
                    latency_ms={"value": None, "unit": "ms", "source": "unavailable"},
                    detail="No runtime endpoint configured",
                )
                continue
            try:
                adapter = self.adapter_manager.get_adapter(row.runtime, row.endpoint)
                endpoint_probes[key] = await adapter.health_check()
            except Exception as exc:
                endpoint_probes[key] = RuntimeHealth(
                    runtime=row.runtime,
                    endpoint=row.endpoint,
                    healthy=False,
                    status="unavailable",
                    source="unavailable",
                    latency_ms={"value": None, "unit": "ms", "source": "unavailable"},
                    detail=str(exc),
                )

        # Update each model's separated operational flags
        for row in rows:
            key = (row.runtime, row.endpoint.strip().rstrip("/"))
            probe = endpoint_probes[key]
            row.last_health_check_at = now
            if not probe.healthy:
                row.runtime_available = False
                row.is_active = False
                row.health_status = "unavailable"
                row.status = "disabled" if not row.enabled else "unavailable"
                continue

            in_runtime = row.runtime_model_id in probe.available_models
            in_memory = row.runtime_model_id in probe.active_models
            row.runtime_available = in_runtime
            row.is_active = in_memory
            row.health_status = "healthy" if in_runtime else "unavailable"
            if not row.enabled:
                row.status = "disabled"
            elif in_runtime:
                row.status = "available"
            else:
                row.status = "unavailable"

            # Sync runtime metadata when available (Ollama /api/show, vLLM /v1/models)
            if in_runtime and row.runtime in ("ollama", "vllm"):
                try:
                    adapter = self.adapter_manager.get_adapter(row.runtime, row.endpoint)
                    info = await adapter.get_model_info(row.runtime_model_id)
                    if info.context_window:
                        row.context_window = min(row.context_window, info.context_window)
                    if info.quantization:
                        row.quantization = info.quantization
                    if info.capabilities_source == "measured":
                        row.capabilities = self._merge_measured_capabilities(
                            row.capabilities, info.capabilities
                        )
                except Exception as exc:
                    logger.debug("Skipping runtime metadata sync for %s: %s", row.id, exc)

        await db.flush()

        runtimes_summary = [
            RuntimeHealthSummary(
                runtime=probe.runtime,
                healthy=probe.healthy,
                status=probe.status,
                source=probe.source,
                latency_ms=probe.latency_ms,
                available_models=probe.available_models,
                active_models=probe.active_models,
                detail=probe.detail,
            )
            for probe in endpoint_probes.values()
        ]
        return ModelsHealthResponse(
            checked_at=now,
            runtimes=runtimes_summary,
            models=[orm_to_public(r) for r in rows],
        )

    @staticmethod
    def _merge_measured_capabilities(
        configured: list[Any], measured: ModelCapabilities
    ) -> list[str]:
        """Keep domain tags (e.g. code/agent) while enforcing measured tool_calling/vision."""
        merged = {str(c).strip().lower() for c in configured if c}
        if measured.tool_calling:
            merged.add("tool_calling")
        else:
            merged.discard("tool_calling")
            merged.discard("tools")
        if measured.vision:
            merged.add("vision")
        else:
            merged.discard("vision")
        if measured.embeddings:
            merged.add("embedding")
        if measured.reasoning:
            merged.add("reasoning")
        return sorted(merged)

    def validate_capabilities(
        self,
        row: ModelRecordORM,
        *,
        required_capabilities: list[str],
        required_input_modalities: list[str],
    ) -> None:
        flags = ModelCapabilities.from_list(list(row.capabilities or []))
        input_mods = {
            m.strip().lower() for m in (row.modalities or {}).get("input", []) if m
        }

        missing_mods = [
            m for m in required_input_modalities if m.strip().lower() not in input_mods
        ]
        cap_map = {
            "chat": flags.chat,
            "text": flags.chat,
            "generate": flags.generate,
            "streaming": flags.streaming,
            "tool_calling": flags.tool_calling,
            "tools": flags.tool_calling,
            "vision": flags.vision,
            "embedding": flags.embeddings,
            "embeddings": flags.embeddings,
            "reasoning": flags.reasoning,
            "json_mode": flags.json_mode,
            "code": flags.code,
        }
        missing_caps = [
            c for c in required_capabilities if not cap_map.get(c.strip().lower(), False)
        ]

        if missing_mods or missing_caps:
            raise CapabilityMismatchError(
                f"Model '{row.id}' lacks required capabilities={missing_caps} "
                f"or input modalities={missing_mods}",
                missing_capabilities=missing_caps,
                missing_modalities=missing_mods,
            )

    async def resolve_model(
        self,
        db: AsyncSession,
        *,
        requested_model: str,
        required_capabilities: list[str],
        required_input_modalities: list[str],
    ) -> ModelRecordORM:
        if requested_model.strip().lower() == "nira-auto":
            candidates = await self.list_models(db, routable_only=True)
            for candidate in candidates:
                try:
                    self.validate_capabilities(
                        candidate,
                        required_capabilities=required_capabilities,
                        required_input_modalities=required_input_modalities,
                    )
                    return candidate
                except CapabilityMismatchError:
                    continue
            raise RuntimeUnavailableError(
                "No healthy, enabled model satisfies required capabilities "
                f"{required_capabilities} and modalities {required_input_modalities}"
            )

        row = await self.get_model(db, requested_model)
        if not row.enabled:
            raise ModelDisabledError(f"Model '{row.id}' is disabled in Model Registry")
        if not row.runtime_available or row.health_status != "healthy":
            # Probe on-demand once before rejecting in case runtime started after boot
            await self.check_health(db)
            row = await self.get_model(db, requested_model)
            if not row.runtime_available or row.health_status != "healthy":
                raise RuntimeUnavailableError(
                    f"Model '{row.id}' ({row.runtime}) is currently unavailable"
                )
        self.validate_capabilities(
            row,
            required_capabilities=required_capabilities,
            required_input_modalities=required_input_modalities,
        )
        return row
