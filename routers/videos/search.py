import logging
import random

import httpx
from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from choco.cache import TTLCache
from choco.errors import log_upstream_failure, upstream_error_response
from choco.http_client import get_client
from choco.settings import PIPED_INSTANCES, PIPED_INSTANCE_URLS, YOUTUBEI_INSTANCES

router = APIRouter()

# ── Piped search / suggestions ────────────────────────────────────────────────

_piped_instance_cache: TTLCache[str, list[str]] = TTLCache(
    default_ttl=10 * 60,
    max_entries=2,
    copy_values=True,
)


async def _load_piped_instances(endpoint: str) -> list[str]:
    url = PIPED_INSTANCE_URLS.get(endpoint)
    if url:
        try:
            client = await get_client()
            resp = await client.get(url, timeout=httpx.Timeout(8.0))
            if resp.is_success:
                data = resp.json()
                instances = data.get("working_instances", [])
                if isinstance(instances, list) and instances:
                    return [str(instance).rstrip("/") for instance in instances]
        except Exception as exc:
            log_upstream_failure(
                "piped",
                "instance-discovery",
                exc,
                level=logging.DEBUG,
                endpoint=endpoint,
            )
    return list(PIPED_INSTANCES)


async def _get_piped_instances(endpoint: str) -> list[str]:
    return await _piped_instance_cache.get_or_load(
        endpoint,
        lambda: _load_piped_instances(endpoint),
    )


def _normalize_piped_item(item: dict) -> dict | None:
    t = item.get("type", "")
    url = item.get("url", "") or ""
    if t == "stream":
        video_id = ""
        if "?v=" in url:
            video_id = url.split("?v=")[-1].split("&")[0]
        elif "/watch?v=" in url:
            video_id = url.split("/watch?v=")[-1].split("&")[0]
        if not video_id:
            return None
        uploader_url = item.get("uploaderUrl", "") or ""
        author_id = uploader_url.split("/channel/")[-1].split("/")[0] if "/channel/" in uploader_url else ""
        uploaded = item.get("uploaded", 0) or 0
        thumb = item.get("thumbnail", "") or ""
        return {
            "type": "video",
            "videoId": video_id,
            "title": item.get("title", ""),
            "author": item.get("uploaderName", ""),
            "authorId": author_id,
            "authorUrl": uploader_url,
            "lengthSeconds": item.get("duration", 0) or 0,
            "viewCount": item.get("views", 0) or 0,
            "published": uploaded // 1000 if uploaded else 0,
            "videoThumbnails": [{"quality": "medium", "url": thumb}] if thumb else [],
            "description": item.get("shortDescription", "") or "",
            "_source": "piped",
        }
    elif t == "channel":
        channel_id = url.split("/channel/")[-1].split("/")[0] if "/channel/" in url else ""
        thumb = item.get("thumbnail", "") or ""
        return {
            "type": "channel",
            "authorId": channel_id,
            "author": item.get("name", "") or item.get("title", ""),
            "description": item.get("description", "") or "",
            "authorThumbnails": [{"quality": "medium", "url": thumb}] if thumb else [],
            "subCount": item.get("subscribers", 0) or 0,
            "_source": "piped",
        }
    elif t == "playlist":
        playlist_id = url.split("?list=")[-1].split("&")[0] if "?list=" in url else ""
        thumb = item.get("thumbnail", "") or ""
        return {
            "type": "playlist",
            "playlistId": playlist_id,
            "title": item.get("name", "") or item.get("title", ""),
            "author": item.get("uploaderName", "") or "",
            "videoCount": item.get("videos", 0) or 0,
            "playlistThumbnail": thumb,
            "_source": "piped",
        }
    return None


_search_cache: TTLCache[str, dict] = TTLCache(default_ttl=60, max_entries=200)
_suggest_cache: TTLCache[str, dict] = TTLCache(default_ttl=30, max_entries=200)


@router.get("/api/piped-search")
async def api_piped_search(
    q: str = Query(...),
    filter: str = Query(default="all"),
    nextpage: str | None = Query(default=None),
):
    cache_key = f"{q}:{filter}:{nextpage or ''}"
    cached = _search_cache.get(cache_key)
    if cached is not None:
        return JSONResponse(cached)

    instances = await _get_piped_instances("search")
    client = await get_client()
    for instance in instances:
        try:
            params: dict = {"q": q, "filter": filter}
            if nextpage:
                params["nextpage"] = nextpage
            resp = await client.get(
                f"{instance}/search",
                params=params,
                timeout=httpx.Timeout(10.0),
            )
            if not resp.is_success:
                log_upstream_failure(
                    "piped",
                    "search",
                    level=logging.DEBUG,
                    instance=instance,
                    upstream_status=resp.status_code,
                )
                continue
            raw = resp.json()
            items = raw.get("items", [])
            results = [r for item in items if (r := _normalize_piped_item(item)) is not None]
            data = {
                "results": results,
                "nextpage": raw.get("nextpage"),
                "_source": "piped",
                "_instance": instance,
            }
            if results:
                _search_cache.set(cache_key, data)
            return JSONResponse(data)
        except Exception as exc:
            log_upstream_failure(
                "piped", "search", exc, level=logging.DEBUG, instance=instance
            )
    return upstream_error_response(
        "piped", "search", message="検索できませんでした"
    )


