"""The shopping list: what the chosen dinners need, and what that costs.

Every ingredient line of every meal is scaled to the household, translated
to the Dutch search term of the dictionary and merged with the other lines
for the same term. Each merged line is then priced at every configured store
with ``PriceIndex.estimate``. The same code prices a single recipe for its
card. Nothing here talks to the model or the database; ``jobs`` does that
and hands the results in.
"""
from __future__ import annotations

import logging
import math
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from . import config, ingredients, measures, prices
from .analysis import Recipe
from .database import PriceStorage
from .ingredients import Term
from .pricefeed import DATASET_URL, PriceFeed
from .prices import PriceIndex

logger = logging.getLogger(__name__)

# The live price list (started and stopped by main.py).
feed = PriceFeed(PriceStorage(), url=config.PRICES_URL or DATASET_URL, stores=config.STORES,
                 refresh_hours=config.PRICES_REFRESH_HOURS)

MIN_PRICED_SHARE = 0.8     # a store's total only judges the budget when this much of its list has a price
MAX_SUGGESTIONS = 15       # names sent to the model in its one call

NOTE_MODEL_TERM = "Dutch name suggested by the model"
_NOTE_NO_PRICES = "Prices are not available right now."
_NOTE_NO_TERM = "No Dutch name is known for this ingredient."
_NOTE_MIXED = "Grams and millilitres were added up as equal."
_NOTE_STOCK = "One stock cube per 500 ml"
_STOCK_ML_PER_CUBE = 500.0
_STOCK_CUBE_G = 10.0


# ── Stores ───────────────────────────────────────────────────────────────────

def store_name(store: str) -> str:
    index = feed.index
    if store in prices.STORE_NAMES:
        return prices.STORE_NAMES[store]
    if index is not None and store in index.stores:
        return index.stores[store].name
    return store.upper() if len(store) <= 3 else store.capitalize()


def stores_public() -> list[dict]:
    return [{"id": s, "name": store_name(s)} for s in config.STORES]


def dataset_version() -> str:
    """Changes whenever the price list does; "" while there is none."""
    meta = feed.meta
    return (meta.sha256[:16] if meta is not None and feed.index is not None else "")


# ── Lines ────────────────────────────────────────────────────────────────────

@dataclass
class Line:
    """One merged line of the list, before prices."""

    name: str
    term: str
    amount: float | None
    unit: str                      # g | ml | piece | ""
    pantry: bool
    used_in: list[str]
    alt: tuple[str, ...] = ()
    piece_g: float | None = None
    source: str = ""               # dictionary | model | ""
    notes: list[str] = field(default_factory=list)


@dataclass
class _Sum:
    term: Term
    spellings: Counter
    used_in: list[str]
    amounts: dict[str, float]
    lines: Counter
    piece_grams: float = 0.0
    piece_grams_known: bool = True
    quantified: int = 0


def _sentence_case(name: str) -> str:
    name = " ".join(name.split()).lower()
    return name[:1].upper() + name[1:]


def amount_label(amount: float | None, unit: str) -> str:
    """The amount as a shopper reads it: "600 g", "1.2 kg", "3", "400 ml", ""."""
    if amount is None or not unit:
        return ""
    if unit == "piece":
        return str(max(1, math.ceil(amount - 1e-6)))
    small, big = ("g", "kg") if unit == "g" else ("ml", "l")
    if amount >= 1000:
        return f"{amount / 1000:.1f}".rstrip("0").rstrip(".") + f" {big}"
    value = 5 * round(amount / 5) if amount >= 100 else max(1, round(amount))
    return f"{value} {small}"


