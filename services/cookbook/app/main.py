"""FastAPI application entry point."""
from __future__ import annotations

import asyncio
import hashlib
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.gzip import GZipMiddleware

from . import jobs, library, shopping
from .database import init_db
from .routers import cookbook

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
    """Normalise COOKBOOK_BASE_PATH to '' or '/prefix' (no trailing slash).

    Set this when the app is served below a path prefix by a reverse proxy.
    The proxy must forward the prefix intact: it becomes the ASGI ``root_path``
    and Starlette strips it when matching routes. The same value is baked into
    the served HTML so the asset links and the frontend API base carry it too.
    """
    raw = os.environ.get("COOKBOOK_BASE_PATH", "").strip().rstrip("/")
    if not raw:
        return ""
    return raw if raw.startswith("/") else f"/{raw}"


BASE_PATH = _base_path()


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    interrupted = jobs.fail_interrupted()
    if interrupted:
        logger.info("%s menu(s) were interrupted by the restart and marked failed", interrupted)
    # Both loops load what the database holds first, then go to their source.
    background = [asyncio.create_task(library.sync_loop()), asyncio.create_task(shopping.feed.run())]
    try:
        yield
    finally:
        for task in background:
            task.cancel()
        for task in background:
            try:
                await task
            except asyncio.CancelledError:
                pass


app = FastAPI(
    title="Atlas Cookbook",
    description=(
        "A week of dinners for the household: real recipes that fit its allergies, meats and "
        "kitchen, chosen by the local LLM, with a shopping list priced at the supermarket."
    ),
    version="0.1.0",
    lifespan=lifespan,
    root_path=BASE_PATH,
)

# The 3D kitchen ships a 2 MB library; text compresses to a fraction of that.
app.add_middleware(GZipMiddleware, minimum_size=1024)

app.include_router(cookbook.router)
app.mount("/static", RevalidatedStaticFiles(directory=STATIC_DIR), name="static")


@app.exception_handler(RequestValidationError)
async def invalid_request(_request, exc: RequestValidationError):
    """A malformed request as one sentence, in the shape of every other error
    (the page shows ``detail`` as text; pydantic's list would print as JSON)."""
    first = exc.errors()[0] if exc.errors() else {}
    where = ".".join(str(part) for part in first.get("loc", ()) if part not in ("body", "query", "path"))
    hint = f" (“{where}”: {str(first.get('msg', '')).lower()})" if where else ""
    return JSONResponse({"detail": f"The request could not be read{hint}."}, status_code=400)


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
