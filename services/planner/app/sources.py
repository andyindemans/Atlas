"""Pull a week's events and tasks from the calendar and tasks services.

Nothing here is stored: every request reads both services live (only the
meals live in the planner's own database). Each source reports its own
reachability, so the page can flag a missing calendar while the tasks still
show, and the other way round. What the page changes (adding an event or a
task, ticking one off) is forwarded to the service that owns it.

Times reach the page already cut into per-day segments of local wall-clock
minutes, so the browser never does time-zone arithmetic of its own.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime, timedelta, timezone

import httpx
from dateutil.relativedelta import relativedelta

from . import config

logger = logging.getLogger(__name__)

DAY_MIN = 24 * 60
_UNIT_DAYS = {"day": 1, "week": 7}
_MAX_PROJECTIONS = 5000  # loop guard when projecting a repeat far ahead


# ── time helpers ─────────────────────────────────────────────────────────────

def now_local() -> datetime:
    return datetime.now(config.zone())


def week_start_of(d: date) -> date:
    """The Monday on or before ``d``."""
    return d - timedelta(days=d.weekday())


def _parse_date(raw: object) -> date | None:
    try:
        return date.fromisoformat(str(raw or "")[:10])
    except ValueError:
        return None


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


def _midnight(d: date, tz) -> datetime:
    return datetime.combine(d, datetime.min.time(), tzinfo=tz)


def _add_interval(d: date, value: int, unit: str) -> date:
    """The tasks service's repeat step: months by the calendar, the rest in days."""
    if unit == "month":
        return d + relativedelta(months=value)
    return d + timedelta(days=value * _UNIT_DAYS.get(unit, 1))


# ── talking to the other services ────────────────────────────────────────────

class SourceError(Exception):
    """A call to another service failed; ``status`` and ``detail`` go to the page."""

    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail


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


async def _fetch_events(client: httpx.AsyncClient, start: date, end: date) -> dict:
    if not config.CALENDAR_API_URL:
        return {"ok": True, "disabled": True, "events": []}
    # A day of margin either side: UTC-stamped events near midnight can land
    # in the week once they are moved to local time.
    lo = (start - timedelta(days=1)).isoformat()
    hi = (end + timedelta(days=1)).isoformat()
    url = f"{config.CALENDAR_API_URL}/api/calendar/events?start={lo}&end={hi}"
    try:
        data = await _get_json(client, url)
    except Exception as exc:  # noqa: BLE001 - reported to the page, not raised
        logger.warning("calendar fetch failed: %s", exc)
        return {"ok": False, "error": _error_text(exc), "events": []}
    return {"ok": True, "events": data.get("events") or []}


async def _fetch_tasks(client: httpx.AsyncClient, start: date, end: date) -> dict:
    empty = {"tasks": [], "completions": [], "people": []}
    if not config.TASKS_API_URL:
        return {"ok": True, "disabled": True, **empty}
    url = f"{config.TASKS_API_URL}/api/tasks/range?start={start.isoformat()}&end={end.isoformat()}"
    try:
        data = await _get_json(client, url)
    except Exception as exc:  # noqa: BLE001
        logger.warning("tasks fetch failed: %s", exc)
        return {"ok": False, "error": _error_text(exc), **empty}
    return {
        "ok": True,
        "tasks": data.get("tasks") or [],
        "completions": data.get("completions") or [],
        "people": data.get("people") or [],
    }


async def _fetch_calendars(client: httpx.AsyncClient) -> list[dict]:
    """The calendars a new event can go in: the local ones, not the read-only
    subscriptions. Empty when the calendar is down; the events report that."""
    if not config.CALENDAR_API_URL:
        return []
    try:
        data = await _get_json(client, f"{config.CALENDAR_API_URL}/api/calendar/calendars")
    except Exception as exc:  # noqa: BLE001
        logger.warning("calendar list fetch failed: %s", exc)
        return []
    return [
        {"href": c["href"], "name": c.get("name") or "", "color": c.get("color") or ""}
        for c in data.get("calendars") or []
        if isinstance(c, dict) and c.get("href") and not c.get("read_only")
    ]