def _resolve(total: _Sum) -> tuple[float | None, str, list[str]]:
    """One amount and unit for a merged line, and what had to be assumed."""
    amounts = {u: a for u, a in total.amounts.items() if a > 0}
    notes: list[str] = []
    if not amounts:
        return None, "", notes
    weighed = False
    if "piece" in amounts and len(amounts) > 1:
        # The same thing counted in one recipe and weighed in another.
        each = total.term.piece_g
        if not each and total.piece_grams_known and total.piece_grams > 0:
            each = total.piece_grams / amounts["piece"]
        if each:
            amounts["g"] = amounts.get("g", 0.0) + amounts.pop("piece") * each
            notes.append(f"1 piece ≈ {round(each)} g assumed")
            weighed = True
        else:
            keep = max(amounts, key=lambda u: (total.lines[u], u != "piece"))
            for unit in [u for u in amounts if u != keep]:
                notes.append(f"Also needed: {amount_label(amounts.pop(unit), unit)}"
                             + (" pieces" if unit == "piece" else ""))
    if "g" in amounts and "ml" in amounts:
        # A weight that came from counted pieces stays a weight.
        keep = "g" if weighed or amounts["g"] >= amounts["ml"] else "ml"
        amounts = {keep: amounts["g"] + amounts["ml"]}
        notes.append(_NOTE_MIXED)
    unit, amount = next(iter(amounts.items()))
    return (round(amount, 2) if unit == "piece" else float(max(1, round(amount)))), unit, notes


def _is_stock(term: Term) -> bool:
    return "bouillon" in term.nl


def _need(measure: str, name: str, factor: float, term: Term) -> measures.Need | None:
    """The scaled need of one line. Stock is written in litres but bought as cubes."""
    need = measures.to_need(measure, name, factor)
    if need is not None and need.unit == "ml" and _is_stock(term):
        cubes = need.amount / _STOCK_ML_PER_CUBE
        return measures.Need(round(cubes, 2), "piece", True, grams=round(cubes * _STOCK_CUBE_G, 1))
    return need


def collect(meals: Sequence[tuple[Recipe, float]],
            learned: Mapping[str, Term] | None = None) -> tuple[list[Line], list[str]]:
    """The merged lines for ``(recipe, people / servings)`` pairs, shop items
    first and pantry staples last, plus the ingredient names nobody knows a
    Dutch term for yet (in the spelling of the recipe)."""
    sums: dict[str, _Sum] = {}
    unknown: dict[str, str] = {}
    for recipe, factor in meals:
        for ing in recipe.ingredients:
            term = ingredients.lookup(ing.name, learned)
            if term.known and not term.nl and term.pantry:
                continue  # water, ice: nothing to buy or tick off
            norm_name = ingredients.key(ing.name)
            if not term.nl and not term.source:
                unknown.setdefault(norm_name, ing.name)
            total = sums.get(term.nl or f"?{norm_name}")
            if total is None:
                total = sums[term.nl or f"?{norm_name}"] = _Sum(term, Counter(), [], {}, Counter())
            total.spellings[_sentence_case(ing.name)] += 1
            if recipe.title not in total.used_in:
                total.used_in.append(recipe.title)
            need = _need(ing.measure, ing.name, factor, term)
            if need is None:
                continue
            total.quantified += 1
            total.amounts[need.unit] = total.amounts.get(need.unit, 0.0) + need.amount
            total.lines[need.unit] += 1
            if need.unit == "piece":
                if need.grams:
                    total.piece_grams += need.grams
                else:
                    total.piece_grams_known = False
    lines: list[Line] = []
    for total in sums.values():
        amount, unit, notes = _resolve(total)
        term = total.term
        if term.note:
            notes.insert(0, term.note[:1].upper() + term.note[1:])
        if _is_stock(term) and unit == "piece":
            notes.append(_NOTE_STOCK)
        lines.append(Line(
            name=total.spellings.most_common(1)[0][0], term=term.nl, amount=amount, unit=unit,
            # "To taste" and "garnish" lines are a decision at the stove, not at the shop.
            pantry=term.pantry or total.quantified == 0,
            used_in=total.used_in, alt=term.alt,
            piece_g=term.piece_g or (_STOCK_CUBE_G if _is_stock(term) else None),
            source=term.source if term.nl else "", notes=list(dict.fromkeys(notes)),
        ))
    lines.sort(key=lambda line: line.pantry)
    return lines, list(unknown.values())


# ── Prices ───────────────────────────────────────────────────────────────────

def _no_match(*notes: str) -> dict:
    return prices.Estimate(notes=[n for n in notes if n]).to_dict()


