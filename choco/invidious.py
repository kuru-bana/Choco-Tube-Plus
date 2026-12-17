"""Invidious instance discovery and parallel proxy requests."""

from __future__ import annotations

import asyncio
import logging
import re

import httpx

from choco.cache import TTLCache
from choco.errors import log_upstream_failure
from choco.http_client import get_client
from choco.settings import INVIDIOUS_LIST_URL

INSTANCE_CACHE_TTL = 5 * 60
_instance_cache: TTLCache[str, list[str]] = TTLCache(
    default_ttl=INSTANCE_CACHE_TTL,
    max_entries=1,
    copy_values=True,
)

_PROXY_TTL = {
    "video": 180,
    "trending": 300,
    "trending_music": 300,
    "trending_gaming": 300,
    "trending_news": 300,
    "trending_movies": 300,
    "search": 60,
    "search_suggestions": 30,
    "channel": 120,
    "channel_videos": 120,
    "channel_shorts": 120,
    "channel_streams": 120,
    "channel_latest": 120,
    "popular": 300,
    "hashtag": 90,
    "comments": 120,
    "playlist": 180,
}
_PROXY_DEFAULT_TTL = 60
_proxy_cache: TTLCache[str, dict] = TTLCache(max_entries=150, copy_values=True)

CHANNEL_VIDEO_CATEGORIES = {
    "channel_videos",
    "channel_shorts",
    "channel_streams",
    "channel_latest",
}
CHANNEL_TAB_RE = re.compile(r"^/api/channels/([^/?]+)/(videos|shorts|streams|latest)")


def _normalize_instances(value) -> list[str]:
    if not isinstance(value, list):
        return []
    instances: list[str] = []
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, str):
            continue
        base = item.strip().rstrip("/")
        if not base.startswith(("https://", "http://")) or base in seen:
            continue
        seen.add(base)
        instances.append(base)
    return instances


async def _fetch_instance_list() -> list[str]:
    client = await get_client()
    response = await client.get(INVIDIOUS_LIST_URL, timeout=10)
    response.raise_for_status()
    return _normalize_instances(response.json())


async def fetch_instance_list() -> list[str]:
    """Fetch the instance list, falling back to a stale copy on failure."""

    cached = _instance_cache.get("instances")
    if cached is not None:
        return cached
    try:
        instances = await _instance_cache.get_or_load(
            "instances",
            _fetch_instance_list,
            cache_if=bool,
        )
    except Exception as exc:
        stale = _instance_cache.peek_stale("instances")
        if stale:
            log_upstream_failure(
                "invidious", "instance-list", exc, level=logging.DEBUG
            )
            return stale
        raise
    if instances:
        return instances
    return _instance_cache.peek_stale("instances") or instances


async def get_instances(category: str | None = None) -> list[str]:
    """Return instances for a category.

    The upstream list is currently shared by every category; keeping the
    category argument preserves the existing call sites if that changes.
    """

    del category
    return await fetch_instance_list()


async def get_video_back_instances() -> list[str]:
    return await fetch_instance_list()


_RETRYABLE = (
    httpx.RemoteProtocolError,
    httpx.LocalProtocolError,
    httpx.ConnectError,
)


async def _try_instance(base: str, invidious_path: str) -> dict:
    client = await get_client()
    for attempt in range(2):
        try:
            response = await client.get(base + invidious_path)
            response.raise_for_status()
            return {"data": response.json(), "used_instance": base}
        except _RETRYABLE:
            if attempt == 0:
                continue
            raise
    raise RuntimeError("unreachable")


def _has_valid_videos(data) -> bool:
    items = data if isinstance(data, list) else data.get("videos", [])
    return any(
        not item.get("errorMessage") and (item.get("videoId") or item.get("title"))
        for item in items
        if isinstance(item, dict)
    )


def _has_valid_stream(data) -> bool:
    if not isinstance(data, dict):
        return False
    streams = data.get("formatStreams") or data.get("adaptiveFormats") or []
    return any(isinstance(stream, dict) and stream.get("url") for stream in streams)


def _is_valid_proxy_data(data) -> bool:
    if data is None:
        return False
    if isinstance(data, dict):
        return bool(data) and not data.get("error")
    if isinstance(data, list):
        return bool(data)
    return True


