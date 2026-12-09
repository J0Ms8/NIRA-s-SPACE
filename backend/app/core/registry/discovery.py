import logging
import re
from dataclasses import dataclass, field
from typing import Literal

from app.config.model_profiles import ModelModalities
from app.config.settings import Settings
from app.core.registry.onboarding import (
    DetectedModelArtifact,
    ModelDiscoveryProvider,
    ModelManifestSpec,
)
from app.inference.base import InferenceAdapter
from app.inference.factory import AdapterManager
from app.inference.ollama_adapter import OllamaAdapter
from app.inference.schemas import ModelInfo
from app.inference.vllm_adapter import VLLMAdapter

logger = logging.getLogger("nira.registry.discovery")

_EMBEDDING_MARKERS = (
    "embed",
    "bge-",
    "bge:",
    "nomic-embed",
    "mxbai-embed",
    "paraphrase-multilingual",
    "snowflake-arctic-embed",
    "all-minilm",
    "e5-",
)

_VISION_MARKERS = (
    "llava",
    "bakllava",
    "moondream",
    "minicpm-v",
    "vision",
    "-vl",
    "qwen2-vl",
    "qwen2.5vl",
    "qwen3-vl",
    "llama3.2-vision",
    "granite3.2-vision",
    "pixtral",
    "internvl",
)

_REASONING_MARKERS = (
    "deepseek-r1",
    "qwq",
    "reasoning",
    "thinking",
)

_CODE_MARKERS = (
    "coder",
    "codellama",
    "starcoder",
    "codegemma",
)


def normalize_model_slug(runtime_model_id: str) -> str:
    """Convert a runtime model tag/path into a safe lowercase registry ID slug."""
    slug = re.sub(r"[^a-z0-9-]+", "-", runtime_model_id.strip().lower()).strip("-")
    slug = re.sub(r"-{2,}", "-", slug)
    if len(slug) < 2:
        slug = f"model-{slug}" if slug else "discovered-model"
    if len(slug) > 128:
        slug = slug[:128].rstrip("-")
    return slug


def infer_modalities_and_capabilities(info: ModelInfo) -> tuple[ModelModalities, list[str]]:
    """Infer NIRA modalities and capability tags from runtime ModelInfo + name hints."""
    lowered = info.runtime_model_id.strip().lower()
    family = (info.family or "").strip().lower()
    combined = f"{lowered} {family}"

    is_embedding = info.capabilities.embeddings or any(
        marker in combined for marker in _EMBEDDING_MARKERS
    )
    if is_embedding:
        return ModelModalities(input=["text"], output=["embedding"]), ["embedding"]

    is_vision = info.capabilities.vision or any(
        marker in combined for marker in _VISION_MARKERS
    )
    caps: list[str] = ["text", "chat", "streaming"]
    if is_vision:
        caps.append("vision")
        modalities = ModelModalities(input=["text", "image"], output=["text"])
    else:
        modalities = ModelModalities(input=["text"], output=["text"])

    if info.capabilities.tool_calling:
        caps.append("tool_calling")
    if info.capabilities.reasoning or any(marker in combined for marker in _REASONING_MARKERS):
        caps.append("reasoning")
    if info.capabilities.code or any(marker in combined for marker in _CODE_MARKERS):
        caps.append("code")

    deduped = list(dict.fromkeys(caps))
    return modalities, deduped


@dataclass
class DiscoveredRuntimeModel:
    runtime: Literal["ollama", "vllm"]
    endpoint: str
    runtime_model_id: str
    modalities: ModelModalities
    capabilities: list[str]
    size_bytes: int | None
    estimated_size_gb: float
    estimated_vram_gb: float
    quantization: str
    context_window: int | None
    family: str | None
    parameter_size: str | None
    loaded_in_memory: bool
    artifact: DetectedModelArtifact
    declared_capabilities: list[str] = field(default_factory=list)
    inferred_capabilities: list[str] = field(default_factory=list)


@dataclass
class RuntimeDiscoveryResult:
    runtime_reachable: bool = False
    models: list[DiscoveredRuntimeModel] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    runtime_statuses: list[dict[str, object]] = field(default_factory=list)


