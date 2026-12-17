"""Shared HTTP client lifecycle."""

from __future__ import annotations

import asyncio

import httpx

CLIENT_TIMEOUT = httpx.Timeout(connect=5.0, read=18.0, write=5.0, pool=5.0)
CLIENT_LIMITS = httpx.Limits(max_keepalive_connections=20, keepalive_expiry=30.0)

_client: httpx.AsyncClient | None = None
_client_lock = asyncio.Lock()


def create_client(**overrides) -> httpx.AsyncClient:
    """Create a client with the application's default timeout and pool limits."""

    options = {
        "timeout": CLIENT_TIMEOUT,
        "limits": CLIENT_LIMITS,
        "follow_redirects": True,
    }
    options.update(overrides)
    return httpx.AsyncClient(**options)


async def get_client() -> httpx.AsyncClient:
    """Return the shared client, recreating it if it was closed."""

    global _client
    if _client is not None and not _client.is_closed:
        return _client
    async with _client_lock:
        if _client is None or _client.is_closed:
            _client = create_client()
        return _client


async def close_client() -> None:
    global _client
    async with _client_lock:
        if _client is not None and not _client.is_closed:
            await _client.aclose()
        _client = None
