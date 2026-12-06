from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException

WEB_DIR = Path(__file__).resolve().parents[1] / "web"

app = FastAPI(title="Fusion Automation System", docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=WEB_DIR / "static"), name="static")


@app.get("/", include_in_schema=False)
def home():
    return FileResponse(WEB_DIR / "mission.html")


@app.get("/modules", include_in_schema=False)
def modules():
    return FileResponse(WEB_DIR / "index.html")


@app.get("/mission", include_in_schema=False)
def mission():
    return FileResponse(WEB_DIR / "mission.html")


@app.get("/health")
def health():
    return {"status": "ok"}


@app.exception_handler(404)
async def not_found(_request: Request, _exc: HTTPException):
    return FileResponse(WEB_DIR / "404.html", status_code=404)
