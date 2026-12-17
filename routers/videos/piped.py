"""Piped video-info conversion and fetching (streams live in streams.py)."""

import logging
import datetime

import httpx
from fastapi import APIRouter

from choco.errors import log_upstream_failure
from choco.http_client import get_client
from choco.settings import PIPED_INSTANCES

router = APIRouter()


def _piped_date_to_relative(date_str: str) -> str:
    try:
        dt = datetime.date.fromisoformat(date_str[:10])
        today = datetime.date.today()
        days = (today - dt).days
        if days < 0:
            return date_str
        if days == 0:
            return "今日"
        if days < 30:
            return f"{days} 日前"
        if days < 365:
            months = days // 30
            return f"{months} ヶ月前"
        years = days // 365
        return f"{years} 年前"
    except Exception:
        return date_str


def _format_sub_count(count: int) -> str:
    if not count:
        return ""
    if count >= 1_000_000:
        return f"{count / 1_000_000:.1f}M"
    if count >= 1_000:
        return f"{round(count / 1_000)}K"
    return str(count)


def _piped_to_invidious(piped: dict) -> dict:
    uploader_url = piped.get("uploaderUrl", "")
    author_id = ""
    if "/channel/" in uploader_url:
        author_id = uploader_url.split("/channel/")[-1].strip("/")
    elif uploader_url.startswith("/@"):
        author_id = uploader_url[1:]
    elif uploader_url.startswith("/c/"):
        author_id = uploader_url[3:]

    upload_date = piped.get("uploadDate", "")
    published_text = _piped_date_to_relative(upload_date) if upload_date else ""

    avatar = piped.get("uploaderAvatar", "")
    author_thumbnails = [{"url": avatar, "width": 48, "height": 48}] if avatar else []

    thumb_url = piped.get("thumbnailUrl", "")
    video_thumbnails = [
        {"quality": "maxresdefault", "url": thumb_url, "width": 1280, "height": 720},
    ] if thumb_url else []

    related_videos = []
    for s in (piped.get("relatedStreams") or []):
        if s.get("type") != "stream":
            continue
        vid_url = s.get("url", "")
        vid_id = ""
        if "?v=" in vid_url:
            vid_id = vid_url.split("?v=")[-1].split("&")[0]
        if not vid_id:
            continue
        up_url = s.get("uploaderUrl", "")
        aut_id = ""
        if "/channel/" in up_url:
            aut_id = up_url.split("/channel/")[-1].strip("/")
        s_thumb = s.get("thumbnail", "")
        related_videos.append({
            "videoId": vid_id,
            "title": s.get("title", ""),
            "author": s.get("uploaderName", ""),
            "authorId": aut_id,
            "lengthSeconds": s.get("duration", 0) or 0,
            "viewCount": s.get("views", 0) or 0,
            "publishedText": s.get("uploadedDate") or "",
            "videoThumbnails": [{"quality": "hq", "url": s_thumb}] if s_thumb else [],
        })

    sub_count = piped.get("uploaderSubscriberCount") or 0

    return {
        "title": piped.get("title", ""),
        "author": piped.get("uploader", "") or "",
        "authorId": author_id,
        "viewCount": piped.get("views", 0) or 0,
        "likeCount": piped.get("likes", 0) or 0,
        "publishedText": published_text,
        "description": "",
        "descriptionHtml": piped.get("description", ""),
        "lengthSeconds": piped.get("duration", 0) or 0,
        "subCount": sub_count,
        "subCountText": _format_sub_count(sub_count),
        "authorVerified": piped.get("uploaderVerified", False),
        "authorThumbnails": author_thumbnails,
        "videoThumbnails": video_thumbnails,
        "recommendedVideos": related_videos,
        "_source": "piped",
    }


async def _fetch_piped_info(video_id: str) -> dict | None:
    client = await get_client()
    for instance in PIPED_INSTANCES:
        try:
            r = await client.get(f"{instance}/streams/{video_id}", timeout=httpx.Timeout(12.0))
            r.raise_for_status()
            data = r.json()
            if isinstance(data, dict) and data.get("error"):
                continue
            if not data.get("title"):
                continue
            return _piped_to_invidious(data)
        except Exception as exc:
            log_upstream_failure(
                "piped",
                "video-info",
                exc,
                level=logging.DEBUG,
                instance=instance,
                video_id=video_id,
            )
            continue
    return None
