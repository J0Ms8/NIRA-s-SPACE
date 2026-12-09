import base64
import time
from collections.abc import AsyncIterator
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

import httpx

from app.inference.base import InferenceAdapter
from app.inference.errors import (
    InferenceTimeoutError,
    InvalidInferenceRequestError,
    ModelNotFoundInRuntimeError,
    RuntimeUnavailableError,
)
from app.inference.schemas import (
    AdapterCapabilities,
    GenerationRequest,
    GenerationResponse,
    ModelCapabilities,
    ModelInfo,
    RuntimeHealth,
    StreamChunk,
)
from app.observability.schemas import MetricValue

if TYPE_CHECKING:
    from app.inference.media.audio_adapter import (
        AudioSpeechResult,
        AudioTranscriptionResult,
        QwenASRAdapter,
        QwenTTSAdapter,
    )
    from app.inference.media.diffusers_adapter import DiffusersAdapter, ImageGenerationResult
    from app.inference.media.wan_adapter import VideoGenerationResult, WanVideoAdapter


def validate_media_endpoint_url(endpoint: str, runtime: str) -> str:
    """Validate and normalize a media/audio HTTP worker base URL."""
    clean = (endpoint or "").strip().rstrip("/")
    parsed = urlparse(clean)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"Invalid {runtime} endpoint URL: {endpoint!r}")
    if clean.endswith("/v1"):
        clean = clean[:-3]
    return clean


def decode_base64_payload(raw_b64: str) -> bytes:
    """Decode base64 string, stripping optional data-URI prefix."""
    cleaned = (raw_b64 or "").strip()
    if cleaned.startswith("data:") and "," in cleaned:
        cleaned = cleaned.split(",", 1)[1]
    return base64.b64decode(cleaned)


