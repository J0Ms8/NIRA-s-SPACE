import time
import uuid
from collections.abc import AsyncIterator
from typing import Any, Literal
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
    GenerationRequest,
    GenerationResponse,
    ModelCapabilities,
    ModelInfo,
    RerankRequest,
    RerankResponse,
    RerankResult,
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


class RerankAdapter(InferenceAdapter):
    """HTTP adapter for dedicated rerank-worker (TEI /rerank or CrossEncoder JSON API)."""

    runtime = "sentence-transformers"

    def __init__(
        self,
        endpoint: str,
        *,
        default_model: str = "BAAI/bge-reranker-v2-m3",
        api_style: Literal["auto", "tei", "cross_encoder"] = "auto",
        connect_timeout: float = 5.0,
        default_timeout: float = 60.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.endpoint = _validate_http_endpoint(endpoint, "Rerank")
        self.default_model = default_model
        self.api_style = api_style
        self.default_timeout = default_timeout
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(
            base_url=self.endpoint,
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
            supports_reranking=True,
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
                f"Rerank model or endpoint not found ({target}): {resp.text[:300]}"
            )
        if resp.status_code in (400, 422):
            raise InvalidInferenceRequestError(
                f"Rerank worker rejected request HTTP {resp.status_code}: {resp.text[:300]}"
            )
        if resp.status_code >= 500:
            raise RuntimeUnavailableError(
                f"Rerank worker returned HTTP {resp.status_code}: {resp.text[:300]}"
            )
        if resp.status_code >= 400:
            raise InvalidInferenceRequestError(
                f"Rerank worker error HTTP {resp.status_code}: {resp.text[:300]}"
            )

    async def _probe_model_metadata(self) -> tuple[str, dict[str, Any]]:
        try:
            info_resp = await self._client.get("/info", timeout=2.0)
            if info_resp.status_code == 200:
                info = info_resp.json()
                if isinstance(info, dict):
                    mid = str(info.get("model_id") or info.get("model") or self.default_model)
                    return mid.strip(), info
        except Exception:
            pass
        return self.default_model, {}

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
                    detail=f"Rerank /health returned HTTP {resp.status_code}",
                )

            available: list[str] = []
            try:
                body = resp.json()
                if isinstance(body, dict):
                    if isinstance(body.get("models"), list):
                        available = [str(m) for m in body["models"] if m]
                    elif isinstance(body.get("model_id"), str):
                        available = [body["model_id"]]
                    elif isinstance(body.get("model"), str):
                        available = [body["model"]]
            except Exception:
                pass

            if not available:
                model_id, _ = await self._probe_model_metadata()
                available = [model_id]

            return RuntimeHealth(
                runtime=self.runtime,
                endpoint=self.endpoint,
                healthy=True,
                status="healthy",
                source="measured",
                latency_ms=MetricValue[float](value=elapsed, unit="ms", source="measured"),
                available_models=available,
                active_models=available,
                detail=f"Rerank worker reachable ({', '.join(available)})",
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
                detail=f"Rerank worker unreachable: {exc}",
            )

    async def list_models(self) -> list[ModelInfo]:
        model_id, info = await self._probe_model_metadata()
        max_len = info.get("max_input_length")
        context_window = int(max_len) if isinstance(max_len, int) and max_len > 0 else None
        return [
            ModelInfo(
                runtime_model_id=model_id,
                runtime=self.runtime,
                context_window=context_window,
                capabilities=ModelCapabilities(
                    chat=False,
                    generate=False,
                    streaming=False,
                    tool_calling=False,
                    vision=False,
                    embeddings=False,
                    reranking=True,
                ),
                capabilities_source="measured" if info else "estimated",
                loaded_in_memory=True,
                raw_metadata=info,
            )
        ]

    async def get_model_info(self, model_name: str) -> ModelInfo:
        models = await self.list_models()
        for item in models:
            if item.runtime_model_id == model_name:
                return item
        raise ModelNotFoundInRuntimeError(
            f"Rerank model '{model_name}' not served by rerank worker"
        )

    async def generate(self, request: GenerationRequest) -> GenerationResponse:
        raise CapabilityMismatchError(
            "Rerank runtime only supports document reranking",
            missing_capabilities=["generate"],
        )

    async def generate_stream(self, request: GenerationRequest) -> AsyncIterator[StreamChunk]:
        raise CapabilityMismatchError(
            "Rerank runtime only supports document reranking",
            missing_capabilities=["generate", "streaming"],
        )
        yield  # pragma: no cover

    async def chat(self, request: GenerationRequest) -> GenerationResponse:
        raise CapabilityMismatchError(
            "Rerank runtime only supports document reranking",
            missing_capabilities=["chat"],
        )

    async def chat_stream(self, request: GenerationRequest) -> AsyncIterator[StreamChunk]:
        raise CapabilityMismatchError(
            "Rerank runtime only supports document reranking",
            missing_capabilities=["chat", "streaming"],
        )
        yield  # pragma: no cover

    def _build_payload(
        self, request: RerankRequest, style: Literal["tei", "cross_encoder"]
    ) -> dict[str, Any]:
        if style == "tei":
            payload: dict[str, Any] = {
                "query": request.query,
                "texts": request.documents,
                "return_text": request.return_documents,
                "truncate": True,
            }
        else:
            payload = {
                "model": request.model,
                "query": request.query,
                "documents": request.documents,
                "return_documents": request.return_documents,
            }
            if request.top_n is not None:
                payload["top_n"] = request.top_n
        if request.extra_options:
            for k, v in request.extra_options.items():
                payload.setdefault(k, v)
        return payload

    async def rerank(self, request: RerankRequest) -> RerankResponse:
        start = time.perf_counter()
        try:
            if self.api_style == "tei":
                resp = await self._client.post(
                    "/rerank",
                    json=self._build_payload(request, "tei"),
                    timeout=request.timeout_seconds,
                )
            elif self.api_style == "cross_encoder":
                resp = await self._client.post(
                    "/rerank",
                    json=self._build_payload(request, "cross_encoder"),
                    timeout=request.timeout_seconds,
                )
            else:
                resp = await self._client.post(
                    "/rerank",
                    json=self._build_payload(request, "cross_encoder"),
                    timeout=request.timeout_seconds,
                )
                if resp.status_code in (400, 422):
                    resp = await self._client.post(
                        "/rerank",
                        json=self._build_payload(request, "tei"),
                        timeout=request.timeout_seconds,
                    )
            elapsed = round((time.perf_counter() - start) * 1000, 2)
            if resp.status_code >= 400:
                self._raise_for_http_error(resp, model_name=request.model)
            raw_data = resp.json()
        except httpx.TimeoutException as exc:
            raise InferenceTimeoutError(f"Rerank /rerank timed out: {exc}") from exc
        except httpx.RequestError as exc:
            raise RuntimeUnavailableError(f"Rerank worker unreachable: {exc}") from exc

        raw_items: list[dict[str, Any]]
        usage = TokenUsage(source="unavailable")
        resolved_model = request.model
        if isinstance(raw_data, list):
            raw_items = [item for item in raw_data if isinstance(item, dict)]
        elif isinstance(raw_data, dict):
            resolved_model = str(raw_data.get("model") or request.model)
            candidates = raw_data.get("results") or raw_data.get("data") or []
            if not isinstance(candidates, list):
                raise RuntimeUnavailableError("Rerank worker returned invalid results payload")
            raw_items = [item for item in candidates if isinstance(item, dict)]
            usage_raw = raw_data.get("usage")
            if isinstance(usage_raw, dict) and usage_raw.get("total_tokens") is not None:
                p = usage_raw.get("prompt_tokens")
                t = int(usage_raw["total_tokens"])
                usage = TokenUsage(
                    prompt_tokens=int(p) if p is not None else t,
                    total_tokens=t,
                    source="measured",
                )
        else:
            raise RuntimeUnavailableError("Rerank worker returned unexpected payload")

        parsed: list[RerankResult] = []
        for item in raw_items:
            idx = int(item.get("index", 0))
            score_raw = item.get("relevance_score", item.get("score", 0.0))
            doc_text: str | None = None
            if request.return_documents:
                raw_doc = item.get("document", item.get("text"))
                if isinstance(raw_doc, dict):
                    raw_doc = raw_doc.get("text")
                if isinstance(raw_doc, str):
                    doc_text = raw_doc
                elif 0 <= idx < len(request.documents):
                    doc_text = request.documents[idx]
            parsed.append(
                RerankResult(
                    index=idx,
                    relevance_score=float(score_raw),
                    document=doc_text,
                )
            )

        parsed.sort(key=lambda r: r.relevance_score, reverse=True)
        if request.top_n is not None:
            parsed = parsed[: request.top_n]

        return RerankResponse(
            id=f"rerank-{uuid.uuid4().hex[:12]}",
            model=resolved_model,
            runtime=self.runtime,
            results=parsed,
            usage=usage,
            latency_ms=MetricValue[float](value=elapsed, unit="ms", source="measured"),
            measurement_quality=usage.source,
        )
