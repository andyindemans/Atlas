"""Background jobs: making a menu and swapping one of its dinners.

One job runs at a time, under an asyncio lock, so the service must stay a
single process (as its Dockerfile starts it). Every stage change is committed
before the work starts, which is what the page shows while it polls. A job
never holds a database session across an ``await``.

A menu fails only at a dead end the household can do something about (no
recipe fits, the catalogue is not loaded). A model that is down, slow or
confused is not one: the note is then skipped, the dinners are picked by the
rules in ``menu``, and a warning on the menu says so.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import date

from . import config, ingredients, library, llm, menu, shopping
from .analysis import Recipe
from .database import Menu, MenuItem, MenuMeal, ProductChoice, SessionLocal, _utcnow
from .llm import LLMError

logger = logging.getLogger(__name__)

STAGES = ("reading_note", "shortlisting", "choosing", "checking", "pricing")
RECENT_MENUS = 2          # dinners of this many earlier menus are avoided

_BUDGET_WARNING_STARTS = ("This menu is about €", "After the swap this menu is about €", "Prices are not available",
                          "Too few items could be priced")

_lock = asyncio.Lock()
_running: str | None = None
_tasks: set[asyncio.Task] = set()  # the loop only keeps weak references to tasks


def stage_label(stage: str) -> str:
    if stage == "pricing":
        names = [s["name"] for s in shopping.stores_public()]
        return "Pricing the shopping list at " + " and ".join(names) + "…"
    return {
        "reading_note": "Reading your note…",
        "shortlisting": "Finding recipes that fit your kitchen…",
        "choosing": "The model is choosing dinners…",
        "checking": "Checking variety and budget…",
    }.get(stage, "")


def busy() -> bool:
    return _lock.locked()


def running() -> str | None:
    """The id of the menu a job is working on, if any."""
    return _running


# ── Starting and stopping ────────────────────────────────────────────────────

def _spawn(menu_id: str, work: Callable[[], Awaitable[None]]) -> bool:
    if _lock.locked():
        return False
    task = asyncio.create_task(_run(menu_id, work))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    return True


def start_menu(menu_id: str) -> bool:
    """Begin making ``menu_id``; False when another job is running."""
    return _spawn(menu_id, lambda: _generate(menu_id))


def start_swap(menu_id: str, day: str) -> bool:
    """Begin replacing the dinner of ``day``; False when another job is running."""
    return _spawn(menu_id, lambda: _swap(menu_id, day))


async def _run(menu_id: str, work: Callable[[], Awaitable[None]]) -> None:
    global _running
    async with _lock:
        _running = menu_id
        try:
            await work()
        except Exception:  # noqa: BLE001 - never let a job die silently
            logger.exception("menu %s: the job crashed", menu_id)
            try:
                await asyncio.to_thread(_close_off, menu_id, "Something went wrong while making this menu. Try again.")
            except Exception:  # noqa: BLE001 - the database is the likely cause; start-up cleans up
                logger.exception("menu %s: could not record the failure", menu_id)
        finally:
            _running = None


def _close_off(menu_id: str, error: str) -> None:
    """End whatever the job left open: a pending menu fails, a swap is undone."""
    db = SessionLocal()
    try:
        row = db.get(Menu, menu_id)
        if row is None:
            return
        if row.status == "pending":
            row.status, row.error, row.finished_at = "failed", error, _utcnow()
        row.stage = ""
        for meal in db.query(MenuMeal).filter(MenuMeal.menu_id == menu_id, MenuMeal.swapping.is_(True)).all():
            meal.swapping = False
        db.commit()
    finally:
        db.close()


def fail_interrupted() -> int:
    """Called once at start-up: no job survives a restart, so a menu still
    ``pending`` and a dinner still ``swapping`` were cut off."""
    db = SessionLocal()
    try:
        rows = db.query(Menu).filter(Menu.status == "pending").all()
        for row in rows:
            row.status, row.finished_at = "failed", _utcnow()
            row.error = "Making this menu was interrupted by a restart. Start it again."
        for row in db.query(Menu).filter(Menu.stage != "").all():
            row.stage = ""
        for meal in db.query(MenuMeal).filter(MenuMeal.swapping.is_(True)).all():
            meal.swapping = False
        db.commit()
        return len(rows)
    finally:
        db.close()


# ── Database steps (blocking: run in a worker thread) ────────────────────────

@dataclass
class _Context:
    menu_id: str
    people: int
    budget: float
    notes: str
    dates: list[date]
    allergies: list[str]
    meats: list[str]
    appliances: list[str]
    understood: dict | None
    warnings: list[str]
    rejected: list[str]
    meals: dict[str, str] = field(default_factory=dict)        # ISO date -> recipe id
    have: dict[str, bool] = field(default_factory=dict)        # item key -> ticked
    recent: set[str] = field(default_factory=set)
    learned: dict = field(default_factory=dict)
    choices: dict = field(default_factory=dict)


def _json(text: str, default):
    try:
        return json.loads(text) if text else default
    except ValueError:
        return default


def _load(menu_id: str) -> _Context | None:
    db = SessionLocal()
    try:
        row = db.get(Menu, menu_id)
        if row is None:
            return None
        ctx = _Context(
            menu_id=row.id, people=row.people, budget=row.budget, notes=row.notes,
            dates=sorted(date.fromisoformat(d) for d in _json(row.days, [])),
            allergies=_json(row.allergies, []), meats=_json(row.meats, []), appliances=_json(row.appliances, []),
            understood=_json(row.understood, None), warnings=_json(row.warnings, []), rejected=_json(row.rejected, []),
        )
        for meal in db.query(MenuMeal).filter(MenuMeal.menu_id == menu_id).all():
            ctx.meals[meal.day.isoformat()] = meal.recipe_id
        for item in db.query(MenuItem).filter(MenuItem.menu_id == menu_id).all():
            ctx.have[shopping.item_key({"term": item.term, "name": item.name})] = bool(item.have)
        earlier = (db.query(Menu.id).filter(Menu.status == "ready", Menu.id != menu_id)
                   .order_by(Menu.created_at.desc()).limit(RECENT_MENUS).all())
        if earlier:
            ids = [m.id for m in earlier]
            ctx.recent = {m.recipe_id for m in db.query(MenuMeal.recipe_id).filter(MenuMeal.menu_id.in_(ids)).all()}
        ctx.learned = ingredients.load_learned(db)
        ctx.choices = {(c.store, c.term): c.key for c in db.query(ProductChoice).all() if c.key}
        return ctx
    finally:
        db.close()


def _update(menu_id: str, **values) -> None:
    db = SessionLocal()
    try:
        row = db.get(Menu, menu_id)
        if row is not None:
            for name, value in values.items():
                setattr(row, name, value)
            db.commit()
    finally:
        db.close()


def _remember(accepted: dict[str, tuple[str, bool]]) -> dict:
    db = SessionLocal()
    try:
        for name, (term, pantry) in accepted.items():
            ingredients.remember(db, name, term, pantry)
        db.commit()
        return ingredients.load_learned(db)
    finally:
        db.close()


def _item_rows(menu_id: str, items: list[dict]) -> list[MenuItem]:
    return [MenuItem(
        menu_id=menu_id, position=i, name=item["name"], term=item["term"], amount=item["amount"],
        unit=item["unit"], pantry=item["pantry"], have=item["have"], used_in=json.dumps(item["used_in"]),
        stores=json.dumps(item["stores"]), alt=json.dumps(item["alt"]), piece_g=item["piece_g"],
        source=item["source"], notes=json.dumps(item["notes"]),
    ) for i, item in enumerate(items)]


def _save_menu(menu_id: str, meals: list[dict], items: list[dict], values: dict) -> None:
    """Write the finished menu: its dinners, its list and its final state."""
    db = SessionLocal()
    try:
        row = db.get(Menu, menu_id)
        if row is None:
            return
        db.query(MenuMeal).filter(MenuMeal.menu_id == menu_id).delete()
        db.query(MenuItem).filter(MenuItem.menu_id == menu_id).delete()
        for meal in meals:
            db.add(MenuMeal(menu_id=menu_id, day=date.fromisoformat(meal["date"]), recipe_id=meal["recipe_id"],
                            reason=meal["reason"], source=meal["source"], card=json.dumps(meal["card"])))
        db.add_all(_item_rows(menu_id, items))
        for name, value in values.items():
            setattr(row, name, value)
        row.status, row.stage, row.error, row.finished_at = "ready", "", "", _utcnow()
        db.commit()
    finally:
        db.close()


def _save_swap(menu_id: str, day: str, meal: dict | None, items: list[dict] | None, values: dict) -> None:
    """Write a swap's result; with ``meal`` None only the flags are cleared."""
    db = SessionLocal()
    try:
        row = db.get(Menu, menu_id)
        if row is None:
            return
        for old in db.query(MenuMeal).filter(MenuMeal.menu_id == menu_id).all():
            old.swapping = False
            if meal is not None and old.day.isoformat() == day:
                old.recipe_id, old.reason, old.source = meal["recipe_id"], meal["reason"], meal["source"]
                old.card = json.dumps(meal["card"])
        if items is not None:
            db.query(MenuItem).filter(MenuItem.menu_id == menu_id).delete()
            db.add_all(_item_rows(menu_id, items))
        for name, value in values.items():
            setattr(row, name, value)
        row.stage = ""
        db.commit()
    finally:
        db.close()