async def _forward(base: str, name: str, method: str, path: str, payload: dict | None) -> dict:
    """Forward a write to another service; its own error message reaches the page."""
    if not base:
        raise SourceError(503, f"The {name} service is not configured.")
    try:
        async with httpx.AsyncClient(timeout=config.SOURCE_TIMEOUT) as client:
            r = await client.request(method, f"{base}{path}", json=payload)
    except httpx.HTTPError as exc:
        raise SourceError(502, f"The {name} service {_error_text(exc)}.") from exc
    try:
        data = r.json()
    except ValueError:
        data = None
    if r.status_code >= 400:
        detail = data.get("detail") if isinstance(data, dict) else None
        if not isinstance(detail, str) or not detail:
            detail = f"The {name} service answered HTTP {r.status_code}."
        raise SourceError(r.status_code, detail)
    return data if isinstance(data, dict) else {}


async def tasks_call(method: str, path: str, payload: dict | None = None) -> dict:
    """Forward a write (add, tick off, undo) to the tasks service."""
    return await _forward(config.TASKS_API_URL, "tasks", method, path, payload)


async def calendar_call(method: str, path: str, payload: dict | None = None) -> dict:
    """Forward a write (add an event) to the calendar service."""
    return await _forward(config.CALENDAR_API_URL, "calendar", method, path, payload)


# ── normalising ──────────────────────────────────────────────────────────────

def _event_out(ev: dict, days: list[date], tz) -> dict | None:
    """One calendar event with the parts of it that fall on each day.

    ``segments`` holds ``{date, from, to}`` in minutes since local midnight;
    an all-day event covers each of its days from 0 to 1440.
    """
    all_day = bool(ev.get("all_day"))
    try:
        start = _local_dt(ev.get("dtstart"), all_day, tz)
        end = _local_dt(ev.get("dtend") or ev.get("dtstart"), all_day, tz)
    except (ValueError, TypeError):
        return None
    if end <= start:
        end = start + (timedelta(days=1) if all_day else timedelta(minutes=30))

    segments = []
    for d in days:
        day_start, day_end = _midnight(d, tz), _midnight(d + timedelta(days=1), tz)
        if not (start < day_end and end > day_start):
            continue
        if all_day:
            segments.append({"date": d.isoformat(), "from": 0, "to": DAY_MIN})
            continue
        lo = start.hour * 60 + start.minute if start > day_start else 0
        hi = end.hour * 60 + end.minute if end < day_end else DAY_MIN
        segments.append({"date": d.isoformat(), "from": lo, "to": max(hi, lo + 1)})
    if not segments:
        return None
    return {
        "uid": ev.get("uid") or "",
        "summary": (ev.get("summary") or "").strip() or "(untitled)",
        "location": (ev.get("location") or "").strip(),
        "calendar": ev.get("calendar") or "",
        "color": ev.get("color") or "",
        "all_day": all_day,
        "start": start.isoformat(),
        "end": end.isoformat(),
        "segments": segments,
    }


