"""All stream acquisition in one place.

Invidious, Piped, Acethinker, Freemake and Rapid stream endpoints
live here so
stream work only needs this file.  Shared instance racing stays in
choco.invidious.proxy_parallel.
"""

import asyncio
import base64 as _b64
import datetime
import hashlib as _hl
import logging
import os
import random
import re
import uuid
from urllib.parse import quote, urlencode, urljoin, urlparse

import httpx
from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse, PlainTextResponse, StreamingResponse

from choco.cache import TTLCache
from choco.errors import log_upstream_failure, upstream_error_response
from choco.http_client import create_client, get_client
from choco.invidious import (
    get_instances,
    get_video_back_instances,
    map_path,
    proxy_parallel,
)
from choco.settings import APP_NAME as _APP_NAME, PIPED_INSTANCES

router = APIRouter()


# ── Invidious stream ─────────────────────────────────────────────────────────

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


# ── Piped stream ─────────────────────────────────────────────────────────────

_PIPED_DAILY_PROXY_LIMIT = 2
_piped_daily: dict = {"date": "", "ips": {}}
_piped_lock = asyncio.Lock()
# Piped stream URLs are signed but normally stay usable for a while.  A short
# cache avoids hitting every instance again when the user toggles proxy/direct
# or retries playback; single-flight also collapses concurrent requests.
_piped_stream_cache: TTLCache[str, dict | None] = TTLCache(
    default_ttl=120, max_entries=200, copy_values=True
)


def _piped_reset_if_new_day() -> None:
    today = datetime.date.today().isoformat()
    if _piped_daily["date"] != today:
        _piped_daily["date"] = today
        _piped_daily["ips"] = {}


def _piped_int(value) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return 0


def _piped_height(stream: dict) -> int:
    height = _piped_int(stream.get("height"))
    if height > 0:
        return height
    match = re.search(r"(\d{3,4})\s*p", str(stream.get("quality") or ""), re.I)
    return int(match.group(1)) if match else 0


