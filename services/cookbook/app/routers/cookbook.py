"""The cookbook API: household profile, recipes, menus and the shopping list."""
from __future__ import annotations

import asyncio
import json
from datetime import date, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from .. import catalog, config, jobs, library, shopping
from ..database import Menu, MenuItem, MenuMeal, ProductChoice, Profile, _utcnow, get_db, iso

router = APIRouter(prefix="/api/cookbook", tags=["cookbook"])

KEEP_MENUS = 20
_WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


# ── Request bodies ───────────────────────────────────────────────────────────
# Every field is checked by hand below, so a mistake comes back as one
# sentence (HTTP 400) instead of pydantic's 422 list.

class ProfileIn(BaseModel):
    people: Any = None
    allergies: Any = None
    meats: Any = None
    appliances: Any = None
    budget: Any = None
    notes: Any = None
    weekdays: Any = None


class MenuIn(BaseModel):
    days: Any = None
    budget: Any = None
    notes: Any = None


class HaveIn(BaseModel):
    have: Any = None


class ProductIn(BaseModel):
    store: Any = None
    key: Any = None


# ── Helpers ──────────────────────────────────────────────────────────────────

def _today() -> date:
    return datetime.now(config.zone()).date()


def _json(text: str, default):
    try:
        return json.loads(text) if text else default
    except ValueError:
        return default


def _number(value: float) -> float | int:
    return int(value) if float(value).is_integer() else round(float(value), 2)


def _day_label(day: date, today: date) -> str:
    return {0: "Today", 1: "Tomorrow"}.get((day - today).days, "")


def _days(today: date) -> list[dict]:
    out = []
    for offset in range(7):
        d = today + timedelta(days=offset)
        name = _WEEKDAYS[d.weekday()]
        out.append({"date": d.isoformat(), "weekday": d.weekday(), "name": name, "short": name[:3], "day": d.day,
                    "month": _MONTHS[d.month - 1], "label": _day_label(d, today)})
    return out


def _profile(db: Session) -> Profile:
    """The household's row, created with the defaults on first use."""
    row = db.get(Profile, 1)
    if row is None:
        row = Profile(id=1, people=4, allergies="[]", meats=json.dumps(list(catalog.MEAT_IDS)),
                      appliances=json.dumps(list(catalog.DEFAULT_APPLIANCES)), weekdays="[0, 1, 2, 3, 4]",
                      budget=75.0, notes="")
        db.add(row)
        db.commit()
    return row


def _household(row: Profile | Menu) -> tuple[list[str], list[str], list[str]]:
    return (catalog.keep_known("allergens", _json(row.allergies, [])),
            catalog.keep_known("meats", _json(row.meats, [])),
            catalog.keep_known("appliances", _json(row.appliances, [])))


def _profile_to_dict(row: Profile) -> dict:
    allergies, meats, appliances = _household(row)
    weekdays = sorted({d for d in _json(row.weekdays, []) if isinstance(d, int) and 0 <= d <= 6})
    return {"people": row.people, "allergies": allergies, "meats": meats, "appliances": appliances,
            "budget": _number(row.budget), "notes": row.notes, "weekdays": weekdays}


def _item_to_dict(row: MenuItem) -> dict:
    return {
        "id": row.id, "name": row.name, "term": row.term, "amount": _number(row.amount) if row.amount else None,
        "unit": row.unit, "amount_label": shopping.amount_label(row.amount, row.unit), "pantry": bool(row.pantry),
        "have": bool(row.have), "used_in": _json(row.used_in, []), "stores": _json(row.stores, {}),
    }


def _items(db: Session, menu_id: str) -> list[MenuItem]:
    return db.query(MenuItem).filter(MenuItem.menu_id == menu_id).order_by(MenuItem.position).all()


def _totals(menu: Menu, items: list[dict]) -> tuple[list[dict], dict | None]:
    totals = shopping.totals(items)
    return totals, shopping.budget_verdict(totals, menu.budget)


