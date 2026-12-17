"""InnerTube response parsing and Invidious-compatible enrichment."""

from __future__ import annotations

import copy
import logging

import httpx

from choco.cache import TTLCache
from choco.errors import log_upstream_failure
from choco.http_client import get_client
from choco.settings import INNERTUBE_BASE

_continuation_cache: TTLCache[tuple[str, str, str], str] = TTLCache(
    default_ttl=600,
    max_entries=1000,
)


def set_continuation(channel_id: str, tab: str, inv_cont: str, innertube_key: str) -> None:
    _continuation_cache.set((channel_id, tab, inv_cont), innertube_key)


def get_continuation(channel_id: str, tab: str, inv_cont: str) -> str | None:
    return _continuation_cache.get((channel_id, tab, inv_cont))


def extract_videos(data: dict) -> tuple[list[dict], str | None]:
    """Parse an InnerTube channel-tab response.

    Returns ``(videos, raw_continuation_token)``.
    """

    result: list[dict] = []
    raw_cont_token = data.get("_rawContToken") or None

    contents = data.get("current_tab", {}).get("content", {}).get("contents", [])
    for item in contents:
        if not isinstance(item, dict):
            continue
        if item.get("type") == "ContinuationItem":
            if not raw_cont_token:
                raw_cont_token = item.get("endpoint", {}).get("payload", {}).get("token")
            continue
        content = item.get("content", {})
        if not isinstance(content, dict) or content.get("content_type") != "VIDEO":
            continue
        video_id = content.get("content_id")
        if not video_id:
            continue
        title_obj = content.get("metadata", {}).get("title", {})
        title = title_obj.get("text", "") if isinstance(title_obj, dict) else str(title_obj)
        result.append({"videoId": video_id, "title": title})

    if not result:
        for item in data.get("videos") or data.get("items") or []:
            if not isinstance(item, dict):
                continue
            video_id = item.get("videoId") or item.get("id")
            if not video_id:
                continue
            title_obj = item.get("title", {})
            title = title_obj.get("text", "") if isinstance(title_obj, dict) else str(title_obj)
            result.append({"videoId": video_id, "title": title})

    return result, raw_cont_token


async def fetch_videos(channel_id: str, tab: str) -> tuple[list[dict], str | None]:
    tab_map = {"videos": "videos", "shorts": "shorts", "streams": "live", "latest": "videos"}
    innertube_tab = tab_map.get(tab, "videos")
    try:
        client = await get_client()
        response = await client.get(
            f"{INNERTUBE_BASE}/channel/{channel_id}/{innertube_tab}",
            timeout=httpx.Timeout(30.0),
        )
        response.raise_for_status()
        return extract_videos(response.json())
    except Exception as exc:
        log_upstream_failure(
            "innertube",
            "channel-videos",
            exc,
            level=logging.DEBUG,
            channel_id=channel_id,
            tab=tab,
        )
        return [], None


async def fetch_continuation(raw_token: str) -> tuple[list[dict], str | None]:
    try:
        client = await get_client()
        response = await client.get(
            f"{INNERTUBE_BASE}/channel/continue-raw",
            params={"token": raw_token},
            timeout=httpx.Timeout(30.0),
        )
        response.raise_for_status()
        return extract_videos(response.json())
    except Exception as exc:
        log_upstream_failure(
            "innertube", "channel-continue", exc, level=logging.DEBUG
        )
        return [], None


def to_invidious(innertube_items: list[dict], channel_id: str = "") -> list[dict]:
    """Convert InnerTube video items to the Invidious-compatible shape."""

    return [
        {
            "videoId": item["videoId"],
            "title": item["title"],
            "author": "",
            "authorId": channel_id,
            "lengthSeconds": 0,
            "viewCount": 0,
            "publishedText": "",
            "authorThumbnails": [],
        }
        for item in innertube_items
    ]


def apply_enrichment(data, innertube_items: list[dict], channel_id: str):
    """Fill missing Invidious video IDs from InnerTube data.

    The input is copied before mutation so cached provider responses cannot be
    polluted by a single request's enrichment.
    """

    if not innertube_items:
        return data

    data = copy.deepcopy(data)
    is_list = isinstance(data, list)
    items = data if is_list else data.get("videos", [])

    valid_items = [item for item in items if not item.get("errorMessage")]
    items_needing_id = [
        item for item in valid_items if not item.get("videoId") and item.get("title")
    ]

    if not items_needing_id and valid_items:
        return data

    if not valid_items:
        fallback = to_invidious(innertube_items, channel_id)
        return fallback if is_list else {"videos": fallback, "continuation": None}

    title_map: dict[str, str] = {}
    for item in innertube_items:
        title = item.get("title", "").strip()
        video_id = item.get("videoId")
        if title and video_id:
            title_map[title] = video_id
            for length in (80, 60, 40, 20):
                if len(title) >= length:
                    title_map[title[:length]] = video_id

    for item in items_needing_id:
        title = item.get("title", "").strip()
        video_id = title_map.get(title)
        if not video_id:
            for length in (80, 60, 40, 20):
                video_id = title_map.get(title[:length])
                if video_id:
                    break
        if not video_id:
            for known_title, known_id in title_map.items():
                min_len = min(len(known_title), len(title), 25)
                if min_len >= 15 and known_title[:min_len] == title[:min_len]:
                    video_id = known_id
                    break
        if video_id:
            item["videoId"] = video_id

    return data
