"""SQLAlchemy engine, session factory and models.


"""
from __future__ import annotations

import os
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, String, Text, create_engine
from sqlalchemy.orm import Session, declarative_base, relationship, sessionmaker

DB_PATH = os.environ.get("CALENDAR_DB_PATH", "./data/calendar.db")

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


class CalendarCal(TimestampMixin, Base):
    """A calendar (e.g. 'Personal', 'Work')."""

    __tablename__ = "calendars"

    id = Column(String, primary_key=True, index=True)
    name = Column(String, nullable=False)
    color = Column(String, default="#5b8abf", nullable=False)

    events = relationship(
        "CalendarEvent", back_populates="calendar", cascade="all, delete-orphan"
    )


class CalendarEvent(TimestampMixin, Base):
    """A calendar event. ``dtstart``/``dtend`` are stored naive.

    ``is_utc`` records whether the stored values are UTC instants (the payload
    carried a timezone offset) or wall-clock values. The serializer appends
    ``Z`` for UTC rows so the browser renders them in local time.
    """

    __tablename__ = "calendar_events"

    uid = Column(String, primary_key=True, index=True)
    calendar_id = Column(String, ForeignKey("calendars.id"), nullable=False, index=True)
    summary = Column(String, nullable=False, default="")
    description = Column(Text, default="")
    location = Column(String, default="")
    dtstart = Column(DateTime, nullable=False, index=True)
    dtend = Column(DateTime, nullable=False)
    all_day = Column(Boolean, default=False, nullable=False)
    is_utc = Column(Boolean, default=False, nullable=False)
    rrule = Column(String, default="")
    recurrence_exdates = Column(Text, default="")  # JSON list of skipped occurrence keys
    color = Column(String, nullable=True)  # per-event color override

    calendar = relationship("CalendarCal", back_populates="events")


def init_db() -> None:
    """Create the database directory and all tables."""
    Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)
    Base.metadata.create_all(bind=engine)


def get_db():
    """FastAPI dependency yielding a request-scoped session."""
    db: Session = SessionLocal()
    try:
        yield db
    finally:
        db.close()
