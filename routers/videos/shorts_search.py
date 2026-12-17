"""Choco API and Xeroxyt Shorts search endpoints."""

import asyncio
import logging
import json

import httpx
from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse, StreamingResponse

from choco.errors import log_upstream_failure, upstream_error_response
from choco.http_client import get_client
from choco.settings import XEROXYT_APIS, YOUTUBEI_INSTANCES
from routers.videos.shorts_normalize import (
    _is_xeroxyt_short,
    _normalize_choco_item,
    _normalize_xeroxyt_item,
)

router = APIRouter()

CHOCO_API_BASE = f"{YOUTUBEI_INSTANCES[0]}/yj/search"


@router.get("/api/choco-shorts-search")
async def choco_shorts_search(q: str = Query(...), page: int = Query(1, ge=1, le=10)):
    """チョコAPIのショート検索をサーバー側でプロキシする"""
    client = await get_client()
    try:
        resp = await client.get(
            CHOCO_API_BASE,
            params={"q": q, "shorts": "", "page": page},
            timeout=httpx.Timeout(15.0),
        )
        resp.raise_for_status()
        raw = resp.json()
    except Exception as exc:
        return upstream_error_response(
            "choco-api",
            "shorts-search",
            exc,
            message="Shortsを検索できませんでした",
            extra={"items": []},
            page=page,
        )

    items_raw = raw if isinstance(raw, list) else (
        raw.get("shorts") or raw.get("items") or raw.get("results") or raw.get("videos") or []
    )
    items = [n for item in items_raw if (n := _normalize_choco_item(item))]
    return JSONResponse({"items": items, "page": page})


@router.get("/api/xeroxyt-shorts-search-stream")
async def xeroxyt_shorts_search_stream(q: str = Query(...)):
    """SSE endpoint: streams short-video batches as each sub-request completes."""
    query_variants = [q, q + " ショート", q + " #shorts"]

    async def fetch_one(client: httpx.AsyncClient, base: str, search_q: str, page: int):
        try:
            resp = await client.get(
                f"{base}/api/search",
                params={"q": search_q, "page": page},
                timeout=httpx.Timeout(15.0),
            )
            resp.raise_for_status()
            data = resp.json()
            if not isinstance(data, dict):
                return []
            candidates = list(data.get("shorts") or [])
            for v in (data.get("videos") or []):
                if _is_xeroxyt_short(v):
                    candidates.append(v)
            return candidates
        except Exception as exc:
            log_upstream_failure(
                "xeroxyt",
                "shorts-search",
                exc,
                level=logging.DEBUG,
                instance=base,
                page=page,
            )
            return []

    async def generate():
        seen: set[str] = set()
        client = await get_client()
        coros = [
            fetch_one(client, base, search_q, page)
            for base in XEROXYT_APIS
            for search_q in query_variants
            for page in range(1, 4)
        ]
        tasks = [asyncio.ensure_future(c) for c in coros]
        try:
            for fut in asyncio.as_completed(tasks):
                batch = await fut
                new_items = []
                for raw in batch:
                    normalized = _normalize_xeroxyt_item(raw)
                    if normalized and normalized["videoId"] not in seen:
                        seen.add(normalized["videoId"])
                        new_items.append(normalized)
                if new_items:
                    yield f"data: {json.dumps({'items': new_items}, ensure_ascii=False)}\n\n"
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        yield 'data: {"done":true}\n\n'

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
