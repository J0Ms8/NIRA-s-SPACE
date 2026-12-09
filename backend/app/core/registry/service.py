import logging
import os
import re
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config.model_profiles import GPUAssignment, ModelModalities, load_model_profiles
from app.config.settings import Settings
from app.core.registry.discovery import RuntimeModelDiscoveryProvider, normalize_model_slug
from app.core.registry.schemas import (
    DiscoveredModelItem,
    ModelDiscoveryResponse,
    ModelPublicResponse,
    ModelRegisterRequest,
    ModelsHealthResponse,
    ModelUpdateRequest,
    RuntimeDiscoveryStatus,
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


def get_model_usage_mode(row: ModelRecordORM) -> tuple[str, bool]:
    """Return (resolved_usage_mode, config_valid) from inference_config."""
    cfg = dict(row.inference_config or {})
    raw_mode = cfg.get("usage_mode", "both")
    if not isinstance(raw_mode, str):
        return (str(raw_mode), False)
    mode = raw_mode.strip().lower()
    if mode not in ("both", "auto", "manual"):
        return (mode, False)

    allow_auto = cfg.get("allow_auto")
    allow_manual = cfg.get("allow_manual")
    if allow_auto is False and allow_manual is False:
        return ("none", False)
    if allow_auto is False:
        if mode == "auto":
            return ("conflict", False)
        mode = "manual"
    elif allow_manual is False:
        if mode == "manual":
            return ("conflict", False)
        mode = "auto"
    return (mode, True)


def is_model_governance_routable(row: ModelRecordORM) -> bool:
    """Return True only when governance, operational health, and resource invariants all pass."""
    cfg = dict(row.inference_config or {})
    if bool(cfg.get("execution_restricted", False)) or bool(cfg.get("restricted_reason")):
        return False
    _, usage_cfg_ok = get_model_usage_mode(row)
    return bool(
        usage_cfg_ok
        and row.enabled
        and row.download_status == "downloaded"
        and row.validation_status == "validated"
        and row.availability_status == "available"
        and row.runtime_available
        and row.health_status == "healthy"
        and row.status != "disabled"
        and bool((row.endpoint or "").strip())
        and bool((row.runtime_model_id or "").strip())
        and row.max_concurrency >= 1
    )


def orm_to_public(row: ModelRecordORM) -> ModelPublicResponse:
    caps_list = list(row.capabilities or [])
    gpu_assign = GPUAssignment.model_validate(row.gpu_assignment)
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
        routable=is_model_governance_routable(row),
        status=row.status,
        experimental_local=row.experimental_local,
        inference_config=dict(row.inference_config or {}),
        model_family=row.model_family,
        revision=row.revision,
        source_url=row.source_url,
        license=row.license,
        parameter_count=row.parameter_count,
        precision=row.precision,
        engine_version=row.engine_version,
        minimum_vram_gb=row.minimum_vram_gb,
        supported_profiles=list(row.supported_profiles or []),
        maximum_resolution=row.maximum_resolution,
        maximum_video_duration_sec=row.maximum_video_duration_sec,
        download_status=row.download_status,
        validation_status=row.validation_status,
        availability_status=row.availability_status,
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
        reconciled = 0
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

                # Production never auto-promotes governance lifecycle flags on existing rows.
                if self.settings.environment in ("development", "test"):
                    if entry.status == "available":
                        target_status = (
                            "available"
                            if existing.runtime_available and existing.health_status == "healthy"
                            else "configured"
                        )
                        changed = (
                            existing.download_status != "downloaded"
                            or existing.validation_status != "validated"
                            or existing.availability_status != "available"
                            or not existing.enabled
                            or existing.status != target_status
                        )
                        existing.download_status = "downloaded"
                        existing.validation_status = "validated"
                        existing.availability_status = "available"
                        existing.enabled = True
                        existing.status = target_status
                        if changed:
                            reconciled += 1
                    else:
                        target_avail = (
                            existing.availability_status
                            if existing.availability_status in ("catalogued", "unavailable")
                            else ("unavailable" if entry.status == "unavailable" else "catalogued")
                        )
                        target_status = (
                            "unavailable"
                            if entry.status == "unavailable"
                            else (
                                "configured"
                                if existing.status == "available"
                                else existing.status
                            )
                        )
                        changed = (
                            existing.enabled
                            or existing.availability_status != target_avail
                            or existing.status != target_status
                        )
                        existing.enabled = False
                        existing.availability_status = target_avail
                        existing.status = target_status
                        if changed:
                            reconciled += 1
                continue
            is_dev_ready = (
                self.settings.environment in ("development", "test")
                and entry.status == "available"
            )
            dl_status = "downloaded" if is_dev_ready else "not_downloaded"
            val_status = "validated" if is_dev_ready else "unvalidated"
            avail_status = "available" if is_dev_ready else "catalogued"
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
                enabled=is_dev_ready,
                runtime_available=False,
                is_active=False,
                health_status="unknown",
                priority=entry.priority,
                context_window=entry.context_window,
                max_concurrency=entry.max_concurrency,
                experimental_local=entry.experimental_local,
                inference_config=dict(entry.inference_config),
                download_status=dl_status,
                validation_status=val_status,
                availability_status=avail_status,
            )
            db.add(row)
            inserted += 1
        await db.flush()
        return inserted + reconciled

    async def discover_from_runtimes(
        self,
        db: AsyncSession,
        *,
        include_vllm: bool = False,
        register_new: bool = True,
        target_runtime_model: tuple[str, str] | None = None,
    ) -> ModelDiscoveryResponse:
        """Discover models from reachable runtimes and optionally register non-routably."""
        provider = RuntimeModelDiscoveryProvider(
            self.settings,
            adapter_manager=self.adapter_manager,
            include_vllm=include_vllm,
        )
        discovery = await provider.discover_runtime_models(include_vllm=include_vllm)

        existing_rows = await self.list_models(db)
        existing_by_id = {r.id: r for r in existing_rows}
        existing_by_runtime = {(r.runtime, r.runtime_model_id): r for r in existing_rows}

        now = datetime.now(UTC)
        items: list[DiscoveredModelItem] = []
        registered_new_count = 0
        already_registered_count = 0

        default_max_vram = (
            float(self.settings.local_gpu_max_vram_gb)
            if self.settings.environment in ("development", "test")
            else 141.0
        )

        for found in discovery.models:
            slug = normalize_model_slug(found.runtime_model_id)
            existing = existing_by_runtime.get(
                (found.runtime, found.runtime_model_id)
            ) or existing_by_id.get(slug)
            provenance = {
                "declared": list(found.declared_capabilities),
                "inferred": list(found.inferred_capabilities),
                "verified": (
                    list(existing.capabilities or [])
                    if existing is not None and existing.validation_status == "validated"
                    else []
                ),
            }

            if existing is not None:
                already_registered_count += 1
                items.append(
                    DiscoveredModelItem(
                        model_id=existing.id,
                        name=existing.name,
                        runtime=existing.runtime,
                        runtime_model_id=existing.runtime_model_id,
                        registration_status="already_registered",
                        enabled=existing.enabled,
                        routable=is_model_governance_routable(existing),
                        status=existing.status,
                        download_status=existing.download_status,
                        validation_status=existing.validation_status,
                        availability_status=existing.availability_status,
                        modalities=ModelModalities.model_validate(existing.modalities),
                        capabilities=list(existing.capabilities or []),
                        capability_provenance=provenance,
                        context_window=existing.context_window,
                        quantization=existing.quantization,
                        size_bytes=found.size_bytes,
                        parameter_size=found.parameter_size,
                        family=found.family,
                    )
                )
                continue

            should_register = register_new or (
                target_runtime_model is not None
                and target_runtime_model == (found.runtime, found.runtime_model_id)
            )
            if not should_register:
                items.append(
                    DiscoveredModelItem(
                        model_id=slug,
                        name=found.runtime_model_id,
                        runtime=found.runtime,
                        runtime_model_id=found.runtime_model_id,
                        registration_status="discovered_unregistered",
                        enabled=False,
                        routable=False,
                        status="discovered",
                        download_status="downloaded",
                        validation_status="unvalidated",
                        availability_status="catalogued",
                        modalities=found.modalities,
                        capabilities=list(found.capabilities),
                        capability_provenance=provenance,
                        context_window=found.context_window,
                        quantization=found.quantization,
                        size_bytes=found.size_bytes,
                        parameter_size=found.parameter_size,
                        family=found.family,
                    )
                )
                continue

            row = ModelRecordORM(
                id=slug,
                name=found.runtime_model_id,
                description=(
                    f"Discovered from {found.runtime} runtime ({found.runtime_model_id}); "
                    "awaiting validation and admin approval."
                ),
                provider=found.runtime,
                runtime=found.runtime,
                runtime_model_id=found.runtime_model_id,
                endpoint=found.endpoint,
                modalities=found.modalities.model_dump(),
                capabilities=list(found.capabilities),
                estimated_size_gb=found.estimated_size_gb,
                estimated_vram_gb=found.estimated_vram_gb,
                quantization=found.quantization,
                gpu_assignment={
                    "device_ids": [0],
                    "tensor_parallel_size": 1,
                    "nvlink_required": False,
                    "max_vram_gb": default_max_vram,
                },
                residency_policy="resident_on_demand",
                # Strictly non-routable until validated and approved by admin
                status="configured",
                enabled=False,
                runtime_available=True,
                is_active=found.loaded_in_memory,
                health_status="healthy",
                priority=50,
                context_window=found.context_window,
                max_concurrency=1,
                experimental_local=False,
                inference_config={"capability_provenance": provenance},
                model_family=found.family,
                parameter_count=found.parameter_size,
                download_status="downloaded",
                validation_status="unvalidated",
                availability_status="catalogued",
                last_health_check_at=now,
            )
            db.add(row)
            existing_by_id[slug] = row
            existing_by_runtime[(found.runtime, found.runtime_model_id)] = row
            registered_new_count += 1
            items.append(
                DiscoveredModelItem(
                    model_id=row.id,
                    name=row.name,
                    runtime=row.runtime,
                    runtime_model_id=row.runtime_model_id,
                    registration_status="registered",
                    enabled=False,
                    routable=False,
                    status=row.status,
                    download_status=row.download_status,
                    validation_status=row.validation_status,
                    availability_status=row.availability_status,
                    modalities=found.modalities,
                    capabilities=list(found.capabilities),
                    capability_provenance=provenance,
                    context_window=row.context_window,
                    quantization=row.quantization,
                    size_bytes=found.size_bytes,
                    parameter_size=found.parameter_size,
                    family=found.family,
                )
            )

        await db.flush()
        runtime_statuses = [
            RuntimeDiscoveryStatus.model_validate(s) for s in discovery.runtime_statuses
        ]
        return ModelDiscoveryResponse(
            checked_at=now,
            runtime_reachable=discovery.runtime_reachable,
            discovered_count=len(discovery.models),
            registered_new_count=registered_new_count,
            already_registered_count=already_registered_count,
            runtimes=runtime_statuses,
            items=items,
            errors=discovery.errors,
        )

    async def onboard_discovered_model(
        self,
        db: AsyncSession,
        *,
        runtime: str,
        runtime_model_id: str,
        display_name: str | None = None,
    ) -> DiscoveredModelItem:
        """Selectively register one discovered model non-routably without duplicating existing."""
        clean_rt = runtime.strip().lower()
        clean_model = runtime_model_id.strip()
        resp = await self.discover_from_runtimes(
            db,
            include_vllm=(clean_rt == "vllm"),
            register_new=False,
            target_runtime_model=(clean_rt, clean_model),
        )
        matched = next(
            (
                item
                for item in resp.items
                if item.runtime == clean_rt and item.runtime_model_id == clean_model
            ),
            None,
        )
        if matched is None:
            raise ModelNotFoundError(
                f"Model '{clean_model}' was not detected in reachable runtime '{clean_rt}'"
            )
        if display_name and display_name.strip():
            row = await self.get_model(db, matched.model_id)
            row.name = display_name.strip()
            await db.flush()
            matched = matched.model_copy(update={"name": row.name})
        return matched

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
                ModelRecordORM.download_status == "downloaded",
                ModelRecordORM.validation_status == "validated",
                ModelRecordORM.availability_status == "available",
                ModelRecordORM.runtime_available.is_(True),
                ModelRecordORM.health_status == "healthy",
                ModelRecordORM.status != "disabled",
                ModelRecordORM.endpoint != "",
                ModelRecordORM.max_concurrency >= 1,
            )
            rows = list((await db.scalars(stmt)).all())
            return [r for r in rows if is_model_governance_routable(r)]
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
            model_family=payload.model_family,
            revision=payload.revision,
            source_url=payload.source_url,
            license=payload.license,
            parameter_count=payload.parameter_count,
            precision=payload.precision,
            engine_version=payload.engine_version,
            minimum_vram_gb=payload.minimum_vram_gb,
            supported_profiles=list(payload.supported_profiles),
            maximum_resolution=payload.maximum_resolution,
            maximum_video_duration_sec=payload.maximum_video_duration_sec,
            download_status=payload.download_status,
            validation_status=payload.validation_status,
            availability_status=payload.availability_status,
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
        if "context_window" in data:
            row.context_window = data["context_window"]

        for field in (
            "name",
            "description",
            "capabilities",
            "estimated_vram_gb",
            "quantization",
            "residency_policy",
            "priority",
            "max_concurrency",
            "enabled",
            "inference_config",
            "model_family",
            "revision",
            "source_url",
            "license",
            "parameter_count",
            "precision",
            "engine_version",
            "minimum_vram_gb",
            "supported_profiles",
            "maximum_resolution",
            "maximum_video_duration_sec",
            "download_status",
            "validation_status",
            "availability_status",
        ):
            if field in data and data[field] is not None:
                setattr(row, field, data[field])

        if "endpoint" in data and data["endpoint"] is not None:
            row.endpoint = data["endpoint"].strip()

        if "enabled" in data:
            if not row.enabled:
                row.status = "disabled"
            elif is_model_governance_routable(row):
                row.status = "available"
            else:
                row.status = "configured"
        if row.availability_status == "disabled":
            row.status = "disabled"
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
        row.availability_status = "disabled"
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
            if not self.adapter_manager.supports_runtime(row.runtime):
                endpoint_probes[key] = RuntimeHealth(
                    runtime=row.runtime,
                    endpoint=row.endpoint,
                    healthy=False,
                    status="unavailable",
                    source="unavailable",
                    latency_ms={"value": None, "unit": "ms", "source": "unavailable"},
                    detail=f"No active adapter registered for runtime '{row.runtime}'",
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
                row.status = (
                    "disabled"
                    if (not row.enabled or row.availability_status == "disabled")
                    else "unavailable"
                )
                continue

            in_runtime = row.runtime_model_id in probe.available_models
            in_memory = row.runtime_model_id in probe.active_models
            row.runtime_available = in_runtime
            row.is_active = in_memory
            row.health_status = "healthy" if in_runtime else "unavailable"
            if not row.enabled or row.availability_status == "disabled":
                row.status = "disabled"
            elif in_runtime:
                governance_approved = (
                    row.download_status == "downloaded"
                    and row.validation_status == "validated"
                    and row.availability_status == "available"
                )
                row.status = "available" if governance_approved else "configured"
            else:
                row.status = "unavailable"

            # Sync runtime metadata when available (Ollama /api/show, vLLM /v1/models).
            # Never auto-promote download_status, validation_status, or availability_status.
            if in_runtime and row.runtime in ("ollama", "vllm"):
                try:
                    adapter = self.adapter_manager.get_adapter(row.runtime, row.endpoint)
                    info = await adapter.get_model_info(row.runtime_model_id)
                    if info.context_window and row.context_window is not None:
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
        raw_caps = list(row.capabilities or [])
        flags = ModelCapabilities.from_list(raw_caps)
        lowered_caps = {str(c).strip().lower() for c in raw_caps if c}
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
            c
            for c in required_capabilities
            if not (
                cap_map[c.strip().lower()]
                if c.strip().lower() in cap_map
                else c.strip().lower() in lowered_caps
            )
        ]

        if missing_mods or missing_caps:
            raise CapabilityMismatchError(
                f"Model '{row.id}' lacks required capabilities={missing_caps} "
                f"or input modalities={missing_mods}",
                missing_capabilities=missing_caps,
                missing_modalities=missing_mods,
            )

    def evaluate_eligibility(
        self,
        row: ModelRecordORM,
        *,
        required_capabilities: list[str] | None = None,
        required_input_modalities: list[str] | None = None,
        required_output_modalities: list[str] | None = None,
        max_tokens: int | None = None,
        usage_mode: str | None = None,
    ) -> tuple[bool, list[str]]:
        """Verify governance, runtime, config, mode, resource, and capability eligibility."""
        reasons: list[str] = []

        if not row.enabled or row.status == "disabled":
            reasons.append("model is disabled")
        if row.download_status != "downloaded":
            reasons.append(f"download_status={row.download_status!r} != 'downloaded'")
        if row.validation_status != "validated":
            reasons.append(f"validation_status={row.validation_status!r} != 'validated'")
        if row.availability_status != "available":
            reasons.append(f"availability_status={row.availability_status!r} != 'available'")
        if not row.runtime_available or row.health_status != "healthy":
            reasons.append(
                f"runtime_available={row.runtime_available}, health_status={row.health_status!r}"
            )

        if not self.adapter_manager.supports_runtime(row.runtime):
            reasons.append(f"unsupported runtime {row.runtime!r} in active adapter manager")
        if not (row.endpoint or "").strip():
            reasons.append("missing runtime endpoint")
        if not (row.runtime_model_id or "").strip():
            reasons.append("missing runtime_model_id")

        try:
            ModelModalities.model_validate(row.modalities)
        except Exception as exc:
            reasons.append(f"invalid modalities config: {exc}")

        cfg = dict(row.inference_config or {})
        if bool(cfg.get("execution_restricted", False)) or bool(cfg.get("restricted_reason")):
            reasons.append(str(cfg.get("restricted_reason") or "execution_restricted"))

        model_mode, mode_ok = get_model_usage_mode(row)
        if not mode_ok:
            reasons.append(f"invalid execution usage_mode configuration ({model_mode!r})")
        elif usage_mode in ("auto", "manual") and model_mode != "both" and model_mode != usage_mode:
            reasons.append(
                f"model usage_mode={model_mode!r} does not permit {usage_mode!r} execution"
            )

        try:
            gpu = GPUAssignment.model_validate(row.gpu_assignment)
        except Exception as exc:
            reasons.append(f"invalid gpu_assignment: {exc}")
            gpu = None

        if gpu is not None:
            gpu_budget = gpu.max_vram_gb * gpu.tensor_parallel_size
            if row.estimated_vram_gb > gpu_budget:
                reasons.append(
                    f"estimated_vram_gb={row.estimated_vram_gb} exceeds GPU budget={gpu_budget}"
                )
            if row.minimum_vram_gb is not None and row.minimum_vram_gb > gpu_budget:
                reasons.append(
                    f"minimum_vram_gb={row.minimum_vram_gb} exceeds GPU budget={gpu_budget}"
                )
            if self.settings.environment in ("development", "test"):
                if row.estimated_vram_gb > self.settings.local_gpu_max_vram_gb:
                    reasons.append(
                        f"estimated_vram_gb={row.estimated_vram_gb} exceeds "
                        f"local_gpu_max_vram_gb={self.settings.local_gpu_max_vram_gb}"
                    )
                if gpu.tensor_parallel_size != 1:
                    reasons.append("multi-GPU tensor parallelism disallowed in dev/test")
                if row.runtime_model_id.strip() == "gemma4:12b":
                    reasons.append("gemma4:12b is excluded from local dev residency")
            elif self.settings.environment == "production":
                if (row.estimated_vram_gb / gpu.tensor_parallel_size) > 141.0:
                    reasons.append("per-GPU VRAM requirement exceeds 141.0 GB H200 limit")
                if gpu.tensor_parallel_size > 1 and not gpu.nvlink_required:
                    reasons.append("TP>1 requires nvlink_required=True")

        if row.max_concurrency < 1:
            reasons.append(f"invalid max_concurrency={row.max_concurrency}")

        if (
            max_tokens is not None
            and row.context_window is not None
            and max_tokens > row.context_window
        ):
            reasons.append(
                f"max_tokens={max_tokens} exceeds context_window={row.context_window}"
            )

        if required_output_modalities:
            out_mods = {
                m.strip().lower() for m in (row.modalities or {}).get("output", []) if m
            }
            missing_out = [
                m for m in required_output_modalities if m.strip().lower() not in out_mods
            ]
            if missing_out:
                reasons.append(f"missing output modalities={missing_out}")

        if required_capabilities is not None or required_input_modalities is not None:
            try:
                self.validate_capabilities(
                    row,
                    required_capabilities=required_capabilities or [],
                    required_input_modalities=required_input_modalities or [],
                )
            except CapabilityMismatchError as exc:
                reasons.append(str(exc))

        return len(reasons) == 0, reasons

    async def assert_execution_eligible(
        self,
        db: AsyncSession,
        model_id: str,
        *,
        required_capabilities: list[str] | None = None,
        required_input_modalities: list[str] | None = None,
        required_output_modalities: list[str] | None = None,
        max_tokens: int | None = None,
        usage_mode: str | None = None,
    ) -> ModelRecordORM:
        """Re-verify fresh DB governance, runtime, capabilities, and resources right before run."""
        row = await db.get(ModelRecordORM, model_id, populate_existing=True)
        if not row:
            raise ModelNotFoundError(f"Model '{model_id}' is not registered")

        if not row.enabled or row.status == "disabled" or row.availability_status == "disabled":
            raise ModelDisabledError(
                f"Model '{row.id}' is disabled or unavailable for execution "
                f"(enabled={row.enabled}, status={row.status}, "
                f"availability_status={row.availability_status})"
            )

        base_eligible, base_reasons = self.evaluate_eligibility(
            row,
            required_capabilities=None,
            required_input_modalities=None,
            required_output_modalities=None,
            max_tokens=None,
            usage_mode=usage_mode,
        )
        if not base_eligible:
            raise RuntimeUnavailableError(
                f"Model '{row.id}' is not eligible for execution: {'; '.join(base_reasons)}"
            )

        self.validate_capabilities(
            row,
            required_capabilities=required_capabilities or [],
            required_input_modalities=required_input_modalities or [],
        )
        if (
            max_tokens is not None
            and row.context_window is not None
            and max_tokens > row.context_window
        ):
            raise InvalidInferenceRequestError(
                f"max_tokens={max_tokens} exceeds model '{row.id}' "
                f"context_window={row.context_window}"
            )

        if required_output_modalities:
            output_mods = {
                m.strip().lower() for m in (row.modalities or {}).get("output", []) if m
            }
            missing_output_mods = [
                m for m in required_output_modalities if m.strip().lower() not in output_mods
            ]
            if missing_output_mods:
                raise CapabilityMismatchError(
                    f"Model '{row.id}' lacks required output modalities={missing_output_mods}",
                    missing_capabilities=[],
                    missing_modalities=missing_output_mods,
                )

        eligible, reasons = self.evaluate_eligibility(
            row,
            required_capabilities=required_capabilities,
            required_input_modalities=required_input_modalities,
            required_output_modalities=required_output_modalities,
            max_tokens=max_tokens,
            usage_mode=usage_mode,
        )
        if not eligible:
            raise RuntimeUnavailableError(
                f"Model '{row.id}' is not eligible for execution: {'; '.join(reasons)}"
            )
        return row

    async def resolve_model(
        self,
        db: AsyncSession,
        *,
        requested_model: str,
        required_capabilities: list[str],
        required_input_modalities: list[str],
        max_tokens: int | None = None,
    ) -> ModelRecordORM:
        if requested_model.strip().lower() == "nira-auto":
            candidates = await self.list_models(db, routable_only=True)
            for candidate in candidates:
                eligible, _ = self.evaluate_eligibility(
                    candidate,
                    required_capabilities=required_capabilities,
                    required_input_modalities=required_input_modalities,
                    max_tokens=max_tokens,
                    usage_mode="auto",
                )
                if eligible:
                    return candidate
            raise RuntimeUnavailableError(
                "No downloaded, validated, healthy, enabled model satisfies required capabilities "
                f"{required_capabilities} and modalities {required_input_modalities}"
            )

        row = await self.get_model(db, requested_model)
        if not row.enabled or row.status == "disabled" or row.availability_status == "disabled":
            raise ModelDisabledError(f"Model '{row.id}' is disabled in Model Registry")

        # Only probe runtime if governance prerequisites (downloaded/validated/available) pass
        if (
            row.download_status == "downloaded"
            and row.validation_status == "validated"
            and row.availability_status == "available"
            and (not row.runtime_available or row.health_status != "healthy")
            and self.adapter_manager.supports_runtime(row.runtime)
            and bool((row.endpoint or "").strip())
        ):
            await self.check_health(db)

        return await self.assert_execution_eligible(
            db,
            row.id,
            required_capabilities=required_capabilities,
            required_input_modalities=required_input_modalities,
            max_tokens=max_tokens,
            usage_mode="manual",
        )