def _menu_to_dict(db: Session, row: Menu, today: date) -> dict:
    meals = db.query(MenuMeal).filter(MenuMeal.menu_id == row.id).order_by(MenuMeal.day).all()
    shopping_block = None
    if row.status == "ready":
        items = [_item_to_dict(i) for i in _items(db, row.id)]
        totals, verdict = _totals(row, items)
        shopping_block = {"items": items, "totals": totals, "budget": verdict, "prices_updated_at": row.prices_at}
    return {
        "id": row.id, "status": row.status, "error": row.error, "stage": row.stage,
        "stage_label": jobs.stage_label(row.stage), "created_at": iso(row.created_at),
        "started_at": iso(row.started_at), "finished_at": iso(row.finished_at), "people": row.people,
        "budget": _number(row.budget), "notes": row.notes, "days": _json(row.days, []),
        "picked_by": row.picked_by, "model": row.model or config.OLLAMA_MODEL,
        "understood": _json(row.understood, None), "warnings": _json(row.warnings, []),
        "meals": [{"date": m.day.isoformat(), "name": _WEEKDAYS[m.day.weekday()], "label": _day_label(m.day, today),
                   "recipe": _json(m.card, {}), "reason": m.reason, "swapping": bool(m.swapping)} for m in meals],
        "shopping": shopping_block,
    }


def _menu_or_404(db: Session, menu_id: str) -> Menu:
    row = db.get(Menu, menu_id)
    if row is None:
        raise HTTPException(404, "That menu does not exist.")
    return row


def _item_or_404(db: Session, menu_id: str, item_id: str) -> MenuItem:
    row = db.get(MenuItem, item_id)
    if row is None or row.menu_id != menu_id:
        raise HTTPException(404, "That item is not on this shopping list.")
    return row


def _not_while_working(menu_id: str) -> None:
    if jobs.running() == menu_id:
        raise HTTPException(409, "The shopping list is being updated. Try again in a moment.")


def _prune(db: Session) -> None:
    """Keep the newest menus only; the rest would never be shown again."""
    old = [m.id for m in db.query(Menu.id).order_by(Menu.created_at.desc()).offset(KEEP_MENUS).all()]
    if old:
        db.query(MenuMeal).filter(MenuMeal.menu_id.in_(old)).delete(synchronize_session=False)
        db.query(MenuItem).filter(MenuItem.menu_id.in_(old)).delete(synchronize_session=False)
        db.query(Menu).filter(Menu.id.in_(old)).delete(synchronize_session=False)


# ── Validation ───────────────────────────────────────────────────────────────

