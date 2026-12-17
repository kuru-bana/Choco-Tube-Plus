"""Cached YouTube Education parameter lookup."""

from __future__ import annotations

import asyncio

from choco.cache import TTLCache
from choco.http_client import get_client
from choco.settings import EDU_PARAMS_URLS

_cache: TTLCache[str, list[dict]] = TTLCache(
    default_ttl=30 * 60,
    max_entries=1,
    copy_values=True,
)


async def _fetch_edu_params() -> list[dict]:
    client = await get_client()
    responses = await asyncio.gather(
        *[client.get(entry["url"], timeout=8) for entry in EDU_PARAMS_URLS],
        return_exceptions=True,
    )
    result: list[dict] = []
    for entry, response in zip(EDU_PARAMS_URLS, responses):
        if isinstance(response, Exception) or not response.is_success:
            result.append({"label": entry["label"], "value": ""})
            continue
        try:
            data = response.json()
        except ValueError:
            data = {}
        result.append({"label": entry["label"], "value": data.get("value", "")})
    return result


async def get_edu_params() -> list[dict]:
    return await _cache.get_or_load(
        "data",
        _fetch_edu_params,
        cache_if=lambda values: any(item.get("value") for item in values),
    )


def cached_edu_params() -> list[dict]:
    """Return the last fetched parameters without starting a network request."""

    return _cache.get("data") or []
