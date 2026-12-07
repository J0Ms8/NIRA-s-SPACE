import contextlib
import json
import time
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx

from app.inference.base import InferenceAdapter
from app.inference.errors import (
    InferenceError,
    InferenceTimeoutError,
    InvalidInferenceRequestError,
    ModelNotFoundInRuntimeError,
    RuntimeUnavailableError,
)
from app.inference.schemas import (
    AdapterCapabilities,
    ChatMessage,
    GenerationRequest,
    GenerationResponse,
    InferenceMetrics,
    ModelCapabilities,
    ModelInfo,
    RuntimeHealth,
    StreamChunk,
    TokenUsage,
)
from app.observability.schemas import MetricValue


def _extract_context_window(model_info: dict[str, Any]) -> int | None:
    for key, val in model_info.items():
        if key.endswith(".context_length") and isinstance(val, int):
            return val
    return None


def _parse_ollama_capabilities(
    raw_caps: list[str] | None, *, families: list[str] | None = None
) -> ModelCapabilities:
    caps_set = {c.strip().lower() for c in (raw_caps or []) if isinstance(c, str)}
    fams_set = {f.strip().lower() for f in (families or []) if isinstance(f, str)}
    has_embed = "embedding" in caps_set
    has_completion = "completion" in caps_set or not caps_set
    has_vision = "vision" in caps_set or any("clip" in f or "mllama" in f for f in fams_set)
    return ModelCapabilities(
        chat=has_completion and not has_embed,
        generate=has_completion and not has_embed,
        streaming=True,
        tool_calling="tools" in caps_set,
        vision=has_vision,
        embeddings=has_embed,
        reasoning="thinking" in caps_set,
        json_mode=has_completion and not has_embed,
        code=False,
    )


def _format_ollama_messages(messages: list[ChatMessage]) -> list[dict[str, Any]]:
    formatted: list[dict[str, Any]] = []
    for msg in messages:
        entry: dict[str, Any] = {"role": msg.role}
        if isinstance(msg.content, str):
            entry["content"] = msg.content
        else:
            text_parts: list[str] = []
            images: list[str] = []
            for block in msg.content:
                btype = block.get("type")
                if btype == "text" and isinstance(block.get("text"), str):
                    text_parts.append(block["text"])
                elif btype == "image_url":
                    url = (block.get("image_url") or {}).get("url", "")
                    if isinstance(url, str) and url:
                        if "," in url and url.startswith("data:"):
                            images.append(url.split(",", 1)[1])
                        else:
                            images.append(url)
                elif btype == "image_base64" and isinstance(block.get("data"), str):
                    images.append(block["data"])
            entry["content"] = "\n".join(text_parts)
            if images:
                entry["images"] = images
        if msg.tool_calls:
            entry["tool_calls"] = msg.tool_calls
        if msg.tool_call_id:
            entry["tool_call_id"] = msg.tool_call_id
        formatted.append(entry)
    return formatted


