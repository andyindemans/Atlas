"""The recipe library: TheMealDB mirrored into the database, analysed in memory.

The raw meals live in the ``recipes`` table; the ``Recipe`` objects derived
from them (a few hundred) are rebuilt at start-up and after every sync, so a
change to the analysis rules needs no migration. The page and the menu job
only ever read the in-memory copy. Recipe photos are fetched from TheMealDB
on first use and served from the ``recipe_images`` table from then on: the
browser never talks to another origin.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import random
import time
from collections.abc import Sequence
from datetime import datetime, timedelta
from urllib.parse import urlsplit

from . import analysis, catalog, config, measures, menu, net, themealdb
from .analysis import Recipe
from .database import RecipeImage, RecipeRow, SessionLocal, State, _utcnow, iso

logger = logging.getLogger(__name__)

_STATE_KEY = "recipes_sync"
_CHECK_SECONDS = 3600          # how often the loop asks whether a sync is due
_RETRY_SECONDS = 30 * 60       # after a failed sync
_MIN_SHARE = 0.9               # a catalogue smaller than this share of the last one is refused
_IMAGE_MAX_BYTES = 3 * 1024 * 1024
_IMAGE_RETRY_SECONDS = 600     # after a failed photo fetch
_IMAGE_HOSTS = frozenset({themealdb.HOST})
_IMAGE_TYPES = frozenset({"image/jpeg", "image/png", "image/webp"})
IMAGE_SIZES = ("full", "small")

if config.RECIPES_URL and urlsplit(config.RECIPES_URL).hostname:
    # An operator's mirror of the API: requests then go to that host only.
    themealdb.BASE = config.RECIPES_URL
    themealdb._ALLOWED = frozenset({urlsplit(config.RECIPES_URL).hostname.lower()})

# ── In-memory state ──────────────────────────────────────────────────────────

_recipes: dict[str, Recipe] = {}       # every stored meal, also those gone upstream
_raws: dict[str, dict] = {}
_dinners: list[Recipe] = []            # what a menu may contain: dinners still upstream
_current = 0                           # number of meals still upstream
_version = 0                           # bumped whenever the library is rebuilt
_loaded = False                        # the first read of the database has finished
_syncing = False
_synced_at: datetime | None = None
_error = ""
_fit_cache: dict[tuple, list[Recipe]] = {}
_sync_lock = asyncio.Lock()
_tasks: set[asyncio.Task] = set()      # the loop only keeps weak references to tasks
_image_locks: dict[tuple[str, str], asyncio.Lock] = {}
_image_failed: dict[tuple[str, str], float] = {}


def ready() -> bool:
    return bool(_dinners)


def status() -> dict:
    """The ``sources.recipes`` block of the page state."""
    if _dinners:
        state = "ready"
    elif _syncing or not _loaded:
        state = "syncing"
    elif _error:
        state = "failed"
    else:
        state = "empty"
    return {"status": state, "count": _current, "dinners": len(_dinners), "synced_at": iso(_synced_at),
            "error": _error}


def get(recipe_id: str) -> Recipe | None:
    return _recipes.get(recipe_id)


def dinners() -> list[Recipe]:
    return _dinners


# ── Building ─────────────────────────────────────────────────────────────────

def _build(rows: Sequence[tuple[str, str, bool]]) -> tuple[dict[str, Recipe], dict[str, dict], list[Recipe], int]:
    """Analyse the stored meals; blocks for a few seconds (about 4 ms a meal)."""
    recipes: dict[str, Recipe] = {}
    raws: dict[str, dict] = {}
    found: list[Recipe] = []
    current = 0
    for recipe_id, raw_json, gone in rows:
        try:
            raw = json.loads(raw_json)
            recipe = analysis.build(raw)
        except Exception as exc:  # noqa: BLE001 - one odd meal must not cost the catalogue
            logger.warning("recipe %s could not be analysed: %s", recipe_id, exc)
            continue
        if recipe is None:
            continue
        recipes[recipe.id], raws[recipe.id] = recipe, raw
        if not gone:
            current += 1
            if analysis.dinner(recipe):
                found.append(recipe)
    found.sort(key=lambda r: (len(r.id), r.id))
    return recipes, raws, found, current


def _adopt(built: tuple[dict[str, Recipe], dict[str, dict], list[Recipe], int]) -> None:
    global _recipes, _raws, _dinners, _current, _version
    _recipes, _raws, _dinners, _current = built
    _version += 1
    _fit_cache.clear()


def install(rows: Sequence[tuple[str, str, bool]]) -> None:
    """Replace the in-memory library with these stored meals (blocking; the tests use it)."""
    _adopt(_build(rows))


def _read_rows() -> tuple[list[tuple[str, str, bool]], dict]:
    db = SessionLocal()
    try:
        rows = [(r.id, r.raw, bool(r.gone)) for r in db.query(RecipeRow).all()]
        state = db.get(State, _STATE_KEY)
        return rows, (json.loads(state.value) if state and state.value else {})
    finally:
        db.close()


def _write_state(synced_at: datetime | None, error: str) -> None:
    db = SessionLocal()
    try:
        row = db.get(State, _STATE_KEY)
        if row is None:
            row = State(key=_STATE_KEY)
            db.add(row)
        row.value = json.dumps({"synced_at": iso(synced_at), "error": error})
        db.commit()
    finally:
        db.close()


def _store(meals: Sequence[dict]) -> list[tuple[str, str, bool]]:
    """Upsert the fetched catalogue and flag what disappeared; the rows as stored."""
    now = _utcnow()
    fetched = {str(m["idMeal"]).strip(): m for m in meals}
    db = SessionLocal()
    try:
        existing = {r.id: r for r in db.query(RecipeRow).all()}
        for recipe_id, meal in fetched.items():
            row = existing.get(recipe_id)
            if row is None:
                row = RecipeRow(id=recipe_id)
                db.add(row)
                existing[recipe_id] = row
            row.title = " ".join(str(meal.get("strMeal") or "").split())[:300]
            row.raw = json.dumps(meal, ensure_ascii=False, separators=(",", ":")).replace("\\u0000", "")
            row.fetched_at, row.gone = now, False
        for recipe_id, row in existing.items():
            if recipe_id not in fetched:
                row.gone = True
        db.commit()
        return [(r.id, r.raw, bool(r.gone)) for r in existing.values()]
    finally:
        db.close()


async def load() -> None:
    """Build the library from the database; called once at start-up."""
    global _loaded, _synced_at, _error
    try:
        rows, state = await asyncio.to_thread(_read_rows)
        started = time.monotonic()
        _adopt(await asyncio.to_thread(_build, rows))
        try:
            _synced_at = datetime.fromisoformat(str(state.get("synced_at") or "").rstrip("Z")) \
                if state.get("synced_at") else None
        except ValueError:
            _synced_at = None
        _error = str(state.get("error") or "")
        logger.info("recipe library loaded: %s meals, %s dinners (%.1f s)", _current, len(_dinners),
                    time.monotonic() - started)
    finally:
        _loaded = True


# ── Syncing ──────────────────────────────────────────────────────────────────

async def sync() -> bool:
    """Mirror the catalogue again. A failure keeps the copy in use and records
    why; True when the library was replaced."""
    global _syncing, _synced_at, _error
    async with _sync_lock:
        _syncing = True
        try:
            meals = await themealdb.fetch_catalogue()
            if len(meals) < _MIN_SHARE * _current:
                raise net.FetchError(f"TheMealDB returned only {len(meals)} recipes where {_current} were "
                                     f"expected; the catalogue in use was kept.")
            rows = await asyncio.to_thread(_store, meals)
            _adopt(await asyncio.to_thread(_build, rows))
            _synced_at, _error = _utcnow(), ""
            logger.info("recipe catalogue synced: %s meals, %s dinners", _current, len(_dinners))
            ok = True
        except Exception as exc:  # noqa: BLE001 - the loop must survive whatever a sync runs into
            _error = str(exc) if isinstance(exc, net.FetchError) else \
                f"The recipe catalogue could not be updated ({exc.__class__.__name__})."
            (logger.warning if isinstance(exc, net.FetchError) else logger.exception)(
                "recipe sync failed: %s", _error)
            ok = False
        finally:
            _syncing = False
        try:
            await asyncio.to_thread(_write_state, _synced_at, _error)
        except Exception as exc:  # noqa: BLE001 - only the bookkeeping failed
            logger.warning("recipe sync state could not be stored: %s", exc)
        return ok


def _due() -> bool:
    if not _dinners or _synced_at is None:
        return True
    return _utcnow() - _synced_at >= timedelta(days=config.RECIPES_REFRESH_DAYS)


async def sync_loop() -> None:
    """Load the stored catalogue, then keep it fresh. Cancel the task to stop it."""
    await load()
    while True:
        pause = _CHECK_SECONDS
        if _due() and not _sync_lock.locked():
            if not await sync():
                pause = _RETRY_SECONDS
        await asyncio.sleep(pause)


def request_sync() -> bool:
    """Start a sync now (the page's button); False when one is already running."""
    if _sync_lock.locked() or not _loaded:
        return False
    task = asyncio.create_task(sync())
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    return True


# ── Fitting a household ──────────────────────────────────────────────────────

def fitting(allergies: Sequence[str], meats: Sequence[str], appliances: Sequence[str]) -> list[Recipe]:
    """The dinner recipes this household can cook (cached until the next sync)."""
    key = (_version, tuple(sorted(allergies)), tuple(sorted(meats)), tuple(sorted(appliances)))
    found = _fit_cache.get(key)
    if found is None:
        if len(_fit_cache) > 200:
            _fit_cache.clear()
        found = _fit_cache[key] = [r for r in _dinners
                                   if analysis.fits(r, allergies=allergies, meats=meats, appliances=appliances)]
    return found


def fit_count(allergies: Sequence[str], meats: Sequence[str], appliances: Sequence[str]) -> dict:
    return {"count": len(fitting(allergies, meats, appliances)), "of": len(_dinners)}


def best_fits(allergies: Sequence[str], meats: Sequence[str], appliances: Sequence[str], limit: int,
              day: str) -> list[Recipe]:
    """A varied handful of fitting main courses; the same all day for one profile."""
    fits = fitting(allergies, meats, appliances)
    seed = hashlib.sha256(f"{day}|{sorted(allergies)}|{sorted(meats)}|{sorted(appliances)}".encode()).hexdigest()
    rng = random.Random(seed)
    score = {r.id: rng.random() + (0.0 if r.tier == "main" else 5.0) for r in fits}
    return menu.spread(fits, limit, lambda r: score[r.id])


# ── What the API shows ───────────────────────────────────────────────────────

def has_image(recipe_id: str) -> bool:
    return themealdb.image_url(_raws.get(recipe_id) or {}) is not None


def card(recipe: Recipe, appliances: Sequence[str], cost: float | None = None) -> dict:
    return {
        "id": recipe.id, "title": recipe.title, "cuisine": recipe.cuisine, "dish": recipe.dish,
        "protein": recipe.protein, "minutes": recipe.minutes, "time_label": recipe.time_label,
        "difficulty": recipe.difficulty, "uses": analysis.uses(recipe, appliances),
        "also_needs": analysis.missing(recipe, appliances), "cost": cost, "has_image": has_image(recipe.id),
    }


def _notes(recipe: Recipe, appliances: Sequence[str]) -> list[str]:
    notes = []
    for protein in recipe.proteins_trace:
        if protein not in recipe.proteins_main:
            notes.append(f"Contains a little {protein.replace('_', ' ')} (a stock, a sauce or a fat).")
    if recipe.uncertain:
        notes.append("The ingredient list and the method disagree about meat: read the recipe before you cook it.")
    if recipe.passive_minutes:
        notes.append(f"Plus about {recipe.passive_minutes} minutes of marinating, resting or chilling.")
    lacking = analysis.missing(recipe, appliances)
    if lacking:
        names = " and ".join(catalog.label("appliances", a).lower() for a in lacking)
        notes.append(f"Needs a kitchen with {names}.")
    return notes


def detail(recipe: Recipe, people: int, appliances: Sequence[str], cost: float | None = None) -> dict:
    """The card plus everything the recipe view shows, scaled to ``people``."""
    factor = people / max(1, recipe.servings)
    out = card(recipe, appliances, cost)
    out.update({
        "people": people, "servings": recipe.servings, "servings_assumed": recipe.servings_assumed,
        "country": recipe.country, "category": recipe.category,
        "ingredients": [{"name": i.name, "amount": measures.scale_measure(i.measure, i.name, factor),
                         "original": i.measure} for i in recipe.ingredients],
        "steps": list(recipe.steps),
        "allergens": [{"id": a, "label": catalog.label("allergens", a), "level": hit.get("level", ""),
                       "because": hit.get("because", "")} for a, hit in recipe.allergens.items()],
        "notes": _notes(recipe, appliances), "source_url": recipe.source_url, "video_url": recipe.video_url,
    })
    return out


# ── Photos ───────────────────────────────────────────────────────────────────

def _read_image(recipe_id: str, size: str) -> tuple[str, bytes] | None:
    db = SessionLocal()
    try:
        row = db.get(RecipeImage, (recipe_id, size))
        return (row.content_type, bytes(row.body)) if row is not None else None
    finally:
        db.close()


def _write_image(recipe_id: str, size: str, content_type: str, body: bytes) -> None:
    db = SessionLocal()
    try:
        row = db.get(RecipeImage, (recipe_id, size))
        if row is None:
            row = RecipeImage(recipe_id=recipe_id, size=size, body=body)
            db.add(row)
        row.content_type, row.body, row.fetched_at = content_type, body, _utcnow()
        db.commit()
    finally:
        db.close()


async def image(recipe_id: str, size: str) -> tuple[str, bytes] | None:
    """A recipe's photo as (content type, bytes); None when there is none.

    Served from the database; fetched from TheMealDB on first use, one fetch
    per photo at a time. The upstream URL only ever comes from
    ``themealdb.image_url`` on a stored meal, never from a request.
    """
    raw = _raws.get(recipe_id)
    url = themealdb.image_url(raw, size) if raw is not None and size in IMAGE_SIZES else None
    if url is None:
        return None
    stored = await asyncio.to_thread(_read_image, recipe_id, size)
    if stored is not None:
        return stored
    key = (recipe_id, size)
    if time.monotonic() - _image_failed.get(key, -_IMAGE_RETRY_SECONDS) < _IMAGE_RETRY_SECONDS:
        return None
    lock = _image_locks.setdefault(key, asyncio.Lock())
    try:
        async with lock:
            stored = await asyncio.to_thread(_read_image, recipe_id, size)
            if stored is not None:
                return stored
            try:
                fetched = await net.fetch(url, allowed_hosts=_IMAGE_HOSTS, max_bytes=_IMAGE_MAX_BYTES,
                                          timeout=20.0, accept=("image/",))
            except net.FetchError as exc:
                logger.warning("photo of recipe %s (%s) not fetched: %s", recipe_id, size, exc)
                _image_failed[key] = time.monotonic()
                return None
            content_type = fetched.content_type.split(";")[0].strip().lower()
            if content_type not in _IMAGE_TYPES:
                # Served from our own origin, so nothing a browser could run (SVG).
                logger.warning("photo of recipe %s refused: %s", recipe_id, content_type)
                _image_failed[key] = time.monotonic()
                return None
            await asyncio.to_thread(_write_image, recipe_id, size, content_type, fetched.body)
            return content_type, fetched.body
    finally:
        if not lock.locked():
            _image_locks.pop(key, None)