async def _race_instances(
    instances: list[str],
    invidious_path: str,
    *,
    prefer_valid_videos: bool,
    prefer_valid_stream: bool,
) -> dict:
    task_to_base = {
        asyncio.create_task(_try_instance(base, invidious_path)): base
        for base in instances
    }
    pending = set(task_to_base)
    errors: list[str] = []
    winner: dict | None = None
    fallback: dict | None = None

    try:
        while pending:
            done, pending = await asyncio.wait(
                pending,
                return_when=asyncio.FIRST_COMPLETED,
            )
            for task in done:
                exc = task.exception()
                if exc is not None:
                    errors.append(
                        f"{task_to_base.get(task, '?')}:{str(exc) or type(exc).__name__}"
                    )
                    continue

                result = task.result()
                if prefer_valid_videos:
                    if _has_valid_videos(result["data"]):
                        winner = winner or result
                    else:
                        fallback = fallback or result
                elif prefer_valid_stream:
                    if _has_valid_stream(result["data"]):
                        winner = winner or result
                    else:
                        fallback = fallback or result
                else:
                    winner = winner or result
            if winner is not None:
                break
    finally:
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

    best = winner or fallback
    if best is None:
        raise RuntimeError("All instances failed: " + ", ".join(errors))
    return best


async def proxy_parallel(
    category: str,
    invidious_path: str,
    exclude_list: list[str] | None = None,
    prefer_valid_videos: bool = False,
    prefer_valid_stream: bool = False,
    override_instances: list[str] | None = None,
    no_cache: bool = False,
) -> dict:
    """Race Invidious instances and return the first usable response."""

    async def load() -> dict:
        instances = (
            override_instances
            if override_instances is not None
            else await get_instances(category)
        )
        if exclude_list:
            instances = [
                base
                for base in instances
                if not any(excluded in base or base in excluded for excluded in exclude_list)
            ]
        if not instances:
            raise RuntimeError(
                f'No working instances for category "{category}" after exclusions'
            )
        return await _race_instances(
            instances,
            invidious_path,
            prefer_valid_videos=prefer_valid_videos,
            prefer_valid_stream=prefer_valid_stream,
        )

    cacheable = not no_cache and not exclude_list and override_instances is None
    if not cacheable:
        return await load()

    cache_key = (
        f"{category}:{int(prefer_valid_videos)}:{int(prefer_valid_stream)}:"
        f"{invidious_path}"
    )
    return await _proxy_cache.get_or_load(
        cache_key,
        load,
        ttl=_PROXY_TTL.get(category, _PROXY_DEFAULT_TTL),
        cache_if=lambda result: _is_valid_proxy_data(result.get("data")),
    )


def map_path(app_path: str) -> tuple[str, str]:
    """Map an application API path to ``(category, invidious_path)``."""

    match = re.match(
        r"^/api/trending/(music|gaming|news|movies)([?].*)?$",
        app_path,
        re.IGNORECASE,
    )
    if match:
        type_name = match.group(1).lower()
        query = match.group(2) or ""
        type_map = {
            "music": "Music",
            "gaming": "Gaming",
            "news": "News",
            "movies": "Movies",
        }
        separator = "&" if query else "?"
        return (
            f"trending_{type_name}",
            f"/api/v1/trending{query}{separator}type={type_map[type_name]}",
        )

    match = re.match(r"^/api/stream/([^?]+)(.*)", app_path)
    if match:
        return "video", f"/api/v1/videos/{match.group(1)}{match.group(2)}"

    if app_path.startswith("/api/search/suggestions"):
        return (
            "search_suggestions",
            "/api/v1/search/suggestions" + app_path[len("/api/search/suggestions") :],
        )

    match = re.match(
        r"^/api/channels/([^/?]+)/(videos|shorts|streams|latest|playlists|comments|search)(.*)",
        app_path,
    )
    if match:
        sub = match.group(2)
        return f"channel_{sub}", f"/api/v1/channels/{match.group(1)}/{sub}{match.group(3)}"

    prefix_map = (
        ("/api/trending", "trending"),
        ("/api/search", "search"),
        ("/api/channels", "channel"),
        ("/api/videos", "video"),
        ("/api/playlists", "playlist"),
        ("/api/mixes", "mix"),
        ("/api/hashtag", "hashtag"),
        ("/api/comments", "comments"),
        ("/api/transcripts", "transcripts"),
        ("/api/captions", "captions"),
        ("/api/annotations", "annotations"),
        ("/api/clip", "clip"),
        ("/api/resolveurl", "resolveurl"),
        ("/api/popular", "popular"),
        ("/api/stats", "stats"),
    )
    for prefix, category in prefix_map:
        if app_path.startswith(prefix):
            return category, "/api/v1" + app_path[4:]

    return "video", "/api/v1" + app_path[4:]
