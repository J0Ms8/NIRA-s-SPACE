import asyncio
import json
import time
import uuid
from collections.abc import AsyncIterator
from typing import Any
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
    ChatMessage,
    EmbeddingData,
    EmbeddingRequest,
    EmbeddingResponse,
    GenerationRequest,
    GenerationResponse,
    InferenceMetrics,
    ModelCapabilities,
    ModelInfo,
    RuntimeHealth,
    StreamChunk,
    TokenUsage,
)
from app.observability.schemas import MetricProvenance, MetricValue

_VLLM_EMBED_MARKERS = (
    "embed",
    "bge-m3",
    "bge-large",
    "bge-base",
    "nomic-embed",
    "mxbai-embed",
    "e5-",
)
_VLLM_RERANK_MARKERS = ("rerank", "bge-reranker")
_VLLM_VISION_MARKERS = (
    "qwen3.6",
    "qwen3-6",
    "qwen2.5-vl",
    "qwen2-vl",
    "qwen3-vl",
    "-vl",
    "vl-",
    "vision",
    "pixtral",
    "llava",
    "internvl",
    "minicpm-v",
)


def _infer_vllm_model_capabilities(
    item: dict[str, Any],
) -> tuple[ModelCapabilities, MetricProvenance]:
    model_id = str(item.get("id", "")).strip().lower()
    raw_tasks = item.get("supported_tasks") or item.get("tasks") or item.get("task")
    raw_caps = item.get("capabilities")
    raw_mods = item.get("modalities")

    task_tokens: set[str] = set()
    if isinstance(raw_tasks, str):
        task_tokens.add(raw_tasks.strip().lower())
    elif isinstance(raw_tasks, list):
        task_tokens.update(str(t).strip().lower() for t in raw_tasks if t)

    explicit_source: MetricProvenance = (
        "measured"
        if (raw_caps is not None or item.get("supported_tasks") is not None)
        else "estimated"
    )

    if isinstance(raw_caps, list):
        caps = ModelCapabilities.from_list([str(c) for c in raw_caps])
        return caps, explicit_source
    if isinstance(raw_caps, dict):
        return ModelCapabilities.model_validate(raw_caps), explicit_source

    is_embed = bool({"embed", "embedding", "embeddings"} & task_tokens) or any(
        marker in model_id for marker in _VLLM_EMBED_MARKERS
    )
    is_rerank = bool({"score", "rerank", "reranking"} & task_tokens) or any(
        marker in model_id for marker in _VLLM_RERANK_MARKERS
    )
    mod_inputs = (
        {str(m).strip().lower() for m in raw_mods.get("input", []) if m}
        if isinstance(raw_mods, dict)
        else set()
    )
    is_vision = (
        "image" in mod_inputs
        or "video" in mod_inputs
        or any(marker in model_id for marker in _VLLM_VISION_MARKERS)
    )

    if is_embed:
        return (
            ModelCapabilities(
                chat=False,
                generate=False,
                streaming=False,
                tool_calling=False,
                vision=False,
                embeddings=True,
                reranking=False,
            ),
            explicit_source,
        )
    if is_rerank:
        return (
            ModelCapabilities(
                chat=False,
                generate=False,
                streaming=False,
                tool_calling=False,
                vision=False,
                embeddings=False,
                reranking=True,
            ),
            explicit_source,
        )

    return (
        ModelCapabilities(
            chat=True,
            generate=True,
            streaming=True,
            tool_calling=False,
            vision=is_vision,
            embeddings=False,
            reranking=False,
        ),
        explicit_source,
    )


def _serialize_vllm_message(msg: ChatMessage) -> dict[str, Any]:
    dumped = msg.model_dump(exclude_none=True)
    if not isinstance(msg.content, list):
        return dumped

    normalized_blocks: list[dict[str, Any]] = []
    for block in msg.content:
        if not isinstance(block, dict):
            continue
        btype = block.get("type")
        if btype == "image_base64":
            b64_data = str(block.get("data") or block.get("image") or "").strip()
            if not b64_data:
                continue
            if b64_data.startswith("data:"):
                data_uri = b64_data
            else:
                mime = str(block.get("mime_type") or "image/png").strip() or "image/png"
                data_uri = f"data:{mime};base64,{b64_data}"
            normalized_blocks.append({"type": "image_url", "image_url": {"url": data_uri}})
        else:
            normalized_blocks.append(block)
    dumped["content"] = normalized_blocks
    return dumped


