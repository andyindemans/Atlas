"""FastAPI application entry point for the Atlas home dashboard."""
from __future__ import annotations

import hashlib
import json
import logging
import os
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import HTMLResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles

from .services import SERVICES, get_status

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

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
    tasks service for the reasoning)."""

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache"
        return response


def _base_path() -> str:
    """Normalise HOME_BASE_PATH to '' or '/prefix' (no trailing slash).

    Set this when the app is served below a path prefix by a reverse proxy.
    The proxy must forward the prefix intact: it becomes the ASGI ``root_path``
    and Starlette strips it when matching routes. The same value is baked into
    the served HTML so the asset links carry it too.
    """
    raw = os.environ.get("HOME_BASE_PATH", "").strip().rstrip("/")
    if not raw:
        return ""
    return raw if raw.startswith("/") else f"/{raw}"


BASE_PATH = _base_path()

app = FastAPI(
    title="Atlas Home",
    description="Dashboard shell: a sidebar of services and a viewport that frames the selected one.",
    version="0.1.0",
    root_path=BASE_PATH,
)

app.mount("/static", RevalidatedStaticFiles(directory=STATIC_DIR), name="static")


@app.middleware("http")
async def cross_origin_isolation(request, call_next):
    """Make the dashboard a cross-origin isolated top-level document.

    Actual Budget needs SharedArrayBuffer, which browsers only expose when the
    top-level page (this one, when Actual is framed) sends these two headers.
    Every framed service must then send a matching Cross-Origin-Embedder-Policy
    too; Actual does so itself, the others get it from a Traefik middleware in
    compose/compose-services.yaml.
    """
    response = await call_next(request)
    response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
    response.headers["Cross-Origin-Embedder-Policy"] = "require-corp"
    return response


@app.get("/api/health", tags=["meta"])
def health():
    return {"status": "ok"}


@app.get("/api/services", tags=["services"])
def services():
    return [s.public() for s in SERVICES]


@app.get("/api/status", tags=["services"])
async def status(fresh: bool = False):
    return await get_status(fresh=fresh)


@app.get("/sw.js", include_in_schema=False)
def no_service_worker():
    """Always 404.

    Traefik routes the domain-root ``/sw.js`` here (see the actual-sw router in
    compose/compose-services.yaml). Actual Budget's service worker would
    otherwise take over every path on the domain; a 404 stops it from being
    registered and makes browsers drop an already installed copy.
    """
    return PlainTextResponse("Not Found", status_code=404)


@app.get("/", include_in_schema=False)
def index():
    """Serve the UI shell with the base path, asset version and service list resolved."""
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    services_json = json.dumps([s.public() for s in SERVICES]).replace("</", "<\\/")
    html = html.replace("__BASE_PATH__", BASE_PATH).replace("__ASSET_VERSION__", ASSET_VERSION)
    return HTMLResponse(html.replace("__SERVICES__", services_json), headers={"Cache-Control": "no-cache"})
