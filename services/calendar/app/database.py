"""SQLAlchemy engine, session factory and models.

The data lives in the shared PostgreSQL server, in a database and under a
login role that both default to ``calendar`` (see compose/compose-core.yaml).
"""
from __future__ import annotations

import logging
import os
import time
from datetime import datetime, timezone

from sqlalchemy import URL, Boolean, Column, DateTime, ForeignKey, String, Text, create_engine, inspect
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, declarative_base, relationship, sessionmaker

logger = logging.getLogger(__name__)

DB_URL = URL.create(
    "postgresql+psycopg",
    username=os.environ.get("CALENDAR_DB_USER", "calendar"),
    password=os.environ.get("CALENDAR_DB_PASSWORD", ""),
    host=os.environ.get("CALENDAR_DB_HOST", "postgres"),
    port=int(os.environ.get("CALENDAR_DB_PORT", "5432")),
    database=os.environ.get("CALENDAR_DB_NAME", "calendar"),
)
_CONNECT_WAIT_SECONDS = 60

# pre_ping swaps out a pooled connection that died with a database restart
# before a request gets it, instead of failing that request.
engine = create_engine(DB_URL, pool_pre_ping=True, future=True)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)
Base = declarative_base()


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class TimestampMixin:
    created_at = Column(DateTime, default=_utcnow, nullable=False)
    updated_at = Column(DateTime, default=_utcnow, onupdate=_utcnow, nullable=False)


class CalendarCal(TimestampMixin, Base):
    """A calendar (e.g. 'Personal', 'Work').

    A calendar with ``ics_url`` set is a *subscription*: its events are pulled
    from a remote iCalendar feed and replaced wholesale on every sync, so it is
    also ``read_only`` -- local edits would be lost on the next refresh.
    """

    __tablename__ = "calendars"

    id = Column(String, primary_key=True, index=True)
    name = Column(String, nullable=False)
    color = Column(String, default="#5b8abf", nullable=False)

    # ── ICS subscription (all NULL/False for local calendars) ──
    ics_url = Column(Text, nullable=True)
    read_only = Column(Boolean, default=False, nullable=False)
    sync_etag = Column(String, nullable=True)          # ETag for conditional GET
    sync_last_modified = Column(String, nullable=True)  # Last-Modified for conditional GET
    last_sync_at = Column(DateTime, nullable=True)
    last_sync_error = Column(Text, nullable=True)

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


# Columns added to an existing table after the move to PostgreSQL, with the
# DDL PostgreSQL needs to add them (see the tasks service for the convention).
_ADDED_COLUMNS: dict[str, dict[str, str]] = {
    # "calendars": {"notes": "TEXT NOT NULL DEFAULT ''"},
}


def _migrate() -> None:
    """Add any columns missing from an already-created table."""
    with engine.begin() as conn:
        insp = inspect(conn)
        for table, columns in _ADDED_COLUMNS.items():
            if not insp.has_table(table):
                continue  # table was just created by create_all with every column
            present = {c["name"] for c in insp.get_columns(table)}
            for name, ddl in columns.items():
                if name not in present:
                    logger.info("Migrating: ALTER TABLE %s ADD COLUMN %s", table, name)
                    conn.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")


def _wait_for_db() -> None:
    """Block until the database accepts connections.

    Compose starts this service only once PostgreSQL is up, but Docker itself
    restarts containers in no particular order after a reboot.
    """
    deadline = time.monotonic() + _CONNECT_WAIT_SECONDS
    while True:
        try:
            with engine.connect():
                return
        except OperationalError as exc:
            if time.monotonic() >= deadline:
                raise
            logger.info("Waiting for the database at %s: %s", DB_URL.host, exc.orig)
            time.sleep(2)


def init_db() -> None:
    """Wait for the database, create all tables, then apply migrations."""
    _wait_for_db()
    Base.metadata.create_all(bind=engine)
    _migrate()


def get_db():
    """FastAPI dependency yielding a request-scoped session."""
    db: Session = SessionLocal()
    try:
        yield db
    finally:
        db.close()
