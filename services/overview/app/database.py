"""SQLAlchemy engine, session factory and the briefings table."""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import Column, Date, DateTime, Integer, String, Text, create_engine
from sqlalchemy.orm import Session, declarative_base, sessionmaker

from .config import DB_PATH

logger = logging.getLogger(__name__)

engine = create_engine(
    f"sqlite:///{DB_PATH}", connect_args={"check_same_thread": False}, future=True
)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)
Base = declarative_base()


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Briefing(Base):
    """The LLM-written text for one local day.

    One row per day. ``status`` walks pending -> ready | failed; a failed row
    is retried by the scheduler and overwritten in place, so the page never
    has to choose between two attempts for the same day. ``snapshot`` keeps
    the data the text was written from, mostly for debugging a strange
    summary after the fact.
    """

    __tablename__ = "briefings"

    day = Column(Date, primary_key=True)
    status = Column(String, default="pending", nullable=False)  # pending | ready | failed
    title = Column(String, default="", nullable=False)
    summary = Column(Text, default="", nullable=False)
    week_ahead = Column(Text, default="", nullable=False)
    quote = Column(Text, default="", nullable=False)
    quote_author = Column(String, default="", nullable=False)
    model = Column(String, default="", nullable=False)
    error = Column(Text, default="", nullable=False)
    attempts = Column(Integer, default=0, nullable=False)
    snapshot = Column(Text, default="", nullable=False)  # JSON
    started_at = Column(DateTime, nullable=True)   # UTC
    generated_at = Column(DateTime, nullable=True)  # UTC
    created_at = Column(DateTime, default=_utcnow, nullable=False)
    updated_at = Column(DateTime, default=_utcnow, onupdate=_utcnow, nullable=False)



_ADDED_COLUMNS: dict[str, dict[str, str]] = {
    # "briefings": {"mood": "TEXT NOT NULL DEFAULT ''"},
}


def _migrate() -> None:
    with engine.begin() as conn:
        for table, columns in _ADDED_COLUMNS.items():
            rows = conn.exec_driver_sql(f"PRAGMA table_info({table})").fetchall()
            if not rows:
                continue
            present = {r[1] for r in rows}
            for name, ddl in columns.items():
                if name not in present:
                    logger.info("Migrating: ALTER TABLE %s ADD COLUMN %s", table, name)
                    conn.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")


def init_db() -> None:
    Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)
    Base.metadata.create_all(bind=engine)
    _migrate()


def get_db():
    db: Session = SessionLocal()
    try:
        yield db
    finally:
        db.close()
