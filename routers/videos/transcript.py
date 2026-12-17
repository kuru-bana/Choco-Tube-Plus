"""Transcript endpoints backed by youtube-transcript-api and Invidious."""

import asyncio
import logging
from urllib.parse import quote

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from youtube_transcript_api import YouTubeTranscriptApi as _YTA_Class

from choco.errors import log_upstream_failure, upstream_error_response
from choco.invidious import proxy_parallel

router = APIRouter()

_YTA = _YTA_Class()


@router.get("/api/transcript-langs/{video_id}")
async def transcript_langs(video_id: str):
    try:
        loop = asyncio.get_running_loop()
        transcript_list = await loop.run_in_executor(None, lambda: list(_YTA.list(video_id)))
        if transcript_list:
            tracks = [
                {
                    "label": t.language,
                    "language_code": t.language_code,
                    "source": "yta",
                    "is_generated": getattr(t, "is_generated", False),
                    "is_translatable": getattr(t, "is_translatable", False),
                }
                for t in transcript_list
            ]
            return JSONResponse(tracks)
    except Exception as exc:
        log_upstream_failure(
            "youtube-transcript", "list", exc, level=logging.DEBUG, video_id=video_id
        )

    try:
        result = await proxy_parallel("captions", f"/api/v1/captions/{video_id}")
        data = result.get("data", {})
        captions = data.get("captions", []) if isinstance(data, dict) else (data if isinstance(data, list) else [])
        if captions:
            return JSONResponse([
                {
                    "label": c.get("label") or c.get("languageCode") or c.get("language_code") or "?",
                    "language_code": c.get("languageCode") or c.get("language_code") or "",
                    "source": "invidious",
                    "is_generated": c.get("isGenerated", False),
                    "is_translatable": False,
                }
                for c in captions
            ])
    except Exception as exc:
        log_upstream_failure(
            "invidious", "captions", exc, level=logging.DEBUG, video_id=video_id
        )

    return upstream_error_response(
        "transcript",
        "list",
        message="no tracks found",
        extra={"tracks": []},
    )


@router.get("/api/transcript-data/{video_id}")
async def transcript_data(video_id: str, lang: str = "en", source: str = "auto"):
    if source != "invidious":
        try:
            loop = asyncio.get_running_loop()
            def _fetch():
                fetched = _YTA.fetch(video_id, languages=[lang])
                return [{"text": s.text, "start": s.start, "duration": s.duration} for s in fetched]
            lines = await loop.run_in_executor(None, _fetch)
            if lines:
                return JSONResponse(lines)
        except Exception as exc:
            log_upstream_failure(
                "youtube-transcript",
                "fetch",
                exc,
                level=logging.DEBUG,
                video_id=video_id,
                lang=lang,
            )

    try:
        result = await proxy_parallel("transcripts", f"/api/v1/transcripts/{video_id}?lang={quote(lang)}")
        data = result.get("data", [])
        if isinstance(data, list):
            lines = data
        elif isinstance(data, dict):
            lines = data.get("transcript", data.get("captions", []))
        else:
            lines = []
        if lines:
            return JSONResponse(lines)
    except Exception as exc:
        log_upstream_failure(
            "invidious",
            "transcripts",
            exc,
            level=logging.DEBUG,
            video_id=video_id,
            lang=lang,
        )

    return upstream_error_response(
        "transcript",
        "fetch",
        message="no transcript found",
    )


@router.get("/api/transcript-translate/{video_id}")
async def transcript_translate(video_id: str, lang: str = "en", target: str = "ja"):
    try:
        loop = asyncio.get_running_loop()
        def _fetch():
            tl = _YTA.list(video_id)
            tr = tl.find_transcript([lang])
            translated = tr.translate(target)
            fetched = translated.fetch()
            return [{"text": s.text, "start": s.start, "duration": s.duration} for s in fetched]
        lines = await loop.run_in_executor(None, _fetch)
        return JSONResponse(lines)
    except Exception as exc:
        return upstream_error_response(
            "youtube-transcript",
            "translate",
            exc,
            message="字幕を翻訳できませんでした",
            video_id=video_id,
            lang=lang,
            target=target,
        )