# ── Shared steps ─────────────────────────────────────────────────────────────

class _Clock:
    """Wall time per stage, for the log."""

    def __init__(self, menu_id: str) -> None:
        self.menu_id = menu_id
        self.started = self.mark = time.monotonic()
        self.stage = ""
        self.spent: list[str] = []

    def _close(self) -> None:
        now = time.monotonic()
        if self.stage:
            self.spent.append(f"{self.stage} {now - self.mark:.1f}")
        self.mark = now

    async def enter(self, stage: str) -> None:
        self._close()
        self.stage = stage
        await asyncio.to_thread(_update, self.menu_id, stage=stage)

    def done(self, what: str) -> None:
        self._close()
        logger.info("menu %s: %s in %.1f s (%s)", self.menu_id, what, time.monotonic() - self.started,
                    ", ".join(self.spent))


def _seed(*parts: object) -> int:
    return int(hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()[:12], 16)


def _factors(recipes: list[Recipe], people: int) -> list[tuple[Recipe, float]]:
    return [(r, people / max(1, r.servings)) for r in recipes]


def _budget_warning(verdict: dict | None, have_prices: bool, after_swap: bool = False) -> str:
    if not have_prices:
        return "Prices are not available right now, so the shopping list has no prices and the budget was not checked."
    if verdict is None:
        return "Too few items could be priced to check the budget."
    if verdict["within"]:
        return ""
    over = max(1, round(verdict["over"]))
    if after_swap:
        return f"After the swap this menu is about €{over} over your budget."
    return f"This menu is about €{over} over your budget: it is the cheapest one found for these wishes."


