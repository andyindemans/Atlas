"""``/api/overview`` routes: the page's data in one call, plus a manual reseed."""
from __future__ import annotations

import asyncio
import time
from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy.orm import Session

from .. import briefing, config, sources
from ..database import get_db

router = APIRouter(prefix="/api/overview", tags=["overview"])

# The page polls while a briefing is being written; the lists do not have to
# be re-fetched from the other services every few seconds for that.
_CACHE_TTL = 60.0
_cache: dict | None = None
_cached_at = 0.0
_cache_lock = asyncio.Lock()


async def _live(fresh: bool) -> dict:
    global _cache, _cached_at
    async with _cache_lock:
        if not fresh and _cache and time.monotonic() - _cached_at < _CACHE_TTL:
            if _cache["today"] == sources.now_local().date().isoformat():
                return _cache
        _cache = await sources.fetch_all()
        _cached_at = time.monotonic()
        return _cache


@router.get("")
async def overview(fresh: bool = False, db: Session = Depends(get_db)):
    data = dict(await _live(fresh))
    now = sources.now_local()
    today = now.date()
    b = briefing.get_briefing(db, today)
    data.update({
        "now": now.isoformat(),
        "briefing": briefing.briefing_to_dict(b),
        "generating": briefing.is_generating(today),
        "seed_hour": config.SEED_HOUR,
        "next_seed_at": briefing.next_seed_at(now).isoformat(),
        "upcoming_days": config.UPCOMING_DAYS,
        "deadline_days": config.DEADLINE_DAYS,
        "deadlines_calendar": config.DEADLINES_CALENDAR,
        "model": config.OLLAMA_MODEL,
        "links": {"calendar": config.CALENDAR_PUBLIC_PATH, "tasks": config.TASKS_PUBLIC_PATH},
    })
    return data


@router.get("/briefings/{day}")
def briefing_for(day: str, db: Session = Depends(get_db)):
    try:
        d = date.fromisoformat(day)
    except ValueError:
        raise HTTPException(400, "day must be YYYY-MM-DD")
    b = briefing.get_briefing(db, d)
    if b is None:
        raise HTTPException(404, "No briefing for that day")
    return briefing.briefing_to_dict(b)


@router.post("/refresh", status_code=202)
async def refresh(response: Response):
    """Rewrite today's briefing now. Returns at once; the page polls."""
    today = sources.now_local().date()
    if briefing.is_generating():
        response.status_code = 200
        return {"ok": True, "started": False, "generating": True}
    asyncio.create_task(briefing.seed(today, "manual"))
    await asyncio.sleep(0)  # let the task take the lock before we answer
    return {"ok": True, "started": True, "generating": True}
