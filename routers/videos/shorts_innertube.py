"""InnerTube-backed Shorts search endpoints."""

import httpx
from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from choco.errors import upstream_error_response
from choco.http_client import get_client
from choco.settings import INNERTUBE_BASE
from routers.videos.shorts_normalize import _parse_innertube_search_shorts

router = APIRouter()


@router.get("/api/innertube-shorts-search")
async def innertube_shorts_search(q: str = Query(...)):
    try:
        client = await get_client()
        resp = await client.get(
            f"{INNERTUBE_BASE}/search",
            params={"q": q, "type": "all"},
            timeout=httpx.Timeout(12.0),
        )
        resp.raise_for_status()
        shorts, cont_key = _parse_innertube_search_shorts(resp.json())
        return JSONResponse({"items": shorts, "contKey": cont_key})
    except Exception as exc:
        return upstream_error_response(
            "innertube", "shorts-search", exc, message="Shortsを検索できませんでした"
        )


@router.get("/api/innertube-shorts-search-cont")
async def innertube_shorts_search_cont(contKey: str = Query(...)):
    try:
        client = await get_client()
        resp = await client.get(
            f"{INNERTUBE_BASE}/search/continue",
            params={"key": contKey},
            timeout=httpx.Timeout(12.0),
        )
        resp.raise_for_status()
        shorts, cont_key = _parse_innertube_search_shorts(resp.json())
        return JSONResponse({"items": shorts, "contKey": cont_key})
    except Exception as exc:
        return upstream_error_response(
            "innertube",
            "shorts-search-continue",
            exc,
            message="Shortsの続きを取得できませんでした",
        )
