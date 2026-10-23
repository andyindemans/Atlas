"""``/api/tasks`` routes: people, chores, routines and the "what now?" picker."""
from __future__ import annotations

import os
import uuid
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from dateutil.relativedelta import relativedelta
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import and_, func, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..database import Completion, Person, Routine, RoutineStep, StepCheck, Task, get_db
from ..schemas import (
    CheckRequest,
    DoneRequest,
    PersonCreate,
    PersonUpdate,
    RoutineCreate,
    RoutineUpdate,
    StepIn,
    TaskCreate,
    TaskUpdate,
)

router = APIRouter(prefix="/api/tasks", tags=["tasks"])

_SLOT_ORDER = {"morning": 0, "evening": 1, "anytime": 2}
_UNIT_DAYS = {"day": 1, "week": 7, "month": 30}  # only used to rank lateness
_ONE_OFF_SCALE_DAYS = 7
_SOON_DAYS = 7
_MAX_RANGE_DAYS = 62


# ── time ─────────────────────────────────────────────────────────────────────

def _zone():
    try:
        return ZoneInfo(os.environ.get("TZ") or "UTC")
    except (ZoneInfoNotFoundError, ValueError):
        return timezone.utc


def _now_local() -> datetime:
    """Local wall-clock time; "today" and the routine slots follow it."""
    return datetime.now(_zone())


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _iso_utc(dt: datetime | None) -> str:
    return dt.isoformat() + "Z" if dt else ""


def _utc_of_local_midnight(d: date) -> datetime:
    """Naive UTC instant at which the local day ``d`` starts."""
    local = datetime.combine(d, datetime.min.time(), tzinfo=_zone())
    return local.astimezone(timezone.utc).replace(tzinfo=None)


def _local_date_of(utc: datetime) -> date:
    return utc.replace(tzinfo=timezone.utc).astimezone(_zone()).date()


def _current_slot(now: datetime) -> str | None:
    if 4 <= now.hour < 12:
        return "morning"
    if now.hour >= 17:
        return "evening"
    return None


def _routine_rank(slot: str, now: datetime) -> int | None:
    """Where a routine sits in the "what now?" order, or None to leave it out.

    The current part of the day comes first, then "anytime" routines (which
    are offered all day), then whatever is left of the morning once it is past
    noon, so a half-finished morning list is not silently dropped at 12:00.
    Evening routines wait until 17:00; after midnight it is a new day.
    """
    current = _current_slot(now)
    if slot == current:
        return 0
    if slot == "anytime":
        return 1
    if slot == "morning" and now.hour >= 12:
        return 2
    return None


def _add_interval(d: date, value: int, unit: str) -> date:
    if unit == "month":
        return d + relativedelta(months=value)
    return d + timedelta(days=value * _UNIT_DAYS[unit])


# ── helpers ──────────────────────────────────────────────────────────────────

def _get_or_404(db: Session, model, obj_id: str, what: str):
    obj = db.get(model, obj_id)
    if not obj:
        raise HTTPException(404, f"{what} not found")
    return obj


def _check_person(db: Session, person_id: str | None) -> str | None:
    if person_id and not db.get(Person, person_id):
        raise HTTPException(404, "Person not found")
    return person_id or None


def _check_interval(value: int | None, unit: str | None) -> None:
    if (value is None) != (unit is None):
        raise HTTPException(400, "A repeat needs both a number and a unit.")


def _is_due(t: Task, today: date) -> bool:
    return t.due_date is not None and t.due_date <= today


def _task_to_dict(t: Task, today: date) -> dict:
    return {
        "id": t.id,
        "title": t.title,
        "notes": t.notes or "",
        "assignee_id": t.assignee_id or "",
        "interval_value": t.interval_value,
        "interval_unit": t.interval_unit or "",
        "repeats": t.interval_value is not None,
        "due_date": t.due_date.isoformat() if t.due_date else "",
        "due_time": (t.due_time or "") if t.due_date else "",
        "days_until": (t.due_date - today).days if t.due_date else None,
        "is_due": _is_due(t, today),
        "last_done_at": _iso_utc(t.last_done_at),
        "last_done_by": t.last_done_by or "",
    }