def build_items(tasks: list[dict], completions: list[dict], people: list[dict],
                start: date, end: date, today: date) -> list[dict]:
    """Every task occurrence that belongs to the days ``start`` to ``end``.

    ``done``: a completion. It stays on the day it was due when it was done
    on time or early, and moves to the day it was done when it was late.
    ``open``: an active task due in the range. In the current week, tasks
    due before it are carried over (``carried``) so nothing late drops out.
    ``expected``: where a repeating chore will come round again if each
    turn is done on its day. Repeats count from when a chore was last done,
    so these are a forecast; they cannot be ticked off.
    """
    by_id = {p.get("id"): p for p in people if isinstance(p, dict)}

    def person(pid: str | None) -> tuple[str, str]:
        p = by_id.get(pid or "") or {}
        return p.get("name") or "", p.get("color") or ""

    def base(t: dict) -> dict:
        name, color = person(t.get("assignee_id"))
        return {
            "task_id": t.get("id") or "",
            "title": (t.get("title") or "").strip() or "(untitled)",
            "time": t.get("due_time") or "",
            "repeats": bool(t.get("repeats")),
            "interval_value": t.get("interval_value"),
            "interval_unit": t.get("interval_unit") or "",
            "assignee": name,
            "assignee_color": color,
            "late": False,
            "carried": False,
            "completion_id": "",
            "undoable": False,
            "done_at": "",
            "done_date": "",
            "done_by": "",
            "done_by_color": "",
        }

    items: list[dict] = []
    for c in completions:
        done_day = _parse_date(c.get("done_date"))
        if done_day is None:
            continue
        due = _parse_date(c.get("prev_due_date"))
        day = due if due and due >= done_day else done_day
        if not start <= day < end:
            continue
        who, who_color = person(c.get("person_id"))
        items.append({
            **base(c.get("task") or {}),
            "key": f"done:{c.get('id')}",
            "date": day.isoformat(),
            "status": "done",
            "due_date": due.isoformat() if due else "",
            "late": bool(due and due < done_day),
            "completion_id": c.get("id") or "",
            "undoable": bool(c.get("is_latest")),
            "done_at": c.get("done_at") or "",
            "done_date": done_day.isoformat(),
            "done_by": who,
            "done_by_color": who_color,
        })

    current_week = start <= today < end
    for t in tasks:
        due = _parse_date(t.get("due_date"))
        if due is None or due >= end:
            continue
        b = base(t)
        if due >= start or current_week:
            items.append({
                **b,
                "key": f"open:{b['task_id']}",
                "date": due.isoformat(),
                "status": "open",
                "due_date": due.isoformat(),
                "late": due < today,
                "carried": due < start,
            })
        value, unit = t.get("interval_value"), t.get("interval_unit")
        if not (t.get("repeats") and isinstance(value, int) and value > 0 and unit):
            continue
        # Due now or overdue: ticking it off today starts the clock from today.
        nxt = max(due, today)
        for _ in range(_MAX_PROJECTIONS):
            nxt = _add_interval(nxt, value, unit)
            if nxt >= end:
                break
            if nxt >= start:
                items.append({
                    **b,
                    "key": f"expected:{b['task_id']}:{nxt.isoformat()}",
                    "date": nxt.isoformat(),
                    "status": "expected",
                    "due_date": nxt.isoformat(),
                })

    items.sort(key=lambda i: (i["date"], i["time"], i["title"].casefold()))
    return items


# ── entry point ──────────────────────────────────────────────────────────────

async def fetch_week(start: date) -> dict:
    """Events and task occurrences for the seven days from ``start``."""
    tz = config.zone()
    now = now_local()
    end = start + timedelta(days=7)
    days = [start + timedelta(days=i) for i in range(7)]
    async with httpx.AsyncClient(timeout=config.SOURCE_TIMEOUT, follow_redirects=True) as client:
        cal, calendars, tasks = await asyncio.gather(
            _fetch_events(client, start, end), _fetch_calendars(client), _fetch_tasks(client, start, end),
        )

    events = [e for e in (_event_out(ev, days, tz) for ev in cal["events"]) if e]
    events.sort(key=lambda e: (not e["all_day"], e["start"], e["summary"].casefold()))
    people = [p for p in tasks["people"] if isinstance(p, dict)]
    items = build_items(tasks["tasks"], tasks["completions"], people, start, end, now.date())
    return {
        "start": start.isoformat(),
        "end": end.isoformat(),
        "days": [d.isoformat() for d in days],
        "today": now.date().isoformat(),
        "now": now.isoformat(),
        "calendar": {"ok": cal["ok"], "disabled": bool(cal.get("disabled")), "error": cal.get("error", "")},
        "tasks": {"ok": tasks["ok"], "disabled": bool(tasks.get("disabled")), "error": tasks.get("error", "")},
        "events": events,
        "items": items,
        "people": [{"id": p.get("id") or "", "name": p.get("name") or "", "color": p.get("color") or ""} for p in people],
        "calendars": calendars,
    }