class BaseHTTPMediaAdapter(InferenceAdapter):
    """Shared HTTP-only InferenceAdapter base for isolated GPU media/audio workers."""

    runtime: str = "media"

    def __init__(
        self,
        endpoint: str,
        *,
        api_key: str | None = None,
        connect_timeout: float = 5.0,
        default_timeout: float = 300.0,
        default_model_id: str | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.endpoint = validate_media_endpoint_url(endpoint, self.runtime)
        self.default_timeout = default_timeout
        self.default_model_id = (
            default_model_id.strip()
            if default_model_id and default_model_id.strip()
            else None
        )
        self._owns_client = client is None
        headers: dict[str, str] = {}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        self._client = client or httpx.AsyncClient(
            base_url=self.endpoint,
            headers=headers,
            timeout=httpx.Timeout(timeout=default_timeout, connect=connect_timeout),
            limits=httpx.Limits(max_connections=32, max_keepalive_connections=16),
        )

    def get_capabilities(self) -> AdapterCapabilities:
        return AdapterCapabilities(
            runtime=self.runtime,
            supports_streaming=False,
            supports_tool_calling=False,
            supports_vision=False,
            supports_embeddings=False,
            supports_continuous_batching=False,
            supports_tensor_parallelism=False,
            supports_kv_cache_metrics=False,
            supports_keep_alive=False,
        )

    def _default_model_capabilities(self) -> ModelCapabilities:
        return ModelCapabilities(chat=False, generate=True, streaming=False)

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    def _raise_for_http_error(self, resp: httpx.Response, model_name: str | None = None) -> None:
        detail = resp.text[:300].strip()
        if resp.status_code in (401, 403):
            raise RuntimeUnavailableError(
                f"{self.runtime} authentication failed (HTTP {resp.status_code})"
            )
        if resp.status_code == 404:
            raise ModelNotFoundInRuntimeError(
                f"{self.runtime} resource/model {model_name or ''} not found: {detail}".strip()
            )
        if resp.status_code >= 500:
            raise RuntimeUnavailableError(
                f"{self.runtime} HTTP {resp.status_code}: {detail}"
            )
        if resp.status_code >= 400:
            raise InvalidInferenceRequestError(
                f"{self.runtime} rejected request HTTP {resp.status_code}: {detail}"
            )

    @staticmethod
    def _extract_models_from_health_payload(payload: Any) -> list[str]:
        if not isinstance(payload, dict):
            return []
        found: list[str] = []
        raw_list = payload.get("models")
        if isinstance(raw_list, list):
            for item in raw_list:
                if isinstance(item, str) and item.strip():
                    found.append(item.strip())
                elif isinstance(item, dict) and isinstance(item.get("id"), str):
                    found.append(item["id"].strip())
        for key in ("model", "model_id", "runtime_model_id"):
            val = payload.get(key)
            if isinstance(val, str) and val.strip() and val.strip() not in found:
                found.append(val.strip())
        return found

    async def _fetch_openai_models(self) -> list[dict[str, Any]]:
        resp = await self._client.get("/v1/models", timeout=5.0)
        if resp.status_code >= 400:
            self._raise_for_http_error(resp)
        data = resp.json()
        if isinstance(data, dict) and isinstance(data.get("data"), list):
            return [item for item in data["data"] if isinstance(item, dict)]
        return []

    async def health_check(self) -> RuntimeHealth:
        start = time.perf_counter()
        try:
            resp = await self._client.get("/health", timeout=3.0)
            elapsed = round((time.perf_counter() - start) * 1000, 2)
            if resp.status_code >= 400:
                return RuntimeHealth(
                    runtime=self.runtime,
                    endpoint=self.endpoint,
                    healthy=False,
                    status="unavailable",
                    source="measured",
                    latency_ms=MetricValue[float](value=elapsed, unit="ms", source="measured"),
                    detail=f"{self.runtime} /health returned HTTP {resp.status_code}",
                )
            available: list[str] = []
            try:
                available = self._extract_models_from_health_payload(resp.json())
            except ValueError:
                available = []

            if not available:
                try:
                    raw_models = await self._fetch_openai_models()
                    available = [
                        str(m.get("id", "")).strip()
                        for m in raw_models
                        if m.get("id")
                    ]
                except Exception:
                    available = []

            if not available and self.default_model_id:
                available = [self.default_model_id]

            return RuntimeHealth(
                runtime=self.runtime,
                endpoint=self.endpoint,
                healthy=True,
                status="healthy" if available else "degraded",
                source="measured",
                latency_ms=MetricValue[float](value=elapsed, unit="ms", source="measured"),
                available_models=available,
                active_models=available,
                detail=f"{self.runtime} reachable ({len(available)} served models)",
            )
        except Exception as exc:
            elapsed = round((time.perf_counter() - start) * 1000, 2)
            return RuntimeHealth(
                runtime=self.runtime,
                endpoint=self.endpoint,
                healthy=False,
                status="unavailable",
                source="unavailable",
                latency_ms=MetricValue[float](value=elapsed, unit="ms", source="measured"),
                detail=f"{self.runtime} unreachable: {exc}",
            )

    async def list_models(self) -> list[ModelInfo]:
        raw_items: list[dict[str, Any]] = []
        try:
            resp = await self._client.get("/v1/models", timeout=5.0)
            if resp.status_code == 404:
                health_resp = await self._client.get("/health", timeout=5.0)
                if health_resp.status_code >= 400:
                    self._raise_for_http_error(health_resp)
                names = self._extract_models_from_health_payload(health_resp.json())
                raw_items = [{"id": name} for name in names]
            elif resp.status_code >= 400:
                self._raise_for_http_error(resp)
            else:
                data = resp.json()
                if isinstance(data, dict) and isinstance(data.get("data"), list):
                    raw_items = [m for m in data["data"] if isinstance(m, dict)]
        except httpx.TimeoutException as exc:
            raise InferenceTimeoutError(f"{self.runtime} model listing timed out: {exc}") from exc
        except httpx.RequestError as exc:
            raise RuntimeUnavailableError(f"{self.runtime} unreachable: {exc}") from exc

        results: list[ModelInfo] = []
        for item in raw_items:
            model_id = str(item.get("id", "")).strip()
            if not model_id:
                continue
            results.append(
                ModelInfo(
                    runtime_model_id=model_id,
                    runtime=self.runtime,
                    capabilities=self._default_model_capabilities(),
                    capabilities_source="estimated",
                    loaded_in_memory=True,
                    raw_metadata=item,
                )
            )
        return results

    async def get_model_info(self, model_name: str) -> ModelInfo:
        models = await self.list_models()
        for item in models:
            if item.runtime_model_id == model_name:
                return item
        raise ModelNotFoundInRuntimeError(
            f"Model '{model_name}' not served by {self.runtime} endpoint"
        )

    async def generate(self, request: GenerationRequest) -> GenerationResponse:
        raise NotImplementedError(
            f"{self.__class__.__name__} does not support text generation; use modality methods"
        )

    async def generate_stream(self, request: GenerationRequest) -> AsyncIterator[StreamChunk]:
        raise NotImplementedError(
            f"{self.__class__.__name__} does not support text streaming"
        )
        yield  # pragma: no cover

    async def chat(self, request: GenerationRequest) -> GenerationResponse:
        raise NotImplementedError(
            f"{self.__class__.__name__} does not support chat completions"
        )

    async def chat_stream(self, request: GenerationRequest) -> AsyncIterator[StreamChunk]:
        raise NotImplementedError(
            f"{self.__class__.__name__} does not support chat streaming"
        )
        yield  # pragma: no cover


def __getattr__(name: str) -> Any:
    if name in ("DiffusersAdapter", "ImageGenerationResult"):
        from app.inference.media import diffusers_adapter

        return getattr(diffusers_adapter, name)
    if name in ("WanVideoAdapter", "VideoGenerationResult"):
        from app.inference.media import wan_adapter

        return getattr(wan_adapter, name)
    if name in (
        "QwenASRAdapter",
        "QwenTTSAdapter",
        "AudioTranscriptionResult",
        "AudioSpeechResult",
    ):
        from app.inference.media import audio_adapter

        return getattr(audio_adapter, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "AudioSpeechResult",
    "AudioTranscriptionResult",
    "BaseHTTPMediaAdapter",
    "DiffusersAdapter",
    "ImageGenerationResult",
    "QwenASRAdapter",
    "QwenTTSAdapter",
    "VideoGenerationResult",
    "WanVideoAdapter",
    "decode_base64_payload",
    "validate_media_endpoint_url",
]
