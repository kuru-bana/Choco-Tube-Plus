"""Piped video-info, stream selection and HLS proxy endpoints."""

import asyncio
import logging
import datetime
import re
from urllib.parse import quote, urljoin, urlparse

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, PlainTextResponse, StreamingResponse

from choco.errors import log_upstream_failure, upstream_error_response
from choco.http_client import create_client, get_client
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


_PIPED_DAILY_PROXY_LIMIT = 2
_piped_daily: dict = {"date": "", "ips": {}}
_piped_lock = asyncio.Lock()


def _piped_reset_if_new_day() -> None:
    today = datetime.date.today().isoformat()
    if _piped_daily["date"] != today:
        _piped_daily["date"] = today
        _piped_daily["ips"] = {}


async def _fetch_piped_streams(video_id: str) -> dict | None:
    """
    Piped API の複数インスタンスを順に試し、利用可能なストリーム情報を返す。

    優先順位:
      1. videoStreams の videoOnly=false MP4（LBRY等 — 音付き）
      2. videoStreams の videoOnly=false 任意形式（音付き）
      3. hls フィールドのHLS URL（音付き、ブラウザ依存）
      4. videoStreams の 360p videoOnly=true（映像のみ、フォールバック）
    """
    client = await get_client()
    for instance in PIPED_INSTANCES:
        try:
            r = await client.get(f"{instance}/streams/{video_id}", timeout=httpx.Timeout(12.0))
            r.raise_for_status()
            data = r.json()
            if isinstance(data, dict) and data.get("error"):
                continue

            video_streams = data.get("videoStreams", [])
            hls_url: str | None = data.get("hls") or None

            # 1) 音付き MP4 / MPEG_4（LBRY・通常配信など）
            combined_url: str | None = None
            for s in video_streams:
                fmt = s.get("format", "").upper()
                if not s.get("videoOnly", True) and fmt in ("MP4", "MPEG_4", "MPEG4"):
                    combined_url = s["url"]
                    break
            # 2) 音付き 任意形式（HLS 除く）
            if not combined_url:
                for s in video_streams:
                    fmt = s.get("format", "").upper()
                    if not s.get("videoOnly", True) and fmt not in ("HLS", ""):
                        combined_url = s["url"]
                        break
            # 3) audioStreams が空でも videoOnly=false なら音付きとして扱う
            if not combined_url and not data.get("audioStreams"):
                for s in video_streams:
                    if not s.get("videoOnly", True):
                        combined_url = s["url"]
                        break

            # 3) 360p 映像のみフォールバック
            fallback_url: str | None = None
            for s in video_streams:
                if "360" in str(s.get("quality", "")) and s.get("videoOnly", True):
                    fallback_url = s["url"]
                    break

            if not combined_url and not hls_url and not fallback_url:
                continue

            return {
                "combined_url": combined_url,
                "hls_url": hls_url,
                "fallback_url": fallback_url,
                "instance": instance,
            }
        except Exception as exc:
            log_upstream_failure(
                "piped",
                "streams",
                exc,
                level=logging.DEBUG,
                instance=instance,
                video_id=video_id,
            )
            continue
    return None


@router.get("/api/pipedstream/{video_id}")
async def api_piped_stream(video_id: str, want_proxy: bool = True, request: Request = None):
    result = await _fetch_piped_streams(video_id)
    if not result:
        return upstream_error_response(
            "piped",
            "streams",
            message="Piped APIからストリームURLを取得できませんでした",
            )

    instance = result["instance"]
    # proxy 用: 音付き MP4 > HLS > 映像のみフォールバック
    proxy_stream_url = result["combined_url"] or result["hls_url"] or result["fallback_url"]
    # direct 用: 音付き MP4 > HLS > 映像のみフォールバック
    direct_stream_url = result["combined_url"] or result["hls_url"] or result["fallback_url"]
    stream_type = (
        "combined" if result["combined_url"]
        else ("hls" if result["hls_url"] else "video_only")
    )

    if want_proxy:
        if not proxy_stream_url:
            return upstream_error_response(
                "piped",
                "streams",
                message="プロキシ用ストリームURLが見つかりませんでした",
                    )
        fwd = request.headers.get("x-forwarded-for", "") if request else ""
        client_ip = (fwd.split(",")[0].strip() if fwd else None) or (
            request.client.host if request and request.client else "unknown"
        )
        async with _piped_lock:
            _piped_reset_if_new_day()
            count = _piped_daily["ips"].get(client_ip, 0)
            if count < _PIPED_DAILY_PROXY_LIMIT:
                _piped_daily["ips"][client_ip] = count + 1
                remaining = _PIPED_DAILY_PROXY_LIMIT - _piped_daily["ips"][client_ip]
                return JSONResponse({
                    "mode": "proxy",
                    "proxy_url": f"/proxy/piped-stream?url={quote(proxy_stream_url)}",
                    "instance": instance,
                    "remaining": remaining,
                    "stream_type": stream_type,
                })
            else:
                return JSONResponse({
                    "mode": "denied",
                    "message": "今日のproxy再生制限（2回）に達しました",
                    "instance": instance,
                    "remaining": 0,
                })
    else:
        if not direct_stream_url:
            return upstream_error_response(
                "piped",
                "streams",
                message="ストリームURLが見つかりませんでした",
                    )
        return JSONResponse({
            "mode": "direct",
            "url": direct_stream_url,
            "instance": instance,
            "stream_type": stream_type,
        })


