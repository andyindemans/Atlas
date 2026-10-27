"""SQLAlchemy engine, session factory and the meals table."""
from __future__ import annotations

import logging
import time
from datetime import datetime, timezone

from sqlalchemy import URL, Column, Date, DateTime, String, create_engine, inspect
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, declarative_base, sessionmaker

from .config import DB_HOST, DB_NAME, DB_PASSWORD, DB_PORT, DB_USER

logger = logging.getLogger(__name__)

DB_URL = URL.create(
    "postgresql+psycopg",
    username=DB_USER,
    password=DB_PASSWORD,
    host=DB_HOST,
    port=DB_PORT,
    database=DB_NAME,
)
_CONNECT_WAIT_SECONDS = 60

# pre_ping swaps out a pooled connection that died with a database restart
# before a request gets it, instead of failing that request.
engine = create_engine(DB_URL, pool_pre_ping=True, future=True)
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


# Columns added to an existing table after the move to PostgreSQL, with the
# DDL PostgreSQL needs to add them (same convention as the calendar and tasks
# services).
_ADDED_COLUMNS: dict[str, dict[str, str]] = {
    # "meals": {"notes": "TEXT NOT NULL DEFAULT ''"},
}


def _migrate() -> None:
    with engine.begin() as conn:
        insp = inspect(conn)
        for table, columns in _ADDED_COLUMNS.items():
            if not insp.has_table(table):
                continue
            present = {c["name"] for c in insp.get_columns(table)}
            for name, ddl in columns.items():
                if name not in present:
                    logger.info("Migrating: ALTER TABLE %s ADD COLUMN %s", table, name)
                    conn.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")


def _wait_for_db() -> None:
    """Block until the database accepts connections (see the tasks service)."""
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
    _wait_for_db()
    Base.metadata.create_all(bind=engine)
    _migrate()


def get_db():
    db: Session = SessionLocal()
    try:
        yield db
    finally:
        db.close()
