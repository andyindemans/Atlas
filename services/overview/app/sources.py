"""Pull today's data from the calendar and tasks services and normalise it.

Everything the page lists comes from here, live; only the briefing text is
stored. Each source reports its own reachability so the page can say
"calendar unreachable" in the cards that need it while the rest still works.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime, timedelta, timezone

import httpx

from . import config

logger = logging.getLogger(__name__)

MAX_TODAY = 30
MAX_UPCOMING = 60
MAX_TASKS = 60
MAX_DEADLINES = 40


# ── time helpers ─────────────────────────────────────────────────────────────

def now_local() -> datetime:
    return datetime.now(config.zone())


def _local_dt(raw: str, all_day: bool, tz) -> datetime:
    """A calendar timestamp as a tz-aware local datetime.

    All-day values are plain dates. Timed values are naive local wall-clock
    time, or UTC when they carry a trailing ``Z`` (see the calendar service).
    """
    raw = (raw or "").strip()
    if all_day or len(raw) == 10:
        return datetime.combine(date.fromisoformat(raw[:10]), datetime.min.time(), tzinfo=tz)
    if raw.endswith(("Z", "z")):
        return datetime.fromisoformat(raw[:-1]).replace(tzinfo=timezone.utc).astimezone(tz)
    parsed = datetime.fromisoformat(raw)
    return parsed.astimezone(tz) if parsed.tzinfo else parsed.replace(tzinfo=tz)


# ── fetching ─────────────────────────────────────────────────────────────────

async def _get_json(client: httpx.AsyncClient, url: str) -> dict:
    r = await client.get(url)
    r.raise_for_status()
    data = r.json()
    if not isinstance(data, dict):
        raise ValueError("unexpected response shape")
    return data


def _error_text(exc: Exception) -> str:
    """Reads as a predicate after "It": "It is not reachable", "It timed out"."""
    if isinstance(exc, httpx.ConnectError):
        return "is not reachable"
    if isinstance(exc, httpx.TimeoutException):
        return "timed out"
    if isinstance(exc, httpx.HTTPStatusError):
        return f"answered HTTP {exc.response.status_code}"
    if isinstance(exc, ValueError):
        return "sent an unexpected response"
    return f"failed: {exc}" if str(exc) else "failed"


async def _fetch_events(client: httpx.AsyncClient, today: date) -> dict:
    if not config.CALENDAR_API_URL:
        return {"ok": True, "disabled": True, "events": []}
    start = (today - timedelta(days=1)).isoformat()
    end = (today + timedelta(days=config.DEADLINE_DAYS + 2)).isoformat()
    url = f"{config.CALENDAR_API_URL}/api/calendar/events?start={start}&end={end}"
    try:
        data = await _get_json(client, url)
    except Exception as exc:  # noqa: BLE001 - reported to the page, not raised
        logger.warning("calendar fetch failed: %s", exc)
        return {"ok": False, "error": _error_text(exc), "events": []}
    return {"ok": True, "events": data.get("events") or []}


async def _fetch_tasks(client: httpx.AsyncClient) -> dict:
    if not config.TASKS_API_URL:
        return {"ok": True, "disabled": True, "tasks": [], "people": []}
    url = f"{config.TASKS_API_URL}/api/tasks/overview"
    try:
        data = await _get_json(client, url)
    except Exception as exc:  # noqa: BLE001
        logger.warning("tasks fetch failed: %s", exc)
        return {"ok": False, "error": _error_text(exc), "tasks": [], "people": []}
    return {"ok": True, "tasks": data.get("tasks") or [], "people": data.get("people") or []}


# ── normalising ──────────────────────────────────────────────────────────────

def _event_out(ev: dict, start: datetime, end: datetime, all_day: bool, is_deadline: bool) -> dict:
    last_day = (end - timedelta(days=1)).date() if all_day else end.date()
    if last_day < start.date():
        last_day = start.date()
    return {
        "uid": ev.get("uid") or "",
        "summary": (ev.get("summary") or "").strip() or "(untitled)",
        "location": (ev.get("location") or "").strip(),
        "calendar": ev.get("calendar") or "",
        "color": ev.get("color") or "",
        "all_day": all_day,
        "start": start.isoformat(),
        "end": end.isoformat(),
        "date": start.date().isoformat(),
        "end_date": last_day.isoformat(),
        "is_deadline": is_deadline,
    }


def _normalise_events(raw: list[dict], now: datetime) -> tuple[list[dict], list[dict], list[dict]]:
    """Split raw calendar events into (today, upcoming, deadlines).

    ``today``: anything overlapping the current local day, all-day first.
    ``upcoming``: starts on one of the next UPCOMING_DAYS days, deadlines
    calendar excluded (those have their own list).
    ``deadlines``: events on the deadlines calendar from today onwards.
    """
    tz = now.tzinfo
    today = now.date()
    day_start = datetime.combine(today, datetime.min.time(), tzinfo=tz)
    day_end = day_start + timedelta(days=1)
    upcoming_end = today + timedelta(days=config.UPCOMING_DAYS)
    deadline_end = today + timedelta(days=config.DEADLINE_DAYS)
    deadline_cal = config.DEADLINES_CALENDAR.casefold()

    today_out: list[dict] = []
    upcoming: list[dict] = []
    deadlines: list[dict] = []
    for ev in raw:
        try:
            all_day = bool(ev.get("all_day"))
            start = _local_dt(ev.get("dtstart"), all_day, tz)
            end = _local_dt(ev.get("dtend"), all_day, tz)
        except (ValueError, TypeError):
            continue
        if end <= start:
            end = start + (timedelta(days=1) if all_day else timedelta(hours=1))
        is_deadline = bool(deadline_cal) and (ev.get("calendar") or "").casefold() == deadline_cal
        out = _event_out(ev, start, end, all_day, is_deadline)

        if start < day_end and end > day_start:
            today_out.append(out)
        elif today < start.date() <= upcoming_end and not is_deadline:
            upcoming.append(out)
        if is_deadline and today <= start.date() <= deadline_end:
            deadlines.append(out)

    key = lambda e: (not e["all_day"], e["start"], e["summary"].casefold())  # noqa: E731
    today_out.sort(key=key)
    upcoming.sort(key=lambda e: (e["date"], not e["all_day"], e["start"]))
    deadlines.sort(key=lambda e: (e["date"], e["summary"].casefold()))
    return today_out[:MAX_TODAY], upcoming[:MAX_UPCOMING], deadlines[:MAX_DEADLINES]


def _normalise_tasks(raw: list[dict], people: list[dict]) -> tuple[list[dict], list[dict]]:
    """Split active tasks into (open, upcoming).

    ``open``: due now (latest first) followed by dateless one-offs.
    ``upcoming``: due within DEADLINE_DAYS, soonest first.
    """
    by_id = {p.get("id"): p for p in people if isinstance(p, dict)}

    def out(t: dict) -> dict:
        p = by_id.get(t.get("assignee_id") or "")
        return {
            "id": t.get("id") or "",
            "title": (t.get("title") or "").strip() or "(untitled)",
            "due_date": t.get("due_date") or "",
            "days_until": t.get("days_until"),
            "is_due": bool(t.get("is_due")),
            "repeats": bool(t.get("repeats")),
            "assignee": (p or {}).get("name") or "",
            "assignee_color": (p or {}).get("color") or "",
        }

    due = [t for t in raw if t.get("is_due")]
    due.sort(key=lambda t: (t.get("days_until") if t.get("days_until") is not None else 0, t.get("title") or ""))
    whenever = [t for t in raw if not t.get("due_date")]
    upcoming = [
        t for t in raw
        if t.get("due_date") and not t.get("is_due")
        and isinstance(t.get("days_until"), int) and 0 < t["days_until"] <= config.DEADLINE_DAYS
    ]
    upcoming.sort(key=lambda t: (t["due_date"], t.get("title") or ""))
    open_out = [out(t) for t in due + whenever][:MAX_TASKS]
    return open_out, [out(t) for t in upcoming][:MAX_TASKS]


# ── entry point ──────────────────────────────────────────────────────────────

async def fetch_all(now: datetime | None = None) -> dict:
    """Everything the page and the briefing prompt need, in one dict."""
    now = now or now_local()
    today = now.date()
    async with httpx.AsyncClient(timeout=config.SOURCE_TIMEOUT, follow_redirects=True) as client:
        cal, tasks = await asyncio.gather(_fetch_events(client, today), _fetch_tasks(client))

    events_today, events_upcoming, deadlines = _normalise_events(cal["events"], now)
    open_tasks, upcoming_tasks = _normalise_tasks(tasks["tasks"], tasks["people"])
    return {
        "today": today.isoformat(),
        "now": now.isoformat(),
        "calendar": {"ok": cal["ok"], "disabled": bool(cal.get("disabled")), "error": cal.get("error", "")},
        "tasks": {"ok": tasks["ok"], "disabled": bool(tasks.get("disabled")), "error": tasks.get("error", "")},
        "events_today": events_today,
        "events_upcoming": events_upcoming,
        "deadlines": deadlines,
        "open_tasks": open_tasks,
        "upcoming_tasks": upcoming_tasks,
    }


async def sources_healthy() -> bool:
    """True when every enabled source answers its health endpoint."""
    urls = [u for u in (config.CALENDAR_API_URL, config.TASKS_API_URL) if u]
    if not urls:
        return True
    async with httpx.AsyncClient(timeout=3.0) as client:
        results = await asyncio.gather(
            *(client.get(f"{u}/api/health") for u in urls), return_exceptions=True
        )
    return all(not isinstance(r, Exception) and r.status_code < 500 for r in results)
