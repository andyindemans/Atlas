"""``/api/planner`` routes: the week in one call, meals, adding events and
tasks, and ticking tasks off."""
from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Literal, Optional
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlalchemy.orm import Session

from .. import config, sources
from ..database import Meal, get_db

router = APIRouter(prefix="/api/planner", tags=["planner"])

MAX_MEAL_LENGTH = 200
MAX_SUGGESTIONS = 80


class MealIn(BaseModel):
    meal: str = Field(default="", max_length=MAX_MEAL_LENGTH)  # empty clears the day


class DoneIn(BaseModel):
    by: Optional[str] = None  # person id credited; the tasks service defaults to the assignee


class EventIn(BaseModel):
    """A new event, with the fields of the calendar's own form. Timed values
    are wall-clock times as the board shows them; all-day ones are dates,
    ``dtend`` being the day after the last."""

    summary: str = Field(min_length=1, max_length=500)
    dtstart: str  # YYYY-MM-DD or YYYY-MM-DDTHH:MM[:SS]
    dtend: str
    all_day: bool = False
    description: str = ""
    location: str = ""
    calendar_href: Optional[str] = None  # default: the calendar's first own calendar
    rrule: str = ""
    color: str = ""


class TaskIn(BaseModel):
    """A new task, with the fields of the tasks service's own form."""

    title: str = Field(min_length=1, max_length=300)
    notes: str = Field(default="", max_length=5000)
    assignee_id: Optional[str] = None
    interval_value: Optional[int] = Field(default=None, ge=1, le=999)  # repeats after done
    interval_unit: Optional[Literal["day", "week", "month"]] = None
    due_date: Optional[date] = None
    due_time: Optional[str] = Field(default=None, pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")


def _parse_day(raw: str) -> date:
    try:
        return date.fromisoformat(raw)
    except ValueError:
        raise HTTPException(400, "Dates must be YYYY-MM-DD.")


def _calendar_time(raw: str, all_day: bool) -> str:
    """A date for an all-day value. A timed one gets the offset of the zone
    the board is drawn in, so the calendar stores the instant, as it does
    for events made in its own form."""
    try:
        if all_day:
            return date.fromisoformat(raw[:10]).isoformat()
        dt = datetime.fromisoformat(raw)
    except ValueError:
        raise HTTPException(400, "Times must be YYYY-MM-DD or YYYY-MM-DDTHH:MM.")
    return (dt if dt.tzinfo else dt.replace(tzinfo=config.zone())).isoformat()


def _suggestions(db: Session) -> list[str]:
    """Meals chosen before, most recent first, one spelling per name: the
    one used last."""
    ranked = db.query(
        Meal.name,
        Meal.day,
        func.row_number().over(partition_by=func.lower(Meal.name), order_by=Meal.day.desc()).label("pick"),
    ).subquery()
    rows = (
        db.query(ranked.c.name).filter(ranked.c.pick == 1)
        .order_by(ranked.c.day.desc()).limit(MAX_SUGGESTIONS).all()
    )
    return [r[0] for r in rows]


@router.get("/week")
async def week(start: str = "", db: Session = Depends(get_db)):
    """Everything the page shows for the seven days from ``start`` (default:
    this week's Monday). The page picks the start, so it can begin weeks on
    a Sunday when the calendar is set up that way."""
    first = _parse_day(start) if start else sources.week_start_of(sources.now_local().date())
    data = await sources.fetch_week(first)
    end = first + timedelta(days=7)
    meals = db.query(Meal).filter(Meal.day >= first, Meal.day < end).all()
    data.update({
        "meals": {m.day.isoformat(): m.name for m in meals},
        "meal_suggestions": _suggestions(db),
        "links": {"calendar": config.CALENDAR_PUBLIC_PATH, "tasks": config.TASKS_PUBLIC_PATH},
    })
    return data


@router.put("/meals/{day}")
def set_meal(day: str, data: MealIn, db: Session = Depends(get_db)):
    d = _parse_day(day)
    name = " ".join(data.meal.split())
    m = db.get(Meal, d)
    if not name:
        if m is not None:
            db.delete(m)
            db.commit()
    elif m is None:
        db.add(Meal(day=d, name=name))
        db.commit()
    elif m.name != name:
        m.name = name
        db.commit()
    return {"ok": True, "day": d.isoformat(), "meal": name, "suggestions": _suggestions(db)}


@router.post("/events", status_code=201)
async def add_event(data: EventIn):
    """Add an event in the calendar service."""
    payload = {
        **data.model_dump(),
        "dtstart": _calendar_time(data.dtstart, data.all_day),
        "dtend": _calendar_time(data.dtend, data.all_day),
        "calendar_href": data.calendar_href or None,
    }
    try:
        return await sources.calendar_call("POST", "/api/calendar/events", payload)
    except sources.SourceError as e:
        raise HTTPException(e.status, e.detail)


@router.post("/tasks", status_code=201)
async def add_task(data: TaskIn):
    """Add a task in the tasks service."""
    try:
        return await sources.tasks_call("POST", "/api/tasks/items", data.model_dump(mode="json"))
    except sources.SourceError as e:
        raise HTTPException(e.status, e.detail)


@router.post("/tasks/{task_id}/done")
async def task_done(task_id: str, data: DoneIn):
    """Tick a task off in the tasks service."""
    payload = {"by": data.by} if data.by else {}
    try:
        return await sources.tasks_call("POST", f"/api/tasks/items/{quote(task_id, safe='')}/done", payload)
    except sources.SourceError as e:
        raise HTTPException(e.status, e.detail)


@router.delete("/completions/{completion_id}")
async def undo_done(completion_id: str):
    """Undo a tick in the tasks service (only its most recent one per task)."""
    try:
        return await sources.tasks_call("DELETE", f"/api/tasks/completions/{quote(completion_id, safe='')}")
    except sources.SourceError as e:
        raise HTTPException(e.status, e.detail)