def _piped_candidate(stream: dict, stream_type: str) -> dict | None:
    if not isinstance(stream, dict):
        return None
    url = stream.get("url")
    if not isinstance(url, str):
        return None
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return None

    height = _piped_height(stream)
    fmt = str(stream.get("format") or "").upper()
    codec = str(stream.get("codec") or "")
    bitrate = _piped_int(stream.get("bitrate"))

    # Prefer a browser-friendly combined stream around 720p.  LBRY entries
    # have no height/codec metadata, so give unknown-height combined streams
    # a middle score: below a known 720p stream, above a known 360p one.
    if height:
        score = height if height <= 720 else max(0, 1440 - height)
    else:
        score = 500 if stream_type == "combined" else 300
    if fmt in {"MP4", "MPEG_4", "MPEG4"}:
        score += 40
    elif fmt == "WEBM":
        score += 10
    codec_l = codec.lower()
    if "avc" in codec_l or "h264" in codec_l:
        score += 30
    elif "vp9" in codec_l:
        score += 10
    score += min(bitrate // 100_000, 20)

    return {
        "url": url,
        "stream_type": stream_type,
        "quality": str(stream.get("quality") or ("HLS" if stream_type == "hls" else "")),
        "format": fmt,
        "codec": codec or None,
        "mime_type": stream.get("mimeType") or None,
        "width": _piped_int(stream.get("width")) or None,
        "height": height or None,
        "fps": _piped_int(stream.get("fps")) or None,
        "bitrate": bitrate or None,
        "content_length": (
            _piped_int(stream.get("contentLength"))
            if _piped_int(stream.get("contentLength")) > 0 else None
        ),
        "itag": stream.get("itag") if isinstance(stream.get("itag"), int) else None,
        "has_audio": stream_type in {"combined", "hls"},
        "_score": score,
    }


def _parse_piped_streams(data, instance: str) -> dict | None:
    """Validate/normalize one Piped /streams response into candidates."""
    if not isinstance(data, dict) or data.get("error"):
        return None
    video_streams = data.get("videoStreams")
    if not isinstance(video_streams, list):
        video_streams = []
    audio_streams = data.get("audioStreams")
    if not isinstance(audio_streams, list):
        audio_streams = []

    combined: list[dict] = []
    hls: list[dict] = []
    video_only: list[dict] = []
    for stream in video_streams:
        if not isinstance(stream, dict):
            continue
        fmt = str(stream.get("format") or "").upper()
        if fmt == "HLS":
            candidate = _piped_candidate(stream, "hls")
            if candidate:
                hls.append(candidate)
        elif stream.get("videoOnly") is False:
            candidate = _piped_candidate(stream, "combined")
            if candidate:
                combined.append(candidate)
        elif stream.get("videoOnly") is True:
            candidate = _piped_candidate(stream, "video_only")
            if candidate:
                video_only.append(candidate)

    # The top-level hls field is separate from videoStreams in real Piped
    # responses; keep it as another HLS candidate and de-duplicate by URL.
    top_hls = data.get("hls")
    if isinstance(top_hls, str) and top_hls:
        candidate = _piped_candidate(
            {"url": top_hls, "format": "HLS", "quality": "HLS",
             "mimeType": "application/x-mpegurl"},
            "hls",
        )
        if candidate and all(c["url"] != candidate["url"] for c in hls):
            hls.append(candidate)

    for group in (combined, hls, video_only):
        group.sort(key=lambda c: c["_score"], reverse=True)
    candidates = combined + hls + video_only
    if not candidates:
        return None

    audio_candidates = []
    for stream in audio_streams:
        candidate = _piped_candidate(stream, "audio")
        if candidate:
            candidate["has_audio"] = True
            audio_candidates.append(candidate)
    audio_candidates.sort(key=lambda c: c["_score"], reverse=True)

    dash_url = data.get("dash")
    if not isinstance(dash_url, str) or urlparse(dash_url).scheme not in {"http", "https"}:
        dash_url = None

    return {
        "candidates": candidates,
        "audio": audio_candidates[0] if audio_candidates else None,
        "instance": instance,
        "title": data.get("title") if isinstance(data.get("title"), str) else None,
        "duration": _piped_int(data.get("duration")) or None,
        "livestream": bool(data.get("livestream")),
        "dash_url": dash_url,
        # Compatibility for any caller still reading the old shape.
        "combined_url": combined[0]["url"] if combined else None,
        "hls_url": hls[0]["url"] if hls else None,
        "fallback_url": video_only[0]["url"] if video_only else None,
    }


async def _fetch_piped_from_instance(client, instance: str, video_id: str) -> dict:
    response = await client.get(
        f"{instance}/streams/{video_id}", timeout=httpx.Timeout(12.0)
    )
    response.raise_for_status()
    result = _parse_piped_streams(response.json(), instance)
    if not result:
        raise ValueError("Piped response contained no usable stream")
    return result


async def _fetch_piped_streams_uncached(video_id: str) -> dict | None:
    """Race Piped instances; dead/slow ones no longer block the healthy one."""
    client = await get_client()
    tasks = {
        asyncio.create_task(_fetch_piped_from_instance(client, instance, video_id)): instance
        for instance in PIPED_INSTANCES
    }
    pending = set(tasks)
    try:
        while pending:
            done, pending = await asyncio.wait(
                pending, return_when=asyncio.FIRST_COMPLETED
            )
            for task in done:
                try:
                    return task.result()
                except Exception as exc:
                    log_upstream_failure(
                        "piped", "streams", exc, level=logging.DEBUG,
                        instance=tasks[task], video_id=video_id,
                    )
        return None
    finally:
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)


async def _fetch_piped_streams(video_id: str) -> dict | None:
    return await _piped_stream_cache.get_or_load(
        video_id,
        lambda: _fetch_piped_streams_uncached(video_id),
        cache_if=lambda result: result is not None,
    )


def _select_piped_candidate(result: dict, *, want_proxy: bool) -> dict | None:
    for candidate in result.get("candidates") or []:
        if not want_proxy or _is_piped_proxy_url_allowed(candidate["url"]):
            return candidate
    return None


