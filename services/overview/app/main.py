"""FastAPI application entry point."""
from __future__ import annotations

import asyncio
import hashlib
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles

from .briefing import scheduler_loop
from .database import init_db
from .routers import overview

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


def _asset_version() -> str:
    """Short hash of everything under static/, so the asset URLs in the served
    HTML change whenever the files do and a redeploy is never served stale."""
    h = hashlib.sha1()
    for p in sorted(STATIC_DIR.rglob("*")):
        if p.is_file():
            h.update(p.relative_to(STATIC_DIR).as_posix().encode())
            h.update(p.read_bytes())
    return h.hexdigest()[:10]


ASSET_VERSION = _asset_version()


class RevalidatedStaticFiles(StaticFiles):
    """Static files the browser must revalidate before reusing (see the
    tasks service for the reasoning: module imports carry no ``?v=``)."""

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache"
        return response


def _base_path() -> str:
    """Normalise OVERVIEW_BASE_PATH to '' or '/prefix' (no trailing slash).

    Set this when the app is served below a path prefix by a reverse proxy.
    The proxy must forward the prefix intact: it becomes the ASGI ``root_path``
    and Starlette strips it when matching routes. The same value is baked into
    the served HTML so the asset links and the frontend API base carry it too.
    """
    raw = os.environ.get("OVERVIEW_BASE_PATH", "").strip().rstrip("/")
    if not raw:
        return ""
    return raw if raw.startswith("/") else f"/{raw}"


BASE_PATH = _base_path()


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    scheduler = asyncio.create_task(scheduler_loop())
    try:
        yield
    finally:
        scheduler.cancel()
        try:
            await scheduler
        except asyncio.CancelledError:
            pass


app = FastAPI(
    title="Atlas Overview",
    description=(
        "Today and the coming days on one page: calendar events, open tasks and "
        "upcoming deadlines, with a short briefing written by the local LLM."
    ),
    version="0.1.0",
    lifespan=lifespan,
    root_path=BASE_PATH,
)

app.include_router(overview.router)
app.mount("/static", RevalidatedStaticFiles(directory=STATIC_DIR), name="static")


@app.get("/api/health", tags=["meta"])
def health():
    return {"status": "ok"}


@app.get("/", include_in_schema=False)
def index():
    """Serve the UI shell with __BASE_PATH__ resolved for the current mount
    and __ASSET_VERSION__ stamped into the asset links."""
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    html = html.replace("__BASE_PATH__", BASE_PATH).replace("__ASSET_VERSION__", ASSET_VERSION)
    return HTMLResponse(html, headers={"Cache-Control": "no-cache"})
