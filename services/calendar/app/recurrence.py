"""Datetime parsing, event serialization and RRULE expansion.

"""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone
from typing import List

from dateutil import parser as du_parser
from dateutil.rrule import rrulestr

from .database import CalendarEvent

logger = logging.getLogger(__name__)

RRULE_EXPANSION_LIMIT = 1000
_UNTIL_Z = re.compile(r"(UNTIL=\d{8}(?:T\d{6})?)Z", re.IGNORECASE)


def parse_dt_pair(s: str) -> tuple[datetime, bool]:
    """Parse a date/datetime string and return ``(naive datetime, is_utc)``.

    ``is_utc`` is True iff the input carried explicit timezone info; the
    returned datetime is then naive UTC. Plain dates and naive datetimes are
    returned unchanged (wall-clock semantics).
    """
    s = (s or "").strip()
    if not s:
        raise ValueError("empty datetime string")
    if len(s) == 10:
        return datetime.fromisoformat(s), False
    normalized = s[:-1] + "+00:00" if s.endswith(("Z", "z")) else s
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        parsed = du_parser.isoparse(normalized)
    if parsed.tzinfo is not None:
        return parsed.astimezone(timezone.utc).replace(tzinfo=None), True
    return parsed, False


def parse_dt(s: str) -> datetime:
    """Parse a date/datetime string to a naive datetime."""
    return parse_dt_pair(s)[0]


def recurrence_exdates(ev: CalendarEvent) -> list[str]:
    raw = ev.recurrence_exdates or ""
    if not raw:
        return []
    try:
        values = json.loads(raw)
    except Exception:
        return []
    if not isinstance(values, list):
        return []
    return [str(v) for v in values if isinstance(v, str) and v.strip()]


def occurrence_exdate_key(uid: str, ev: CalendarEvent) -> str:
    """Extract the exdate key (``YYYY-MM-DD`` or ``YYYY-MM-DDTHH:MM``) from a compound uid."""
    if "::" not in uid:
        return ""
    suffix = uid.split("::", 1)[1]
    return suffix[:10] if ev.all_day else suffix[:16]


def resolve_base_uid(uid: str) -> str:
    base = uid.split("::", 1)[0].strip()
    if not base:
        raise ValueError("invalid event uid")
    return base


def event_to_dict(ev: CalendarEvent) -> dict:
    """Serialize an event. UTC rows get a trailing ``Z`` on timed values."""
    if ev.all_day:
        start_str = ev.dtstart.strftime("%Y-%m-%d")
        end_str = ev.dtend.strftime("%Y-%m-%d")
    else:
        suffix = "Z" if ev.is_utc else ""
        start_str = ev.dtstart.isoformat() + suffix
        end_str = ev.dtend.isoformat() + suffix
    return {
        "uid": ev.uid,
        "series_uid": ev.uid,
        "is_recurrence": False,
        "summary": ev.summary or "",
        "dtstart": start_str,
        "dtend": end_str,
        "all_day": bool(ev.all_day),
        "is_utc": bool(ev.is_utc),
        "description": ev.description or "",
        "location": ev.location or "",
        "rrule": ev.rrule or "",
        "recurrence_exdates": recurrence_exdates(ev),
        "calendar": ev.calendar.name if ev.calendar else "",
        "calendar_href": ev.calendar_id,
        "color": ev.color or (ev.calendar.color if ev.calendar else ""),
    }


def expand_rrule(ev: CalendarEvent, start: datetime, end: datetime) -> List[dict]:
    """Expand a recurring event into occurrence dicts inside ``[start, end)``.

    Occurrences get a compound uid ``{base_uid}::{date_or_datetime}`` so the
    frontend can distinguish them while the series uid stays recoverable.
    Non-recurring events are returned as a single-item list.
    """
    duration = ev.dtend - ev.dtstart

    if not (ev.rrule or "").strip():
        d = event_to_dict(ev)
        d["truncated"] = False
        return [d]

    # dateutil refuses a UTC (``Z``) UNTIL combined with a naive DTSTART.
    rrule_str = _UNTIL_Z.sub(r"\1", ev.rrule)
    try:
        rule = rrulestr(rrule_str, dtstart=ev.dtstart)
    except Exception as ex:  # malformed rule: fall back to the base event
        logger.warning("Failed to parse rrule=%r for event %s: %s", ev.rrule, ev.uid, ex)
        if ev.dtstart < end and ev.dtend > start:
            d = event_to_dict(ev)
            d["truncated"] = False
            return [d]
        return []

    expand_start = start - duration
    results: List[dict] = []
    truncated = False
    base = event_to_dict(ev)
    exdates = set(recurrence_exdates(ev))

    for occ_start in rule.xafter(expand_start, inc=True):
        if occ_start >= end:
            break
        occ_end = occ_start + duration
        if occ_end <= start:
            continue
        if len(results) >= RRULE_EXPANSION_LIMIT:
            truncated = True
            break

        key = occ_start.strftime("%Y-%m-%d") if ev.all_day else occ_start.strftime("%Y-%m-%dT%H:%M")
        if key in exdates:
            continue

        d = dict(base)
        d["uid"] = f"{ev.uid}::{key}"
        d["series_uid"] = ev.uid
        d["is_recurrence"] = True
        d["truncated"] = False
        if ev.all_day:
            d["dtstart"] = occ_start.strftime("%Y-%m-%d")
            d["dtend"] = occ_end.strftime("%Y-%m-%d")
        else:
            suffix = "Z" if ev.is_utc else ""
            d["dtstart"] = occ_start.isoformat() + suffix
            d["dtend"] = occ_end.isoformat() + suffix
        results.append(d)

    if truncated:
        for d in results:
            d["truncated"] = True
    return results