async def _priced_list(ctx: _Context, recipes: list[Recipe], pricer: shopping.Pricer, ask_model: bool,
                       have: dict[str, bool] | None = None) -> list[dict]:
    """The final shopping list of these dinners. Names the dictionary does not
    know go to the model once; a suggestion counts only when a store sells it."""
    meals = _factors(recipes, ctx.people)
    lines, unknown = await asyncio.to_thread(shopping.collect, meals, ctx.learned)
    if unknown and ask_model and pricer.index is not None:
        names = unknown[:shopping.MAX_SUGGESTIONS]
        try:
            answers = await llm.suggest_terms(names)
            accepted = await asyncio.to_thread(shopping.accept_suggestions, pricer.index, names, answers)
            ctx.learned = await asyncio.to_thread(_remember, accepted)
            lines, _unknown = await asyncio.to_thread(shopping.collect, meals, ctx.learned)
        except LLMError as exc:
            logger.info("menu %s: no Dutch terms for %s unknown ingredients (%s)", ctx.menu_id, len(names), exc)
    return await asyncio.to_thread(pricer.items, lines, have)


# ── Making a menu ────────────────────────────────────────────────────────────

async def _read_note(note: str) -> dict:
    for attempt in (1, 2):
        try:
            return await llm.parse_note(note)
        except LLMError as exc:
            if not exc.invalid or attempt == 2:
                raise
            logger.info("note answer unusable (%s); asking once more", exc)
    raise LLMError("the model gave no usable answer", invalid=True)


