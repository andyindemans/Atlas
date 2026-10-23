"""SQLAlchemy engine, session factory and models."""
from __future__ import annotations

import logging
import os
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import Column, Date, DateTime, ForeignKey, Integer, String, Text, create_engine
from sqlalchemy.orm import Session, declarative_base, relationship, sessionmaker

logger = logging.getLogger(__name__)

DB_PATH = os.environ.get("TASKS_DB_PATH", "./data/tasks.db")

engine = create_engine(
    f"sqlite:///{DB_PATH}", connect_args={"check_same_thread": False}, future=True
)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)
Base = declarative_base()


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class TimestampMixin:
    created_at = Column(DateTime, default=_utcnow, nullable=False)
    updated_at = Column(DateTime, default=_utcnow, onupdate=_utcnow, nullable=False)


class Person(TimestampMixin, Base):
    """Someone in the household that tasks and routines can be assigned to."""

    __tablename__ = "people"

    id = Column(String, primary_key=True, index=True)
    name = Column(String, nullable=False)
    color = Column(String, default="#5b8abf", nullable=False)


class Task(TimestampMixin, Base):
    """A chore or one-off task.

    A task with ``interval_value`` set repeats *from when it was last done*:
    completing it moves ``due_date`` to the completion day plus the interval,
    so a late chore never leaves a backlog of missed dates behind. A one-off
    task has no interval and gets ``completed_at`` set instead.
    ``due_date`` is a local calendar date; NULL on a one-off means "whenever".
    ``due_time`` is an optional local "HH:MM" on that date, kept across
    repeats; it is cleared whenever the date is.
    """

    __tablename__ = "tasks"

    id = Column(String, primary_key=True, index=True)
    title = Column(String, nullable=False)
    notes = Column(Text, default="", nullable=False)
    assignee_id = Column(String, ForeignKey("people.id"), nullable=True, index=True)
    interval_value = Column(Integer, nullable=True)
    interval_unit = Column(String, nullable=True)  # 'day' | 'week' | 'month'
    due_date = Column(Date, nullable=True, index=True)
    due_time = Column(String, nullable=True)        # 'HH:MM' local, or NULL
    last_done_at = Column(DateTime, nullable=True)  # UTC
    last_done_by = Column(String, nullable=True)    # person id
    completed_at = Column(DateTime, nullable=True)  # UTC; one-off tasks only

    completions = relationship(
        "Completion", back_populates="task", cascade="all, delete-orphan"
    )


class Completion(Base):
    """One "done" on a task, kept for credit and so it can be undone.

    The ``prev_*`` columns snapshot the task before the completion, which is
    what undo restores.
    """

    __tablename__ = "completions"

    id = Column(String, primary_key=True, index=True)
    task_id = Column(String, ForeignKey("tasks.id"), nullable=False, index=True)
    person_id = Column(String, nullable=True, index=True)
    done_at = Column(DateTime, default=_utcnow, nullable=False, index=True)  # UTC
    prev_due_date = Column(Date, nullable=True)
    prev_last_done_at = Column(DateTime, nullable=True)
    prev_last_done_by = Column(String, nullable=True)

    task = relationship("Task", back_populates="completions")


class Routine(TimestampMixin, Base):
    """An ordered checklist (e.g. 'Morning') whose ticks reset every day."""

    __tablename__ = "routines"

    id = Column(String, primary_key=True, index=True)
    name = Column(String, nullable=False)
    slot = Column(String, default="morning", nullable=False)  # 'morning' | 'evening' | 'anytime'
    assignee_id = Column(String, ForeignKey("people.id"), nullable=True, index=True)

    steps = relationship(
        "RoutineStep",
        back_populates="routine",
        cascade="all, delete-orphan",
        order_by="RoutineStep.position",
    )


class RoutineStep(Base):
    __tablename__ = "routine_steps"

    id = Column(String, primary_key=True, index=True)
    routine_id = Column(String, ForeignKey("routines.id"), nullable=False, index=True)
    title = Column(String, nullable=False)
    position = Column(Integer, default=0, nullable=False)

    routine = relationship("Routine", back_populates="steps")
    checks = relationship("StepCheck", cascade="all, delete-orphan")


class StepCheck(Base):
    """A step ticked off on a given local day. No row means unticked."""

    __tablename__ = "step_checks"

    step_id = Column(String, ForeignKey("routine_steps.id"), primary_key=True)
    day = Column(Date, primary_key=True, index=True)
    person_id = Column(String, nullable=True)
    checked_at = Column(DateTime, default=_utcnow, nullable=False)  # UTC


# Schema migration path (same convention as the calendar service).
#
# ``create_all`` only ever creates tables that are missing; it never alters an
# existing one. So the models above always describe the *current* schema, and
# every column added to an existing table after the first release is listed
# here too, with the DDL SQLite needs to add it. On start-up ``_migrate`` adds
# whatever a database created by an earlier version lacks. Brand-new tables
# need no entry. Renames and drops are not covered: do those as add-copy-drop.
_ADDED_COLUMNS: dict[str, dict[str, str]] = {
    "tasks": {"due_time": "VARCHAR"},
}


def _migrate() -> None:
    """Add any columns missing from an already-created table (SQLite)."""
    with engine.begin() as conn:
        for table, columns in _ADDED_COLUMNS.items():
            rows = conn.exec_driver_sql(f"PRAGMA table_info({table})").fetchall()
            if not rows:
                continue  # table was just created by create_all with every column
            present = {r[1] for r in rows}
            for name, ddl in columns.items():
                if name not in present:
                    logger.info("Migrating: ALTER TABLE %s ADD COLUMN %s", table, name)
                    conn.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")


def init_db() -> None:
    """Create the database directory and all tables, then apply migrations."""
    Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)
    Base.metadata.create_all(bind=engine)
    _migrate()


def get_db():
    """FastAPI dependency yielding a request-scoped session."""
    db: Session = SessionLocal()
    try:
        yield db
    finally:
        db.close()
