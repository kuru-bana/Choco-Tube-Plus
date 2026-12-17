"""Video metadata endpoint racing Invidious and Piped."""

import asyncio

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
    return result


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
