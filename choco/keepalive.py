"""Best-effort keepalive pings for dependent free-tier services."""

from __future__ import annotations

import asyncio
import logging
import re
import time

from choco.errors import log_upstream_failure
from choco.http_client import get_client
from choco.settings import KEEPALIVE_TARGETS, LINKUP_JSON_URL

_self_url = ""
_linkup_task: asyncio.Task[None] | None = None
_last_linkup_ping = 0.0
_LINKUP_PING_INTERVAL = 10 * 60


def remember_self_url(url: str) -> None:
    global _self_url
    if url and not _self_url:
        _self_url = url.rstrip("/")


async def periodic_keepalive() -> None:
    """Ping dependent services, and this app once its public URL is known."""

    await asyncio.sleep(60)
    while True:
        targets = list(KEEPALIVE_TARGETS)
        if _self_url:
            targets.append(f"{_self_url}/whats")
        client = await get_client()
        for target in targets:
            try:
                await client.get(target, timeout=10)
            except Exception as exc:
                log_upstream_failure(
                    "keepalive",
                    "ping",
                    exc,
                    level=logging.DEBUG,
                    instance=target,
                )
        await asyncio.sleep(10 * 60)


async def _fetch_linkup_bases() -> list[str]:
    try:
        client = await get_client()
        response = await client.get(LINKUP_JSON_URL, timeout=10)
        # linkup.json is intentionally maintained as a loose URL list rather
        # than strict JSON, so extract URLs instead of requiring valid JSON.
        bases = re.findall(r"https?://[^\s\],'\"]+", response.text)
        return [base.rstrip("/") for base in bases if base]
    except Exception as exc:
        log_upstream_failure(
            "keepalive", "linkup-list", exc, level=logging.DEBUG
        )
        return []


async def _ping_linkup(self_url: str) -> None:
    for base in await _fetch_linkup_bases():
        try:
            client = await get_client()
            response = await client.get(f"{base}/url={self_url}", timeout=15)
            if response.status_code < 500:
                return
        except Exception as exc:
            log_upstream_failure(
                "keepalive",
                "linkup-ping",
                exc,
                level=logging.DEBUG,
                instance=base,
            )
            continue


def schedule_linkup_ping(self_url: str) -> None:
    """Schedule at most one linkup ping per interval for this process."""

    global _linkup_task, _last_linkup_ping
    now = time.monotonic()
    if _linkup_task is not None and not _linkup_task.done():
        return
    if now - _last_linkup_ping < _LINKUP_PING_INTERVAL:
        return
    _last_linkup_ping = now
    _linkup_task = asyncio.create_task(_ping_linkup(self_url))
