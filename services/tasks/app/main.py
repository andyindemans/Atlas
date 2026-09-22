"""FastAPI application entry point."""
from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles

from .database import init_db
from .routers import tasks

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


def _base_path() -> str:
    """Normalise TASKS_BASE_PATH to '' or '/prefix' (no trailing slash).

    Set this when the app is served below a path prefix by a reverse proxy.
    The proxy must forward the prefix intact: it becomes the ASGI ``root_path``
    and Starlette strips it when matching routes. The same value is baked into
    the served HTML so the asset links and the frontend API base carry it too.
    """
    raw = os.environ.get("TASKS_BASE_PATH", "").strip().rstrip("/")
    if not raw:
        return ""
    return raw if raw.startswith("/") else f"/{raw}"


BASE_PATH = _base_path()


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    yield


app = FastAPI(
    title="Atlas Tasks",
    description=(
        "Household tasks: chores that repeat from when they were last done, "
        "daily morning/evening checklists, who does what, and a one-task 'what now?' picker."
    ),
    version="0.1.0",
    lifespan=lifespan,
    root_path=BASE_PATH,
)

app.include_router(tasks.router)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/api/health", tags=["meta"])
def health():
    return {"status": "ok"}


@app.get("/", include_in_schema=False)
def index():
    """Serve the UI shell with __BASE_PATH__ resolved for the current mount."""
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    return HTMLResponse(html.replace("__BASE_PATH__", BASE_PATH))
