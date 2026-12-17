"""Common upstream-error responses and failure logging.

Clients keep receiving the historical ``{"error": ...}`` shape.  Provider and
operation names are added for debugging, while raw exception text stays in
server logs instead of being returned to the browser.
"""

from __future__ import annotations

import logging
from typing import Any
from urllib.parse import urlparse

import httpx
from fastapi.responses import JSONResponse

logger = logging.getLogger("choco.upstream")


class UpstreamError(Exception):
    """An upstream failure with a safe message for API clients."""

    def __init__(
        self,
        provider: str,
        operation: str,
        message: str = "上流サービスから取得できませんでした",
        *,
        status_code: int = 502,
        cause: BaseException | None = None,
    ) -> None:
        super().__init__(message)
        self.provider = provider
        self.operation = operation
        self.message = message
        self.status_code = status_code
        self.cause = cause


def _safe_context_value(value: Any) -> str:
    text = str(value)
    parsed = urlparse(text)
    if parsed.scheme in {"http", "https"} and parsed.hostname:
        # Instance identity is useful; paths and query strings are not.
        return parsed.hostname
    return text[:120]


def log_upstream_failure(
    provider: str,
    operation: str,
    exc: BaseException | None = None,
    *,
    level: int = logging.WARNING,
    **context: Any,
) -> None:
    """Log an upstream failure without leaking URLs, queries or secrets."""

    fields = [f"provider={provider}", f"operation={operation}"]
    if exc is not None:
        fields.append(f"error_type={type(exc).__name__}")
        if isinstance(exc, httpx.HTTPStatusError):
            fields.append(f"upstream_status={exc.response.status_code}")
        elif isinstance(exc, httpx.TimeoutException):
            fields.append("upstream_status=timeout")
    for key, value in context.items():
        if value is not None:
            fields.append(f"{key}={_safe_context_value(value)}")
    logger.log(level, "upstream failure %s", " ".join(fields))


def error_payload(
    message: str,
    *,
    provider: str | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {"error": message}
    if provider:
        payload["provider"] = provider
    if extra:
        payload.update(extra)
    return payload


def upstream_error_response(
    provider: str,
    operation: str,
    exc: BaseException | None = None,
    *,
    message: str = "上流サービスから取得できませんでした",
    status_code: int = 502,
    extra: dict[str, Any] | None = None,
    log: bool = True,
    **context: Any,
) -> JSONResponse:
    if log:
        log_upstream_failure(provider, operation, exc, **context)
    return JSONResponse(
        error_payload(message, provider=provider, extra=extra),
        status_code=status_code,
    )


def upstream_error_handler(_request, exc: UpstreamError) -> JSONResponse:
    return upstream_error_response(
        exc.provider,
        exc.operation,
        exc.cause,
        message=exc.message,
        status_code=exc.status_code,
    )