class Pricer:
    """Prices lines against one price index, remembering every answer.

    A menu job prices dozens of slightly different lists while it looks for
    one that fits the budget; most of their lines repeat, so the estimates are
    kept by (store, term, amount). ``choices`` maps (store, term) to the
    product key the household picked itself.
    """

    def __init__(self, index: PriceIndex | None, stores: Sequence[str] = config.STORES,
                 choices: Mapping[tuple[str, str], str] | None = None) -> None:
        self.index = index
        self.stores = tuple(stores)
        self.choices = dict(choices or {})
        self._memo: dict[tuple, prices.Estimate] = {}

    def _estimate(self, store: str, line: Line) -> prices.Estimate:
        prefer = self.choices.get((store, line.term))
        key = (store, line.term, line.amount, line.unit, prefer, line.alt, line.piece_g)
        found = self._memo.get(key)
        if found is None:
            found = self._memo[key] = self.index.estimate(
                store, line.term, line.amount, line.unit or "piece",
                alt_terms=line.alt, prefer=prefer, piece_g=line.piece_g)
        return found

    def matches(self, line: Line) -> dict[str, dict]:
        """The StoreMatch of every store for one line."""
        if self.index is None:
            return {s: _no_match(*line.notes, _NOTE_NO_PRICES) for s in self.stores}
        if not line.term:
            return {s: _no_match(*line.notes, _NOTE_NO_TERM) for s in self.stores}
        found = {s: self._estimate(s, line) for s in self.stores}
        doubt = prices.implausible(found)
        out: dict[str, dict] = {}
        for store, est in found.items():
            match = est.to_dict()
            match["notes"] = list(line.notes) + match["notes"]
            if line.source == "model" and est.status != "none":
                match["status"] = "approximate"
                match["notes"].append(NOTE_MODEL_TERM)
            if doubt and est.status != "none":
                match["notes"].append(doubt + ".")
            out[store] = match
        return out

    def items(self, lines: Sequence[Line], have: Mapping[str, bool] | None = None) -> list[dict]:
        """The priced list. ``have`` carries earlier ticks by item key (see item_key)."""
        out = []
        for line in lines:
            item = {
                "name": line.name, "term": line.term, "amount": line.amount, "unit": line.unit,
                "amount_label": amount_label(line.amount, line.unit), "pantry": line.pantry, "have": line.pantry,
                "used_in": list(line.used_in), "stores": self.matches(line),
                "alt": list(line.alt), "piece_g": line.piece_g, "source": line.source, "notes": list(line.notes),
            }
            if have and item_key(item) in have:
                item["have"] = bool(have[item_key(item)])
            out.append(item)
        return out

    def total(self, meals: Sequence[tuple[Recipe, float]], learned: Mapping[str, Term] | None = None) -> float | None:
        """What this set of meals costs at the store the budget is judged on."""
        if self.index is None:
            return None
        lines, _unknown = collect(meals, learned)
        judged = judged_total(totals(self.items(lines), self.stores))
        return judged[1] if judged else None

    def recipe_cost(self, recipe: Recipe, factor: float, learned: Mapping[str, Term] | None = None) -> float | None:
        """The ingredients one dinner uses up, in euro, at the cheapest store.

        Pantry staples and unquantified lines are left out. What a store does
        not sell counts at the other store's price, so a store never looks
        cheap for lacking the meat. None when there are no prices or fewer
        than half of the lines could be priced anywhere.
        """
        if self.index is None:
            return None
        used = dict.fromkeys(self.stores, 0.0)
        counted = priced = 0
        for ing in recipe.ingredients:
            term = ingredients.lookup(ing.name, learned)
            if term.pantry:
                continue
            need = _need(ing.measure, ing.name, factor, term)
            if need is None:
                continue
            counted += 1
            if not term.nl:
                continue
            amount = round(need.amount, 2) if need.unit == "piece" else float(max(1, round(need.amount)))
            line = Line(ing.name, term.nl, amount, need.unit, False, [], term.alt, term.piece_g)
            found = {s: est.used for s in self.stores if (est := self._estimate(s, line)).status != "none"}
            if found:
                priced += 1
                for store in self.stores:
                    used[store] += found.get(store, min(found.values()))
        if not counted or priced * 2 < counted:
            return None
        return round(min(used.values()), 2)