def _checked_steps(db: Session, routine: Routine, today: date) -> set[str]:
    ids = [s.id for s in routine.steps]
    if not ids:
        return set()
    rows = db.query(StepCheck.step_id).filter(StepCheck.step_id.in_(ids), StepCheck.day == today).all()
    return {r[0] for r in rows}


def _routine_to_dict(db: Session, r: Routine, today: date) -> dict:
    checked = _checked_steps(db, r, today)
    return {
        "id": r.id,
        "name": r.name,
        "slot": r.slot,
        "assignee_id": r.assignee_id or "",
        "steps": [{"id": s.id, "title": s.title, "checked": s.id in checked} for s in r.steps],
        "done": sum(1 for s in r.steps if s.id in checked),
        "total": len(r.steps),
    }


def _person_to_dict(p: Person) -> dict:
    return {"id": p.id, "name": p.name, "color": p.color}


def _for_person(assignee_id: str | None, person: str) -> bool:
    """A task or routine belongs on a person's list if it is theirs or anyone's."""
    return not person or not assignee_id or assignee_id == person


def _active_tasks(db: Session) -> list[Task]:
    return db.query(Task).filter(Task.completed_at.is_(None)).order_by(Task.created_at).all()


def _done_tasks(db: Session, today: date) -> list[dict]:
    """Every finished one-off, newest first, each with the completion that
    can restore it. The UI folds away the older ones; nothing is hidden for
    good, so a finished task can always be found and put back."""
    rows = (
        db.query(Task).filter(Task.completed_at.isnot(None))
        .order_by(Task.completed_at.desc()).all()
    )
    out = []
    for t in rows:
        latest = (
            db.query(Completion).filter(Completion.task_id == t.id)
            .order_by(Completion.done_at.desc()).first()
        )
        out.append({
            **_task_to_dict(t, today),
            "completed_at": _iso_utc(t.completed_at),
            "completion_id": latest.id if latest else "",
        })
    return out


def _sorted_routines(db: Session) -> list[Routine]:
    rs = db.query(Routine).order_by(Routine.created_at).all()
    return sorted(rs, key=lambda r: _SLOT_ORDER.get(r.slot, 9))


def _lateness(t: Task, today: date) -> float:
    """How late a due task is, relative to how often it comes round.

    Two days late on a daily chore is worse than two days late on a monthly
    one, so the picker ranks by days late divided by the interval.
    """
    late = (today - t.due_date).days
    scale = _ONE_OFF_SCALE_DAYS
    if t.interval_value:
        scale = t.interval_value * _UNIT_DAYS.get(t.interval_unit or "day", 1)
    return late / max(scale, 1)


def _sync_steps(db: Session, routine: Routine, steps: list[StepIn | str]) -> None:
    """Replace a routine's steps with ``steps``, in that order.

    A step that carries the ``id`` of an existing step keeps that row, so it
    can be retitled without losing today's tick. A step without an id (or a
    bare string) is matched to a leftover existing step by exact title, and
    otherwise created. Whatever is left is removed by delete-orphan.
    """
    wanted: list[tuple[str | None, str]] = []
    for s in steps:
        sid, title = (None, s) if isinstance(s, str) else (s.id, s.title)
        title = (title or "").strip()[:300]
        if title:
            wanted.append((sid, title))

    by_id = {s.id: s for s in routine.steps}
    claimed: set[str] = set()
    kept: list[RoutineStep | None] = [None] * len(wanted)

    # First pass: explicit ids win, so a retitled step is never mistaken for a new one.
    for pos, (sid, title) in enumerate(wanted):
        step = by_id.get(sid) if sid else None
        if step is not None and step.id not in claimed:
            claimed.add(step.id)
            step.title = title
            kept[pos] = step

    # Second pass: match the rest by title among the unclaimed, then create.
    pool: dict[str, list[RoutineStep]] = {}
    for s in routine.steps:
        if s.id not in claimed:
            pool.setdefault(s.title, []).append(s)
    for pos, (_, title) in enumerate(wanted):
        if kept[pos] is not None:
            continue
        same = pool.get(title)
        kept[pos] = same.pop(0) if same else RoutineStep(id=str(uuid.uuid4()), title=title)

    for pos, step in enumerate(kept):
        step.position = pos
    routine.steps[:] = kept  # delete-orphan removes the rest


# ── overview ─────────────────────────────────────────────────────────────────