async def _generate(menu_id: str) -> None:
    clock = _Clock(menu_id)
    ctx = await asyncio.to_thread(_load, menu_id)
    if ctx is None:
        return
    pool = library.fitting(ctx.allergies, ctx.meats, ctx.appliances)
    if not library.ready():
        await asyncio.to_thread(_close_off, menu_id, "The recipe catalogue is not loaded yet. Try again in a minute.")
        return
    if not pool:
        await asyncio.to_thread(_close_off, menu_id, "No recipe fits this household. Allow more meats or "
                                "appliances, or remove an allergy, and try again.")
        return
    warnings: list[str] = []
    model_error = ""          # set once the model failed: the rest of the job runs on rules
    understood: dict | None = None

    if ctx.notes.strip():
        await clock.enter("reading_note")
        try:
            understood, notes = menu.understand(await _read_note(ctx.notes), ctx.dates, ctx.notes)
            warnings += notes
            await asyncio.to_thread(_update, menu_id, understood=json.dumps(understood))
        except LLMError as exc:
            model_error = str(exc)
            warnings.append(f"Your note could not be read ({model_error}), so it was ignored.")

    await clock.enter("shortlisting")
    index = shopping.feed.index
    pricer = shopping.Pricer(index, choices=ctx.choices)
    costs = await asyncio.to_thread(shopping.recipe_costs, pool, ctx.people, pricer, ctx.learned)

    def build(size: int) -> menu.Plan:
        return menu.make_plan(pool, ctx.dates, understood, people=ctx.people, budget=ctx.budget,
                              appliances=ctx.appliances, costs=costs, recent=ctx.recent,
                              seed=_seed(menu_id), size=size)

    plan = await asyncio.to_thread(menu.plan_for_model, build, llm.fits)
    warnings += plan.warnings
    logger.info("menu %s: %s recipes fit, %s on the shortlist", menu_id, len(pool), len(plan.candidates))

    await clock.enter("choosing")
    picks: dict[str, int] | None = None
    if not model_error:
        try:
            picks = await menu.choose(plan, llm)
        except LLMError as exc:
            model_error = str(exc)
    picked_by = "model" if picks is not None else "rules"
    if picks is None:
        picks = menu.rules_pick(plan)
        warnings.append(f"The model could not be used ({model_error}), so these dinners were picked by simple rules.")

    await clock.enter("checking")
    picks, sources, notes = await menu.check(plan, picks, None if model_error else llm, source=picked_by)
    warnings += notes

    def total_of(recipes: list[Recipe]) -> float | None:
        return pricer.total(_factors(recipes, ctx.people), ctx.learned)

    picks, swapped, _total = await asyncio.to_thread(menu.fit_budget, plan, picks, total_of)
    if swapped:
        picks = menu.vary(plan, picks)
        sources.update(dict.fromkeys(swapped, "budget"))

    await clock.enter("pricing")
    items = await _priced_list(ctx, plan.recipes(picks), pricer, ask_model=not model_error)
    totals = shopping.totals(items)
    warning = _budget_warning(shopping.budget_verdict(totals, ctx.budget), index is not None)
    if warning:
        warnings.append(warning)
    meals = []
    for d in plan.dates:
        iso = d.isoformat()
        cand = plan.cand(picks[iso])
        source = sources.get(cand.n, picked_by)
        meals.append({"date": iso, "recipe_id": cand.recipe.id, "reason": plan.reason(iso, cand.n, source),
                      "source": source, "card": library.card(cand.recipe, ctx.appliances, cand.cost)})
    await asyncio.to_thread(_save_menu, menu_id, meals, items, {
        "warnings": json.dumps(list(dict.fromkeys(warnings))), "picked_by": picked_by,
        "model": config.OLLAMA_MODEL if picked_by == "model" else "",
        "understood": json.dumps(understood) if understood is not None else "",
        "prices_at": shopping.feed.status()["updated_at"] if index is not None else "",
    })
    clock.done(f"ready, picked by {picked_by}")