def _people(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not config.PEOPLE_MIN <= value <= config.PEOPLE_MAX:
        raise HTTPException(400, f"The number of people must be between {config.PEOPLE_MIN} and {config.PEOPLE_MAX}.")
    return value


def _budget(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value \
            or not config.BUDGET_MIN <= value <= config.BUDGET_MAX:
        raise HTTPException(400, f"The budget must be between €{config.BUDGET_MIN} and €{config.BUDGET_MAX}.")
    return round(float(value), 2)


def _notes(value: Any) -> str:
    if not isinstance(value, str):
        raise HTTPException(400, "The note must be text.")
    text = value.replace("\x00", "").strip()
    if len(text) > config.NOTES_MAX:
        raise HTTPException(400, f"The note can be at most {config.NOTES_MAX} characters.")
    return text


def _ids(kind: str, value: Any) -> list[str]:
    if not isinstance(value, list):
        raise HTTPException(400, f"The {kind} must be a list.")
    try:
        return catalog.validate(kind, value)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None


def _weekdays(value: Any) -> list[int]:
    if not isinstance(value, list) or any(isinstance(d, bool) or not isinstance(d, int) or not 0 <= d <= 6
                                          for d in value):
        raise HTTPException(400, "Weekdays are numbers from 0 (Monday) to 6 (Sunday).")
    return sorted(set(value))


def _menu_days(value: Any, today: date) -> list[date]:
    offered = {d["date"] for d in _days(today)}
    if not isinstance(value, list) or not value:
        raise HTTPException(400, "Choose at least one day.")
    if any(not isinstance(d, str) or d not in offered for d in value):
        raise HTTPException(400, "Dinners can only be planned for the coming seven days.")
    if len(set(value)) != len(value):
        raise HTTPException(400, "Each day can only be chosen once.")
    return sorted(date.fromisoformat(d) for d in value)


# ── State ────────────────────────────────────────────────────────────────────

@router.get("/state")
def state(db: Session = Depends(get_db)):
    """Everything the page renders, in one round-trip. Cheap on purpose: it is
    polled every few seconds while a menu is being made."""
    today = _today()
    profile = _profile(db)
    latest = db.query(Menu).order_by(Menu.created_at.desc()).first()
    return {
        "today": today.isoformat(),
        "options": {
            **catalog.options(),
            "people_min": config.PEOPLE_MIN, "people_max": config.PEOPLE_MAX,
            "budget_min": config.BUDGET_MIN, "budget_max": config.BUDGET_MAX, "notes_max": config.NOTES_MAX,
            "stores": shopping.stores_public(),
        },
        "profile": _profile_to_dict(profile),
        "days": _days(today),
        "fit": library.fit_count(*_household(profile)),
        "sources": {"recipes": library.status(), "prices": shopping.feed.status(), "model": config.OLLAMA_MODEL},
        "menu": _menu_to_dict(db, latest, today) if latest is not None else None,
        "busy": jobs.busy(),
    }


# ── Profile ──────────────────────────────────────────────────────────────────

@router.put("/profile")
def update_profile(body: ProfileIn, db: Session = Depends(get_db)):
    profile = _profile(db)
    sent = body.model_fields_set
    if "people" in sent:
        profile.people = _people(body.people)
    if "allergies" in sent:
        profile.allergies = json.dumps(_ids("allergens", body.allergies))
    if "meats" in sent:
        profile.meats = json.dumps(_ids("meats", body.meats))
    if "appliances" in sent:
        profile.appliances = json.dumps(_ids("appliances", body.appliances))
    if "budget" in sent:
        profile.budget = _budget(body.budget)
    if "notes" in sent:
        profile.notes = _notes(body.notes)
    if "weekdays" in sent:
        profile.weekdays = json.dumps(_weekdays(body.weekdays))
    db.commit()
    return {"ok": True, "profile": _profile_to_dict(profile), "fit": library.fit_count(*_household(profile))}


# ── Recipes ──────────────────────────────────────────────────────────────────

@router.get("/recipes")
async def recipes(limit: int = 8, db: Session = Depends(get_db)):
    """The best fits for the saved profile; the same selection all day."""
    if not 1 <= limit <= 50:
        raise HTTPException(400, "The limit must be between 1 and 50.")
    profile = _profile(db)
    allergies, meats, appliances = _household(profile)
    people = profile.people
    found = library.best_fits(allergies, meats, appliances, limit, _today().isoformat())
    costs = await asyncio.to_thread(shopping.recipe_costs, found, people)
    return {**library.fit_count(allergies, meats, appliances),
            "recipes": [library.card(r, appliances, costs.get(r.id)) for r in found]}


@router.post("/recipes/sync", status_code=202)
async def sync_recipes(response: Response):
    """Fetch the recipe catalogue again now."""
    started = library.request_sync()
    if not started:
        response.status_code = 200
    await asyncio.sleep(0)  # let the task start before we answer
    return {"ok": True, "started": started}


@router.get("/recipes/{recipe_id}")
async def recipe_detail(recipe_id: str, people: int | None = None, db: Session = Depends(get_db)):
    recipe = library.get(recipe_id)
    if recipe is None:
        raise HTTPException(404, "That recipe is not in the cookbook.")
    profile = _profile(db)
    people = _people(people) if people is not None else profile.people
    _allergies, _meats, appliances = _household(profile)
    costs = await asyncio.to_thread(shopping.recipe_costs, [recipe], people)
    return library.detail(recipe, people, appliances, costs.get(recipe.id))


@router.get("/recipes/{recipe_id}/image")
async def recipe_image(recipe_id: str, size: str = "full"):
    if size not in library.IMAGE_SIZES:
        raise HTTPException(400, "The size must be “full” or “small”.")
    found = await library.image(recipe_id, size)
    if found is None:
        raise HTTPException(404, "There is no photo for this recipe.")
    content_type, body = found
    return Response(content=body, media_type=content_type,
                    headers={"Cache-Control": "private, max-age=604800", "X-Content-Type-Options": "nosniff"})


# ── Menus ────────────────────────────────────────────────────────────────────

def _ready_or_503() -> None:
    if library.ready():
        return
    status = library.status()
    if status["status"] == "failed":
        raise HTTPException(503, f"The recipes could not be fetched. {status['error']}".strip())
    raise HTTPException(503, "The recipes are still being fetched. Try again in a minute.")


@router.post("/menus", status_code=202)
async def create_menu(body: MenuIn, db: Session = Depends(get_db)):
    """Save the wishes to the profile and start making a menu in the background."""
    today = _today()
    days = _menu_days(body.days, today)
    profile = _profile(db)
    sent = body.model_fields_set
    budget = _budget(body.budget) if "budget" in sent and body.budget is not None else profile.budget
    notes = _notes(body.notes) if "notes" in sent and body.notes is not None else profile.notes
    if jobs.busy():
        raise HTTPException(409, "A menu is already being made. Wait until it is finished.")
    _ready_or_503()

    profile.budget, profile.notes = budget, notes
    profile.weekdays = json.dumps(sorted({d.weekday() for d in days}))
    allergies, meats, appliances = _household(profile)
    row = Menu(status="pending", people=profile.people, budget=budget, notes=notes,
               days=json.dumps([d.isoformat() for d in days]), allergies=json.dumps(allergies),
               meats=json.dumps(meats), appliances=json.dumps(appliances), started_at=_utcnow())
    db.add(row)
    db.flush()
    _prune(db)
    db.commit()
    started = jobs.start_menu(row.id)
    await asyncio.sleep(0)  # let the job take the lock before we answer
    return {"ok": True, "started": started, "menu": _menu_to_dict(db, row, today)}


@router.post("/menus/{menu_id}/meals/{day}/swap", status_code=202)
async def swap_meal(menu_id: str, day: str, db: Session = Depends(get_db)):
    """Pick a different dinner for one day in the background, then re-price the list."""
    row = _menu_or_404(db, menu_id)
    meals = db.query(MenuMeal).filter(MenuMeal.menu_id == menu_id).all()
    meal = next((m for m in meals if m.day.isoformat() == day), None)
    if meal is None:
        raise HTTPException(404, "That day is not part of this menu.")
    if row.status != "ready":
        raise HTTPException(409, "This menu is not finished, so nothing can be swapped yet.")
    if jobs.busy():
        raise HTTPException(409, "A menu is already being made. Wait until it is finished.")
    _ready_or_503()
    meal.swapping = True
    db.commit()
    started = jobs.start_swap(menu_id, day)
    await asyncio.sleep(0)
    return {"ok": True, "started": started, "menu": _menu_to_dict(db, row, _today())}


# ── Shopping list ────────────────────────────────────────────────────────────

def _list_answer(db: Session, menu: Menu, item: MenuItem) -> dict:
    totals, verdict = _totals(menu, [_item_to_dict(i) for i in _items(db, menu.id)])
    return {"ok": True, "item": _item_to_dict(item), "totals": totals, "budget": verdict}


@router.put("/menus/{menu_id}/items/{item_id}")
def tick_item(menu_id: str, item_id: str, body: HaveIn, db: Session = Depends(get_db)):
    """Mark an item as already in the house (it then leaves the totals) or not."""
    menu = _menu_or_404(db, menu_id)
    item = _item_or_404(db, menu_id, item_id)
    if not isinstance(body.have, bool):
        raise HTTPException(400, "“have” must be true or false.")
    _not_while_working(menu_id)
    item.have = body.have
    db.commit()
    return _list_answer(db, menu, item)


@router.put("/menus/{menu_id}/items/{item_id}/product")
def choose_product(menu_id: str, item_id: str, body: ProductIn, db: Session = Depends(get_db)):
    """Use another product for this item at one store ("" goes back to the
    automatic pick). The choice is remembered for later menus."""
    menu = _menu_or_404(db, menu_id)
    item = _item_or_404(db, menu_id, item_id)
    if not isinstance(body.store, str) or body.store not in config.STORES:
        raise HTTPException(400, "That store is not one of the configured stores.")
    if not isinstance(body.key, str) or len(body.key) > 300:
        raise HTTPException(400, "The product key must be text.")
    if not item.term:
        raise HTTPException(400, "This item has no search term, so no product can be chosen for it.")
    _not_while_working(menu_id)
    index = shopping.feed.index
    if index is None:
        raise HTTPException(503, "Prices are not available right now.")

    store, key = body.store, body.key.strip()
    choices = {(c.store, c.term): c.key for c in db.query(ProductChoice).filter(ProductChoice.term == item.term)}
    choices.pop((store, item.term), None)
    if key:
        choices[(store, item.term)] = key
    line = shopping.Line(name=item.name, term=item.term, amount=item.amount, unit=item.unit, pantry=bool(item.pantry),
                         used_in=_json(item.used_in, []), alt=tuple(_json(item.alt, [])), piece_g=item.piece_g,
                         source=item.source, notes=_json(item.notes, []))
    match = shopping.Pricer(index, choices=choices).matches(line)[store]
    if key and not match.get("chosen"):
        raise HTTPException(400, f"That product is not in the price list of {shopping.store_name(store)}.")

    saved = db.get(ProductChoice, (store, item.term))
    if key:
        if saved is None:
            saved = ProductChoice(store=store, term=item.term)
            db.add(saved)
        saved.key = key
    elif saved is not None:
        db.delete(saved)
    stores = _json(item.stores, {})
    stores[store] = match
    item.stores = json.dumps(stores)
    db.commit()
    return _list_answer(db, menu, item)
