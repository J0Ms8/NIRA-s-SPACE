import logging
import uuid
from typing import Any

from fastapi import FastAPI, Request, status
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.observability.logging import request_id_ctx

try:
    from minio.error import MinioException
except ImportError:  # pragma: no cover
    MinioException = None  # type: ignore[assignment,misc]

try:
    from urllib3.exceptions import HTTPError as Urllib3HTTPError
except ImportError:  # pragma: no cover
    Urllib3HTTPError = None  # type: ignore[assignment,misc]

logger = logging.getLogger("nira.gateway.errors")


def _resolve_request_id(request: Request) -> str:
    ctx_id = request_id_ctx.get()
    if ctx_id:
        return ctx_id
    header_id = (request.headers.get("X-Request-ID") or "").strip()
    if header_id:
        return header_id[:128]
    state_id = getattr(request.state, "request_id", None)
    if isinstance(state_id, str) and state_id:
        return state_id
    return str(uuid.uuid4())


def _error_response(
    request: Request,
    *,
    status_code: int,
    detail: Any,
    error_type: str,
    extra_headers: dict[str, str] | None = None,
) -> JSONResponse:
    req_id = _resolve_request_id(request)
    headers: dict[str, str] = {}
    if extra_headers:
        headers.update({str(k): str(v) for k, v in extra_headers.items()})
    rl_headers = getattr(request.state, "rate_limit_headers", None)
    if isinstance(rl_headers, dict):
        for k, v in rl_headers.items():
            headers.setdefault(str(k), str(v))
    headers["X-Request-ID"] = req_id
    return JSONResponse(
        status_code=status_code,
        content={
            "detail": detail,
            "error_type": error_type,
            "request_id": req_id,
        },
        headers=headers,
    )


def register_exception_handlers(app: FastAPI) -> None:
    """Register global sanitized JSON exception handlers with X-Request-ID propagation."""

    @app.exception_handler(StarletteHTTPException)
    async def _http_exception_handler(
        request: Request, exc: StarletteHTTPException
    ) -> JSONResponse:
        if exc.status_code == status.HTTP_503_SERVICE_UNAVAILABLE:
            error_type = "service_unavailable"
        elif exc.status_code >= 500:
            error_type = "internal_error"
        else:
            error_type = "http_error"

        detail: Any = exc.detail
        if exc.status_code >= 500 and not isinstance(detail, str):
            detail = "Service error"

        return _error_response(
            request,
            status_code=exc.status_code,
            detail=detail,
            error_type=error_type,
            extra_headers=dict(exc.headers) if exc.headers else None,
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_exception_handler(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        sanitized_errors = [
            {
                "loc": err.get("loc"),
                "msg": err.get("msg"),
                "type": err.get("type"),
            }
            for err in exc.errors()
        ]
        return _error_response(
            request,
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=jsonable_encoder(sanitized_errors),
            error_type="http_error",
        )

    @app.exception_handler(SQLAlchemyError)
    async def _sqlalchemy_exception_handler(
        request: Request, exc: SQLAlchemyError
    ) -> JSONResponse:
        req_id = _resolve_request_id(request)
        logger.error(
            "Database failure on %s %s (request_id=%s, error_class=%s)",
            request.method,
            request.url.path,
            req_id,
            exc.__class__.__name__,
        )
        return _error_response(
            request,
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database service temporarily unavailable",
            error_type="service_unavailable",
        )

    async def _storage_exception_handler(
        request: Request, exc: Exception
    ) -> JSONResponse:
        req_id = _resolve_request_id(request)
        logger.error(
            "Object storage failure on %s %s (request_id=%s, error_class=%s)",
            request.method,
            request.url.path,
            req_id,
            exc.__class__.__name__,
        )
        return _error_response(
            request,
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Object storage temporarily unavailable",
            error_type="service_unavailable",
        )

    if MinioException is not None:
        app.add_exception_handler(MinioException, _storage_exception_handler)
    if Urllib3HTTPError is not None:
        app.add_exception_handler(Urllib3HTTPError, _storage_exception_handler)

    @app.exception_handler(ConnectionError)
    @app.exception_handler(TimeoutError)
    async def _connection_exception_handler(
        request: Request, exc: Exception
    ) -> JSONResponse:
        req_id = _resolve_request_id(request)
        logger.error(
            "Upstream dependency connection failure on %s %s (request_id=%s, error_class=%s)",
            request.method,
            request.url.path,
            req_id,
            exc.__class__.__name__,
        )
        return _error_response(
            request,
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Service temporarily unavailable",
            error_type="service_unavailable",
        )

    @app.exception_handler(Exception)
    async def _unhandled_exception_handler(
        request: Request, exc: Exception
    ) -> JSONResponse:
        req_id = _resolve_request_id(request)
        logger.exception(
            "Unhandled exception on %s %s (request_id=%s, error_class=%s)",
            request.method,
            request.url.path,
            req_id,
            exc.__class__.__name__,
        )
        return _error_response(
            request,
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An unexpected internal error occurred",
            error_type="internal_error",
        )