# ── YouTubei.js search ────────────────────────────────────────────────────────

_yj_cache: TTLCache[str, dict] = TTLCache(default_ttl=60, max_entries=150)


def _normalize_yj_item(item: dict) -> dict | None:
    t = item.get("type", "")
    item_id = item.get("id", "")
    if not item_id:
        return None
    thumb = item.get("thumbnail", "")
    if t in ("video", "short"):
        return {
            "type": "video",
            "videoId": item_id,
            "title": item.get("title", ""),
            "author": item.get("author", ""),
            "authorId": "",
            "lengthSeconds": item.get("duration", 0) or 0,
            "viewCount": item.get("views", 0) or 0,
            "publishedText": str(item.get("published", "") or ""),
            "videoThumbnails": [{"quality": "medium", "url": thumb}] if thumb else [],
            "isShort": t == "short",
            "_source": "youtubei",
        }
    elif t == "channel":
        return {
            "type": "channel",
            "authorId": item_id,
            "author": item.get("title", "") or item.get("author", ""),
            "description": "",
            "authorThumbnails": [{"quality": "medium", "url": thumb}] if thumb else [],
            "subCount": 0,
            "_source": "youtubei",
        }
    elif t == "playlist":
        return {
            "type": "playlist",
            "playlistId": item_id,
            "title": item.get("title", ""),
            "author": item.get("author", ""),
            "videoCount": 0,
            "playlistThumbnail": thumb,
            "_source": "youtubei",
        }
    return None


@router.get("/api/yj-search")
async def api_yj_search(
    q: str = Query(...),
    page: int = Query(default=1),
    filter: str = Query(default="all"),
):
    cache_key = f"yj:{q}:{page}:{filter}"
    cached = _yj_cache.get(cache_key)
    if cached is not None:
        return JSONResponse(cached)

    instance = random.choice(YOUTUBEI_INSTANCES)
    client = await get_client()
    params: dict = {"q": q, "page": page}
    if filter and filter != "all":
        params[filter] = "true"

    try:
        resp = await client.get(
            f"{instance}/yj/search",
            params=params,
            timeout=httpx.Timeout(15.0),
        )
        if not resp.is_success:
            return upstream_error_response(
                "youtubei",
                "search",
                message="検索できませんでした",
                instance=instance,
                upstream_status=resp.status_code,
            )
        raw = resp.json()
        results_raw = raw.get("results", [])
        results = [r for item in results_raw if (r := _normalize_yj_item(item)) is not None]
        data = {
            "results": results,
            "page": raw.get("page", page),
            "count": raw.get("count", len(results)),
            "_source": "youtubei",
            "_instance": instance,
        }
        if results:
            _yj_cache.set(cache_key, data)
        return JSONResponse(data)
    except Exception as exc:
        return upstream_error_response(
            "youtubei", "search", exc, message="検索できませんでした", instance=instance
        )


@router.get("/api/piped-suggestions")
async def api_piped_suggestions(q: str = Query(...)):
    cached = _suggest_cache.get(q)
    if cached is not None:
        return JSONResponse(cached)

    instances = await _get_piped_instances("suggestions")
    client = await get_client()
    for instance in instances:
        try:
            resp = await client.get(
                f"{instance}/suggestions",
                params={"query": q},
                timeout=httpx.Timeout(6.0),
            )
            if not resp.is_success:
                log_upstream_failure(
                    "piped",
                    "suggestions",
                    level=logging.DEBUG,
                    instance=instance,
                    upstream_status=resp.status_code,
                )
                continue
            data = resp.json()
            result = {"suggestions": data if isinstance(data, list) else []}
            _suggest_cache.set(q, result)
            return JSONResponse(result)
        except Exception as exc:
            log_upstream_failure(
                "piped",
                "suggestions",
                exc,
                level=logging.DEBUG,
                instance=instance,
            )
    return JSONResponse({"suggestions": []})