def _validate_endpoint_url(endpoint: str) -> str:
    clean = endpoint.strip().rstrip("/")
    parsed = urlparse(clean)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"Invalid vLLM endpoint URL: {endpoint!r}")
    # Strip trailing /v1 if user passed OpenAI base URL so adapter paths stay uniform
    if clean.endswith("/v1"):
        clean = clean[:-3]
    return clean


class VLLMAdapter(InferenceAdapter):
    """Production OpenAI-compatible HTTP adapter targeting vLLM on 2x NVIDIA H200 + NVLink."""

    runtime = "vllm"

    def __init__(
        self,
        endpoint: str,
        *,
        api_key: str | None = None,
        connect_timeout: float = 5.0,
        default_timeout: float = 120.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.endpoint = _validate_endpoint_url(endpoint)
        self.default_timeout = default_timeout
        self._owns_client = client is None
        headers: dict[str, str] = {}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        self._client = client or httpx.AsyncClient(
            base_url=self.endpoint,
            headers=headers,
            timeout=httpx.Timeout(timeout=default_timeout, connect=connect_timeout),
            limits=httpx.Limits(max_connections=64, max_keepalive_connections=32),
        )

    def get_capabilities(self) -> AdapterCapabilities:
        return AdapterCapabilities(
            runtime=self.runtime,
            supports_streaming=True,
            supports_tool_calling=True,
            supports_vision=True,
            supports_embeddings=True,
            supports_reranking=False,
            supports_continuous_batching=True,
            supports_tensor_parallelism=True,
            supports_kv_cache_metrics=True,
            supports_keep_alive=False,
        )

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    def _raise_for_http_error(self, resp: httpx.Response, model_name: str | None = None) -> None:
        if resp.status_code in (401, 403):
            raise RuntimeUnavailableError(
                f"vLLM authentication failed (HTTP {resp.status_code}): verify VLLM_API_KEY"
            )
        if resp.status_code == 404:
            raise ModelNotFoundInRuntimeError(
                f"vLLM model {model_name or ''} not found: {resp.text[:300]}".strip()
            )
        if resp.status_code in (502, 503, 504) or resp.status_code >= 500:
            raise RuntimeUnavailableError(
                f"vLLM HTTP {resp.status_code}: {resp.text[:300]}"
            )
        if resp.status_code >= 400:
            raise InvalidInferenceRequestError(
                f"vLLM rejected request HTTP {resp.status_code}: {resp.text[:300]}"
            )

    @staticmethod
    def _parse_usage(usage_raw: dict[str, Any] | None) -> TokenUsage:
        if not isinstance(usage_raw, dict):
            return TokenUsage(source="unavailable")
        p = usage_raw.get("prompt_tokens")
        c = usage_raw.get("completion_tokens")
        t = usage_raw.get("total_tokens")
        prompt_details = usage_raw.get("prompt_tokens_details")
        cached = (
            prompt_details.get("cached_tokens")
            if isinstance(prompt_details, dict)
            else None
        )
        completion_details = usage_raw.get("completion_tokens_details")
        reasoning = (
            completion_details.get("reasoning_tokens")
            if isinstance(completion_details, dict)
            else None
        )
        if p is None and c is None and t is None:
            return TokenUsage(source="unavailable")
        return TokenUsage(
            prompt_tokens=int(p) if p is not None else None,
            completion_tokens=int(c) if c is not None else None,
            total_tokens=int(t) if t is not None else None,
            cached_tokens=int(cached) if cached is not None else None,
            reasoning_tokens=int(reasoning) if reasoning is not None else None,
            source="measured",
        )

    async def health_check(self) -> RuntimeHealth:
        start = time.perf_counter()
        try:
            health_resp = await self._client.get("/health", timeout=3.0)
            elapsed = round((time.perf_counter() - start) * 1000, 2)
            if health_resp.status_code in (401, 403):
                return RuntimeHealth(
                    runtime=self.runtime,
                    endpoint=self.endpoint,
                    healthy=False,
                    status="unavailable",
                    source="measured",
                    latency_ms=MetricValue[float](value=elapsed, unit="ms", source="measured"),
                    detail=(
                        "vLLM authentication failed on /health "
                        f"(HTTP {health_resp.status_code})"
                    ),
                )
            if health_resp.status_code >= 400:
                return RuntimeHealth(
                    runtime=self.runtime,
                    endpoint=self.endpoint,
                    healthy=False,
                    status="unavailable",
                    source="measured",
                    latency_ms=MetricValue[float](value=elapsed, unit="ms", source="measured"),
                    detail=f"vLLM /health returned HTTP {health_resp.status_code}",
                )
            models_resp = await self._client.get("/v1/models", timeout=3.0)
            if models_resp.status_code in (401, 403):
                return RuntimeHealth(
                    runtime=self.runtime,
                    endpoint=self.endpoint,
                    healthy=False,
                    status="unavailable",
                    source="measured",
                    latency_ms=MetricValue[float](value=elapsed, unit="ms", source="measured"),
                    detail=(
                        "vLLM authentication failed on /v1/models "
                        f"(HTTP {models_resp.status_code})"
                    ),
                )
            available: list[str] = []
            if models_resp.status_code == 200:
                available = [
                    m.get("id", "") for m in models_resp.json().get("data", []) if m.get("id")
                ]
            return RuntimeHealth(
                runtime=self.runtime,
                endpoint=self.endpoint,
                healthy=True,
                status="healthy" if available else "degraded",
                source="measured",
                latency_ms=MetricValue[float](value=elapsed, unit="ms", source="measured"),
                available_models=available,
                active_models=available,
                detail=f"vLLM reachable ({len(available)} served models)",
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
                detail=f"vLLM unreachable: {exc}",
            )

    async def list_models(self) -> list[ModelInfo]:
        try:
            resp = await self._client.get("/v1/models", timeout=5.0)
            if resp.status_code >= 400:
                self._raise_for_http_error(resp)
            raw = resp.json().get("data", [])
        except httpx.TimeoutException as exc:
            raise InferenceTimeoutError(f"vLLM /v1/models timed out: {exc}") from exc
        except httpx.RequestError as exc:
            raise RuntimeUnavailableError(f"vLLM unreachable: {exc}") from exc

        results: list[ModelInfo] = []
        for item in raw:
            model_id = item.get("id", "")
            caps, caps_source = _infer_vllm_model_capabilities(item)
            results.append(
                ModelInfo(
                    runtime_model_id=model_id,
                    runtime=self.runtime,
                    context_window=item.get("max_model_len"),
                    capabilities=caps,
                    capabilities_source=caps_source,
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
        raise ModelNotFoundInRuntimeError(f"Model '{model_name}' not served by vLLM endpoint")

    def _build_chat_payload(
        self, request: GenerationRequest, *, stream: bool
    ) -> dict[str, Any]:
        messages = list(request.messages)
        if request.system and (not messages or messages[0].role != "system"):
            messages.insert(0, ChatMessage(role="system", content=request.system))
        if not messages and request.prompt:
            messages = [ChatMessage(role="user", content=request.prompt)]
        if not messages:
            raise InvalidInferenceRequestError("vLLM chat() requires 'messages' or 'prompt'")

        payload: dict[str, Any] = {
            "model": request.model,
            "messages": [_serialize_vllm_message(m) for m in messages],
            "stream": stream,
        }
        if stream:
            payload["stream_options"] = {"include_usage": True}
        if request.temperature is not None:
            payload["temperature"] = request.temperature
        if request.top_p is not None:
            payload["top_p"] = request.top_p
        if request.max_tokens is not None:
            payload["max_tokens"] = request.max_tokens
        if request.stop is not None:
            payload["stop"] = request.stop
        if request.tools:
            payload["tools"] = request.tools
        if request.response_format == "json":
            payload["response_format"] = {"type": "json_object"}
        elif isinstance(request.response_format, dict):
            payload["response_format"] = request.response_format
        if request.extra_options:
            payload.update(request.extra_options)
        return payload

    def _build_completions_payload(
        self, request: GenerationRequest, *, stream: bool
    ) -> dict[str, Any]:
        if not request.prompt:
            raise InvalidInferenceRequestError("vLLM generate() requires non-empty 'prompt'")
        payload: dict[str, Any] = {
            "model": request.model,
            "prompt": request.prompt,
            "stream": stream,
        }
        if stream:
            payload["stream_options"] = {"include_usage": True}
        if request.temperature is not None:
            payload["temperature"] = request.temperature
        if request.top_p is not None:
            payload["top_p"] = request.top_p
        if request.max_tokens is not None:
            payload["max_tokens"] = request.max_tokens
        if request.stop is not None:
            payload["stop"] = request.stop
        return payload

    async def generate(self, request: GenerationRequest) -> GenerationResponse:
        payload = self._build_completions_payload(request, stream=False)
        start = time.perf_counter()
        try:
            resp = await self._client.post(
                "/v1/completions", json=payload, timeout=request.timeout_seconds
            )
            elapsed = round((time.perf_counter() - start) * 1000, 2)
            if resp.status_code >= 400:
                self._raise_for_http_error(resp, model_name=request.model)
            data = resp.json()
        except httpx.TimeoutException as exc:
            raise InferenceTimeoutError(f"vLLM completion timed out: {exc}") from exc
        except httpx.RequestError as exc:
            raise RuntimeUnavailableError(f"vLLM unreachable: {exc}") from exc

        choice = (data.get("choices") or [{}])[0]
        usage = self._parse_usage(data.get("usage"))
        return GenerationResponse(
            id=data.get("id") or f"vllm-gen-{uuid.uuid4().hex[:12]}",
            model=data.get("model") or request.model,
            runtime=self.runtime,
            content=choice.get("text", ""),
            finish_reason=choice.get("finish_reason") or "stop",
            metrics=InferenceMetrics(
                total_latency_ms=MetricValue[float](value=elapsed, unit="ms", source="measured"),
                ttft_ms=MetricValue[float](
                    value=elapsed,
                    unit="ms",
                    source="measured",
                    note="non-streaming completion",
                ),
                usage=usage,
                cached_tokens=usage.cached_tokens,
                reasoning_tokens=usage.reasoning_tokens,
                measurement_quality=usage.source,
            ),
        )

    @staticmethod
    def _build_stream_done_chunk(
        *,
        req_id: str,
        model: str,
        runtime: str,
        start: float,
        first_token_ms: float | None,
        finish_reason: str | None,
        usage: TokenUsage,
    ) -> StreamChunk:
        total_ms = round((time.perf_counter() - start) * 1000, 2)
        return StreamChunk(
            id=req_id,
            model=model,
            runtime=runtime,
            delta="",
            done=True,
            finish_reason=finish_reason or "stop",
            metrics=InferenceMetrics(
                total_latency_ms=MetricValue[float](value=total_ms, unit="ms", source="measured"),
                ttft_ms=MetricValue[float](
                    value=first_token_ms if first_token_ms is not None else total_ms,
                    unit="ms",
                    source="measured",
                ),
                usage=usage,
                cached_tokens=usage.cached_tokens,
                reasoning_tokens=usage.reasoning_tokens,
                measurement_quality=usage.source,
            ),
        )

    async def generate_stream(self, request: GenerationRequest) -> AsyncIterator[StreamChunk]:
        payload = self._build_completions_payload(request, stream=True)
        req_id = f"vllm-gen-{uuid.uuid4().hex[:12]}"
        start = time.perf_counter()
        first_token_ms: float | None = None
        last_finish_reason: str | None = None
        last_usage: TokenUsage = TokenUsage(source="unavailable")
        sent_done = False
        try:
            async with self._client.stream(
                "POST", "/v1/completions", json=payload, timeout=request.timeout_seconds
            ) as resp:
                if resp.status_code >= 400:
                    await resp.aread()
                    self._raise_for_http_error(resp, model_name=request.model)
                async for line in resp.aiter_lines():
                    if not line or line.startswith(":") or not line.startswith("data:"):
                        continue
                    raw_data = line[5:].strip()
                    if raw_data == "[DONE]":
                        sent_done = True
                        yield self._build_stream_done_chunk(
                            req_id=req_id,
                            model=request.model,
                            runtime=self.runtime,
                            start=start,
                            first_token_ms=first_token_ms,
                            finish_reason=last_finish_reason,
                            usage=last_usage,
                        )
                        return
                    try:
                        data = json.loads(raw_data)
                    except json.JSONDecodeError as exc:
                        raise RuntimeUnavailableError(
                            "Malformed SSE JSON payload from vLLM"
                        ) from exc
                    if isinstance(data, dict) and data.get("error"):
                        raise RuntimeUnavailableError(f"vLLM stream error: {data['error']}")
                    if isinstance(data, dict) and data.get("usage"):
                        last_usage = self._parse_usage(data["usage"])
                    choices = data.get("choices") or []
                    if not choices:
                        continue
                    choice = choices[0]
                    delta = choice.get("text", "")
                    if choice.get("finish_reason"):
                        last_finish_reason = choice["finish_reason"]
                    if delta and first_token_ms is None:
                        first_token_ms = round((time.perf_counter() - start) * 1000, 2)
                    yield StreamChunk(
                        id=data.get("id") or req_id,
                        model=request.model,
                        runtime=self.runtime,
                        delta=delta,
                        done=False,
                        finish_reason=choice.get("finish_reason"),
                    )
            if not sent_done and last_finish_reason is not None:
                yield self._build_stream_done_chunk(
                    req_id=req_id,
                    model=request.model,
                    runtime=self.runtime,
                    start=start,
                    first_token_ms=first_token_ms,
                    finish_reason=last_finish_reason,
                    usage=last_usage,
                )
        except asyncio.CancelledError:
            raise
        except httpx.TimeoutException as exc:
            raise InferenceTimeoutError(f"vLLM stream timed out: {exc}") from exc
        except httpx.RequestError as exc:
            raise RuntimeUnavailableError(f"vLLM stream unreachable: {exc}") from exc

    async def chat(self, request: GenerationRequest) -> GenerationResponse:
        payload = self._build_chat_payload(request, stream=False)
        start = time.perf_counter()
        try:
            resp = await self._client.post(
                "/v1/chat/completions", json=payload, timeout=request.timeout_seconds
            )
            elapsed = round((time.perf_counter() - start) * 1000, 2)
            if resp.status_code >= 400:
                self._raise_for_http_error(resp, model_name=request.model)
            data = resp.json()
        except httpx.TimeoutException as exc:
            raise InferenceTimeoutError(f"vLLM chat timed out: {exc}") from exc
        except httpx.RequestError as exc:
            raise RuntimeUnavailableError(f"vLLM unreachable: {exc}") from exc

        choice = (data.get("choices") or [{}])[0]
        msg = choice.get("message") or {}
        usage = self._parse_usage(data.get("usage"))
        return GenerationResponse(
            id=data.get("id") or f"vllm-chat-{uuid.uuid4().hex[:12]}",
            model=data.get("model") or request.model,
            runtime=self.runtime,
            content=msg.get("content") or "",
            finish_reason=choice.get("finish_reason") or "stop",
            tool_calls=msg.get("tool_calls"),
            metrics=InferenceMetrics(
                total_latency_ms=MetricValue[float](value=elapsed, unit="ms", source="measured"),
                ttft_ms=MetricValue[float](
                    value=elapsed,
                    unit="ms",
                    source="measured",
                    note="non-streaming completion",
                ),
                usage=usage,
                cached_tokens=usage.cached_tokens,
                reasoning_tokens=usage.reasoning_tokens,
                measurement_quality=usage.source,
            ),
        )

    async def chat_stream(self, request: GenerationRequest) -> AsyncIterator[StreamChunk]:
        payload = self._build_chat_payload(request, stream=True)
        req_id = f"vllm-chat-{uuid.uuid4().hex[:12]}"
        start = time.perf_counter()
        first_token_ms: float | None = None
        last_finish_reason: str | None = None
        last_usage: TokenUsage = TokenUsage(source="unavailable")
        sent_done = False
        try:
            async with self._client.stream(
                "POST", "/v1/chat/completions", json=payload, timeout=request.timeout_seconds
            ) as resp:
                if resp.status_code >= 400:
                    await resp.aread()
                    self._raise_for_http_error(resp, model_name=request.model)
                async for line in resp.aiter_lines():
                    if not line or line.startswith(":") or not line.startswith("data:"):
                        continue
                    raw_data = line[5:].strip()
                    if raw_data == "[DONE]":
                        sent_done = True
                        yield self._build_stream_done_chunk(
                            req_id=req_id,
                            model=request.model,
                            runtime=self.runtime,
                            start=start,
                            first_token_ms=first_token_ms,
                            finish_reason=last_finish_reason,
                            usage=last_usage,
                        )
                        return
                    try:
                        data = json.loads(raw_data)
                    except json.JSONDecodeError as exc:
                        raise RuntimeUnavailableError(
                            "Malformed SSE JSON payload from vLLM"
                        ) from exc
                    if isinstance(data, dict) and data.get("error"):
                        raise RuntimeUnavailableError(f"vLLM stream error: {data['error']}")
                    if isinstance(data, dict) and data.get("usage"):
                        last_usage = self._parse_usage(data["usage"])
                    choices = data.get("choices") or []
                    if not choices:
                        continue
                    choice = choices[0]
                    delta_obj = choice.get("delta") or {}
                    delta_text = delta_obj.get("content") or ""
                    tool_calls = delta_obj.get("tool_calls")
                    if choice.get("finish_reason"):
                        last_finish_reason = choice["finish_reason"]
                    if (delta_text or tool_calls) and first_token_ms is None:
                        first_token_ms = round((time.perf_counter() - start) * 1000, 2)
                    yield StreamChunk(
                        id=data.get("id") or req_id,
                        model=request.model,
                        runtime=self.runtime,
                        delta=delta_text,
                        done=False,
                        finish_reason=choice.get("finish_reason"),
                        tool_calls=tool_calls,
                    )
            if not sent_done and last_finish_reason is not None:
                yield self._build_stream_done_chunk(
                    req_id=req_id,
                    model=request.model,
                    runtime=self.runtime,
                    start=start,
                    first_token_ms=first_token_ms,
                    finish_reason=last_finish_reason,
                    usage=last_usage,
                )
        except asyncio.CancelledError:
            raise
        except httpx.TimeoutException as exc:
            raise InferenceTimeoutError(f"vLLM chat stream timed out: {exc}") from exc
        except httpx.RequestError as exc:
            raise RuntimeUnavailableError(f"vLLM chat stream unreachable: {exc}") from exc

    async def embed(self, request: EmbeddingRequest) -> EmbeddingResponse:
        payload: dict[str, Any] = {
            "model": request.model,
            "input": request.input if isinstance(request.input, str) else request.inputs,
            "encoding_format": request.encoding_format,
        }
        if request.dimensions is not None:
            payload["dimensions"] = request.dimensions
        if request.extra_options:
            for k, v in request.extra_options.items():
                payload.setdefault(k, v)

        start = time.perf_counter()
        try:
            resp = await self._client.post(
                "/v1/embeddings", json=payload, timeout=request.timeout_seconds
            )
            elapsed = round((time.perf_counter() - start) * 1000, 2)
            if resp.status_code >= 400:
                self._raise_for_http_error(resp, model_name=request.model)
            data = resp.json()
        except httpx.TimeoutException as exc:
            raise InferenceTimeoutError(f"vLLM embeddings timed out: {exc}") from exc
        except httpx.RequestError as exc:
            raise RuntimeUnavailableError(f"vLLM embeddings unreachable: {exc}") from exc

        raw_items = data.get("data")
        if not isinstance(raw_items, list) or not raw_items:
            raise RuntimeUnavailableError("vLLM /v1/embeddings returned no embedding vectors")

        sorted_items = sorted(raw_items, key=lambda item: int(item.get("index", 0)))
        emb_data = [
            EmbeddingData(
                index=int(item.get("index", idx)),
                embedding=[float(v) for v in (item.get("embedding") or [])],
            )
            for idx, item in enumerate(sorted_items)
        ]
        usage = self._parse_usage(data.get("usage"))
        dims = (
            len(emb_data[0].embedding)
            if emb_data and emb_data[0].embedding
            else request.dimensions
        )
        return EmbeddingResponse(
            id=data.get("id") or f"vllm-emb-{uuid.uuid4().hex[:12]}",
            model=data.get("model") or request.model,
            runtime=self.runtime,
            data=emb_data,
            dimensions=dims,
            usage=usage,
            latency_ms=MetricValue[float](value=elapsed, unit="ms", source="measured"),
            measurement_quality=usage.source,
        )