class RuntimeModelDiscoveryProvider(ModelDiscoveryProvider):
    """Concrete ModelDiscoveryProvider querying reachable Ollama (and optional vLLM) runtimes."""

    def __init__(
        self,
        settings: Settings,
        *,
        adapter_manager: AdapterManager | None = None,
        include_vllm: bool = False,
    ) -> None:
        self.settings = settings
        self.adapter_manager = adapter_manager
        self.include_vllm = include_vllm

    def _configured_targets(
        self, *, include_vllm: bool
    ) -> list[tuple[Literal["ollama", "vllm"], str]]:
        targets: list[tuple[Literal["ollama", "vllm"], str]] = []
        seen: set[tuple[str, str]] = set()

        ollama_url = (self.settings.ollama_base_url or "").strip().rstrip("/")
        if ollama_url:
            targets.append(("ollama", ollama_url))
            seen.add(("ollama", ollama_url))

        if include_vllm:
            for raw in (
                self.settings.vllm_prime_endpoint,
                self.settings.vllm_code_endpoint,
                self.settings.vllm_vision_endpoint,
            ):
                ep = (raw or "").strip().rstrip("/")
                if ep and ("vllm", ep) not in seen:
                    targets.append(("vllm", ep))
                    seen.add(("vllm", ep))
        return targets

    def _acquire_adapter(
        self, runtime: Literal["ollama", "vllm"], endpoint: str
    ) -> tuple[InferenceAdapter, bool]:
        if self.adapter_manager is not None and self.adapter_manager.supports_runtime(runtime):
            return self.adapter_manager.get_adapter(runtime, endpoint), False
        if runtime == "ollama":
            return OllamaAdapter(endpoint=endpoint), True
        return (
            VLLMAdapter(
                endpoint=endpoint,
                api_key=self.settings.vllm_api_key,
                default_timeout=self.settings.vllm_timeout_seconds,
            ),
            True,
        )

    async def discover_runtime_models(
        self, *, include_vllm: bool | None = None
    ) -> RuntimeDiscoveryResult:
        use_vllm = self.include_vllm if include_vllm is None else include_vllm
        targets = self._configured_targets(include_vllm=use_vllm)
        result = RuntimeDiscoveryResult()

        runtime_counters: dict[str, dict[str, object]] = {
            "ollama": {
                "runtime": "ollama",
                "configured_targets": 0,
                "reachable": False,
                "discovered_count": 0,
                "detail": "not configured",
            },
            "vllm": {
                "runtime": "vllm",
                "configured_targets": 0,
                "reachable": False,
                "discovered_count": 0,
                "detail": "disabled (include_vllm=false)" if not use_vllm else "not configured",
            },
        }

        for runtime, endpoint in targets:
            stat = runtime_counters[runtime]
            stat["configured_targets"] = int(stat["configured_targets"]) + 1
            adapter, owns_adapter = self._acquire_adapter(runtime, endpoint)
            try:
                listed = await adapter.list_models()
                result.runtime_reachable = True
                stat["reachable"] = True
                count_for_target = 0
                for item in listed:
                    model_id = (item.runtime_model_id or "").strip()
                    if not model_id:
                        continue
                    enriched = item
                    if runtime == "ollama":
                        try:
                            detailed = await adapter.get_model_info(model_id)
                            enriched = detailed.model_copy(
                                update={
                                    "size_bytes": detailed.size_bytes or item.size_bytes,
                                    "loaded_in_memory": (
                                        detailed.loaded_in_memory or item.loaded_in_memory
                                    ),
                                }
                            )
                        except Exception as exc:
                            logger.debug(
                                "Ollama /api/show enrichment skipped for %s: %s",
                                model_id,
                                exc,
                            )

                    modalities, capabilities = infer_modalities_and_capabilities(enriched)
                    declared_caps = [
                        k
                        for k, v in (
                            ("chat", enriched.capabilities.chat),
                            ("streaming", enriched.capabilities.streaming),
                            ("tool_calling", enriched.capabilities.tool_calling),
                            ("vision", enriched.capabilities.vision),
                            ("embeddings", enriched.capabilities.embeddings),
                            ("reranking", enriched.capabilities.reranking),
                            ("reasoning", enriched.capabilities.reasoning),
                            ("code", enriched.capabilities.code),
                        )
                        if v
                    ]
                    inferred_caps = [c for c in capabilities if c not in declared_caps]
                    size_gb = (
                        round(max(enriched.size_bytes / (1024**3), 0.01), 2)
                        if enriched.size_bytes and enriched.size_bytes > 0
                        else 1.0
                    )
                    vram_gb = round(max(size_gb * 1.25, 0.5), 2)
                    quantization = (enriched.quantization or "").strip() or "unknown"
                    source_kind: Literal["ollama_manifest", "custom"] = (
                        "ollama_manifest" if runtime == "ollama" else "custom"
                    )
                    artifact = DetectedModelArtifact(
                        model_name=model_id,
                        source_path=f"{runtime}://{model_id}",
                        source_kind=source_kind,
                        architecture=enriched.family,
                        parameter_count=enriched.parameter_size,
                        quantization=quantization if quantization != "unknown" else None,
                        artifact_size_gb=size_gb,
                        detected_modalities=modalities,
                        manifest_present=False,
                    )
                    result.models.append(
                        DiscoveredRuntimeModel(
                            runtime=runtime,
                            endpoint=endpoint,
                            runtime_model_id=model_id,
                            modalities=modalities,
                            capabilities=capabilities,
                            size_bytes=enriched.size_bytes,
                            estimated_size_gb=size_gb,
                            estimated_vram_gb=vram_gb,
                            quantization=quantization,
                            context_window=enriched.context_window,
                            family=enriched.family,
                            parameter_size=enriched.parameter_size,
                            loaded_in_memory=bool(enriched.loaded_in_memory),
                            artifact=artifact,
                            declared_capabilities=declared_caps,
                            inferred_capabilities=inferred_caps,
                        )
                    )
                    count_for_target += 1
                stat["discovered_count"] = int(stat["discovered_count"]) + count_for_target
                stat["detail"] = f"ok ({stat['discovered_count']} models)"
            except Exception as exc:
                # Never expose raw internal URLs or stack traces in API-visible discovery errors
                logger.warning("Runtime discovery failed for %s: %s", runtime, exc)
                msg = f"{runtime} runtime unreachable ({type(exc).__name__})"
                result.errors.append(msg)
                stat["detail"] = msg
            finally:
                if owns_adapter:
                    await adapter.close()

        result.runtime_statuses = [runtime_counters["ollama"], runtime_counters["vllm"]]
        return result

    async def detect_installed_models(self) -> list[DetectedModelArtifact]:
        """Scan configured runtimes and return discovered model artifacts."""
        discovery = await self.discover_runtime_models()
        return [item.artifact for item in discovery.models]

    async def read_manifest(self, artifact: DetectedModelArtifact) -> ModelManifestSpec | None:
        """Runtime discovery inspects live tags without external manifest files."""
        if not artifact.manifest_present:
            return None
        return None