@router.get("/overview")
def overview(db: Session = Depends(get_db)):
    """Everything the UI renders, in one round-trip."""
    now = _now_local()
    today = now.date()
    week_ago = _utcnow() - timedelta(days=7)

    done_week: dict[str, int] = {}
    for (pid,) in db.query(Completion.person_id).filter(Completion.done_at >= week_ago).all():
        done_week[pid or ""] = done_week.get(pid or "", 0) + 1
    for (pid,) in db.query(StepCheck.person_id).filter(StepCheck.checked_at >= week_ago).all():
        done_week[pid or ""] = done_week.get(pid or "", 0) + 1

    people = db.query(Person).order_by(Person.created_at).all()
    return {
        "today": today.isoformat(),
        "slot": _current_slot(now) or "",
        "people": [{**_person_to_dict(p), "done_week": done_week.get(p.id, 0)} for p in people],
        "tasks": [_task_to_dict(t, today) for t in _active_tasks(db)],
        "done_tasks": _done_tasks(db, today),
        "routines": [_routine_to_dict(db, r, today) for r in _sorted_routines(db)],
    }


@router.get("/range")
def task_range(start: date, end: date, db: Session = Depends(get_db)):
    """What a planner needs for the local days ``start`` up to (not including) ``end``.

    ``tasks``: every active task with a due date before ``end``, overdue ones
    included, so a week view can carry them over and project repeats forward.
    ``completions``: every "done" that was either due in the range or ticked
    off in it, oldest first. ``is_latest`` marks the ones that can be undone.
    """
    if end <= start:
        raise HTTPException(400, "end must be after start")
    if (end - start).days > _MAX_RANGE_DAYS:
        raise HTTPException(400, f"The range can span at most {_MAX_RANGE_DAYS} days.")
    today = _now_local().date()

    tasks = (
        db.query(Task)
        .filter(Task.completed_at.is_(None), Task.due_date.isnot(None), Task.due_date < end)
        .order_by(Task.due_date, Task.created_at).all()
    )

    lo, hi = _utc_of_local_midnight(start), _utc_of_local_midnight(end)
    rows = (
        db.query(Completion).join(Task)
        .filter(or_(
            and_(Completion.done_at >= lo, Completion.done_at < hi),
            and_(Completion.prev_due_date >= start, Completion.prev_due_date < end),
        ))
        .order_by(Completion.done_at).all()
    )
    latest: dict[str, datetime] = {}
    if rows:
        task_ids = {c.task_id for c in rows}
        latest = dict(
            db.query(Completion.task_id, func.max(Completion.done_at))
            .filter(Completion.task_id.in_(task_ids)).group_by(Completion.task_id).all()
        )
    completions = [{
        "id": c.id,
        "task": _task_to_dict(c.task, today),
        "person_id": c.person_id or "",
        "done_at": _iso_utc(c.done_at),
        "done_date": _local_date_of(c.done_at).isoformat(),
        "prev_due_date": c.prev_due_date.isoformat() if c.prev_due_date else "",
        "is_latest": latest.get(c.task_id) == c.done_at,
    } for c in rows]

    people = db.query(Person).order_by(Person.created_at).all()
    return {
        "today": today.isoformat(),
        "people": [_person_to_dict(p) for p in people],
        "tasks": [_task_to_dict(t, today) for t in tasks],
        "completions": completions,
    }


# ── what now? ────────────────────────────────────────────────────────────────

