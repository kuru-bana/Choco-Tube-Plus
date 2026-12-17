import asyncio
import logging
from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from choco.errors import log_upstream_failure, upstream_error_response
from choco.innertube import (
    apply_enrichment,
    fetch_continuation,
    fetch_videos,
    get_continuation,
    set_continuation,
    to_invidious,
)
from choco.invidious import (
    CHANNEL_TAB_RE,
    CHANNEL_VIDEO_CATEGORIES,
    get_instances,
    get_video_back_instances,
    map_path,
    proxy_parallel,
)

router = APIRouter()


@router.get("/proxy/main/{path:path}")
async def proxy_main(path: str, request: Request):
    qs = request.url.query
    app_path = "/" + path + ("?" + qs if qs else "")
    category, invidious_path = map_path(app_path)

    ch_match = CHANNEL_TAB_RE.match(app_path) if category in CHANNEL_VIDEO_CATEGORIES else None
    channel_id = ch_match.group(1) if ch_match else None
    tab = ch_match.group(2) if ch_match else None

    if ch_match:
        inv_cont_in = request.query_params.get("continuation")
        innertube_cont_key = get_continuation(channel_id, tab, inv_cont_in) if inv_cont_in else None

        invidious_task = asyncio.create_task(
            proxy_parallel(category, invidious_path, prefer_valid_videos=True)
        )
        if innertube_cont_key:
            innertube_task = asyncio.create_task(fetch_continuation(innertube_cont_key))
        else:
            innertube_task = asyncio.create_task(fetch_videos(channel_id, tab))

        innertube_result = ([], None)
        try:
            innertube_result = await asyncio.wait_for(innertube_task, timeout=8.0)
        except Exception as exc:
            log_upstream_failure(
                "innertube",
                "channel-videos",
                exc,
                level=logging.DEBUG,
                channel_id=channel_id,
                tab=tab,
            )
            innertube_result = ([], None)

        try:
            inv_result = await invidious_task
        except Exception as e:
            inv_result = e

        innertube_items, new_innertube_cont_key = (
            innertube_result if isinstance(innertube_result, tuple) else (innertube_result, None)
        )

        if isinstance(inv_result, Exception):
            if innertube_items:
                fallback = to_invidious(innertube_items, channel_id)
                return JSONResponse(fallback if tab == "latest" else {"videos": fallback, "continuation": None})
            return upstream_error_response(
                "invidious",
                "channel-proxy",
                inv_result,
                message="チャンネル情報を取得できませんでした",
                category=category,
            )

        if new_innertube_cont_key:
            inv_data = inv_result["data"]
            inv_cont_out = inv_data.get("continuation") if isinstance(inv_data, dict) else None
            if inv_cont_out:
                set_continuation(channel_id, tab, inv_cont_out, new_innertube_cont_key)

        data = apply_enrichment(inv_result["data"], innertube_items, channel_id)
        return JSONResponse(data)

    try:
        result = await proxy_parallel(category, invidious_path)
        return JSONResponse(result["data"])
    except Exception as exc:
        return upstream_error_response(
            "invidious",
            "proxy",
            exc,
            message="上流サービスから取得できませんでした",
            category=category,
        )


@router.get("/proxy/stream/{path:path}")
async def proxy_stream(path: str, request: Request):
    try:
        params = dict(request.query_params)
        exclude_list = [s.strip() for s in params.pop("exclude", "").split(",") if s.strip()]
        qs = urlencode(params) if params else ""
        app_path = "/" + path + ("?" + qs if qs else "")
        _, invidious_path = map_path(app_path)

        try:
            vb_instances = await get_video_back_instances()
        except Exception as exc:
            log_upstream_failure(
                "invidious",
                "video-back-instances",
                exc,
                level=logging.DEBUG,
            )
            vb_instances = []
        if not vb_instances:
            vb_instances = await get_instances("video")

        result = await proxy_parallel(
            "video", invidious_path, exclude_list,
            prefer_valid_stream=True, override_instances=vb_instances,
        )
        headers = {}
        if result.get("used_instance"):
            headers["X-Instance-Used"] = result["used_instance"]
        return JSONResponse(result["data"], headers=headers)
    except Exception as exc:
        return upstream_error_response(
            "invidious",
            "stream-proxy",
            exc,
            message="ストリーム情報を取得できませんでした",
        )
