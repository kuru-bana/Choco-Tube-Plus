import asyncio
import logging

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from choco.cache import TTLCache
from choco.errors import log_upstream_failure, upstream_error_response
from choco.http_client import get_client
from choco.settings import (
    APP_NAME,
    APP_VERSION,
    CHAT_TOS_FALLBACK_URL,
    CHAT_TOS_URL,
    CHAT_URL_JSON_URL,
    LINKLIST_URL,
)

router = APIRouter()


@router.get("/whats")
async def whats():
    return {"name": APP_NAME}


@router.get("/version")
async def version():
    return {"ver": APP_VERSION}


# ── Link list status ──────────────────────────────────────────────────────────


async def _check_one(url: str) -> dict:
    base = url.rstrip("/")
    try:
        client = await get_client()
        r = await client.get(f"{base}/version", timeout=8)
        if r.status_code == 200:
            data = r.json()
            return {"url": base, "ver": data.get("ver", "?"), "online": True}
        return {"url": base, "ver": None, "online": False}
    except Exception as exc:
        log_upstream_failure(
            "linklist", "version-check", exc, level=logging.DEBUG, instance=base
        )
        return {"url": base, "ver": None, "online": False}


@router.get("/api/linklist-status")
async def linklist_status():
    try:
        client = await get_client()
        r = await client.get(LINKLIST_URL, timeout=10)
        r.raise_for_status()
        urls = r.json()
    except Exception as exc:
        return upstream_error_response(
            "linklist", "fetch", exc, message="リンク一覧を取得できませんでした"
        )
    results = await asyncio.gather(*[_check_one(u) for u in urls])
    return list(results)


# ── Choco chat ────────────────────────────────────────────────────────────────

_tos_cache: TTLCache[str, object] = TTLCache(
    default_ttl=30 * 60,
    max_entries=1,
    copy_values=True,
)
_chat_url_cache: TTLCache[str, object] = TTLCache(
    default_ttl=30 * 60,
    max_entries=1,
    copy_values=True,
)


async def _fetch_json(url: str):
    client = await get_client()
    resp = await client.get(url, timeout=10)
    resp.raise_for_status()
    return resp.json()


async def _load_tos():
    try:
        return await _fetch_json(CHAT_TOS_URL)
    except Exception as exc:
        log_upstream_failure(
            "choco-chat", "tos-primary", exc, level=logging.DEBUG
        )
        return await _fetch_json(CHAT_TOS_FALLBACK_URL)


@router.get("/api/tos")
async def api_tos():
    cached = _tos_cache.get("data")
    if cached is not None:
        return JSONResponse(cached)
    try:
        data = await _tos_cache.get_or_load("data", _load_tos)
        return JSONResponse(data)
    except Exception as exc:
        stale = _tos_cache.peek_stale("data")
        if stale is not None:
            log_upstream_failure("choco-chat", "tos", exc)
            return JSONResponse(stale)
        return upstream_error_response(
            "choco-chat", "tos", exc, message="利用規約を取得できませんでした"
        )


@router.get("/choco-chat-new")
async def choco_chat_new():
    cached = _chat_url_cache.get("data")
    if cached is not None:
        return JSONResponse(cached)
    try:
        data = await _chat_url_cache.get_or_load(
            "data",
            lambda: _fetch_json(CHAT_URL_JSON_URL),
        )
        return JSONResponse(data)
    except Exception as exc:
        return upstream_error_response(
            "choco-chat", "url", exc, message="チャットURLを取得できませんでした"
        )
