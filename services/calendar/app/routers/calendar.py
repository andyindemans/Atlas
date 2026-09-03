"""``/api/calendar`` routes: calendar CRUD and event CRUD with recurrence expansion."""
from __future__ import annotations

import json
import logging
import uuid
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import and_, or_
from sqlalchemy.orm import Session

from ..database import CalendarCal, CalendarEvent, get_db
from ..recurrence import (
    event_to_dict,
    expand_rrule,
    occurrence_exdate_key,
    parse_dt,
    parse_dt_pair,
    recurrence_exdates,
    resolve_base_uid,
)
from ..schemas import CalendarCreate, CalendarUpdate, EventCreate, EventUpdate

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/calendar", tags=["calendar"])

DEFAULT_CALENDAR_ID = "personal"
DEFAULT_CALENDAR_NAME = "Personal"
DEFAULT_CALENDAR_COLOR = "#5b8abf"


# ── helpers ──────────────────────────────────────────────────────────────────

def _ensure_default_calendar(db: Session) -> CalendarCal:
    """Return the first calendar, creating the default one when none exist."""
    cal = db.query(CalendarCal).order_by(CalendarCal.created_at).first()
    if cal:
        return cal
    cal = CalendarCal(id=DEFAULT_CALENDAR_ID, name=DEFAULT_CALENDAR_NAME, color=DEFAULT_CALENDAR_COLOR)
    db.add(cal)
    db.flush()
    return cal


def _get_calendar_or_404(db: Session, cal_id: str) -> CalendarCal:
    cal = db.get(CalendarCal, cal_id)
    if not cal:
        raise HTTPException(404, "Calendar not found")
    return cal


def _get_event_or_404(db: Session, uid: str) -> CalendarEvent:
    ev = db.get(CalendarEvent, uid)
    if not ev:
        raise HTTPException(404, "Event not found")
    return ev


def _calendar_to_dict(cal: CalendarCal) -> dict:
    return {"name": cal.name, "href": cal.id, "color": cal.color}


# ── calendars ────────────────────────────────────────────────────────────────

@router.get("/calendars")
def list_calendars(db: Session = Depends(get_db)):
    _ensure_default_calendar(db)
    db.commit()
    cals = db.query(CalendarCal).order_by(CalendarCal.created_at).all()
    return {"calendars": [_calendar_to_dict(c) for c in cals]}


@router.post("/calendars", status_code=201)
def create_calendar(data: CalendarCreate, db: Session = Depends(get_db)):
    cal = CalendarCal(id=str(uuid.uuid4()), name=data.name.strip(), color=data.color)
    db.add(cal)
    db.commit()
    return {"ok": True, **_calendar_to_dict(cal)}


@router.put("/calendars/{cal_id}")
def update_calendar(cal_id: str, data: CalendarUpdate, db: Session = Depends(get_db)):
    cal = _get_calendar_or_404(db, cal_id)
    if data.name is not None:
        cal.name = data.name.strip()
    if data.color is not None:
        cal.color = data.color
    db.commit()
    return {"ok": True, **_calendar_to_dict(cal)}


@router.delete("/calendars/{cal_id}")
def delete_calendar(cal_id: str, db: Session = Depends(get_db)):
    cal = _get_calendar_or_404(db, cal_id)
    db.delete(cal)  # cascades to events
    db.commit()
    return {"ok": True}


# ── events ───────────────────────────────────────────────────────────────────

@router.get("/events")
def list_events(start: str, end: str, calendar: str = "", db: Session = Depends(get_db)):
    try:
        start_dt = parse_dt(start)
        end_dt = parse_dt(end)
    except ValueError:
        logger.warning("list_events: unparseable range start=%r end=%r", start, end)
        return {"events": []}
    if end_dt <= start_dt:
        raise HTTPException(400, "end must be after start")

    q = db.query(CalendarEvent).join(CalendarCal).filter(
        or_(
            # Non-recurring: the event window must overlap the query window.
            and_(
                or_(CalendarEvent.rrule == "", CalendarEvent.rrule.is_(None)),
                CalendarEvent.dtstart < end_dt,
                CalendarEvent.dtend > start_dt,
            ),
            # Recurring: fetch every series that started before the window
            # ends; expansion below decides which occurrences fall inside.
            and_(
                CalendarEvent.rrule.isnot(None),
                CalendarEvent.rrule != "",
                CalendarEvent.dtstart < end_dt,
            ),
        )
    )
    if calendar:
        q = q.filter((CalendarEvent.calendar_id == calendar) | (CalendarCal.name == calendar))

    expanded: list[dict] = []
    for ev in q.order_by(CalendarEvent.dtstart).all():
        expanded.extend(expand_rrule(ev, start_dt, end_dt))
    expanded.sort(key=lambda d: d["dtstart"])

    response: dict = {"events": expanded}
    if any(d.get("truncated") for d in expanded):
        response["truncated"] = True
    return response