class OllamaAdapter(InferenceAdapter):
    """Real HTTP InferenceAdapter for local Ollama runtime (never auto-pulls models)."""

    runtime = "ollama"

    def __init__(
        self,
        endpoint: str,
        *,
        connect_timeout: float = 5.0,
        default_timeout: float = 60.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.endpoint = endpoint.rstrip("/")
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
            supports_streaming=True,
            supports_tool_calling=True,
            supports_vision=True,
            supports_embeddings=True,
            supports_continuous_batching=False,
            supports_tensor_parallelism=False,
            supports_kv_cache_metrics=False,
            supports_keep_alive=True,
        )

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    def _raise_for_http_error(self, resp: httpx.Response, model_name: str | None = None) -> None:
        if resp.status_code == 404:
            detail = resp.text
            with contextlib.suppress(Exception):
                detail = resp.json().get("error", detail)
            raise ModelNotFoundInRuntimeError(
                f"Ollama model {model_name or ''} not found: {detail}".strip()
            )
        if resp.status_code >= 500:
            raise RuntimeUnavailableError(
                f"Ollama returned HTTP {resp.status_code}: {resp.text[:300]}"
            )
        if resp.status_code >= 400:
            raise InvalidInferenceRequestError(
                f"Ollama rejected request HTTP {resp.status_code}: {resp.text[:300]}"
            )

    def _build_options(self, request: GenerationRequest) -> dict[str, Any]:
        options = dict(request.extra_options)
        if request.temperature is not None:
            options["temperature"] = request.temperature
        if request.top_p is not None:
            options["top_p"] = request.top_p
        if request.max_tokens is not None:
            options["num_predict"] = request.max_tokens
        if request.stop is not None:
            options["stop"] = request.stop
        return options

    def _build_usage(self, data: dict[str, Any]) -> TokenUsage:
        prompt_eval = data.get("prompt_eval_count")
        eval_count = data.get("eval_count")
        if isinstance(prompt_eval, int) or isinstance(eval_count, int):
            p = int(prompt_eval or 0)
            c = int(eval_count or 0)
            return TokenUsage(
                prompt_tokens=p,
                completion_tokens=c,
                total_tokens=p + c,
                source="measured",
            )
        return TokenUsage(source="unavailable")

    async def health_check(self) -> RuntimeHealth:
        start = time.perf_counter()
        try:
            tags_resp = await self._client.get("/api/tags", timeout=3.0)
            elapsed = round((time.perf_counter() - start) * 1000, 2)
            tags_resp.raise_for_status()
            available = [
                m.get("name", "") for m in tags_resp.json().get("models", []) if m.get("name")
            ]

            active: list[str] = []
            try:
                ps_resp = await self._client.get("/api/ps", timeout=2.0)
                if ps_resp.status_code == 200:
                    active = [
                        m.get("name", "")
                        for m in ps_resp.json().get("models", [])
                        if m.get("name")
                    ]
            except Exception:
                active = []

            status = "healthy" if available else "degraded"
            detail = (
                f"Ollama reachable ({len(available)} models available, {len(active)} loaded)"
                if available
                else "Ollama reachable with 0 models installed"
            )
            return RuntimeHealth(
                runtime=self.runtime,
                endpoint=self.endpoint,
                healthy=True,
                status=status,
                source="measured",
                latency_ms=MetricValue[float](value=elapsed, unit="ms", source="measured"),
                available_models=available,
                active_models=active,
                detail=detail,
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
                detail=f"Ollama unreachable: {exc}",
            )

    async def list_models(self) -> list[ModelInfo]:
        try:
            tags_resp = await self._client.get("/api/tags", timeout=5.0)
            if tags_resp.status_code >= 400:
                self._raise_for_http_error(tags_resp)
            raw_models = tags_resp.json().get("models", [])
        except httpx.TimeoutException as exc:
            raise InferenceTimeoutError(f"Ollama /api/tags timed out: {exc}") from exc
        except httpx.RequestError as exc:
            raise RuntimeUnavailableError(f"Ollama unreachable: {exc}") from exc

        loaded_names: set[str] = set()
        try:
            ps_resp = await self._client.get("/api/ps", timeout=2.0)
            if ps_resp.status_code == 200:
                loaded_names = {
                    m.get("name", "") for m in ps_resp.json().get("models", []) if m.get("name")
                }
        except Exception:
            pass

        items: list[ModelInfo] = []
        for entry in raw_models:
            name = entry.get("name", "")
            details = entry.get("details") or {}
            families = details.get("families") or []
            items.append(
                ModelInfo(
                    runtime_model_id=name,
                    runtime=self.runtime,
                    size_bytes=entry.get("size"),
                    quantization=details.get("quantization_level"),
                    parameter_size=details.get("parameter_size"),
                    family=details.get("family"),
                    capabilities=_parse_ollama_capabilities(None, families=families),
                    capabilities_source="estimated",
                    loaded_in_memory=name in loaded_names,
                    raw_metadata=entry,
                )
            )
        return items

    async def get_model_info(self, model_name: str) -> ModelInfo:
        try:
            resp = await self._client.post(
                "/api/show", json={"name": model_name}, timeout=5.0
            )
            if resp.status_code >= 400:
                self._raise_for_http_error(resp, model_name=model_name)
            data = resp.json()
        except httpx.TimeoutException as exc:
            raise InferenceTimeoutError(f"Ollama /api/show timed out: {exc}") from exc
        except httpx.RequestError as exc:
            raise RuntimeUnavailableError(f"Ollama unreachable: {exc}") from exc

        details = data.get("details") or {}
        model_info = data.get("model_info") or {}
        raw_caps = data.get("capabilities")
        caps_source = "measured" if isinstance(raw_caps, list) else "estimated"
        caps = _parse_ollama_capabilities(raw_caps, families=details.get("families"))

        loaded = False
        try:
            ps_resp = await self._client.get("/api/ps", timeout=2.0)
            if ps_resp.status_code == 200:
                loaded = any(
                    m.get("name") == model_name for m in ps_resp.json().get("models", [])
                )
        except Exception:
            pass

        return ModelInfo(
            runtime_model_id=model_name,
            runtime=self.runtime,
            quantization=details.get("quantization_level"),
            parameter_size=details.get("parameter_size"),
            family=details.get("family"),
            context_window=_extract_context_window(model_info),
            capabilities=caps,
            capabilities_source=caps_source,
            loaded_in_memory=loaded,
            raw_metadata={"details": details, "capabilities": raw_caps or []},
        )

    def _prepare_generate_payload(
        self, request: GenerationRequest, *, stream: bool
    ) -> dict[str, Any]:
        if not request.prompt:
            raise InvalidInferenceRequestError("generate() requires non-empty 'prompt'")
        payload: dict[str, Any] = {
            "model": request.model,
            "prompt": request.prompt,
            "stream": stream,
        }
        if request.system:
            payload["system"] = request.system
        if request.keep_alive is not None:
            payload["keep_alive"] = request.keep_alive
        if request.response_format == "json" or (
            isinstance(request.response_format, dict)
            and request.response_format.get("type") == "json_object"
        ):
            payload["format"] = "json"
        options = self._build_options(request)
        if options:
            payload["options"] = options
        return payload

    def _prepare_chat_payload(
        self, request: GenerationRequest, *, stream: bool
    ) -> dict[str, Any]:
        messages = list(request.messages)
        if request.system and (not messages or messages[0].role != "system"):
            messages.insert(0, ChatMessage(role="system", content=request.system))
        if not messages and request.prompt:
            messages = [ChatMessage(role="user", content=request.prompt)]
        if not messages:
            raise InvalidInferenceRequestError("chat() requires 'messages' or 'prompt'")

        payload: dict[str, Any] = {
            "model": request.model,
            "messages": _format_ollama_messages(messages),
            "stream": stream,
        }
        if request.tools:
            payload["tools"] = request.tools
        if request.keep_alive is not None:
            payload["keep_alive"] = request.keep_alive
        if request.response_format == "json" or (
            isinstance(request.response_format, dict)
            and request.response_format.get("type") == "json_object"
        ):
            payload["format"] = "json"
        options = self._build_options(request)
        if options:
            payload["options"] = options
        return payload

    async def generate(self, request: GenerationRequest) -> GenerationResponse:
        payload = self._prepare_generate_payload(request, stream=False)
        req_id = f"nira-gen-{uuid.uuid4().hex[:12]}"
        start = time.perf_counter()
        try:
            resp = await self._client.post(
                "/api/generate", json=payload, timeout=request.timeout_seconds
            )
            elapsed = round((time.perf_counter() - start) * 1000, 2)
            if resp.status_code >= 400:
                self._raise_for_http_error(resp, model_name=request.model)
            data = resp.json()
        except httpx.TimeoutException as exc:
            raise InferenceTimeoutError(f"Ollama generate timed out: {exc}") from exc
        except httpx.RequestError as exc:
            raise RuntimeUnavailableError(f"Ollama unreachable: {exc}") from exc

        return GenerationResponse(
            id=req_id,
            model=request.model,
            runtime=self.runtime,
            content=data.get("response", ""),
            finish_reason=data.get("done_reason") or "stop",
            metrics=InferenceMetrics(
                total_latency_ms=MetricValue[float](value=elapsed, unit="ms", source="measured"),
                ttft_ms=MetricValue[float](
                    value=elapsed,
                    unit="ms",
                    source="measured",
                    note="non-streaming completion",
                ),
                usage=self._build_usage(data),
            ),
        )

    async def generate_stream(self, request: GenerationRequest) -> AsyncIterator[StreamChunk]:
        payload = self._prepare_generate_payload(request, stream=True)
        req_id = f"nira-gen-{uuid.uuid4().hex[:12]}"
        start = time.perf_counter()
        first_token_ms: float | None = None
        try:
            async with self._client.stream(
                "POST", "/api/generate", json=payload, timeout=request.timeout_seconds
            ) as resp:
                if resp.status_code >= 400:
                    await resp.aread()
                    self._raise_for_http_error(resp, model_name=request.model)
                async for line in resp.aiter_lines():
                    if not line:
                        continue
                    data = json.loads(line)
                    if "error" in data:
                        raise InferenceError(str(data["error"]))
                    delta = data.get("response", "")
                    if delta and first_token_ms is None:
                        first_token_ms = round((time.perf_counter() - start) * 1000, 2)
                    done = bool(data.get("done", False))
                    metrics: InferenceMetrics | None = None
                    if done:
                        total_ms = round((time.perf_counter() - start) * 1000, 2)
                        metrics = InferenceMetrics(
                            total_latency_ms=MetricValue[float](
                                value=total_ms, unit="ms", source="measured"
                            ),
                            ttft_ms=MetricValue[float](
                                value=first_token_ms if first_token_ms is not None else total_ms,
                                unit="ms",
                                source="measured",
                            ),
                            usage=self._build_usage(data),
                        )
                    yield StreamChunk(
                        id=req_id,
                        model=request.model,
                        runtime=self.runtime,
                        delta=delta,
                        done=done,
                        finish_reason=data.get("done_reason") if done else None,
                        metrics=metrics,
                    )
        except httpx.TimeoutException as exc:
            raise InferenceTimeoutError(f"Ollama stream timed out: {exc}") from exc
        except httpx.RequestError as exc:
            raise RuntimeUnavailableError(f"Ollama stream unreachable: {exc}") from exc

    async def chat(self, request: GenerationRequest) -> GenerationResponse:
        payload = self._prepare_chat_payload(request, stream=False)
        req_id = f"nira-chat-{uuid.uuid4().hex[:12]}"
        start = time.perf_counter()
        try:
            resp = await self._client.post(
                "/api/chat", json=payload, timeout=request.timeout_seconds
            )
            elapsed = round((time.perf_counter() - start) * 1000, 2)
            if resp.status_code >= 400:
                self._raise_for_http_error(resp, model_name=request.model)
            data = resp.json()
        except httpx.TimeoutException as exc:
            raise InferenceTimeoutError(f"Ollama chat timed out: {exc}") from exc
        except httpx.RequestError as exc:
            raise RuntimeUnavailableError(f"Ollama unreachable: {exc}") from exc

        msg = data.get("message") or {}
        tool_calls = msg.get("tool_calls")
        finish_reason = "tool_calls" if tool_calls else (data.get("done_reason") or "stop")
        return GenerationResponse(
            id=req_id,
            model=request.model,
            runtime=self.runtime,
            content=msg.get("content", ""),
            finish_reason=finish_reason,
            tool_calls=tool_calls,
            metrics=InferenceMetrics(
                total_latency_ms=MetricValue[float](value=elapsed, unit="ms", source="measured"),
                ttft_ms=MetricValue[float](
                    value=elapsed,
                    unit="ms",
                    source="measured",
                    note="non-streaming completion",
                ),
                usage=self._build_usage(data),
            ),
        )

    async def chat_stream(self, request: GenerationRequest) -> AsyncIterator[StreamChunk]:
        payload = self._prepare_chat_payload(request, stream=True)
        req_id = f"nira-chat-{uuid.uuid4().hex[:12]}"
        start = time.perf_counter()
        first_token_ms: float | None = None
        try:
            async with self._client.stream(
                "POST", "/api/chat", json=payload, timeout=request.timeout_seconds
            ) as resp:
                if resp.status_code >= 400:
                    await resp.aread()
                    self._raise_for_http_error(resp, model_name=request.model)
                async for line in resp.aiter_lines():
                    if not line:
                        continue
                    data = json.loads(line)
                    if "error" in data:
                        raise InferenceError(str(data["error"]))
                    msg = data.get("message") or {}
                    delta = msg.get("content", "")
                    tool_calls = msg.get("tool_calls")
                    if (delta or tool_calls) and first_token_ms is None:
                        first_token_ms = round((time.perf_counter() - start) * 1000, 2)
                    done = bool(data.get("done", False))
                    metrics: InferenceMetrics | None = None
                    if done:
                        total_ms = round((time.perf_counter() - start) * 1000, 2)
                        metrics = InferenceMetrics(
                            total_latency_ms=MetricValue[float](
                                value=total_ms, unit="ms", source="measured"
                            ),
                            ttft_ms=MetricValue[float](
                                value=first_token_ms if first_token_ms is not None else total_ms,
                                unit="ms",
                                source="measured",
                            ),
                            usage=self._build_usage(data),
                        )
                    yield StreamChunk(
                        id=req_id,
                        model=request.model,
                        runtime=self.runtime,
                        delta=delta,
                        done=done,
                        finish_reason=(
                            ("tool_calls" if tool_calls else data.get("done_reason") or "stop")
                            if done
                            else None
                        ),
                        tool_calls=tool_calls,
                        metrics=metrics,
                    )
        except httpx.TimeoutException as exc:
            raise InferenceTimeoutError(f"Ollama chat stream timed out: {exc}") from exc
        except httpx.RequestError as exc:
            raise RuntimeUnavailableError(f"Ollama chat stream unreachable: {exc}") from exc
