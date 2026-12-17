"""Video metadata endpoint racing Invidious and Piped."""

import asyncio
import re
from urllib.parse import quote

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from choco.cache import TTLCache
from choco.errors import log_upstream_failure, upstream_error_response
from choco.invidious import proxy_parallel
from routers.videos.piped import _fetch_piped_info

router = APIRouter()

_videoinfo_cache: TTLCache[str, dict] = TTLCache(
    default_ttl=600,
    max_entries=300,
    copy_values=True,
)


def _related_from_search(data, video_id: str) -> list[dict]:
    """Pick usable related videos out of an Invidious search response."""
    if not isinstance(data, list):
        return []
    related = []
    for item in data:
        if not isinstance(item, dict):
            continue
        if item.get("type") not in (None, "video"):
            continue
        item_id = item.get("videoId")
        if not item_id or item_id == video_id or not item.get("title"):
            continue
        related.append(item)
        if len(related) >= 20:
            break
    return related


def _has_author_icon(result: dict) -> bool:
    thumbs = result.get("authorThumbnails") or []
    return any(isinstance(t, dict) and t.get("url") for t in thumbs)


def _has_sub_count(result: dict) -> bool:
    if result.get("subCount"):
        return True
    text = str(result.get("subCountText") or "").strip()
    return bool(text) and text != "-"


def _clean_title_query(title: str) -> str:
    """Exact title+author searches often return only the video itself.
    Drop bracketed decorations and symbols so search finds neighbours."""
    cleaned = re.sub(r"[【\[（(][^】\]）)]*[】\]）)]", " ", title)
    cleaned = re.sub(r'[×✕/／|｜・:：~〜!！?？"\'“”‘’]', ' ', cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


async def _enrich_video_info(result: dict, video_id: str) -> dict:
    """Some instances (e.g. darkness.services) answer fast but with
    recommendedVideos=[], authorThumbnails with empty URLs and
    subCountText="-".  Fill those gaps from the channel endpoint and,
    for related videos, a cleaned-title search."""
    needs_related = not result.get("recommendedVideos")
    needs_author = not _has_author_icon(result) or not _has_sub_count(result)
    if not needs_related and not needs_author:
        return result
    result = dict(result)
    author_id = str(result.get("authorId") or "").strip()

    channel = None
    if author_id:
        try:
            fetched = await proxy_parallel(
                "channel", f"/api/v1/channels/{quote(author_id, safe='')}"
            )
            if isinstance(fetched.get("data"), dict):
                channel = fetched["data"]
        except Exception as exc:
            log_upstream_failure(
                "invidious", "channel-enrich", exc, video_id=video_id
            )

    if channel:
        if not _has_author_icon(result) and _has_author_icon(channel):
            result["authorThumbnails"] = channel["authorThumbnails"]
        if not _has_sub_count(result) and _has_sub_count(channel):
            result["subCount"] = channel.get("subCount")
            result["subCountText"] = channel.get("subCountText")
    if not result.get("recommendedVideos"):
        title = str(result.get("title") or "").strip()
        author = str(result.get("author") or "").strip()
        queries = []
        cleaned = _clean_title_query(title)
        if cleaned:
            queries.append(cleaned)
        if title and author:
            queries.append(f"{title} {author}")
        if author:
            queries.append(author)
        seen_queries = set()
        for query in queries:
            if query in seen_queries:
                continue
            seen_queries.add(query)
            try:
                search = await proxy_parallel(
                    "search",
                    f"/api/v1/search?q={quote(query)}&type=video&region=JP",
                    prefer_valid_videos=True,
                )
            except Exception as exc:
                log_upstream_failure(
                    "invidious", "related-search", exc, video_id=video_id
                )
                continue
            related = _related_from_search(search.get("data"), video_id)
            if related:
                result["recommendedVideos"] = related
                result["_related_source"] = "search"
                break
    if not result.get("recommendedVideos") and channel:
        related = _related_from_search(channel.get("latestVideos"), video_id)
        if related:
            result["recommendedVideos"] = related
            result["_related_source"] = "channel"
    return result


async def _load_video_info(video_id: str) -> dict:
    async def _inv() -> dict | None:
        try:
            result = await proxy_parallel("video", f"/api/v1/videos/{video_id}")
            return result["data"]
        except Exception as exc:
            log_upstream_failure("invidious", "video-info", exc, video_id=video_id)
            return None

    pending = {
        asyncio.create_task(_inv()),
        asyncio.create_task(_fetch_piped_info(video_id)),
    }
    result = None
    try:
        while pending and result is None:
            done, pending = await asyncio.wait(
                pending, return_when=asyncio.FIRST_COMPLETED
            )
            for task in done:
                try:
                    candidate = task.result()
                except Exception as exc:
                    log_upstream_failure(
                        "videoinfo", "load", exc, video_id=video_id
                    )
                    continue
                if candidate is not None:
                    result = candidate
                    break
    finally:
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

    if result is None:
        raise LookupError("動画情報の取得に失敗しました")
    return await _enrich_video_info(result, video_id)


@router.get("/api/videoinfo/{video_id}")
async def api_video_info(video_id: str, nocache: bool = False):
    try:
        if nocache:
            result = await _load_video_info(video_id)
        else:
            result = await _videoinfo_cache.get_or_load(
                video_id,
                lambda: _load_video_info(video_id),
                cache_if=lambda data: not data.get("error"),
            )
    except LookupError:
        return upstream_error_response(
            "videoinfo",
            "load",
            message="動画情報の取得に失敗しました",
            )
    return JSONResponse(result)