def _is_piped_proxy_url_allowed(url: str) -> bool:
    parsed = urlparse(url)
    hostname = parsed.hostname or ""
    return (
        hostname.startswith("pipedproxy.")
        or hostname.startswith("proxy.")
        or hostname in {"pipedapi.wireway.ch", "api.piped.private.coffee", "pipedapi.winscloud.net"}
        or hostname.endswith(".piped.private.coffee")
        or hostname == "proxy.piped.private.coffee"
        or hostname.endswith(".googlevideo.com")
        or hostname == "googlevideo.com"
        or hostname.endswith(".youtube.com")
        or hostname == "player.odycdn.com"
        or hostname.endswith(".odycdn.com")
        or hostname.endswith(".ggpht.com")
    )


def _rewrite_hls_manifest(body: str, base_url: str) -> str:
    """m3u8 内の相対/絶対URLを自プロキシ経由のURLへ書き換える。"""
    lines = body.splitlines()
    out_lines: list[str] = []
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            if stripped.startswith("#EXT-X-KEY") or stripped.startswith("#EXT-X-MEDIA"):
                def _repl(m: "re.Match") -> str:
                    orig = m.group(1)
                    absolute = urljoin(base_url, orig)
                    return f'URI="/proxy/piped-stream?url={quote(absolute)}"'

                line = re.sub(r'URI="([^"]+)"', _repl, line)
            out_lines.append(line)
            continue
        absolute = urljoin(base_url, stripped)
        out_lines.append(f"/proxy/piped-stream?url={quote(absolute)}")
    return "\n".join(out_lines) + "\n"


@router.get("/proxy/piped-stream")
async def proxy_piped_stream(url: str, request: Request):
    if not _is_piped_proxy_url_allowed(url):
        return JSONResponse({"error": "不正なURL"}, status_code=400)

    req_headers: dict[str, str] = {}
    range_val = request.headers.get("range")
    if range_val:
        req_headers["Range"] = range_val

    cl = create_client(
        timeout=httpx.Timeout(connect=10.0, read=90.0, write=10.0, pool=5.0),
        follow_redirects=True,
    )
    is_manifest = ".m3u8" in url or "/manifest/hls_" in url

    if is_manifest:
        try:
            resp = await cl.get(url, headers=req_headers)
        except Exception as exc:
            await cl.aclose()
            return upstream_error_response(
                "piped", "hls-manifest", exc, message="HLSマニフェストを取得できませんでした"
            )
        try:
            content_type = resp.headers.get("content-type", "application/vnd.apple.mpegurl")
            rewritten = _rewrite_hls_manifest(resp.text, str(resp.url))
            return PlainTextResponse(
                rewritten,
                status_code=resp.status_code,
                media_type=content_type,
                headers={"cache-control": "no-cache"},
            )
        finally:
            await cl.aclose()

    try:
        req = cl.build_request("GET", url, headers=req_headers)
        resp = await cl.send(req, stream=True)
    except Exception as exc:
        await cl.aclose()
        return upstream_error_response(
            "piped", "stream-proxy", exc, message="ストリームを取得できませんでした"
        )

    fwd: dict[str, str] = {}
    for h in ("content-type", "content-length", "content-range", "accept-ranges", "cache-control"):
        if h in resp.headers:
            fwd[h] = resp.headers[h]
    if "accept-ranges" not in fwd:
        fwd["accept-ranges"] = "bytes"

    async def _gen():
        try:
            async for chunk in resp.aiter_bytes(65536):
                yield chunk
        finally:
            await resp.aclose()
            await cl.aclose()

    return StreamingResponse(_gen(), status_code=resp.status_code, headers=fwd)
