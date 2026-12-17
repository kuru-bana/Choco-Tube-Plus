"""Watch router aggregator (streams live in streams.py)."""

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from choco.edu_params import get_edu_params
from choco.errors import upstream_error_response
from routers.videos import streams as _streams
from routers.videos import transcript as _transcript
from routers.videos import videoinfo as _videoinfo

router = APIRouter()


@router.get("/api/edu-params")
async def api_edu_params():
    try:
        return JSONResponse(await get_edu_params())
    except Exception as exc:
        return upstream_error_response(
            "edu-params", "fetch", exc, message="Eduパラメータを取得できませんでした"
        )


router.include_router(_transcript.router)
router.include_router(_videoinfo.router)
router.include_router(_streams.router)