# ── Swapping one dinner ──────────────────────────────────────────────────────

async def _swap(menu_id: str, day: str) -> None:
    clock = _Clock(menu_id)
    ctx = await asyncio.to_thread(_load, menu_id)
    if ctx is None:
        return
    old_id = ctx.meals.get(day, "")
    others = {iso: library.get(rid) for iso, rid in ctx.meals.items() if iso != day}
    fixed = {iso: r for iso, r in others.items() if r is not None}
    pool = library.fitting(ctx.allergies, ctx.meats, ctx.appliances)

    await clock.enter("choosing")
    index = shopping.feed.index
    pricer = shopping.Pricer(index, choices=ctx.choices)
    costs = await asyncio.to_thread(shopping.recipe_costs, pool, ctx.people, pricer, ctx.learned)
    # What the budget allows: the old dinner's cost plus whatever room the week has left.
    max_cost = None
    old_cost = costs.get(old_id)
    current = await asyncio.to_thread(
        pricer.total, _factors([r for r in (*fixed.values(), library.get(old_id)) if r is not None], ctx.people),
        ctx.learned)
    if old_cost is not None and current is not None:
        max_cost = old_cost + max(0.0, ctx.budget - current) / menu.PAY_FACTOR
    plan = await asyncio.to_thread(
        lambda: menu.make_plan(pool, [date.fromisoformat(day)], ctx.understood, people=ctx.people,
                               budget=ctx.budget, appliances=ctx.appliances, costs=costs,
                               seed=_seed(menu_id, day, len(ctx.rejected)), size=menu.SWAP_SHORTLIST, fixed=fixed,
                               taken={*ctx.meals.values(), *ctx.rejected}, max_cost=max_cost))
    options = plan.allowed.get(day) or []
    if not options:
        notes = [w for w in ctx.warnings if not w.startswith("No other recipe fits")]
        notes.append(f"No other recipe fits {menu.WEEKDAYS[date.fromisoformat(day).weekday()]}, so that dinner stays.")
        await asyncio.to_thread(_save_swap, menu_id, day, None, None, {"warnings": json.dumps(notes)})
        clock.done("swap found no alternative")
        return
    try:
        n = await menu.ask_day(plan, {}, day, options, menu.WHY_SWAP, llm)
    except LLMError as exc:
        logger.info("menu %s: swap picked by rules (%s)", menu_id, exc)
        n = menu.pick_by_rules(plan, {}, day, options)
    cand = plan.cand(n)

    await clock.enter("pricing")
    recipes = [r for _iso, r in sorted({**fixed, day: cand.recipe}.items())]
    items = await _priced_list(ctx, recipes, pricer, ask_model=True, have=ctx.have)
    warnings = [w for w in ctx.warnings if not w.startswith(_BUDGET_WARNING_STARTS)]
    warning = _budget_warning(shopping.budget_verdict(shopping.totals(items), ctx.budget), index is not None, True)
    if warning:
        warnings.append(warning)
    meal = {"recipe_id": cand.recipe.id, "reason": plan.reason(day, n, "swap"), "source": "swap",
            "card": library.card(cand.recipe, ctx.appliances, cand.cost)}
    await asyncio.to_thread(_save_swap, menu_id, day, meal, items, {
        "warnings": json.dumps(warnings), "rejected": json.dumps([*ctx.rejected, old_id][-30:]),
        "prices_at": shopping.feed.status()["updated_at"] if index is not None else "",
    })
    clock.done(f"swapped {day}")