@router.get("/events/{uid}")
def get_event(uid: str, db: Session = Depends(get_db)):
    try:
        base_uid = resolve_base_uid(uid)
    except ValueError as e:
        raise HTTPException(400, str(e))
    ev = _get_event_or_404(db, base_uid)
    return event_to_dict(ev)


@router.post("/events", status_code=201)
def create_event(data: EventCreate, db: Session = Depends(get_db)):
    cal = None
    if data.calendar_href:
        cal = db.get(CalendarCal, data.calendar_href)
        if not cal:
            raise HTTPException(404, "Calendar not found")
    if not cal:
        cal = _ensure_default_calendar(db)

    try:
        dtstart, is_utc = parse_dt_pair(data.dtstart)
        if data.dtend:
            dtend, end_utc = parse_dt_pair(data.dtend)
            is_utc = is_utc or end_utc
        elif data.all_day:
            dtend = dtstart + timedelta(days=1)
        else:
            dtend = dtstart + timedelta(hours=1)
    except ValueError as e:
        raise HTTPException(400, f"Invalid datetime: {e}")

    if data.all_day:
        dtstart = dtstart.replace(hour=0, minute=0, second=0, microsecond=0)
        dtend = dtend.replace(hour=0, minute=0, second=0, microsecond=0)
        if dtend <= dtstart:
            dtend = dtstart + timedelta(days=1)
    elif dtend <= dtstart:
        raise HTTPException(400, "End must be after start")

    ev = CalendarEvent(
        uid=str(uuid.uuid4()),
        calendar_id=cal.id,
        summary=data.summary.strip(),
        description=data.description or "",
        location=data.location or "",
        dtstart=dtstart,
        dtend=dtend,
        all_day=data.all_day,
        is_utc=is_utc and not data.all_day,
        rrule=(data.rrule or "").strip(),
        color=data.color or None,
    )
    db.add(ev)
    db.commit()
    db.refresh(ev)
    return {"ok": True, "uid": ev.uid, "event": event_to_dict(ev)}


@router.put("/events/{uid}")
def update_event(uid: str, data: EventUpdate, db: Session = Depends(get_db)):
    try:
        base_uid = resolve_base_uid(uid)
    except ValueError as e:
        raise HTTPException(400, str(e))
    ev = _get_event_or_404(db, base_uid)

    try:
        if data.summary is not None:
            ev.summary = data.summary.strip()
        if data.description is not None:
            ev.description = data.description
        if data.location is not None:
            ev.location = data.location
        if data.calendar_href is not None:
            _get_calendar_or_404(db, data.calendar_href)
            ev.calendar_id = data.calendar_href
        if data.dtstart is not None:
            ev.dtstart, s_utc = parse_dt_pair(data.dtstart)
            if s_utc:
                ev.is_utc = True
        if data.dtend is not None:
            ev.dtend, e_utc = parse_dt_pair(data.dtend)
            if e_utc:
                ev.is_utc = True
    except ValueError as e:
        raise HTTPException(400, f"Invalid datetime: {e}")

    if data.all_day is not None:
        ev.all_day = data.all_day
        if data.all_day:
            ev.is_utc = False
            ev.dtstart = ev.dtstart.replace(hour=0, minute=0, second=0, microsecond=0)
            ev.dtend = ev.dtend.replace(hour=0, minute=0, second=0, microsecond=0)
            if ev.dtend <= ev.dtstart:
                ev.dtend = ev.dtstart + timedelta(days=1)
    if not ev.all_day and ev.dtend <= ev.dtstart:
        db.rollback()
        raise HTTPException(400, "End must be after start")
    if data.rrule is not None:
        new_rule = data.rrule.strip()
        if new_rule != (ev.rrule or ""):
            ev.recurrence_exdates = ""  # a new rule invalidates old skipped occurrences
        ev.rrule = new_rule
    if data.color is not None:
        ev.color = data.color or None

    db.commit()
    db.refresh(ev)
    return {"ok": True, "event": event_to_dict(ev)}


@router.delete("/events/{uid}")
def delete_event(uid: str, scope: str = "series", db: Session = Depends(get_db)):
    try:
        base_uid = resolve_base_uid(uid)
    except ValueError as e:
        raise HTTPException(400, str(e))
    ev = _get_event_or_404(db, base_uid)

    is_occurrence_delete = scope in {"occurrence", "instance"} and "::" in uid and bool(ev.rrule)
    if is_occurrence_delete:
        key = occurrence_exdate_key(uid, ev)
        if not key:
            raise HTTPException(400, "Invalid recurring occurrence uid")
        exdates = recurrence_exdates(ev)
        if key not in exdates:
            exdates.append(key)
        ev.recurrence_exdates = json.dumps(sorted(exdates))
        db.commit()
        return {"ok": True, "scope": "occurrence", "exdate": key}

    db.delete(ev)
    db.commit()
    return {"ok": True, "scope": "series"}