def _piped_response_metadata(result: dict, candidate: dict) -> dict:
    metadata = {
        key: candidate.get(key)
        for key in (
            "stream_type", "quality", "format", "codec", "mime_type",
            "width", "height", "fps", "bitrate", "content_length", "itag",
            "has_audio",
        )
    }
    metadata.update({
        "instance": result["instance"],
        "title": result.get("title"),
        "duration": result.get("duration"),
        "livestream": result.get("livestream", False),
        "dash_url": result.get("dash_url"),
    })
    audio = result.get("audio")
    if candidate.get("stream_type") == "video_only" and audio:
        metadata["audio_url"] = audio["url"]
        metadata["audio_quality"] = audio.get("quality")
        metadata["audio_bitrate"] = audio.get("bitrate")
    return metadata


@router.get("/api/pipedstream/{video_id}")
async def api_piped_stream(video_id: str, want_proxy: bool = True, request: Request = None):
    result = await _fetch_piped_streams(video_id)
    if not result:
        return upstream_error_response(
            "piped", "streams",
            message="Piped APIからストリームURLを取得できませんでした",
        )

    candidate = _select_piped_candidate(result, want_proxy=want_proxy)
    if not candidate:
        return upstream_error_response(
            "piped", "streams",
            message="プロキシ可能なストリームURLが見つかりませんでした",
            instance=result["instance"],
        )
    metadata = _piped_response_metadata(result, candidate)

    if not want_proxy:
        return JSONResponse({"mode": "direct", "url": candidate["url"], **metadata})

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
                "proxy_url": f"/proxy/piped-stream?url={quote(candidate['url'])}",
                "remaining": remaining,
                **metadata,
            })

    # Proxy quota is exhausted, but the already-fetched direct URL can still
    # play.  Returning it lets the frontend fall back instead of dead-ending.
    direct = _select_piped_candidate(result, want_proxy=False) or candidate
    return JSONResponse({
        "mode": "denied",
        "message": "今日のproxy再生制限（2回）に達しました",
        "url": direct["url"],
        "remaining": 0,
        **_piped_response_metadata(result, direct),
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
            if not resp.is_success:
                return upstream_error_response(
                    "piped", "hls-manifest",
                    message="HLSマニフェストを取得できませんでした",
                    extra={"upstream_status": resp.status_code},
                )
            content_type = resp.headers.get("content-type", "application/vnd.apple.mpegurl")
            rewritten = _rewrite_hls_manifest(resp.text, str(resp.url))
            return PlainTextResponse(
                rewritten,
                status_code=200,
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

    if not resp.is_success:
        status_code = resp.status_code
        await resp.aclose()
        await cl.aclose()
        return upstream_error_response(
            "piped", "stream-proxy",
            message="ストリームを取得できませんでした",
            extra={"upstream_status": status_code},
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


# ── Acethinker / Freemake streams ────────────────────────────────────────────
# Both are unofficial downloader APIs.  Their responses are normalized into
# the Invidious shape ({formatStreams, adaptiveFormats}) the frontend
# already understands.  formatStreams = combined audio+video (normal mode),
# adaptiveFormats = video-only / audio-only (HQ mode).

_ace_stream_cache: TTLCache[str, dict | None] = TTLCache(
    default_ttl=300, max_entries=200, copy_values=True
)
_freemake_stream_cache: TTLCache[str, dict | None] = TTLCache(
    default_ttl=300, max_entries=200, copy_values=True
)

_BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/149.0.0.0 Safari/537.36"
)


def _itag_from_url(url: str) -> str:
    match = re.search(r"[?&]itag=(\d+)", url or "")
    return match.group(1) if match else ""


def _height_from_label(label: str) -> int:
    match = re.match(r"(\d+)p", str(label or ""))
    return int(match.group(1)) if match else 0


def _parse_acethinker(data, video_id: str) -> dict | None:
    """Normalize an Acethinker dlapinewv2 response.

    Real shape: {"res_data": {"title", "duration", "formats": [
        {"url", "quality": "360p"|"high", "ext", "vcodec", "acodec",
         "filesize"}]}}.  vcodec/acodec "none" marks video-only/audio-only.
    """
    if not isinstance(data, dict):
        return None
    res = data.get("res_data")
    if not isinstance(res, dict):
        return None
    duration = _piped_int(res.get("duration"))
    format_streams: list[dict] = []
    adaptive: list[dict] = []
    for fmt in res.get("formats") or []:
        if not isinstance(fmt, dict) or not fmt.get("url"):
            continue
        url = fmt["url"]
        vcodec = str(fmt.get("vcodec") or "none")
        acodec = str(fmt.get("acodec") or "none")
        ext = str(fmt.get("ext") or "mp4").lower()
        quality = str(fmt.get("quality") or "")
        itag = _itag_from_url(url)
        filesize = _piped_int(fmt.get("filesize"))
        bitrate = str(filesize * 8 // duration) if filesize and duration else "0"
        if vcodec != "none" and acodec != "none":
            format_streams.append({
                "url": url,
                "itag": itag,
                "type": "video/mp4",
                "quality": quality,
                "qualityLabel": quality,
                "fps": 30,
                "size": "",
                "bitrate": bitrate,
                "container": "mp4",
                "encoding": "H.264" if itag == "18" else vcodec,
            })
        elif vcodec != "none":
            adaptive.append({
                "url": url,
                "itag": itag,
                "type": "video/webm" if ext == "webm" else "video/mp4",
                "quality": quality,
                "qualityLabel": quality,
                "fps": 30,
                "size": "",
                "bitrate": bitrate,
                "container": ext,
                "encoding": vcodec,
            })
        elif acodec != "none":
            adaptive.append({
                "url": url,
                "itag": itag,
                "type": "audio/mp4" if ext in ("m4a", "mp4") else "audio/webm",
                "quality": quality,
                "qualityLabel": "",
                "fps": 0,
                "size": "",
                "bitrate": bitrate,
                "container": ext,
                "encoding": acodec,
            })
    if not format_streams and not adaptive:
        return None
    format_streams.sort(
        key=lambda f: _height_from_label(f["qualityLabel"]), reverse=True
    )
    return {
        "title": res.get("title") or "",
        "videoId": video_id,
        "lengthSeconds": duration or None,
        "formatStreams": format_streams,
        "adaptiveFormats": adaptive,
        "_source": "acethinker",
    }


async def _fetch_acethinker_uncached(video_id: str) -> dict | None:
    client = await get_client()
    watch_url = f"https://www.youtube.com/watch?v={video_id}"
    response = await client.get(
        "https://api.acethinker.ai/downloader/api/dlapinewv2.php",
        params={"url": watch_url},
        headers={"User-Agent": _BROWSER_UA, "Accept": "application/json"},
        timeout=httpx.Timeout(25.0),
    )
    response.raise_for_status()
    return _parse_acethinker(response.json(), video_id)


@router.get("/api/acethinkerstream/{video_id}")
async def api_acethinker_stream(video_id: str):
    try:
        result = await _ace_stream_cache.get_or_load(
            video_id, lambda: _fetch_acethinker_uncached(video_id),
            cache_if=bool,
        )
    except Exception as exc:
        log_upstream_failure("acethinker", "streams", exc, video_id=video_id)
        result = None
    if not result:
        return upstream_error_response(
            "acethinker", "streams",
            message="AcethinkerからストリームURLを取得できませんでした",
        )
    return JSONResponse(result, headers={"X-Instance-Used": "acethinker"})


def _freemake_headers() -> dict:
    return {
        "Accept": "application/json, text/javascript, */*; q=0.01",
        "Origin": "https://www.freemake.com",
        "Referer": "https://www.freemake.com/jp/free_video_downloader/",
        "User-Agent": _BROWSER_UA,
        "X-Analytics-Header": "UA-18256617-1",
        "X-CF-Country": "JP",
        "X-Experiments": (
            "ss641.disabled;ss644_360p.disabled;ss656.disabled;"
            "ss661.enabled;cs210.media_element"
        ),
        "X-Processing-Id": str(uuid.uuid4()),
        "X-Remote-Host": "www.freemake.com",
        "X-Request-Attempt": "1",
        "X-Session-Id": str(random.randint(0, 2_000_000_000)),
        "X-User-Browser": "Chrome",
        "X-User-Id": str(uuid.uuid4()),
        "X-User-Platform": "Windows x86_64",
    }


def _parse_freemake(data, video_id: str) -> dict | None:
    """Normalize a Freemake videoinfo response.

    Real shape: {"status": "Success", "metaInfo": {"title", "duration"},
    "qualities": [{"url", "qualityInfo": {"itag", "format",
    "qualityLabel", "audioBitrate"}}]}.  itag 18 is combined; other
    entries are video-only (audioBitrate 0) or audio-only.
    """
    if not isinstance(data, dict):
        return None
    meta = data.get("metaInfo") or {}
    duration = _piped_int(meta.get("duration"))
    format_streams: list[dict] = []
    adaptive: list[dict] = []
    seen: set[str] = set()
    for entry in data.get("qualities") or []:
        if not isinstance(entry, dict) or not entry.get("url"):
            continue
        url = entry["url"]
        if url in seen:
            continue
        seen.add(url)
        info = entry.get("qualityInfo") or {}
        itag = str(info.get("itag") or _itag_from_url(url))
        container = str(info.get("format") or "mp4").lower()
        label = str(info.get("qualityLabel") or "")
        abr = _piped_int(info.get("audioBitrate"))
        if itag == "18":
            format_streams.append({
                "url": url,
                "itag": itag,
                "type": "video/mp4",
                "quality": label,
                "qualityLabel": label or "360p",
                "fps": 30,
                "size": "",
                "bitrate": "0",
                "container": "mp4",
                "encoding": "H.264",
            })
        elif abr == 0:
            adaptive.append({
                "url": url,
                "itag": itag,
                "type": "video/webm" if container == "webm" else "video/mp4",
                "quality": label,
                "qualityLabel": label,
                "fps": 30,
                "size": "",
                "bitrate": "0",
                "container": container,
                "encoding": "H.264" if container == "mp4" else container,
            })
        else:
            adaptive.append({
                "url": url,
                "itag": itag,
                "type": "audio/mp4" if container in ("m4a", "mp4") else "audio/webm",
                "quality": "",
                "qualityLabel": "",
                "fps": 0,
                "size": "",
                "bitrate": str(abr * 1000),
                "container": container,
                "encoding": "aac" if container in ("m4a", "mp4") else container,
            })
    if not format_streams and not adaptive:
        return None
    format_streams.sort(
        key=lambda f: _height_from_label(f["qualityLabel"]), reverse=True
    )
    return {
        "title": meta.get("title") or "",
        "videoId": video_id,
        "lengthSeconds": duration or None,
        "formatStreams": format_streams,
        "adaptiveFormats": adaptive,
        "_source": "freemake",
    }


async def _fetch_freemake_uncached(video_id: str) -> dict | None:
    client = await get_client()
    response = await client.get(
        f"https://downloader.freemake.com/api/videoinfo/{video_id}",
        params={"atn": 1},
        headers=_freemake_headers(),
        timeout=httpx.Timeout(15.0),
    )
    response.raise_for_status()
    return _parse_freemake(response.json(), video_id)


@router.get("/api/freemakestream/{video_id}")
async def api_freemake_stream(video_id: str):
    try:
        result = await _freemake_stream_cache.get_or_load(
            video_id, lambda: _fetch_freemake_uncached(video_id),
            cache_if=bool,
        )
    except Exception as exc:
        log_upstream_failure("freemake", "streams", exc, video_id=video_id)
        result = None
    if not result:
        return upstream_error_response(
            "freemake", "streams",
            message="FreemakeからストリームURLを取得できませんでした",
        )
    return JSONResponse(result, headers={"X-Instance-Used": "freemake"})


# ── Rapid stream ─────────────────────────────────────────────

_PORT=int(os.environ.get('PORT',5000));_R_ENC=["vbTXuEZyWDamPELNOVCupGJ2sHkmK23QPTiBMWMiKeC05IO6FyIfaak7SZs0F/DzY3w=","4+bU7hZ5CjGlP0bIOVCu9mB55X4mK2bVa2uCZDl1dbq8vNG4FyIfaaRtQM5uR6Dxanw=","sLXUskZ6DzehOkadOVCu8WAutCkmK2HSY2yCYmMidbqws9a+FyIfafI7Qso2G6X4ZC0=","vLbWu0FyWGCjbUDKOVCu8WJ7sC4mK2TWa2vTMTh1erfjt9S4FiIfafRqR85vFv2lMCo="];_H_ENC="ERFeI4oqifV87VLOQbxec9V/SFxxvNpiyuVyWlU33gQTElN6jD7F/HT4QcgcuAk="
_kl=asyncio.Lock();_kr=False;_RK:list[str]=[];_YH:str="";_RKI=0
def _decode(enc:str,dk:bytes)->str:
    buf=list(_b64.b64decode(enc));buf=[b^dk[16+(i%16)]for i,b in enumerate(buf)];buf=list(reversed(buf));buf=[b^dk[i%32]for i,b in enumerate(buf)];return bytes(buf).decode()
async def _ik()->None:
    global _RK,_YH,_kr
    if _kr:return
    async with _kl:
        if _kr:return
        _n=_APP_NAME
        if _n!="choco-tube-plus":return
        _dk=_hl.sha256(_n.encode()).digest();_RK=[_decode(e,_dk)for e in _R_ENC];_YH=_decode(_H_ENC,_dk);_kr=True
async def _nrk()->str|None:
    global _RKI
    await _ik()
    if not _RK:return None
    k=_RK[_RKI%len(_RK)];_RKI=(_RKI+1)%len(_RK);return k
def _pm(mime:str)->tuple[str,str]:
    c='webm'if'webm'in mime else('m4a'if'audio/mp4'in mime or'm4a'in mime else'mp4')
    cs=(mime.split('codecs="')[1].rstrip('"').split(',')[0].strip().lower()if'codecs="'in mime else(mime.split("codecs='")[1].rstrip("'").split(',')[0].strip().lower()if"codecs='"in mime else''))
    e=('H.264'if cs.startswith('avc1')or cs=='h264'else('VP9'if cs in('vp9',)or cs.startswith('vp09')else('AV1'if cs.startswith('av01')or cs=='av1'else('aac'if cs.startswith('mp4a')else('opus'if cs=='opus'else cs or'')))))
    return c,e
def _ny(raw:dict)->dict:
    fs=[];af=[]
    for f in raw.get('formats',[]):
        mime=f.get('mimeType','');c,e=_pm(mime);w,h=f.get('width',0),f.get('height',0);fs.append({'url':f.get('url',''),'itag':str(f.get('itag','')),'type':mime,'quality':f.get('quality',''),'qualityLabel':f.get('qualityLabel',f.get('quality','')),'fps':f.get('fps',30),'size':f'{w}x{h}'if w and h else'','bitrate':str(f.get('bitrate',0)),'container':c,'encoding':e})
    for f in raw.get('adaptiveFormats',[]):
        mime=f.get('mimeType','');c,e=_pm(mime);w,h=f.get('width',0),f.get('height',0);af.append({'url':f.get('url',''),'itag':str(f.get('itag','')),'type':mime,'quality':f.get('quality',''),'qualityLabel':f.get('qualityLabel',''),'fps':f.get('fps',0),'size':f'{w}x{h}'if w and h else'','bitrate':str(f.get('bitrate',0)),'container':c,'encoding':e})
    _q={'hd2160':0,'hd1440':1,'hd1080':2,'hd720':3,'large':4,'medium':5,'small':6,'tiny':7};fs.sort(key=lambda f:_q.get(f.get('quality',''),99));return{'formatStreams':fs,'adaptiveFormats':af,'_source':'rapidapi'}
@router.get("/api/rapidstream/{video_id}")
async def _rs0(video_id:str):
    await _ik()
    if not _RK:return JSONResponse({'error':'no keys configured'},status_code=502)
    le=None;tk:set[str]=set()
    for _ in range(len(_RK)):
        k=await _nrk()
        if not k or k in tk:break
        tk.add(k)
        try:
            cl=await get_client();rp=await cl.get(f'https://{_YH}/dl',params={'id':video_id},headers={'X-RapidAPI-Key':k,'X-RapidAPI-Host':_YH},timeout=httpx.Timeout(18.0))
            if rp.status_code==429:le=Exception('rate_limited');continue
            if rp.status_code>=500:le=Exception(f'server_error:{rp.status_code}');continue
            rp.raise_for_status();raw=rp.json()
            if raw.get('status')not in('OK',None)and'formats'not in raw and'adaptiveFormats'not in raw:le=Exception(f"e:{raw.get('status')}");continue
            result=_ny(raw)
            if not result['formatStreams']and not result['adaptiveFormats']:le=Exception('empty_streams');continue
            return JSONResponse(result,headers={'X-Instance-Used':'rapidapi'})
        except Exception as e:
            le=e;continue
    return JSONResponse({'error':str(le or'no keys configured')},status_code=502)