@router.get("/next")
def next_up(person: str = "", skip: str = "", db: Session = Depends(get_db)):
    """Pick exactly one thing to do now.

    Order: the next unticked routine step (see ``_routine_rank`` for which
    routines count when), then the due chore that is latest relative to its
    interval, then a dateless one-off. ``skip`` is a comma-separated list of
    ``task:<id>`` / ``step:<id>`` keys the user said "not now" to.
    """
    skipped = {s for s in skip.split(",") if s}
    now = _now_local()
    today = now.date()

    ranked = [
        (rank, r) for r in _sorted_routines(db)
        if (rank := _routine_rank(r.slot, now)) is not None and _for_person(r.assignee_id, person)
    ]
    for _, r in sorted(ranked, key=lambda x: x[0]):
        checked = _checked_steps(db, r, today)
        for i, s in enumerate(r.steps):
            if s.id not in checked and f"step:{s.id}" not in skipped:
                return {
                    "kind": "step",
                    "routine": _routine_to_dict(db, r, today),
                    "step": {"id": s.id, "title": s.title, "index": i},
                }

    tasks = [
        t for t in _active_tasks(db)
        if _for_person(t.assignee_id, person) and f"task:{t.id}" not in skipped
    ]
    due = sorted(
        (t for t in tasks if _is_due(t, today)),
        key=lambda t: (-_lateness(t, today), t.due_date, t.created_at),
    )
    if due:
        return {"kind": "task", "task": _task_to_dict(due[0], today)}
    whenever = [t for t in tasks if t.due_date is None]
    if whenever:
        return {"kind": "task", "task": _task_to_dict(whenever[0], today)}

    upcoming = sorted((t for t in tasks if t.due_date), key=lambda t: t.due_date)
    return {
        "kind": "none",
        "upcoming": _task_to_dict(upcoming[0], today) if upcoming else None,
        "skipped": len(skipped),
    }


# ── people ───────────────────────────────────────────────────────────────────

@router.post("/people", status_code=201)
def create_person(data: PersonCreate, db: Session = Depends(get_db)):
    p = Person(id=str(uuid.uuid4()), name=data.name.strip(), color=data.color)
    db.add(p)
    db.commit()
    return {"ok": True, **_person_to_dict(p)}


@router.put("/people/{person_id}")
def update_person(person_id: str, data: PersonUpdate, db: Session = Depends(get_db)):
    p = _get_or_404(db, Person, person_id, "Person")
    if data.name is not None:
        p.name = data.name.strip()
    if data.color is not None:
        p.color = data.color
    db.commit()
    return {"ok": True, **_person_to_dict(p)}


@router.delete("/people/{person_id}")
def delete_person(person_id: str, db: Session = Depends(get_db)):
    """Remove a person; their tasks and routines become anyone's."""
    p = _get_or_404(db, Person, person_id, "Person")
    db.query(Task).filter(Task.assignee_id == person_id).update({Task.assignee_id: None})
    db.query(Routine).filter(Routine.assignee_id == person_id).update({Routine.assignee_id: None})
    db.delete(p)
    db.commit()
    return {"ok": True}


# ── tasks ────────────────────────────────────────────────────────────────────

@router.post("/items", status_code=201)
def create_task(data: TaskCreate, db: Session = Depends(get_db)):
    _check_interval(data.interval_value, data.interval_unit)
    today = _now_local().date()
    due = data.due_date
    if data.interval_value and due is None:
        due = today  # a new chore starts out due
    t = Task(
        id=str(uuid.uuid4()),
        title=data.title.strip(),
        notes=data.notes or "",
        assignee_id=_check_person(db, data.assignee_id),
        interval_value=data.interval_value,
        interval_unit=data.interval_unit,
        due_date=due,
        due_time=data.due_time if due else None,
    )
    db.add(t)
    db.commit()
    return {"ok": True, "task": _task_to_dict(t, today)}


@router.put("/items/{task_id}")
def update_task(task_id: str, data: TaskUpdate, db: Session = Depends(get_db)):
    t = _get_or_404(db, Task, task_id, "Task")
    sent = data.model_fields_set
    if data.title is not None:
        t.title = data.title.strip()
    if data.notes is not None:
        t.notes = data.notes
    if "assignee_id" in sent:
        t.assignee_id = _check_person(db, data.assignee_id)
    if "interval_value" in sent or "interval_unit" in sent:
        _check_interval(data.interval_value, data.interval_unit)
        t.interval_value = data.interval_value
        t.interval_unit = data.interval_unit
    if "due_date" in sent:
        t.due_date = data.due_date
    if "due_time" in sent:
        t.due_time = data.due_time
    today = _now_local().date()
    if t.interval_value and t.due_date is None:
        t.due_date = today
    if t.due_date is None:
        t.due_time = None
    db.commit()
    return {"ok": True, "task": _task_to_dict(t, today)}


@router.delete("/items/{task_id}")
def delete_task(task_id: str, db: Session = Depends(get_db)):
    t = _get_or_404(db, Task, task_id, "Task")
    db.delete(t)
    db.commit()
    return {"ok": True}


