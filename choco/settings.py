"""Central settings and filesystem paths.

Keeping these values in one module prevents routers from each defining their
own copy of an upstream URL or relying on the process working directory.
"""

from __future__ import annotations

import os
from pathlib import Path


def _env(name: str, default: str) -> str:
    return os.environ.get(name, default).rstrip("/")


BASE_DIR = Path(__file__).resolve().parent.parent
TEMPLATES_DIR = BASE_DIR / "templates"
STATIC_DIR = TEMPLATES_DIR / "static"
PHOTO_DIR = BASE_DIR / "photo"


def template_path(*parts: str) -> Path:
    """Return an absolute path inside the templates directory."""

    return TEMPLATES_DIR.joinpath(*parts)


APP_NAME = "choco-tube-plus"
APP_VERSION = "1.50"

INVIDIOUS_LIST_URL = _env(
    "INVIDIOUS_LIST_URL",
    "https://raw.githubusercontent.com/kuru-bana/yt-data/refs/heads/main/list/injidious.json",
)
INNERTUBE_BASE = _env(
    "INNERTUBE_BASE",
    "https://choco-youtube-js.onrender.com",
)
LINKUP_JSON_URL = _env(
    "LINKUP_JSON_URL",
    "https://raw.githubusercontent.com/kuru-bana/Choco-Tube-Plus/main/linkup.json",
)
ACCESS_COUNTER_URL = _env(
    "ACCESS_COUNTER_URL",
    "https://choco-access-counter.onrender.com/api/count",
)
LINKLIST_URL = _env(
    "LINKLIST_URL",
    "https://raw.githubusercontent.com/kuru-bana/Link-list/refs/heads/main/choco-tube-plus.json",
)
CHAT_TOS_URL = _env(
    "CHAT_TOS_URL",
    "https://raw.githubusercontent.com/kuru-bana/choco-chat-tool/refs/heads/main/tos.json",
)
CHAT_TOS_FALLBACK_URL = _env(
    "CHAT_TOS_FALLBACK_URL",
    "https://cdn.jsdelivr.net/gh/kuru-bana/choco-chat-tool@main/tos.json",
)
CHAT_URL_JSON_URL = _env(
    "CHAT_URL_JSON_URL",
    "https://raw.githubusercontent.com/kuru-bana/choco-chat-tool/refs/heads/main/url.json",
)

KEEPALIVE_TARGETS = (f"{INNERTUBE_BASE}/version",)

PIPED_INSTANCES = (
    "https://pipedapi.wireway.ch",
    "https://api.piped.private.coffee",
    "https://pipedapi.winscloud.net",
)
PIPED_INSTANCE_URLS = {
    "search": "https://raw.githubusercontent.com/kuru-bana/yt-data/main/piped/search.json",
    "suggestions": "https://raw.githubusercontent.com/kuru-bana/yt-data/main/piped/suggestions.json",
}

YOUTUBEI_INSTANCES = (
    "https://choco-yt-node-api.onrender.com",
    "https://node-yt-api-2.onrender.com",
)

XEROXYT_APIS = (
    "https://xeroxyt-nt-apiv1-0ydt.onrender.com",
    "https://xeroxyt-nt-apiv1-5vsz.onrender.com",
    "https://xeroxyt-nt-apiv1-m28t.onrender.com",
)

EDU_PARAMS_URLS = (
    {
        "label": "choco-1",
        "url": "https://raw.githubusercontent.com/choco-1515/About-youtube/refs/heads/main/edu/key1.json",
    },
    {
        "label": "choco-2",
        "url": "https://raw.githubusercontent.com/choco-1515/About-youtube/refs/heads/main/edu/key2.json",
    },
    {
        "label": "choco-3",
        "url": "https://raw.githubusercontent.com/choco-1515/About-youtube/refs/heads/main/edu/key3.json",
    },
)
