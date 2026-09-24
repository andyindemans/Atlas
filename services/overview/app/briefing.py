"""Seeding: when and how the day's briefing gets written.

A briefing is written for the current local day at start-up and once a day at
``SEED_HOUR``. A failed attempt is retried a few times at a growing interval.
The scheduler is one asyncio task that wakes every ``_TICK`` seconds and
decides whether anything needs doing, so a container that was asleep or
restarted at an odd hour catches up on its own.
"""
from __future__ import annotations

import asyncio
import json
import logging
from datetime import date, datetime, timedelta, timezone

from sqlalchemy.orm import Session

from . import config, llm, sources
from .database import Briefing, SessionLocal

logger = logging.getLogger(__name__)

_TICK = 30                       # seconds between scheduler checks
_STARTUP_GRACE = 90              # seconds to wait for calendar/tasks before the first seed
_RETRY_BASE = 300                # first retry after 5 minutes, then doubling
_MAX_ATTEMPTS = 8                # per day; after that the page shows the failure
_STALE_PENDING = config.LLM_TIMEOUT + 120  # a "pending" older than this was interrupted

_lock = asyncio.Lock()
_running_for: date | None = None


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def is_generating(day: date | None = None) -> bool:
    return _running_for is not None and (day is None or _running_for == day)


def briefing_to_dict(b: Briefing | None) -> dict | None:
    if b is None:
        return None
    return {
        "day": b.day.isoformat(),
        "status": b.status,
        "title": b.title or "",
        "summary": b.summary or "",
        "week_ahead": b.week_ahead or "",
        "quote": b.quote or "",
        "quote_author": b.quote_author or "",
        "model": b.model or "",
        "error": b.error or "",
        "attempts": b.attempts or 0,
        "has_text": bool(b.summary),
        "generated_at": b.generated_at.isoformat() + "Z" if b.generated_at else "",
        "started_at": b.started_at.isoformat() + "Z" if b.started_at else "",
    }


def get_briefing(db: Session, day: date) -> Briefing | None:
    return db.get(Briefing, day)


# ── seeding ──────────────────────────────────────────────────────────────────

async def seed(day: date, reason: str) -> bool:
    """Write (or rewrite) the briefing for ``day``.

    Returns False without doing anything when another seed is in progress.
    An existing text stays on the row until the new one has arrived, so the
    page keeps showing yesterday's evening state rather than a spinner.
    """
    global _running_for
    if _lock.locked():
        return False
    async with _lock:
        _running_for = day
        try:
            await _seed_locked(day, reason)
        finally:
            _running_for = None
    return True


async def _seed_locked(day: date, reason: str) -> None:
    logger.info("Seeding briefing for %s (%s)", day.isoformat(), reason)
    db = SessionLocal()
    try:
        b = db.get(Briefing, day)
        if b is None:
            b = Briefing(day=day)
            db.add(b)
        b.status = "pending"
        b.error = ""
        b.started_at = _utcnow()
        b.attempts = (b.attempts or 0) + 1
        db.commit()
    finally:
        db.close()

    error = ""
    result: dict | None = None
    snapshot: dict | None = None
    try:
        now = sources.now_local()
        if now.date() != day:
            # Seeding "today" across midnight: pin the data to the requested day.
            now = datetime.combine(day, now.time(), tzinfo=now.tzinfo)
        snapshot = await sources.fetch_all(now)
        down = [
            name for name in ("calendar", "tasks")
            if not snapshot[name]["ok"] and not snapshot[name]["disabled"]
        ]
        if down:
            # Writing "nothing planned" because a source was down would be
            # wrong in a way nobody would notice. Fail and let the retry win.
            raise RuntimeError(f"{' and '.join(down)} service {'is' if len(down) == 1 else 'are'} unreachable")
        result = await llm.generate(snapshot)
    except Exception as exc:  # noqa: BLE001 - stored on the row and shown on the page
        error = llm.describe_error(exc)
        logger.warning("Briefing for %s failed: %s", day.isoformat(), error)

    db = SessionLocal()
    try:
        b = db.get(Briefing, day)
        if b is None:  # deleted meanwhile; nothing to update
            return
        if result:
            b.status = "ready"
            b.title = result["title"]
            b.summary = result["summary"]
            b.week_ahead = result["week_ahead"]
            b.quote = result["quote"]
            b.quote_author = result["quote_author"]
            b.model = config.OLLAMA_MODEL
            b.error = ""
            b.generated_at = _utcnow()
            b.snapshot = json.dumps(_trim_snapshot(snapshot or {}), ensure_ascii=False)
            logger.info("Briefing for %s ready: %r", day.isoformat(), b.title)
        else:
            b.status = "failed"
            b.error = error
        db.commit()
    finally:
        db.close()


def _trim_snapshot(snapshot: dict) -> dict:
    keep = ("today", "now", "events_today", "events_upcoming", "deadlines", "open_tasks", "upcoming_tasks")
    return {k: snapshot.get(k) for k in keep}


# ── scheduler ────────────────────────────────────────────────────────────────

def _retry_due(b: Briefing, now_utc: datetime) -> bool:
    """Whether a failed or interrupted row should be tried again now."""
    attempts = b.attempts or 0
    if b.status == "pending":
        started = b.started_at or b.updated_at
        return started is not None and (now_utc - started).total_seconds() > _STALE_PENDING
    if b.status == "failed":
        if attempts >= _MAX_ATTEMPTS:
            return False
        wait = _RETRY_BASE * (2 ** max(0, attempts - 1))
        return (now_utc - (b.updated_at or b.created_at)).total_seconds() >= wait
    return False


def _what_needs_seeding(now_local: datetime) -> tuple[date, str] | None:
    """The day to seed now and why, or None."""
    today = now_local.date()
    db = SessionLocal()
    try:
        b = db.get(Briefing, today)
        if b is None:
            return (today, "daily") if now_local.hour >= config.SEED_HOUR else None
        if _retry_due(b, _utcnow()):
            return today, f"retry {b.attempts or 0}"
        return None
    finally:
        db.close()


async def scheduler_loop() -> None:
    """Start-up seed, then the daily seed and retries."""
    await asyncio.sleep(3)
    deadline = asyncio.get_running_loop().time() + _STARTUP_GRACE
    while asyncio.get_running_loop().time() < deadline:
        try:
            if await sources.sources_healthy():
                break
        except Exception:  # noqa: BLE001
            pass
        await asyncio.sleep(5)
    try:
        await seed(sources.now_local().date(), "startup")
    except Exception:  # noqa: BLE001
        logger.exception("start-up seed crashed")

    while True:
        await asyncio.sleep(_TICK)
        try:
            job = await asyncio.to_thread(_what_needs_seeding, sources.now_local())
            if job:
                await seed(*job)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.exception("scheduler tick failed")


def next_seed_at(now_local: datetime) -> datetime:
    """When the next daily briefing is written, for the page's empty state."""
    at = now_local.replace(hour=config.SEED_HOUR, minute=0, second=0, microsecond=0)
    if at <= now_local:
        at += timedelta(days=1)
    return at
