"""Shorts search router aggregator."""

from fastapi import APIRouter

from routers.videos import shorts_innertube, shorts_search
from routers.videos.shorts_normalize import (  # noqa: F401  (compatibility)
    _is_xeroxyt_short,
    _normalize_choco_item,
    _normalize_xeroxyt_item,
    _parse_innertube_search_shorts,
)
from routers.videos.shorts_search import CHOCO_API_BASE  # noqa: F401

router = APIRouter()
router.include_router(shorts_innertube.router)
router.include_router(shorts_search.router)
