"""SQLAlchemy engine, session factory and the meals table."""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import Column, Date, DateTime, String, create_engine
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


class Meal(Base):
    """The meal chosen for one local day. No row means nothing chosen yet."""

    __tablename__ = "meals"

    day = Column(Date, primary_key=True)
    name = Column(String, nullable=False)
    created_at = Column(DateTime, default=_utcnow, nullable=False)
    updated_at = Column(DateTime, default=_utcnow, onupdate=_utcnow, nullable=False)


# Columns added to an existing table after the first release, with the DDL
# SQLite needs to add them (same convention as the calendar and tasks services).
_ADDED_COLUMNS: dict[str, dict[str, str]] = {
    # "meals": {"notes": "TEXT NOT NULL DEFAULT ''"},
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
