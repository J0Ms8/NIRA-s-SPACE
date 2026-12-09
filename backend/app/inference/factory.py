from collections.abc import Callable

from app.inference.base import InferenceAdapter
from app.inference.errors import InferenceError
from app.inference.media.audio_adapter import QwenASRAdapter, QwenTTSAdapter
from app.inference.media.diffusers_adapter import DiffusersAdapter
from app.inference.media.wan_adapter import WanVideoAdapter
from app.inference.ollama_adapter import OllamaAdapter
from app.inference.rerank_adapter import RerankAdapter
from app.inference.tei_adapter import TEIAdapter
from app.inference.vllm_adapter import VLLMAdapter

AdapterFactoryFn = Callable[[str], InferenceAdapter]


class AdapterManager:
    """Manages reusable InferenceAdapter instances keyed by (runtime, endpoint)."""

    def __init__(
        self,
        *,
        vllm_api_key: str | None = None,
        vllm_timeout_seconds: float = 120.0,
        media_timeout_seconds: float = 300.0,
    ) -> None:
        self._vllm_api_key = vllm_api_key
        self._vllm_timeout_seconds = vllm_timeout_seconds
        self._media_timeout_seconds = media_timeout_seconds
        self._factories: dict[str, AdapterFactoryFn] = {
            "ollama": lambda endpoint: OllamaAdapter(endpoint=endpoint),
            "vllm": lambda endpoint: VLLMAdapter(
                endpoint=endpoint,
                api_key=self._vllm_api_key,
                default_timeout=self._vllm_timeout_seconds,
            ),
            "tei": lambda endpoint: TEIAdapter(
                endpoint=endpoint,
                expected_dimensions=1024,
            ),
            "sentence-transformers": lambda endpoint: RerankAdapter(
                endpoint=endpoint,
            ),
            "diffusers": lambda endpoint: DiffusersAdapter(
                endpoint=endpoint,
                default_timeout=self._media_timeout_seconds,
            ),
            "wan2.2-pytorch": lambda endpoint: WanVideoAdapter(
                endpoint=endpoint,
                default_timeout=self._media_timeout_seconds,
            ),
            "qwen-asr": lambda endpoint: QwenASRAdapter(
                endpoint=endpoint,
                api_key=self._vllm_api_key,
                default_timeout=self._media_timeout_seconds,
            ),
            "qwen-tts": lambda endpoint: QwenTTSAdapter(
                endpoint=endpoint,
                default_timeout=self._media_timeout_seconds,
            ),
        }
        self._instances: dict[tuple[str, str], InferenceAdapter] = {}

    def register(self, runtime: str, factory_fn: AdapterFactoryFn) -> None:
        self._factories[runtime.strip().lower()] = factory_fn

    def supports_runtime(self, runtime: str) -> bool:
        return runtime.strip().lower() in self._factories

    def get_adapter(self, runtime: str, endpoint: str) -> InferenceAdapter:
        key_runtime = runtime.strip().lower()
        key_endpoint = endpoint.strip().rstrip("/")
        cache_key = (key_runtime, key_endpoint)
        if cache_key not in self._instances:
            factory = self._factories.get(key_runtime)
            if factory is None:
                raise InferenceError(f"Unsupported inference runtime: {runtime!r}")
            self._instances[cache_key] = factory(key_endpoint)
        return self._instances[cache_key]

    async def close_all(self) -> None:
        for adapter in self._instances.values():
            await adapter.close()
        self._instances.clear()
