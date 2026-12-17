"""Logging setup and lightweight API request logging."""

from __future__ import annotations

import logging
import os
import time
import uuid

from starlette.middleware.base import BaseHTTPMiddleware

logger = logging.getLogger("choco.request")
_configured = False


def configure_logging() -> None:
    global _configured
    if _configured:
        return
    level_name = os.environ.get("LOG_LEVEL", "INFO").upper()
    level = getattr(logging, level_name, logging.INFO)
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    # httpx logs full URLs at INFO, including query strings.
    logging.getLogger("httpx").setLevel(max(level, logging.WARNING))
    _configured = True


class RequestLoggingMiddleware(BaseHTTPMiddleware):
    """Log API/proxy requests with a request ID, excluding query strings."""

    async def dispatch(self, request, call_next):
        path = request.url.path
        if not path.startswith(("/api/", "/proxy/")):
            return await call_next(request)

        request_id = request.headers.get("x-request-id") or uuid.uuid4().hex[:12]
        started = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception:
            duration_ms = (time.perf_counter() - started) * 1000
            logger.exception(
                "request failed request_id=%s method=%s path=%s duration_ms=%.1f",
                request_id,
                request.method,
                path,
                duration_ms,
            )
            raise

        duration_ms = (time.perf_counter() - started) * 1000
        response.headers["X-Request-ID"] = request_id
        logger.info(
            "request request_id=%s method=%s path=%s status=%s duration_ms=%.1f",
            request_id,
            request.method,
            path,
            response.status_code,
            duration_ms,
        )
        return response
