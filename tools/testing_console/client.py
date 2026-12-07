import json
import time
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any, Literal
from urllib.parse import urlparse

import httpx
from pydantic import BaseModel, Field

Provenance = Literal["measured", "estimated", "unavailable"]


class ConsoleApiError(Exception):
    """Structured HTTP or transport error returned by NiraConsoleClient."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        request_id: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.request_id = request_id


class RouterPendingError(ConsoleApiError):
    """Raised when Phase 3 router endpoint is not yet implemented on the backend."""


class AuthCredentials(BaseModel):
    auth_type: Literal["jwt", "api_key"]
    secret: str
    email: str | None = None
    role: str | None = None

    def to_headers(self) -> dict[str, str]:
        if self.auth_type == "api_key":
            return {"X-API-Key": self.secret}
        return {"Authorization": f"Bearer {self.secret}"}


class ExecutionEvent(BaseModel):
    timestamp: str
    event: str
    detail: str = ""


class MetricReading(BaseModel):
    value: float | int | None = None
    unit: str | None = None
    source: Provenance = "unavailable"


class ExecutionRecord(BaseModel):
    request_id: str | None = None
    requested_model: str
    resolved_model_id: str | None = None
    resolved_runtime_model_id: str | None = None
    runtime: str | None = None
    selection_mode: str | None = None
    routing_decision: dict[str, Any] | None = None
    content: str = ""
    latency_ms: MetricReading = Field(default_factory=MetricReading)
    ttft_ms: MetricReading = Field(default_factory=MetricReading)
    prompt_tokens: MetricReading = Field(default_factory=MetricReading)
    completion_tokens: MetricReading = Field(default_factory=MetricReading)
    total_tokens: MetricReading = Field(default_factory=MetricReading)
    status: Literal["running", "success", "error"] = "running"
    error: str | None = None
    events: list[ExecutionEvent] = Field(default_factory=list)
    created_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())


class StreamUpdate(BaseModel):
    stage: Literal["start", "delta", "complete", "error"]
    delta: str = ""
    accumulated_text: str = ""
    record: ExecutionRecord


def is_localhost_url(url: str) -> bool:
    try:
        parsed = urlparse(url.strip())
        return parsed.hostname in ("127.0.0.1", "localhost", "::1")
    except Exception:
        return False


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def _extract_error_detail(resp: httpx.Response) -> str:
    try:
        body = resp.json()
        detail = body.get("detail")
        if isinstance(detail, str):
            return detail
        if detail is not None:
            return json.dumps(detail)
    except Exception:
        pass
    return resp.text[:300] or f"HTTP {resp.status_code}"


def _metric_from_dict(raw: dict[str, Any] | None, default_unit: str | None = None) -> MetricReading:
    if not isinstance(raw, dict):
        return MetricReading(value=None, unit=default_unit, source="unavailable")
    return MetricReading(
        value=raw.get("value"),
        unit=raw.get("unit") or default_unit,
        source=raw.get("source", "unavailable"),
    )


def _apply_usage(record: ExecutionRecord, usage: dict[str, Any] | None) -> None:
    if not isinstance(usage, dict):
        return
    src: Provenance = usage.get("source", "unavailable")
    if usage.get("prompt_tokens") is not None:
        record.prompt_tokens = MetricReading(
            value=usage["prompt_tokens"], unit="tokens", source=src
        )
    if usage.get("completion_tokens") is not None:
        record.completion_tokens = MetricReading(
            value=usage["completion_tokens"], unit="tokens", source=src
        )
    if usage.get("total_tokens") is not None:
        record.total_tokens = MetricReading(value=usage["total_tokens"], unit="tokens", source=src)


class NiraConsoleClient:
    """Pure HTTP client communicating exclusively with NIRA SPACE backend API."""

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:8000",
        *,
        timeout_seconds: float = 60.0,
        client: httpx.Client | None = None,
    ) -> None:
        self.base_url = base_url.strip().rstrip("/")
        self.timeout_seconds = timeout_seconds
        self._owns_client = client is None
        self._client = client or httpx.Client(
            base_url=self.base_url,
            timeout=httpx.Timeout(timeout=timeout_seconds, connect=5.0),
        )

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def _request(
        self,
        method: str,
        path: str,
        *,
        auth: AuthCredentials | None = None,
        json_body: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
    ) -> tuple[Any, str | None]:
        headers = auth.to_headers() if auth else {}
        try:
            resp = self._client.request(
                method, path, headers=headers, json=json_body, params=params
            )
        except httpx.TimeoutException as exc:
            raise ConsoleApiError(f"Request timed out calling {path}: {exc}") from exc
        except httpx.RequestError as exc:
            raise ConsoleApiError(f"Backend unreachable at {self.base_url}: {exc}") from exc

        req_id = resp.headers.get("X-Request-ID")
        if resp.status_code >= 400:
            raise ConsoleApiError(
                _extract_error_detail(resp),
                status_code=resp.status_code,
                request_id=req_id,
            )
        if resp.status_code == 204:
            return None, req_id
        return resp.json(), req_id

    def get_system_live(self) -> dict[str, Any]:
        data, _ = self._request("GET", "/api/v1/system/live")
        return dict(data)

    def get_system_health(self, auth: AuthCredentials | None = None) -> dict[str, Any]:
        try:
            data, _ = self._request("GET", "/api/v1/system/health", auth=auth)
            return dict(data)
        except ConsoleApiError as exc:
            if exc.status_code in (401, 403):
                live = self.get_system_live()
                live["restricted"] = True
                return live
            raise

    def check_router_endpoint_available(self) -> bool:
        try:
            schema, _ = self._request("GET", "/api/v1/openapi.json")
            paths = schema.get("paths") or {}
            return "/api/v1/router/preview" in paths
        except ConsoleApiError:
            return False

    def register(self, email: str, password: str) -> dict[str, Any]:
        data, _ = self._request(
            "POST",
            "/api/v1/auth/register",
            json_body={"email": email, "password": password},
        )
        # Wait briefly if backend yield-dependency commit is still finalizing
        cand = AuthCredentials(auth_type="jwt", secret=data["access_token"])
        for _ in range(6):
            try:
                self.me(cand)
                break
            except ConsoleApiError as exc:
                if exc.status_code == 401:
                    time.sleep(0.08)
                    continue
                raise
        return dict(data)

    def login(self, email: str, password: str) -> dict[str, Any]:
        data, _ = self._request(
            "POST",
            "/api/v1/auth/login",
            json_body={"email": email, "password": password},
        )
        return dict(data)

    def me(self, auth: AuthCredentials) -> dict[str, Any]:
        data, _ = self._request("GET", "/api/v1/auth/me", auth=auth)
        return dict(data)

    def list_models(
        self, auth: AuthCredentials, *, refresh_health: bool = False
    ) -> list[dict[str, Any]]:
        data, _ = self._request(
            "GET",
            "/api/v1/models",
            auth=auth,
            params={"refresh_health": str(refresh_health).lower()},
        )
        return list(data)

    def get_models_health(self, auth: AuthCredentials) -> dict[str, Any]:
        data, _ = self._request("GET", "/api/v1/models/health", auth=auth)
        return dict(data)

    def get_router_health(
        self, auth: AuthCredentials, *, probe: bool = False
    ) -> dict[str, Any]:
        data, _ = self._request(
            "GET",
            "/api/v1/router/health",
            auth=auth,
            params={"probe": str(probe).lower()},
        )
        return dict(data)

    def classify_router(self, auth: AuthCredentials, payload: dict[str, Any]) -> dict[str, Any]:
        data, _ = self._request("POST", "/api/v1/router/classify", auth=auth, json_body=payload)
        return dict(data)

    def preview_router(self, auth: AuthCredentials, payload: dict[str, Any]) -> dict[str, Any]:
        if not self.check_router_endpoint_available():
            raise RouterPendingError(
                "Router preview endpoint (/api/v1/router/preview) is pending Phase 3",
                status_code=501,
            )
        data, _ = self._request("POST", "/api/v1/router/preview", auth=auth, json_body=payload)
        return dict(data)

    def chat_completion(
        self,
        auth: AuthCredentials,
        *,
        model: str,
        messages: list[dict[str, Any]],
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> ExecutionRecord:
        payload: dict[str, Any] = {"model": model, "messages": messages, "stream": False}
        if temperature is not None:
            payload["temperature"] = temperature
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens

        record = ExecutionRecord(
            requested_model=model,
            events=[ExecutionEvent(timestamp=_now_iso(), event="request.sent", detail=model)],
        )
        start = time.perf_counter()
        try:
            data, req_id = self._request(
                "POST", "/api/v1/chat/completions", auth=auth, json_body=payload
            )
        except ConsoleApiError as exc:
            elapsed = round((time.perf_counter() - start) * 1000, 2)
            record.request_id = exc.request_id
            record.status = "error"
            record.error = str(exc)
            record.latency_ms = MetricReading(value=elapsed, unit="ms", source="measured")
            record.events.append(
                ExecutionEvent(timestamp=_now_iso(), event="request.error", detail=str(exc))
            )
            return record

        record.request_id = req_id
        nira = data.get("nira") or {}
        record.resolved_model_id = nira.get("model_id") or data.get("model")
        record.resolved_runtime_model_id = nira.get("runtime_model_id")
        record.runtime = nira.get("runtime")
        record.selection_mode = nira.get("selection_mode")
        record.routing_decision = nira.get("routing")

        choices = data.get("choices") or []
        if choices:
            record.content = (choices[0].get("message") or {}).get("content") or ""

        metrics = nira.get("metrics") or {}
        record.latency_ms = _metric_from_dict(metrics.get("total_latency_ms"), "ms")
        record.ttft_ms = _metric_from_dict(metrics.get("ttft_ms"), "ms")
        _apply_usage(record, metrics.get("usage"))
        if record.total_tokens.source == "unavailable" and isinstance(data.get("usage"), dict):
            u = data["usage"]
            if u.get("total_tokens") is not None:
                record.prompt_tokens = MetricReading(
                    value=u.get("prompt_tokens"), unit="tokens", source="measured"
                )
                record.completion_tokens = MetricReading(
                    value=u.get("completion_tokens"), unit="tokens", source="measured"
                )
                record.total_tokens = MetricReading(
                    value=u.get("total_tokens"), unit="tokens", source="measured"
                )

        record.status = "success"
        record.events.append(
            ExecutionEvent(
                timestamp=_now_iso(),
                event="completion.done",
                detail=f"resolved={record.resolved_model_id} runtime={record.runtime}",
            )
        )
        return record

    def stream_chat(
        self,
        auth: AuthCredentials,
        *,
        model: str,
        messages: list[dict[str, Any]],
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> Iterator[StreamUpdate]:
        payload: dict[str, Any] = {"model": model, "messages": messages, "stream": True}
        if temperature is not None:
            payload["temperature"] = temperature
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens

        record = ExecutionRecord(
            requested_model=model,
            events=[ExecutionEvent(timestamp=_now_iso(), event="stream.open", detail=model)],
        )
        start = time.perf_counter()
        first_token_seen = False
        accumulated: list[str] = []

        try:
            with self._client.stream(
                "POST",
                "/api/v1/chat/stream",
                headers=auth.to_headers(),
                json=payload,
            ) as resp:
                record.request_id = resp.headers.get("X-Request-ID")
                if resp.status_code >= 400:
                    resp.read()
                    err_msg = _extract_error_detail(resp)
                    record.status = "error"
                    record.error = err_msg
                    record.latency_ms = MetricReading(
                        value=round((time.perf_counter() - start) * 1000, 2),
                        unit="ms",
                        source="measured",
                    )
                    record.events.append(
                        ExecutionEvent(
                            timestamp=_now_iso(),
                            event="stream.http_error",
                            detail=f"HTTP {resp.status_code}: {err_msg}",
                        )
                    )
                    yield StreamUpdate(stage="error", record=record.model_copy(deep=True))
                    return

                current_event_type = "message"
                for raw_line in resp.iter_lines():
                    line = raw_line.strip()
                    if not line:
                        current_event_type = "message"
                        continue
                    if line.startswith("event:"):
                        current_event_type = line[6:].strip()
                        continue
                    if not line.startswith("data:"):
                        continue
                    raw_data = line[5:].strip()
                    if raw_data == "[DONE]":
                        if record.status == "running":
                            record.status = "success"
                        if record.latency_ms.source == "unavailable":
                            record.latency_ms = MetricReading(
                                value=round((time.perf_counter() - start) * 1000, 2),
                                unit="ms",
                                source="measured",
                            )
                        record.content = "".join(accumulated)
                        record.events.append(
                            ExecutionEvent(
                                timestamp=_now_iso(),
                                event="stream.done",
                                detail=f"resolved={record.resolved_model_id}",
                            )
                        )
                        yield StreamUpdate(
                            stage="complete",
                            accumulated_text=record.content,
                            record=record.model_copy(deep=True),
                        )
                        return

                    parsed = json.loads(raw_data)
                    if current_event_type == "error" or "error" in parsed:
                        err_obj = parsed.get("error") or {}
                        err_msg = (
                            err_obj.get("message") if isinstance(err_obj, dict) else str(err_obj)
                        )
                        record.status = "error"
                        record.error = err_msg
                        record.events.append(
                            ExecutionEvent(
                                timestamp=_now_iso(), event="stream.error", detail=err_msg
                            )
                        )
                        yield StreamUpdate(
                            stage="error",
                            accumulated_text="".join(accumulated),
                            record=record.model_copy(deep=True),
                        )
                        continue

                    if parsed.get("event") == "start":
                        nira = parsed.get("nira") or {}
                        record.resolved_model_id = nira.get("model_id")
                        if nira.get("runtime_model_id"):
                            record.resolved_runtime_model_id = nira.get("runtime_model_id")
                        record.runtime = nira.get("runtime")
                        record.selection_mode = nira.get("selection_mode")
                        if isinstance(nira.get("routing"), dict):
                            record.routing_decision = nira["routing"]
                        record.events.append(
                            ExecutionEvent(
                                timestamp=_now_iso(),
                                event="stream.start",
                                detail=(
                                    f"resolved={record.resolved_model_id} runtime={record.runtime}"
                                ),
                            )
                        )
                        yield StreamUpdate(
                            stage="start",
                            accumulated_text="",
                            record=record.model_copy(deep=True),
                        )
                        continue

                    nira = parsed.get("nira") or {}
                    if nira.get("model_id"):
                        record.resolved_model_id = nira.get("model_id")
                    if nira.get("runtime"):
                        record.runtime = nira.get("runtime")

                    choices = parsed.get("choices") or []
                    delta_text = ""
                    if choices:
                        delta_text = (choices[0].get("delta") or {}).get("content") or ""
                    if delta_text:
                        accumulated.append(delta_text)
                        if not first_token_seen:
                            first_token_seen = True
                            ttft = round((time.perf_counter() - start) * 1000, 2)
                            record.ttft_ms = MetricReading(value=ttft, unit="ms", source="measured")
                            record.events.append(
                                ExecutionEvent(
                                    timestamp=_now_iso(),
                                    event="stream.first_token",
                                    detail=f"ttft={ttft} ms",
                                )
                            )

                    if isinstance(nira.get("metrics"), dict):
                        m = nira["metrics"]
                        record.latency_ms = _metric_from_dict(m.get("total_latency_ms"), "ms")
                        if (m.get("ttft_ms") or {}).get("value") is not None:
                            record.ttft_ms = _metric_from_dict(m.get("ttft_ms"), "ms")
                        _apply_usage(record, m.get("usage"))

                    record.content = "".join(accumulated)
                    yield StreamUpdate(
                        stage="delta",
                        delta=delta_text,
                        accumulated_text=record.content,
                        record=record.model_copy(deep=True),
                    )
        except httpx.TimeoutException as exc:
            record.status = "error"
            record.error = f"Stream timed out: {exc}"
            record.events.append(
                ExecutionEvent(timestamp=_now_iso(), event="stream.timeout", detail=str(exc))
            )
            yield StreamUpdate(
                stage="error",
                accumulated_text="".join(accumulated),
                record=record.model_copy(deep=True),
            )
        except httpx.RequestError as exc:
            record.status = "error"
            record.error = f"Backend connection lost: {exc}"
            record.events.append(
                ExecutionEvent(timestamp=_now_iso(), event="stream.connect_error", detail=str(exc))
            )
            yield StreamUpdate(
                stage="error",
                accumulated_text="".join(accumulated),
                record=record.model_copy(deep=True),
            )