@router.post("/items/{task_id}/done")
def complete_task(task_id: str, data: DoneRequest, db: Session = Depends(get_db)):
    """Mark a task done. A chore's next due date counts from today, not from
    the date it was due -- that is the whole point of repeat-after-done."""
    t = _get_or_404(db, Task, task_id, "Task")
    if t.completed_at is not None:
        raise HTTPException(409, "That task is already done.")
    by = _check_person(db, data.by) or t.assignee_id
    now = _utcnow()
    today = _now_local().date()

    c = Completion(
        id=str(uuid.uuid4()),
        task_id=t.id,
        person_id=by,
        done_at=now,
        prev_due_date=t.due_date,
        prev_last_done_at=t.last_done_at,
        prev_last_done_by=t.last_done_by,
    )
    db.add(c)
    t.last_done_at = now
    t.last_done_by = by
    if t.interval_value:
        t.due_date = _add_interval(today, t.interval_value, t.interval_unit or "day")
    else:
        t.completed_at = now
    db.commit()
    return {"ok": True, "completion_id": c.id, "task": _task_to_dict(t, today)}


@router.delete("/completions/{completion_id}")
def undo_completion(completion_id: str, db: Session = Depends(get_db)):
    """Undo a "done": restore the task exactly as it was before."""
    c = _get_or_404(db, Completion, completion_id, "Completion")
    t = c.task
    latest = (
        db.query(Completion).filter(Completion.task_id == t.id)
        .order_by(Completion.done_at.desc()).first()
    )
    if latest is None or latest.id != c.id:
        raise HTTPException(409, "Only the most recent completion can be undone.")
    t.due_date = c.prev_due_date
    t.last_done_at = c.prev_last_done_at
    t.last_done_by = c.prev_last_done_by
    t.completed_at = None
    db.delete(c)
    db.commit()
    return {"ok": True, "task": _task_to_dict(t, _now_local().date())}


# ── routines ─────────────────────────────────────────────────────────────────

@router.post("/routines", status_code=201)
def create_routine(data: RoutineCreate, db: Session = Depends(get_db)):
    r = Routine(
        id=str(uuid.uuid4()),
        name=data.name.strip(),
        slot=data.slot,
        assignee_id=_check_person(db, data.assignee_id),
    )
    _sync_steps(db, r, data.steps)
    db.add(r)
    db.commit()
    return {"ok": True, "routine": _routine_to_dict(db, r, _now_local().date())}


@router.put("/routines/{routine_id}")
def update_routine(routine_id: str, data: RoutineUpdate, db: Session = Depends(get_db)):
    r = _get_or_404(db, Routine, routine_id, "Routine")
    if data.name is not None:
        r.name = data.name.strip()
    if data.slot is not None:
        r.slot = data.slot
    if "assignee_id" in data.model_fields_set:
        r.assignee_id = _check_person(db, data.assignee_id)
    if data.steps is not None:
        _sync_steps(db, r, data.steps)
    db.commit()
    return {"ok": True, "routine": _routine_to_dict(db, r, _now_local().date())}


@router.delete("/routines/{routine_id}")
def delete_routine(routine_id: str, db: Session = Depends(get_db)):
    r = _get_or_404(db, Routine, routine_id, "Routine")
    db.delete(r)
    db.commit()
    return {"ok": True}


@router.post("/routines/{routine_id}/steps/{step_id}/check")
def check_step(routine_id: str, step_id: str, data: CheckRequest, db: Session = Depends(get_db)):
    """Tick or untick a step for today."""
    r = _get_or_404(db, Routine, routine_id, "Routine")
    step = next((s for s in r.steps if s.id == step_id), None)
    if not step:
        raise HTTPException(404, "Step not found")
    today = _now_local().date()
    existing = db.get(StepCheck, (step.id, today))
    if data.checked and not existing:
        by = _check_person(db, data.by) or r.assignee_id
        db.add(StepCheck(step_id=step.id, day=today, person_id=by))
        try:
            db.commit()
        except IntegrityError:
            # Two quick ticks raced past the lookup; the step is checked either way.
            db.rollback()
    elif not data.checked and existing:
        db.delete(existing)
        db.commit()
    return {"ok": True, "routine": _routine_to_dict(db, r, today)}
