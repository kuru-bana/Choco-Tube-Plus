import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.middleware.gzip import GZipMiddleware
from starlette.responses import RedirectResponse

from choco.errors import UpstreamError, upstream_error_handler
from choco.http_client import close_client, get_client
from choco.keepalive import periodic_keepalive
from choco.observability import RequestLoggingMiddleware, configure_logging
from choco.settings import PHOTO_DIR, STATIC_DIR, template_path
from routers import pages, static
from routers.proxy import proxy, thumb
from routers.videos import watch, channel, shorts, search, download
from routers.tool import youtube as tool_youtube
from routers.tool import game as tool_game
from routers.tool import programing as tool_programing
from routers.tool import proxy as tool_proxy

AUTH_COOKIE_NAME = "choco_auth"
AUTH_COOKIE_VALUE = "choco_session_ok"

# パスを完全一致 or prefix で許可するリスト（ログイン不要）
_PUBLIC_EXACT = {"/login", "/api/login", "/forgot", "/api/quiz-login", "/whats", "/version"}
_PUBLIC_PREFIX = ("/static/", "/photo/", "/proxy/", "/thumb/")


class AuthMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        path = request.url.path
        if path in _PUBLIC_EXACT or path.startswith(_PUBLIC_PREFIX):
            return await call_next(request)
        token = request.cookies.get(AUTH_COOKIE_NAME)
        if token != AUTH_COOKIE_VALUE:
            return RedirectResponse(url="/login")
        return await call_next(request)


@asynccontextmanager
async def lifespan(app: FastAPI):
    await get_client()
    task = asyncio.create_task(periodic_keepalive())
    try:
        yield
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await close_client()


configure_logging()
app = FastAPI(lifespan=lifespan)
app.add_exception_handler(UpstreamError, upstream_error_handler)

app.include_router(proxy.router)
app.include_router(thumb.router)
app.include_router(shorts.router)
app.include_router(watch.router)
app.include_router(channel.router)
app.include_router(search.router)
app.include_router(download.router)
app.include_router(static.router)
app.include_router(pages.router)
app.include_router(tool_youtube.router)
app.include_router(tool_game.router)
app.include_router(tool_programing.router)
app.include_router(tool_proxy.router)

app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
app.mount("/photo", StaticFiles(directory=PHOTO_DIR), name="photo")
# ↓wistaのサーバー認証偽装（必ず一番最後）
@app.get("/{full_path:path}")
async def spa_fallback(full_path: str):
    from fastapi.responses import JSONResponse, Response
    if full_path.startswith(("api/", "proxy/")):
        return JSONResponse({"error": "見つかりませんでした"}, status_code=404)
    if (
        full_path.startswith("__replco")
        or full_path.startswith("@")
        or full_path.startswith("node_modules")
        or full_path.endswith(".js")
        or full_path.endswith(".ts")
        or full_path.endswith(".tsx")
        or full_path.endswith(".jsx")
        or full_path.endswith(".map")
    ):
        return Response(status_code=404)
    return FileResponse(template_path("tool", "youtube", "wista.html"))

class StaticCacheMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        response = await call_next(request)
        if request.url.path.startswith("/static/"):
            response.headers["Cache-Control"] = "public, max-age=86400"
        return response


app.add_middleware(AuthMiddleware)
app.add_middleware(StaticCacheMiddleware)
app.add_middleware(GZipMiddleware, minimum_size=500)
app.add_middleware(RequestLoggingMiddleware)
