"""SQLAlchemy engine, session factory and the cookbook's tables."""
from __future__ import annotations

import gzip
import logging
import time
import uuid
from datetime import datetime, timezone

from sqlalchemy import (URL, Boolean, Column, Date, DateTime, Float, Integer, LargeBinary, String, Text,
                        create_engine, inspect)
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, declarative_base, sessionmaker

from . import config
from .pricefeed import Meta

logger = logging.getLogger(__name__)

DB_URL = URL.create(
    "postgresql+psycopg",
    username=config.DB_USER,
    password=config.DB_PASSWORD,
    host=config.DB_HOST,
    port=config.DB_PORT,
    database=config.DB_NAME,
)
_CONNECT_WAIT_SECONDS = 60

if config.DB_URL.startswith("sqlite"):
    # The test suite: a throwaway SQLite file, reachable from worker threads.
    engine = create_engine(config.DB_URL, future=True, connect_args={"check_same_thread": False})
else:
    # pre_ping swaps out a pooled connection that died with a database restart
    # before a request gets it, instead of failing that request.
    engine = create_engine(DB_URL, pool_pre_ping=True, future=True)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)
Base = declarative_base()


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _uuid() -> str:
    return str(uuid.uuid4())


def iso(moment: datetime | None) -> str:
    """A stored naive-UTC time as the API writes it; "" when there is none."""
    return moment.replace(microsecond=0).isoformat() + "Z" if moment else ""


# ── Household ────────────────────────────────────────────────────────────────

class Profile(Base):
    """The household's settings: one row (id = 1)."""

    __tablename__ = "profile"

    id = Column(Integer, primary_key=True)
    people = Column(Integer, default=4, nullable=False)
    allergies = Column(Text, default="[]", nullable=False)   # JSON list of allergen ids
    meats = Column(Text, default="[]", nullable=False)       # JSON list of meat ids
    appliances = Column(Text, default="[]", nullable=False)  # JSON list of appliance ids
    weekdays = Column(Text, default="[]", nullable=False)    # JSON list, 0 = Monday
    budget = Column(Float, default=75.0, nullable=False)
    notes = Column(Text, default="", nullable=False)
    updated_at = Column(DateTime, default=_utcnow, onupdate=_utcnow, nullable=False)


# ── Sources ──────────────────────────────────────────────────────────────────

class RecipeRow(Base):
    """One raw TheMealDB meal. Everything derived from it lives in memory only
    (see library.py), so a change to the rules needs no migration."""

    __tablename__ = "recipes"

    id = Column(String, primary_key=True)  # TheMealDB idMeal
    title = Column(String, default="", nullable=False)
    raw = Column(Text, default="", nullable=False)  # JSON
    fetched_at = Column(DateTime, default=_utcnow, nullable=False)
    # No longer upstream; kept because a stored menu may still show it.
    gone = Column(Boolean, default=False, nullable=False)


class State(Base):
    """Bookkeeping that must survive a restart, one JSON value per key."""

    __tablename__ = "state"

    key = Column(String, primary_key=True)
    value = Column(Text, default="", nullable=False)  # JSON
    updated_at = Column(DateTime, default=_utcnow, onupdate=_utcnow, nullable=False)


class RecipeImage(Base):
    """A recipe photo fetched once from TheMealDB and served from here."""

    __tablename__ = "recipe_images"

    recipe_id = Column(String, primary_key=True)
    size = Column(String, primary_key=True)  # full | small
    content_type = Column(String, default="", nullable=False)
    body = Column(LargeBinary, nullable=False)
    fetched_at = Column(DateTime, default=_utcnow, nullable=False)


class PriceDataset(Base):
    """The last good copy of the price list: one row (id = 1), gzipped."""

    __tablename__ = "price_dataset"

    id = Column(Integer, primary_key=True)
    etag = Column(String, default="", nullable=False)
    sha256 = Column(String, default="", nullable=False)
    size = Column(Integer, default=0, nullable=False)
    fetched_at = Column(Float, default=0.0, nullable=False)  # epoch seconds, as pricefeed.Meta
    checked_at = Column(Float, default=0.0, nullable=False)
    payload = Column(LargeBinary, nullable=False)


# ── Menus ────────────────────────────────────────────────────────────────────

class Menu(Base):
    """One generated week. ``status`` walks pending -> ready | failed; the
    household settings it was made for are copied onto the row, so a later
    swap plans against the same household even after the profile changed."""

    __tablename__ = "menus"

    id = Column(String, primary_key=True, default=_uuid)
    status = Column(String, default="pending", nullable=False)  # pending | ready | failed
    stage = Column(String, default="", nullable=False)
    error = Column(Text, default="", nullable=False)
    people = Column(Integer, default=4, nullable=False)
    budget = Column(Float, default=0.0, nullable=False)
    notes = Column(Text, default="", nullable=False)
    days = Column(Text, default="[]", nullable=False)        # JSON list of ISO dates
    allergies = Column(Text, default="[]", nullable=False)   # JSON
    meats = Column(Text, default="[]", nullable=False)       # JSON
    appliances = Column(Text, default="[]", nullable=False)  # JSON
    understood = Column(Text, default="", nullable=False)    # JSON, "" until the note was read
    warnings = Column(Text, default="[]", nullable=False)    # JSON list of sentences
    rejected = Column(Text, default="[]", nullable=False)    # JSON: recipe ids swapped away
    picked_by = Column(String, default="", nullable=False)   # model | rules
    model = Column(String, default="", nullable=False)
    prices_at = Column(String, default="", nullable=False)   # the price list's date when the list was priced
    created_at = Column(DateTime, default=_utcnow, nullable=False)
    started_at = Column(DateTime, nullable=True)
    finished_at = Column(DateTime, nullable=True)


