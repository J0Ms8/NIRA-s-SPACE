import time
import uuid
from collections.abc import AsyncIterator
from typing import Any
from urllib.parse import urlparse

import httpx

from app.inference.base import InferenceAdapter
from app.inference.errors import (
    CapabilityMismatchError,
    InferenceTimeoutError,
    InvalidInferenceRequestError,
    ModelNotFoundInRuntimeError,
    RuntimeUnavailableError,
)
from app.inference.schemas import (
    AdapterCapabilities,
    EmbeddingData,
    EmbeddingRequest,
    EmbeddingResponse,
    GenerationRequest,
    GenerationResponse,
    ModelCapabilities,
    ModelInfo,
    RuntimeHealth,
    StreamChunk,
    TokenUsage,
)
from app.observability.schemas import MetricValue


def _validate_http_endpoint(endpoint: str, label: str) -> str:
    clean = endpoint.strip().rstrip("/")
    parsed = urlparse(clean)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"Invalid {label} endpoint URL: {endpoint!r}")
    return clean


class TEIAdapter(InferenceAdapter):
    """HTTP adapter for HuggingFace Text Embeddings Inference (TEI) embeddings runtime."""

    runtime = "tei"

    def __init__(
        self,
        endpoint: str,
        *,
        default_model: str = "Qwen/Qwen3-Embedding-0.6B",
        expected_dimensions: int | None = 1024,
        connect_timeout: float = 5.0,
        default_timeout: float = 60.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.endpoint = _validate_http_endpoint(endpoint, "TEI")
        self.default_model = default_model
        self.expected_dimensions = expected_dimensions
        self.default_timeout = default_timeout
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(
            base_url=self.endpoint,
            timeout=httpx.Timeout(timeout=default_timeout, connect=connect_timeout),
            limits=httpx.Limits(max_connections=64, max_keepalive_connections=32),
        )

    def get_capabilities(self) -> AdapterCapabilities:
        return AdapterCapabilities(
            runtime=self.runtime,
            supports_streaming=False,
            supports_tool_calling=False,
            supports_vision=False,
            supports_embeddings=True,
            supports_reranking=False,
            supports_continuous_batching=True,
            supports_tensor_parallelism=False,
            supports_kv_cache_metrics=False,
            supports_keep_alive=False,
        )

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    def _raise_for_http_error(self, resp: httpx.Response, model_name: str | None = None) -> None:
        if resp.status_code == 404:
            target = model_name or self.default_model
            raise ModelNotFoundInRuntimeError(
                f"TEI model or route not found ({target}): {resp.text[:300]}"
            )
        if resp.status_code in (400, 422):
            raise InvalidInferenceRequestError(
                f"TEI rejected request HTTP {resp.status_code}: {resp.text[:300]}"
            )
        if resp.status_code >= 500:
            raise RuntimeUnavailableError(
                f"TEI returned HTTP {resp.status_code}: {resp.text[:300]}"
            )
        if resp.status_code >= 400:
            raise InvalidInferenceRequestError(
                f"TEI error HTTP {resp.status_code}: {resp.text[:300]}"
            )

    async def get_info(self) -> dict[str, Any]:
        try:
            resp = await self._client.get("/info", timeout=3.0)
            if resp.status_code >= 400:
                self._raise_for_http_error(resp)
            data = resp.json()
            return data if isinstance(data, dict) else {}
        except httpx.TimeoutException as exc:
            raise InferenceTimeoutError(f"TEI /info timed out: {exc}") from exc
        except httpx.RequestError as exc:
            raise RuntimeUnavailableError(f"TEI unreachable: {exc}") from exc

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
                    detail=f"TEI /health returned HTTP {resp.status_code}",
                )

            model_id = self.default_model
            try:
                info = await self.get_info()
                if isinstance(info.get("model_id"), str) and info["model_id"].strip():
                    model_id = info["model_id"].strip()
            except Exception:
                pass

            return RuntimeHealth(
                runtime=self.runtime,
                endpoint=self.endpoint,
                healthy=True,
                status="healthy",
                source="measured",
                latency_ms=MetricValue[float](value=elapsed, unit="ms", source="measured"),
                available_models=[model_id],
                active_models=[model_id],
                detail=f"TEI reachable (model={model_id})",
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
                detail=f"TEI unreachable: {exc}",
            )

    async def list_models(self) -> list[ModelInfo]:
        info = await self.get_info()
        model_id = str(info.get("model_id") or self.default_model).strip()
        max_len = info.get("max_input_length")
        context_window = int(max_len) if isinstance(max_len, int) and max_len > 0 else None
        return [
            ModelInfo(
                runtime_model_id=model_id,
                runtime=self.runtime,
                quantization=str(info.get("model_dtype")) if info.get("model_dtype") else None,
                context_window=context_window,
                capabilities=ModelCapabilities(
                    chat=False,
                    generate=False,
                    streaming=False,
                    tool_calling=False,
                    vision=False,
                    embeddings=True,
                    reranking=False,
                ),
                capabilities_source="measured",
                loaded_in_memory=True,
                raw_metadata=info,
            )
        ]

    async def get_model_info(self, model_name: str) -> ModelInfo:
        models = await self.list_models()
        for item in models:
            if item.runtime_model_id == model_name:
                return item
        raise ModelNotFoundInRuntimeError(f"Model '{model_name}' not served by TEI endpoint")

    async def generate(self, request: GenerationRequest) -> GenerationResponse:
        raise CapabilityMismatchError(
            "TEI runtime only supports embeddings",
            missing_capabilities=["generate"],
        )

    async def generate_stream(self, request: GenerationRequest) -> AsyncIterator[StreamChunk]:
        raise CapabilityMismatchError(
            "TEI runtime only supports embeddings",
            missing_capabilities=["generate", "streaming"],
        )
        yield  # pragma: no cover

    async def chat(self, request: GenerationRequest) -> GenerationResponse:
        raise CapabilityMismatchError(
            "TEI runtime only supports embeddings",
            missing_capabilities=["chat"],
        )

    async def chat_stream(self, request: GenerationRequest) -> AsyncIterator[StreamChunk]:
        raise CapabilityMismatchError(
            "TEI runtime only supports embeddings",
            missing_capabilities=["chat", "streaming"],
        )
        yield  # pragma: no cover

    async def embed(self, request: EmbeddingRequest) -> EmbeddingResponse:
        inputs = request.inputs
        payload: dict[str, Any] = {
            "inputs": inputs if len(inputs) > 1 else inputs[0],
            "normalize": request.normalize,
            "truncate": True,
        }
        if request.dimensions is not None:
            payload["dimensions"] = request.dimensions
        if request.extra_options:
            for k, v in request.extra_options.items():
                payload.setdefault(k, v)

        start = time.perf_counter()
        try:
            resp = await self._client.post(
                "/embed", json=payload, timeout=request.timeout_seconds
            )
            elapsed = round((time.perf_counter() - start) * 1000, 2)
            if resp.status_code >= 400:
                self._raise_for_http_error(resp, model_name=request.model)
            raw_data = resp.json()
        except httpx.TimeoutException as exc:
            raise InferenceTimeoutError(f"TEI /embed timed out: {exc}") from exc
        except httpx.RequestError as exc:
            raise RuntimeUnavailableError(f"TEI unreachable: {exc}") from exc

        vectors: list[list[float]] = []
        usage = TokenUsage(source="unavailable")
        if isinstance(raw_data, list):
            if raw_data and isinstance(raw_data[0], (int, float)):
                vectors = [[float(v) for v in raw_data]]
            else:
                vectors = [[float(v) for v in vec] for vec in raw_data]
        elif isinstance(raw_data, dict) and isinstance(raw_data.get("data"), list):
            sorted_items = sorted(raw_data["data"], key=lambda item: int(item.get("index", 0)))
            vectors = [[float(v) for v in (item.get("embedding") or [])] for item in sorted_items]
            usage_raw = raw_data.get("usage")
            if isinstance(usage_raw, dict) and usage_raw.get("prompt_tokens") is not None:
                p = int(usage_raw["prompt_tokens"])
                t = int(usage_raw.get("total_tokens", p))
                usage = TokenUsage(prompt_tokens=p, total_tokens=t, source="measured")
        else:
            raise RuntimeUnavailableError("TEI /embed returned unexpected payload format")

        if len(vectors) != len(inputs):
            raise RuntimeUnavailableError(
                f"TEI /embed returned {len(vectors)} vectors for {len(inputs)} inputs"
            )

        expected_dim = (
            request.dimensions if request.dimensions is not None else self.expected_dimensions
        )
        if expected_dim is not None:
            for idx, vec in enumerate(vectors):
                if len(vec) != expected_dim:
                    raise InvalidInferenceRequestError(
                        f"TEI embedding dimension mismatch at index {idx}: "
                        f"expected {expected_dim}, got {len(vec)}"
                    )

        dims = len(vectors[0]) if vectors else expected_dim
        return EmbeddingResponse(
            id=f"tei-emb-{uuid.uuid4().hex[:12]}",
            model=request.model or self.default_model,
            runtime=self.runtime,
            data=[EmbeddingData(index=idx, embedding=vec) for idx, vec in enumerate(vectors)],
            dimensions=dims,
            usage=usage,
            latency_ms=MetricValue[float](value=elapsed, unit="ms", source="measured"),
            measurement_quality=usage.source,
        )
