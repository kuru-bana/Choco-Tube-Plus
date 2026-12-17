"""Video metadata endpoint racing Invidious and Piped."""

import asyncio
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


async def _fill_related_fallback(result: dict, video_id: str) -> dict:
    """Some Invidious instances return recommendedVideos=[] even when the
    stream works.  In that case, approximate related videos with a title
    search so the sidebar is not empty."""
    if result.get("recommendedVideos"):
        return result
    title = str(result.get("title") or "").strip()
    if not title:
        return result
    author = str(result.get("author") or "").strip()
    query = f"{title} {author}".strip()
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
        return result
    related = _related_from_search(search.get("data"), video_id)
    if related:
        result = dict(result)
        result["recommendedVideos"] = related
        result["_related_source"] = "search"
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
    return await _fill_related_fallback(result, video_id)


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