def item_key(item: Mapping) -> str:
    """What a "have" tick is remembered by when the list is rebuilt."""
    return item.get("term") or "?" + str(item.get("name", "")).lower()


def blank_match() -> dict:
    return _no_match()


# ── Totals and the budget ────────────────────────────────────────────────────

def totals(items: Sequence[Mapping], stores: Sequence[str] = config.STORES) -> list[dict]:
    """Per store: what the till charges for the items still to buy."""
    out = []
    for store in stores:
        pay = used = 0.0
        priced = unpriced = 0
        for item in items:
            if item.get("have"):
                continue
            match = (item.get("stores") or {}).get(store) or {}
            if match.get("status") in ("exact", "approximate"):
                pay += float(match.get("pay") or 0)
                used += float(match.get("used") or 0)
                priced += 1
            else:
                unpriced += 1
        out.append({"store": store, "name": store_name(store), "pay": round(pay, 2), "used": round(used, 2),
                    "priced": priced, "unpriced": unpriced})
    return out


def judged_total(store_totals: Sequence[Mapping]) -> tuple[str, float] | None:
    """The cheapest store that priced enough of the list to be believed."""
    eligible = [t for t in store_totals
                if t["priced"] and t["priced"] >= MIN_PRICED_SHARE * (t["priced"] + t["unpriced"])]
    if not eligible:
        return None
    best = min(eligible, key=lambda t: t["pay"])
    return best["store"], float(best["pay"])


def budget_verdict(store_totals: Sequence[Mapping], budget: float) -> dict | None:
    judged = judged_total(store_totals)
    if judged is None or not budget > 0:
        return None
    store, total = judged
    over = round(max(0.0, total - budget), 2)
    return {"amount": _number(budget), "store": store, "total": round(total, 2), "over": over, "within": over <= 0}


def _number(value: float) -> float | int:
    return int(value) if float(value).is_integer() else round(float(value), 2)


# ── Recipe costs ─────────────────────────────────────────────────────────────

_COSTS: dict[tuple[str, int, str], float | None] = {}
_COSTS_VERSION = ""


def recipe_costs(recipes: Sequence[Recipe], people: int, pricer: Pricer | None = None,
                 learned: Mapping[str, Term] | None = None) -> dict[str, float | None]:
    """Estimated cost per recipe id for a household of ``people``.

    Blocks (about a millisecond per uncached ingredient): call it from a
    worker thread. Answers are cached until the price list changes.
    """
    global _COSTS_VERSION
    version = dataset_version()
    if version != _COSTS_VERSION:
        _COSTS.clear()
        _COSTS_VERSION = version
    pricer = pricer or Pricer(feed.index)
    out: dict[str, float | None] = {}
    for recipe in recipes:
        key = (recipe.id, people, version)
        if key not in _COSTS:
            _COSTS[key] = pricer.recipe_cost(recipe, people / max(1, recipe.servings), learned)
        out[recipe.id] = _COSTS[key]
    return out


# ── Terms the model suggested ────────────────────────────────────────────────

def accept_suggestions(index: PriceIndex | None, names: Sequence[str], answers: Sequence[Mapping],
                       stores: Sequence[str] = config.STORES) -> dict[str, tuple[str, bool]]:
    """Keep a suggested Dutch term only when a store sells something under it.

    Returns name -> (term, pantry) for every name that was asked about; the
    term is "" when the suggestion was refused, so it is not asked again.
    """
    out: dict[str, tuple[str, bool]] = {}
    for name, answer in zip(names, answers):
        nl = " ".join(str(answer.get("nl") or "").lower().split())[:prices.MAX_TERM_LEN]
        usable = bool(nl) and index is not None and any(
            index.estimate(store, nl, None, "piece").status != "none" for store in stores)
        out[name] = (nl if usable else "", bool(answer.get("pantry")) if usable else False)
        logger.info("model term for %r: %r %s", name, nl, "accepted" if usable else "refused")
    return out
