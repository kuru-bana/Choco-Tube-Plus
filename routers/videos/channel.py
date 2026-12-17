from fastapi import APIRouter
from fastapi.responses import JSONResponse

from choco.errors import log_upstream_failure, upstream_error_response
from choco.http_client import get_client
from choco.invidious import get_instances
from choco.settings import INNERTUBE_BASE

router = APIRouter()

# ── Channel home ──────────────────────────────────────────────────────────────


@router.get("/api/channel-home/{channel_id}")
async def api_channel_home(channel_id: str):
    try:
        client = await get_client()
        resp = await client.get(f"{INNERTUBE_BASE}/channel/{channel_id}", timeout=15)
        resp.raise_for_status()
        return JSONResponse(resp.json())
    except Exception as exc:
        return upstream_error_response(
            "innertube",
            "channel-home",
            exc,
            message="チャンネル情報を取得できませんでした",
            channel_id=channel_id,
        )


# ── Instances list ────────────────────────────────────────────────────────────

_INSTANCE_CATEGORIES = (
    "video", "search", "trending", "trending_music", "trending_gaming",
    "trending_news", "trending_movies", "channel", "channel_videos",
    "channel_shorts", "channel_streams", "channel_latest", "channel_playlists",
    "channel_comments", "channel_search", "playlist", "mix", "hashtag",
    "comments", "transcripts", "captions", "annotations", "clip",
    "resolveurl", "popular", "stats", "search_suggestions", "search_filters",
)


@router.get("/api/instances")
async def api_instances():
    # The upstream list is shared by all categories, so fetch it once while
    # preserving the existing response shape.
    try:
        instances = await get_instances()
    except Exception as exc:
        log_upstream_failure("invidious", "instances", exc)
        return JSONResponse({"all": {}})
    return JSONResponse({"all": {category: instances for category in _INSTANCE_CATEGORIES}})