class MenuMeal(Base):
    __tablename__ = "menu_meals"

    id = Column(String, primary_key=True, default=_uuid)
    menu_id = Column(String, index=True, nullable=False)
    day = Column(Date, nullable=False)
    recipe_id = Column(String, default="", nullable=False)
    reason = Column(Text, default="", nullable=False)
    source = Column(String, default="", nullable=False)  # model | rules | swap | budget
    swapping = Column(Boolean, default=False, nullable=False)
    # The card as it was served, so an old menu renders after the recipe is gone.
    card = Column(Text, default="", nullable=False)  # JSON


class MenuItem(Base):
    """One line of a menu's shopping list, with what is needed to price it again."""

    __tablename__ = "menu_items"

    id = Column(String, primary_key=True, default=_uuid)
    menu_id = Column(String, index=True, nullable=False)
    position = Column(Integer, default=0, nullable=False)
    name = Column(String, default="", nullable=False)
    term = Column(String, default="", nullable=False)
    amount = Column(Float, nullable=True)
    unit = Column(String, default="", nullable=False)  # g | ml | piece | ""
    pantry = Column(Boolean, default=False, nullable=False)
    have = Column(Boolean, default=False, nullable=False)
    used_in = Column(Text, default="[]", nullable=False)  # JSON list of recipe titles
    stores = Column(Text, default="{}", nullable=False)   # JSON: store id -> StoreMatch
    alt = Column(Text, default="[]", nullable=False)      # JSON list of fallback search terms
    piece_g = Column(Float, nullable=True)
    source = Column(String, default="", nullable=False)   # dictionary | model | ""
    notes = Column(Text, default="[]", nullable=False)    # JSON: notes that hold at every store


# ── What the household taught the service ────────────────────────────────────

class IngredientTerm(Base):
    """The model's Dutch term for an ingredient the dictionary does not know.
    An empty ``term`` records that the model was asked and nothing usable came
    back, so the same name is not asked about again every week."""

    __tablename__ = "ingredient_terms"

    name = Column(String, primary_key=True)  # English, lower case
    term = Column(String, default="", nullable=False)
    pantry = Column(Boolean, default=False, nullable=False)
    source = Column(String, default="model", nullable=False)
    created_at = Column(DateTime, default=_utcnow, nullable=False)


class ProductChoice(Base):
    """A product the household picked itself for a search term at one store."""

    __tablename__ = "product_choices"

    store = Column(String, primary_key=True)
    term = Column(String, primary_key=True)
    key = Column(String, default="", nullable=False)
    updated_at = Column(DateTime, default=_utcnow, onupdate=_utcnow, nullable=False)


# ── Price list storage ───────────────────────────────────────────────────────

class PriceStorage:
    """pricefeed.Storage on PostgreSQL: the container has no writable disk."""

    def load(self) -> tuple[bytes, Meta] | None:
        db = SessionLocal()
        try:
            row = db.get(PriceDataset, 1)
            if row is None:
                return None
            meta = Meta(etag=row.etag, sha256=row.sha256, size=row.size,
                        fetched_at=row.fetched_at, checked_at=row.checked_at)
            return gzip.decompress(bytes(row.payload)), meta
        finally:
            db.close()

    def save(self, raw: bytes, meta: Meta) -> None:
        packed = gzip.compress(raw, compresslevel=6)
        db = SessionLocal()
        try:
            row = db.get(PriceDataset, 1)
            if row is None:
                row = PriceDataset(id=1, payload=packed)
                db.add(row)
            row.payload = packed
            row.etag, row.sha256, row.size = meta.etag, meta.sha256, meta.size
            row.fetched_at, row.checked_at = meta.fetched_at, meta.checked_at
            db.commit()
        finally:
            db.close()

    def save_meta(self, meta: Meta) -> None:
        db = SessionLocal()
        try:
            row = db.get(PriceDataset, 1)
            if row is None:
                return
            row.etag, row.checked_at = meta.etag, meta.checked_at
            db.commit()
        finally:
            db.close()


# ── Set-up ───────────────────────────────────────────────────────────────────

# Columns added to an existing table after its first release, with the DDL
# PostgreSQL needs to add them (same convention as the other services).
_ADDED_COLUMNS: dict[str, dict[str, str]] = {
    # "menus": {"servings": "INTEGER NOT NULL DEFAULT 4"},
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
