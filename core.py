"""Compatibility facade for the former monolithic ``core`` module.

New code should import from the focused modules under :mod:`choco`.  This
facade keeps older routers and deployment snippets working while the refactor
is completed in stages.
"""

from choco.edu_params import cached_edu_params, get_edu_params
from choco.http_client import CLIENT_LIMITS, CLIENT_TIMEOUT, close_client, create_client, get_client
from choco.innertube import (
    apply_enrichment,
    extract_videos,
    fetch_continuation,
    fetch_videos,
    get_continuation,
    set_continuation,
    to_invidious,
)
from choco.invidious import (
    CHANNEL_TAB_RE,
    CHANNEL_VIDEO_CATEGORIES,
    fetch_instance_list,
    get_instances,
    get_video_back_instances,
    map_path,
    proxy_parallel,
)
from choco import http_client as _http_client_module
from choco import keepalive as _keepalive_module
from choco.keepalive import periodic_keepalive, remember_self_url, schedule_linkup_ping
from choco.settings import APP_NAME, APP_VERSION, INNERTUBE_BASE, INVIDIOUS_LIST_URL
from choco.templating import STATIC_VERSION, templates

# Historical private names retained for compatibility.
_CLIENT_TIMEOUT = CLIENT_TIMEOUT
_CLIENT_LIMITS = CLIENT_LIMITS
_periodic_keepalive = periodic_keepalive
_fetch_invidious_list = fetch_instance_list
_extract_innertube_videos = extract_videos
_fetch_innertube_videos = fetch_videos
_fetch_innertube_continuation = fetch_continuation
_innertube_to_invidious = to_invidious
_apply_enrichment = apply_enrichment
_innertube_cont_get = get_continuation
_innertube_cont_set = set_continuation
_CH_TAB_RE = CHANNEL_TAB_RE
_STATIC_VER = STATIC_VERSION
_ping_keepalive = _keepalive_module._ping_linkup


def __getattr__(name: str):
    """Expose mutable historical globals without duplicating their state."""

    if name == "http_client":
        return _http_client_module._client
    if name == "_keepalive_self_url":
        return _keepalive_module._self_url
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

__all__ = [
    "APP_NAME",
    "APP_VERSION",
    "CHANNEL_TAB_RE",
    "CHANNEL_VIDEO_CATEGORIES",
    "CLIENT_LIMITS",
    "CLIENT_TIMEOUT",
    "INNERTUBE_BASE",
    "INVIDIOUS_LIST_URL",
    "STATIC_VERSION",
    "apply_enrichment",
    "cached_edu_params",
    "close_client",
    "create_client",
    "extract_videos",
    "fetch_continuation",
    "fetch_instance_list",
    "fetch_videos",
    "get_client",
    "get_continuation",
    "get_edu_params",
    "get_instances",
    "get_video_back_instances",
    "map_path",
    "periodic_keepalive",
    "proxy_parallel",
    "remember_self_url",
    "schedule_linkup_ping",
    "set_continuation",
    "templates",
    "to_invidious",
]
