from contextlib import asynccontextmanager
from pathlib import Path

import anyio
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException

from .ai.routes import router as ai_router
from .ai.runtime import supervisor_loop, review_loop
from .digital_twin import DEVICES, router as digital_twin_router
from .demo import TICK_SECONDS, router as demo_router, tick
from .device_agents import router as device_agents_router

WEB_DIR = Path(__file__).resolve().parents[1] / "web"


async def update_demo():
    while True:
        await anyio.sleep(TICK_SECONDS)
        await anyio.to_thread.run_sync(tick)


@asynccontextmanager
async def lifespan(app):
    async with anyio.create_task_group() as tasks:
        tasks.start_soon(update_demo)
        tasks.start_soon(supervisor_loop)
        tasks.start_soon(review_loop)
        yield
        tasks.cancel_scope.cancel()


app = FastAPI(title="Fusion Automation System", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)


NO_CACHE_PAGE_PATHS = {"/", "/energy", "/network", "/mission", "/digital-twin", "/guide"}


def should_no_cache(path: str) -> bool:
    """页面路由（无 .html 后缀）、静态资源与设备子页面都不缓存。"""

    return (
        path in NO_CACHE_PAGE_PATHS
        or path == "/api/ai/connection"
        or path.startswith("/digital-twin/")
        or path.endswith(".html")
        or path.startswith("/static/")
    )


@app.middleware("http")
async def no_cache_pages(request: Request, call_next):
    """演示期间页面与静态脚本不缓存，避免改了代码刷新后仍是旧 JS。"""

    response = await call_next(request)
    path = request.url.path
    if should_no_cache(path):
        response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
    return response


app.mount("/static", StaticFiles(directory=WEB_DIR / "static"), name="static")
app.include_router(digital_twin_router)
app.include_router(demo_router)
app.include_router(device_agents_router)
app.include_router(ai_router)


@app.get("/", include_in_schema=False)
def home():
    return FileResponse(WEB_DIR / "index.html")


@app.get("/guide", include_in_schema=False)
def guide():
    return FileResponse(WEB_DIR / "guide.html")


@app.get("/mission", include_in_schema=False)
def mission():
    return FileResponse(WEB_DIR / "mission.html")


@app.get("/digital-twin", include_in_schema=False)
def digital_twin():
    return FileResponse(WEB_DIR / "digital-twin.html")


@app.get("/energy", include_in_schema=False)
def energy():
    return FileResponse(WEB_DIR / "energy.html")


@app.get("/network", include_in_schema=False)
def network():
    return FileResponse(WEB_DIR / "network.html")


@app.get("/digital-twin/{device_id}", include_in_schema=False)
def digital_twin_device(device_id: str):
    if device_id not in DEVICES:
        raise HTTPException(404)
    return digital_twin()


@app.get("/health")
def health():
    return {"status": "ok"}


@app.exception_handler(404)
async def not_found(request: Request, exc: HTTPException):
    if request.url.path.startswith("/api/"):
        return JSONResponse({"detail": exc.detail}, status_code=404)
    return FileResponse(WEB_DIR / "404.html", status_code=404)
