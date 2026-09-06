"""FastAPI application entry point for Atlas Chat."""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles

from . import config
from .database import init_db
from .routers import chat, sessions

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    logger.info("Ollama at %s, default model %s, num_ctx %s", config.OLLAMA_URL, config.DEFAULT_MODEL, config.NUM_CTX or "server default")
    yield


app = FastAPI(
    title="Atlas Chat",
    description="Chat with the local Ollama models. Conversations are kept in SQLite.",
    version="0.1.0",
    lifespan=lifespan,
    # Set when served below a path prefix by the reverse proxy: the prefix is
    # forwarded intact, becomes the ASGI root_path and is baked into the HTML.
    root_path=config.BASE_PATH,
)

app.include_router(sessions.router)
app.include_router(chat.router)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/api/health", tags=["meta"])
def health():
    return {"status": "ok"}


@app.get("/", include_in_schema=False)
def index():
    """Serve the UI shell with __BASE_PATH__ resolved for the current mount."""
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    return HTMLResponse(html.replace("__BASE_PATH__", config.BASE_PATH))
