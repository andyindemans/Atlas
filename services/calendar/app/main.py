"""FastAPI application entry point."""
from __future__ import annotations

import asyncio
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles

from .database import SessionLocal, init_db
from .ics import sync_due_calendars
from .routers import calendar

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

logger = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"
_SWEEP_SECONDS = 5 * 60  # how often due subscriptions are looked for


def _base_path() -> str:
    """Normalise CALENDAR_BASE_PATH to '' or '/prefix' (no trailing slash).

    Set this when the app is served below a path prefix by a reverse proxy.
    The proxy must forward the prefix intact: it becomes the ASGI ``root_path``
    and Starlette strips it when matching routes. The same value is baked into
    the served HTML so the asset links and the frontend API base carry it too.
    """
    raw = os.environ.get("CALENDAR_BASE_PATH", "").strip().rstrip("/")
    if not raw:
        return ""
    return raw if raw.startswith("/") else f"/{raw}"


BASE_PATH = _base_path()


def _sync_due() -> int:
    db = SessionLocal()
    try:
        return sync_due_calendars(db)
    finally:
        db.close()


async def _subscription_refresh_loop() -> None:
    """Periodically pull every ICS subscription that has gone stale."""
    # A short initial delay lets the app finish starting before the first pull.
    await asyncio.sleep(10)
    while True:
        try:
            count = await asyncio.to_thread(_sync_due)
            if count:
                logger.info("Refreshed %d ICS subscription(s)", count)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("ICS refresh sweep failed")
        await asyncio.sleep(_SWEEP_SECONDS)


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    refresher = asyncio.create_task(_subscription_refresh_loop())
    try:
        yield
    finally:
        refresher.cancel()
        try:
            await refresher
        except asyncio.CancelledError:
            pass


app = FastAPI(
    title="Atlas Calendar",
    description=(
        "Standalone calendar webservice: local calendars and events with add, edit and "
        "remove, plus read-only subscriptions to shared ICS feeds."
    ),
    version="0.2.0",
    lifespan=lifespan,
    root_path=BASE_PATH,
)

app.include_router(calendar.router)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/api/health", tags=["meta"])
def health():
    return {"status": "ok"}


@app.get("/", include_in_schema=False)
def index():
    """Serve the UI shell with __BASE_PATH__ resolved for the current mount."""
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    return HTMLResponse(html.replace("__BASE_PATH__", BASE_PATH))
