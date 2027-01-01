"""Planning a week of dinners: everything between the note and the picks.

The division of labour follows what the small local model was measured to do
well. Code decides which recipes are allowed on which day (the household's
exclusions, time limits, weekday wishes, "one soup this week") and hands the
model a numbered shortlist with a per-day set of allowed numbers; the model
only chooses inside those sets. Code then checks the answer (duplicates,
counts, budget), repairs it, spreads proteins over the week and writes the
reason shown with each dinner. When the model cannot be used the same code
picks by rules, so a menu never fails for want of a model.

Nothing here does I/O: the model arrives as an object with ``pick_week`` and
``pick_day`` coroutines (the ``llm`` module, or a fake in the tests) and
prices arrive as a callback.
"""
from __future__ import annotations

import logging
import random
import re
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from itertools import combinations

from . import catalog
from .analysis import Recipe, matches, uses
from .llm import LLMError, week_tokens
from .measures import norm

logger = logging.getLogger(__name__)

WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]

SHORTLIST = 60            # candidates in the week prompt: about 2850 tokens of the 4096
SHORTLIST_STEP = 10
SWAP_SHORTLIST = 20
MIN_CHOICE = 3            # a limit or filter only holds when it leaves this many recipes
MIN_WISH_MATCHES = 2
MAX_REPAIR_CALLS = 3
ONLY_IDS_MAX = 14         # a day's set is spelled out in the prompt up to this size
BUDGET_ROUNDS = 6
BUDGET_TRIES = 10         # cheaper candidates priced per day and round
# The till charges whole packs: over 30 random five-dinner menus the cheapest
# store's total was 1.3 to 2.1 times (median 1.46) what the recipes use up.
PAY_FACTOR = 1.5
_FAIR_SHARE = 0.7         # of the budget per day: below this a dinner's cost does not affect its rank


# ── Reading the note ─────────────────────────────────────────────────────────

# The model is told to answer in English but leaves Dutch words standing in
# about one note out of three; these are the ones households actually write.
_NL_EN = {
    "vis": "fish", "kip": "chicken", "kipfilet": "chicken", "rund": "beef", "rundvlees": "beef",
    "varken": "pork", "varkensvlees": "pork", "lam": "lamb", "lamsvlees": "lamb", "vlees": "meat",
    "gehakt": "mince", "garnalen": "prawn", "garnaal": "prawn", "zalm": "salmon", "tonijn": "tuna",
    "schaaldieren": "shellfish", "champignons": "mushroom", "champignon": "mushroom",
    "paddenstoelen": "mushroom", "paddenstoel": "mushroom", "ui": "onion", "uien": "onion",
    "knoflook": "garlic", "koriander": "coriander", "spruitjes": "brussels sprout",
    "spruiten": "brussels sprout", "tomaat": "tomato", "tomaten": "tomato", "aardappel": "potato",
    "aardappelen": "potato", "wortel": "carrot", "wortels": "carrot", "bloemkool": "cauliflower",
    "spinazie": "spinach", "kaas": "cheese", "noten": "nuts", "pinda": "peanut", "ei": "egg",
    "eieren": "egg", "olijven": "olive", "bonen": "bean", "linzen": "lentil", "kikkererwten": "chickpea",
    "rijst": "rice", "soep": "soup", "stoofpot": "stew", "salade": "salad", "ovenschotel": "casserole",
    "noedels": "noodles", "vegetarisch": "vegetarian", "vega": "vegetarian", "veganistisch": "vegan",
    "pittig": "spicy", "scherp": "spicy", "snel": "quick", "makkelijk": "easy", "simpel": "easy",
    "goedkoop": "cheap", "italiaans": "italian", "mexicaans": "mexican", "indiaas": "indian",
    "chinees": "chinese", "thais": "thai", "japans": "japanese", "grieks": "greek", "frans": "french",
    "spaans": "spanish", "aziatisch": "asian", "hollands": "dutch", "nederlands": "dutch", "prei": "leek",
    "biet": "beetroot", "bieten": "beetroot", "boerenkool": "kale", "zuurkool": "sauerkraut",
    "paprikapoeder": "paprika", "room": "cream", "melk": "milk", "worst": "sausage", "spek": "bacon",
}
_DUTCH_WORDS = frozenset("""
geen niet graag zonder keer iets een het eten vlees vis kip soep snel maximaal minuten doordeweeks
gerecht lekker liever ook deze wij ons onze alleen veel weinig maandag dinsdag woensdag donderdag
vrijdag zaterdag zondag
""".split())
_WISH_STOP = frozenset("""
something dish meal a an the or and with like nice food dinner day days some of for please kind
iets met wat lekker graag maaltijd gerecht eten
""".split())
# A wish that is only about effort becomes a time limit.
_EFFORT_MINUTES = {"quick": 30, "fast": 30, "speedy": 30}
_NOTHING = frozenset({"", "none", "nothing", "n/a", "no", "empty"})
_COUNT_WORDS = ["no", "one", "two", "three", "four", "five", "six", "seven"]


def empty_understood() -> dict:
    return {"exclude": [], "counts": [], "day_wishes": [], "max_minutes_weekdays": 0,
            "max_minutes_weekend": 0, "likes": []}


def is_dutch(note: str) -> bool:
    return bool(_DUTCH_WORDS.intersection(re.findall(r"[a-z]+", norm(note))))


def _term(value: object, dutch: bool) -> str:
    """One food word or short phrase as the matcher wants it: English, lower case."""
    text = " ".join(norm(str(value or "")).replace("_", " ").split()).strip(" .,;:!?'\"()[]")[:40]
    if text in _NOTHING:
        return ""
    words = [_NL_EN.get(w, w) for w in text.split()]
    if dutch:
        # False friend: to a Dutch speaker "paprika" is a bell pepper; the spice
        # is "paprikapoeder" (mapped above). In an English note the word stays
        # the spice, which is what English recipes mean by it.
        words = ["bell pepper" if w == "paprika" else w for w in words]
    return " ".join(words)


def _int(value: object, lo: int, hi: int) -> int:
    try:
        return max(lo, min(hi, int(value)))
    except (TypeError, ValueError):
        return lo


def _unique(values: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(v for v in values if v))


def _minutes(value: object) -> int:
    limit = _int(value, 0, 240)
    return 0 if limit <= 0 else max(10, limit)


def understand(raw: object, dates: Sequence[date], note: str = "") -> tuple[dict, list[str]]:
    """The model's reading of the note, cleaned, plus sentences about what cannot be honoured.

    Lower-cases and trims every term, drops empties and repeats, translates
    Dutch words the model left standing, turns "X: at most 0" into an
    exclusion, caps counts at the number of planned days and reports wishes
    for weekdays that are not planned.
    """
    raw = raw if isinstance(raw, dict) else {}
    dutch = is_dutch(note)
    warnings: list[str] = []
    out = empty_understood()

    def listed(name: str) -> list:
        value = raw.get(name)
        return value if isinstance(value, list) else []

    exclude = [_term(x, dutch) for x in listed("exclude")]
    counts: dict[str, dict] = {}
    for entry in listed("counts"):
        if not isinstance(entry, dict):
            continue
        what = _term(entry.get("what"), dutch)
        low, high = _int(entry.get("min"), 0, 7), _int(entry.get("max"), 0, 7)
        if not what:
            continue
        if high == 0 and low == 0:
            exclude.append(what)
            continue
        high = max(low, high)
        if low > len(dates):
            warnings.append(f"You asked for {_COUNT_WORDS[low]} {what} dinners, but only {len(dates)} "
                            f"{'day is' if len(dates) == 1 else 'days are'} planned.")
            low = len(dates)
        counts.setdefault(what, {"what": what, "min": low, "max": max(low, high)})
    out["exclude"] = _unique(exclude)[:10]
    out["counts"] = list(counts.values())[:6]

    planned = {WEEKDAYS[d.weekday()] for d in dates}
    wishes: dict[str, dict] = {}
    for entry in listed("day_wishes"):
        if not isinstance(entry, dict) or entry.get("weekday") not in WEEKDAYS:
            continue
        wish, limit = _term(entry.get("wish"), dutch), _minutes(entry.get("max_minutes"))
        if not wish and not limit:
            continue
        weekday = entry["weekday"]
        wishes.setdefault(weekday, {"weekday": weekday, "wish": wish, "max_minutes": limit})
        if weekday not in planned and (wish or limit):
            asked = f"“{wish}”" if wish else f"at most {limit} minutes"
            warnings.append(f"You asked for {asked} on {weekday}, but {weekday} is not one of the planned days.")
    out["day_wishes"] = sorted(wishes.values(), key=lambda w: WEEKDAYS.index(w["weekday"]))
    out["max_minutes_weekdays"] = _minutes(raw.get("max_minutes_weekdays"))
    out["max_minutes_weekend"] = _minutes(raw.get("max_minutes_weekend"))
    said = {*out["exclude"], *counts}
    out["likes"] = [x for x in _unique(_term(x, dutch) for x in listed("likes")) if x not in said][:8]
    return out, _unique(warnings)


# ── The plan ─────────────────────────────────────────────────────────────────

@dataclass
class Candidate:
    n: int                         # the short number the model sees
    recipe: Recipe
    cost: float | None             # what the dinner uses up, in euro, for this household
    rank: float                    # lower is a better fit for this household and week


@dataclass
class Plan:
    """What may be cooked when. ``allowed`` holds, per ISO date, the numbers
    of the candidates that pass that day's limit, wish and reserved count."""

    dates: list[date]
    people: int
    budget: float
    appliances: list[str]
    understood: dict
    candidates: list[Candidate]
    allowed: dict[str, list[int]]
    limits: dict[str, int] = field(default_factory=dict)      # the time limit in force per day
    wishes: dict[str, str] = field(default_factory=dict)      # day wishes that code enforces
    soft: dict[str, str] = field(default_factory=dict)        # day wishes only the model can judge
    pinned: dict[str, dict] = field(default_factory=dict)     # the count a day is reserved for
    fixed: dict[str, Recipe] = field(default_factory=dict)    # days that are not being planned (a swap)
    warnings: list[str] = field(default_factory=list)
    week_days: int = 0                                        # planned and fixed days together

    def __post_init__(self) -> None:
        self._by_n = {c.n: c for c in self.candidates}
        self.week_days = self.week_days or len(self.dates) + len(self.fixed)

    def cand(self, n: int) -> Candidate:
        return self._by_n[n]

    def recipes(self, picks: Mapping[str, int]) -> list[Recipe]:
        return [self._by_n[picks[d.isoformat()]].recipe for d in self.dates]

    @property
    def per_day(self) -> float:
        return self.budget / max(1, self.week_days)

    def reason(self, iso: str, n: int, source: str = "") -> str:
        day = date.fromisoformat(iso)
        return reason(self._by_n[n].recipe, day=day, wish=self.wishes.get(iso, ""), count=self.pinned.get(iso),
                      limit=self.limits.get(iso, 0), likes=self.understood.get("likes") or (),
                      source=source, appliances=self.appliances)


def _wish_words(wish: str) -> list[str]:
    return [w for w in re.findall(r"[a-z][a-z-]*", norm(wish)) if w not in _WISH_STOP]


def _wish_hits(recipes: Sequence[Recipe], words: Sequence[str]) -> list[Recipe]:
    """Recipes that answer a wish: the whole phrase, else every word, else any word."""
    phrase = " ".join(words)
    best: list[Recipe] = [r for r in recipes if matches(r, phrase)]
    if len(best) >= MIN_WISH_MATCHES or len(words) < 2:
        return best
    for test in (all, any):
        hits = [r for r in recipes if test(matches(r, w) for w in words)]
        if len(hits) >= MIN_WISH_MATCHES:
            return hits
        best = max(best, hits, key=len)
    return best


def spread(recipes: Sequence[Recipe], n: int, score: Callable[[Recipe], float],
           chosen: Sequence[Recipe] = ()) -> list[Recipe]:
    """Up to ``n`` recipes, best score first, but never a run of one protein,
    cuisine or dish type: each pick makes its like a little less attractive."""
    seen: Counter = Counter()
    for r in chosen:
        seen.update((f"p:{r.protein}", f"c:{r.cuisine}", f"d:{r.dish}"))
    rest = {r.id: (score(r), r) for r in recipes}
    out: list[Recipe] = []
    while rest and len(out) < n:
        _value, pick = min(
            rest.values(),
            key=lambda sr: sr[0] + 0.5 * seen[f"p:{sr[1].protein}"] + 0.3 * seen[f"c:{sr[1].cuisine}"]
            + (0.3 * seen[f"d:{sr[1].dish}"] if sr[1].dish else 0.0))
        del rest[pick.id]
        out.append(pick)
        seen.update((f"p:{pick.protein}", f"c:{pick.cuisine}", f"d:{pick.dish}"))
    return out


def _shortlist(allowed: Mapping[str, list[Recipe]], size: int, score: Callable[[Recipe], float],
               keep: Sequence[Recipe]) -> dict[str, Recipe]:
    """At most ``size`` recipes that still give every day a fair choice.

    The days' sets are served smallest first, each with a share of the room
    that is left in proportion to the days it serves. A narrow set (the
    Friday wish, the soup day) is then listed whole or nearly so, without
    crowding out what the other days choose from.
    """
    chosen: dict[str, Recipe] = {r.id: r for r in keep}
    groups: dict[frozenset[str], tuple[list[Recipe], int]] = {}
    for recipes in allowed.values():
        key = frozenset(r.id for r in recipes)
        groups[key] = (recipes, groups.get(key, (recipes, 0))[1] + 1)
    days_left = len(allowed)
    for group, days in sorted(groups.values(), key=lambda g: len(g[0])):
        room = max(0, size - len(chosen))
        new = [r for r in group if r.id not in chosen]
        # A share of new recipes, not of members: a big set must not go empty-handed
        # because a smaller one it contains was served first.
        want = max(room * days // days_left, MIN_CHOICE - (len(group) - len(new)))
        days_left -= days
        for r in spread(new, want, score, list(chosen.values())):
            chosen[r.id] = r
    return chosen


def make_plan(pool: Sequence[Recipe], dates: Sequence[date], understood: Mapping | None, *, people: int,
              budget: float, appliances: Sequence[str], costs: Mapping[str, float | None] | None = None,
              recent: Iterable[str] = (), seed: int = 0, size: int = SHORTLIST,
              fixed: Mapping[str, Recipe] | None = None, taken: Iterable[str] = (),
              max_cost: float | None = None) -> Plan:
    """Turn the fitting recipes and the understood wishes into per-day sets.

    ``pool`` is every dinner recipe that fits the household. ``recent`` are
    recipe ids of earlier menus, avoided while enough others remain. A swap
    plans one date with the rest of the week in ``fixed``, the recipes it may
    not return in ``taken`` and optionally a ``max_cost`` per dinner.
    """
    und = {**empty_understood(), **(understood or {})}
    costs, fixed = costs or {}, dict(fixed or {})
    recent, taken = set(recent), set(taken)
    rng = random.Random(seed)
    dates = sorted(dates)
    warnings: list[str] = []
    week_days = len(dates) + len(fixed)
    enough = max(4 * MIN_CHOICE, MIN_CHOICE * len(dates))

    usable = [r for r in pool if r.id not in taken]
    ok = usable
    for term in und["exclude"]:
        kept = [r for r in ok if not matches(r, term)]
        if len(kept) >= min(len(dates), len(ok)):
            ok = kept
        else:
            warnings.append(f"Leaving out “{term}” would leave too few recipes, so that wish was ignored.")

    # Light meals (soups, salads) only when a wish asks for them or mains are scarce.
    mains = [r for r in ok if r.tier == "main"]
    base = mains if len(mains) >= enough else ok
    fresh = [r for r in base if r.id not in recent]
    if len(fresh) >= enough:
        base = fresh

    by_weekday = {w["weekday"]: w for w in und["day_wishes"]}
    allowed: dict[str, list[Recipe]] = {}
    wide: dict[str, list[Recipe]] = {}      # the same day without the main-course and freshness filters
    limits: dict[str, int] = {}
    wishes: dict[str, str] = {}
    soft: dict[str, str] = {}
    keep: list[Recipe] = []
    for d in dates:
        iso, weekday = d.isoformat(), WEEKDAYS[d.weekday()]
        entry = by_weekday.get(weekday) or {}
        limit = int(entry.get("max_minutes") or 0) or int(
            und["max_minutes_weekend"] if d.weekday() >= 5 else und["max_minutes_weekdays"])
        wish = str(entry.get("wish") or "")
        words = _wish_words(wish)
        if words and all(w in _EFFORT_MINUTES for w in words):
            limit = min(limit or 240, min(_EFFORT_MINUTES[w] for w in words))
            words = []
        day_base, day_ok = base, ok
        if limit:
            timed = [r for r in base if r.minutes <= limit]
            if len(timed) >= MIN_CHOICE:
                day_base, day_ok, limits[iso] = timed, [r for r in ok if r.minutes <= limit], limit
            else:
                warnings.append(f"Fewer than three recipes take {limit} minutes or less, "
                                f"so the time limit was dropped for {weekday}.")
        if words:
            hits = _wish_hits(day_ok, words)
            if len(hits) < MIN_WISH_MATCHES and iso in limits:
                wider = _wish_hits(ok, words)
                if len(wider) >= MIN_WISH_MATCHES:
                    hits, day_ok = wider, ok
                    warnings.append(f"Nothing “{wish}” takes {limits.pop(iso)} minutes or less, "
                                    f"so the time limit gave way to the wish on {weekday}.")
            if len(hits) >= MIN_WISH_MATCHES:
                unseen = [r for r in hits if r.id not in recent]
                day_base, day_ok = (unseen if len(unseen) >= MIN_WISH_MATCHES else hits), hits
                wishes[iso] = " ".join(words)   # "something with chicken" reads back as "chicken"
            else:
                soft[iso] = wish
                keep.extend(hits)
                if not hits:
                    warnings.append(f"No recipe matched “{wish}” for {weekday}; the wish was passed on "
                                    f"to the model, but it could not be checked.")
        elif wish and iso not in limits:
            soft[iso] = wish
        allowed[iso], wide[iso] = day_base, day_ok

    # Counts: reserve days for "at least N of X", then close X off elsewhere once its maximum is reserved.
    pinned: dict[str, dict] = {}
    for count in und["counts"]:
        what, low, high = count["what"], int(count["min"]), int(count["max"])
        already = sum(1 for r in fixed.values() if matches(r, what))
        need = max(0, low - already)
        options = []
        for d in dates:
            iso = d.isoformat()
            hits = [r for r in wide[iso] if matches(r, what)]
            if hits and iso not in pinned:
                options.append((iso in wishes, -len(hits), rng.random(), iso, hits))
        options.sort()
        for _wished, _size, _tie, iso, hits in options[:need]:
            unseen = [r for r in hits if r.id not in recent]
            allowed[iso] = unseen if len(unseen) >= MIN_CHOICE else hits
            pinned[iso] = count
        placed = min(need, len(options))
        if placed < need:
            if not options and not already:
                warnings.append(f"No recipe matched “{what}”, so that wish could not be honoured.")
            else:
                warnings.append(f"Only {_COUNT_WORDS[placed + already]} of the {_COUNT_WORDS[low]} {what} dinners "
                                f"you asked for could be placed.")
        if already + placed >= high:
            for d in dates:
                iso = d.isoformat()
                if pinned.get(iso) is not count:
                    others = [r for r in allowed[iso] if not matches(r, what)]
                    if len(others) >= MIN_CHOICE:
                        allowed[iso] = others

    if max_cost is not None:
        for iso, recipes in allowed.items():
            cheap = [r for r in recipes if costs.get(r.id) is not None and costs[r.id] <= max_cost]
            if len(cheap) >= MIN_CHOICE:
                allowed[iso] = cheap

    # Rank: a like pulls a recipe forward; a high cost, a light meal or a recent one push it back.
    likes = [x for x in und["likes"] if x not in _EFFORT_MINUTES and x not in ("cheap", "budget")]
    thrifty = 2.0 if {"cheap", "budget"}.intersection(und["likes"]) else 1.0
    quick = bool(set(und["likes"]).intersection(_EFFORT_MINUTES))
    per_day = budget / max(1, week_days)
    rank: dict[str, float] = {}

    def score(r: Recipe) -> float:
        if r.id not in rank:
            cost = costs.get(r.id)
            # Cost only counts once a dinner would take more than its share of the
            # budget: a household with room to spare should not be fed the cheapest recipes.
            share = cost * PAY_FACTOR / per_day if cost and per_day > 0 else 1.0
            value = rng.random() + thrifty * min(3.0, max(0.0, share - (0.0 if thrifty > 1 else _FAIR_SHARE)))
            if any(matches(r, x) for x in likes):
                value -= 1.5
            if quick and r.minutes <= 30:
                value -= 0.7
            if r.tier != "main":
                value += 0.8
            if r.id in recent:
                value += 3.0
            rank[r.id] = value
        return rank[r.id]

    # Sorted so the random part of the rank does not depend on the order recipes arrived in.
    for r in sorted({r.id: r for rs in allowed.values() for r in rs}.values(), key=lambda r: r.id):
        score(r)
    chosen = _shortlist(allowed, size, score, keep)
    order = sorted(chosen.values(), key=lambda r: r.id)
    rng.shuffle(order)
    candidates = [Candidate(n, r, costs.get(r.id), score(r)) for n, r in enumerate(order, 1)]
    number = {c.recipe.id: c.n for c in candidates}
    sets = {iso: sorted(number[r.id] for r in recipes if r.id in number) for iso, recipes in allowed.items()}
    for d in dates:
        if not sets[d.isoformat()]:
            # Nothing left for this day (a tiny pool): any listed recipe will have to do.
            sets[d.isoformat()] = sorted(number.values())
    return Plan(dates=list(dates), people=people, budget=budget, appliances=list(appliances), understood=und,
                candidates=candidates, allowed=sets, limits=limits, wishes=wishes, soft=soft, pinned=pinned,
                fixed=fixed, warnings=warnings, week_days=week_days)


# ── Prompts ──────────────────────────────────────────────────────────────────

HEADER = "id | title | cuisine | dish type | protein | minutes | estimated cost for this household | main ingredients"

WEEK_PROMPT = """You plan the dinners of a household for the coming week. Choose ONLY from the numbered CANDIDATES below; they are real recipes. Never invent a dish.

CANDIDATES ({header})
{candidates}

HOUSEHOLD: {people} people. Kitchen appliances: {appliances}.
WEEKLY BUDGET: {budget} euro for {n} dinners (about {per_day} euro per dinner).

DAYS TO PLAN
{days}

WEEK WISHES
{week}

RULES
1. One candidate per day, each candidate at most once in the week.
2. When a day lists "only ids", choose one of those ids for that day.
3. Vary the week: not the same protein two days in a row, not the same dish type twice in a row, mix cuisines.
4. Respect the week wishes and counts, and keep the total estimated cost within the budget.

Return JSON with one id per day: {day_keys}"""

DAY_PROMPT = """You plan the dinners of a household. One day of the week plan has to be replaced. Choose ONLY from the numbered CANDIDATES below; they are real recipes.

CANDIDATES ({header})
{candidates}

THE REST OF THE WEEK (keep it varied: avoid the protein and dish type of the neighbouring days)
{planned}

CHOOSE A DINNER FOR {date} ({weekday}). {why}
Money available for this dinner: about {money} euro.

Return JSON: {{"recipe_id": <id>}}"""

WHY_DUPLICATE = "This recipe was already used earlier in the week."
WHY_BUDGET = "The week is over budget; choose a cheaper dinner."
WHY_SWAP = "The household asked for a different dinner on this day."


def _line(c: Candidate) -> str:
    r = c.recipe
    # The cost shown is what the till will roughly charge, so it compares with the budget.
    cost = f"~€{max(1, round(c.cost * PAY_FACTOR))}" if c.cost else "?"
    key = ", ".join(" ".join(k.split())[:24].lower() for k in r.key_ingredients[:5])
    return f"{c.n} | {r.title[:60]} | {r.cuisine or '-'} | {r.dish or '-'} | {r.protein} | {r.minutes} min | {cost} | {key}"


def _appliance_names(ids: Sequence[str]) -> str:
    return ", ".join(catalog.label("appliances", a).lower() for a in ids) or "none"


def _week_lines(plan: Plan) -> str:
    out = []
    for c in plan.understood["counts"]:
        if c["min"] == c["max"]:
            out.append(f"- {c['what']}: exactly {c['min']} dinner(s) this week")
        elif c["min"] == 0:
            out.append(f"- {c['what']}: at most {c['max']} dinner(s) this week")
        else:
            out.append(f"- {c['what']}: at least {c['min']} dinner(s) this week")
    if plan.understood["likes"]:
        out.append("- they like: " + ", ".join(plan.understood["likes"]))
    return "\n".join(out) or "- (none)"


def _day_lines(plan: Plan) -> str:
    out = []
    for d in plan.dates:
        iso = d.isoformat()
        bits = [f"- {iso} ({WEEKDAYS[d.weekday()]})"]
        if iso in plan.limits:
            bits.append(f"max {plan.limits[iso]} min")
        if iso in plan.soft:
            bits.append(f'wish: "{plan.soft[iso]}"')
        if len(plan.allowed[iso]) < len(plan.candidates) and len(plan.allowed[iso]) <= ONLY_IDS_MAX:
            bits.append("only ids " + ", ".join(str(n) for n in plan.allowed[iso]))
        out.append("; ".join(bits))
    return "\n".join(out)


def week_prompt(plan: Plan) -> str:
    keys = "{" + ", ".join(f'"{WEEKDAYS[d.weekday()].lower()}": <id>' for d in plan.dates) + "}"
    return WEEK_PROMPT.format(
        header=HEADER, candidates="\n".join(_line(c) for c in plan.candidates), people=plan.people,
        appliances=_appliance_names(plan.appliances), budget=f"{plan.budget:.0f}", n=len(plan.dates),
        per_day=f"{plan.per_day:.0f}", days=_day_lines(plan), week=_week_lines(plan), day_keys=keys)


def week_schema(plan: Plan) -> dict:
    props = {WEEKDAYS[d.weekday()].lower(): {"type": "integer", "enum": list(plan.allowed[d.isoformat()])}
             for d in plan.dates}
    return {"type": "object", "properties": props, "required": list(props)}


def plan_for_model(build: Callable[[int], Plan], fits: Callable[[str, int], bool],
                   size: int = SHORTLIST) -> Plan:
    """The plan with the longest shortlist whose prompt fits the model's context."""
    while True:
        plan = build(size)
        if size <= 2 * SHORTLIST_STEP or fits(week_prompt(plan), week_tokens(len(plan.dates))):
            return plan
        size -= SHORTLIST_STEP


# ── Checks ───────────────────────────────────────────────────────────────────

def _count_hits(plan: Plan, picks: Mapping[str, int], what: str, skip: str = "") -> int:
    hits = sum(1 for r in plan.fixed.values() if matches(r, what))
    return hits + sum(1 for iso, n in picks.items() if iso != skip and matches(plan.cand(n).recipe, what))


def _options(plan: Plan, picks: Mapping[str, int], iso: str, anywhere: bool = False) -> list[int]:
    """Candidates that may replace this day's dinner without breaking the week:
    allowed that day, not used on another day, and not one too many of a count."""
    used = {n for other, n in picks.items() if other != iso}
    full = [c["what"] for c in plan.understood["counts"]
            if _count_hits(plan, picks, c["what"], skip=iso) >= int(c["max"])]
    pool = [c.n for c in plan.candidates] if anywhere else plan.allowed[iso]
    return [n for n in pool if n not in used and not any(matches(plan.cand(n).recipe, what) for what in full)]


def _violation(plan: Plan, picks: Mapping[str, int]) -> tuple[str, str] | None:
    """The first thing wrong with the week as (ISO date to replace, why)."""
    seen: set[int] = set()
    for d in plan.dates:
        iso = d.isoformat()
        if picks[iso] not in plan.allowed[iso]:
            return iso, "That recipe does not fit this day."
        if picks[iso] in seen:
            return iso, WHY_DUPLICATE
        seen.add(picks[iso])
    for c in plan.understood["counts"]:
        what = c["what"]
        days = [iso for iso in picks if matches(plan.cand(picks[iso]).recipe, what)]
        if len(days) + sum(1 for r in plan.fixed.values() if matches(r, what)) > int(c["max"]):
            free = [iso for iso in days if plan.pinned.get(iso) is not c]
            if free:
                return max(free), f"The week already has enough {what}; choose something else."
    return None


def _neighbours(plan: Plan, picks: Mapping[str, int], iso: str) -> list[Recipe]:
    day = date.fromisoformat(iso).toordinal()
    out = [plan.cand(n).recipe for other, n in picks.items()
           if other != iso and abs(date.fromisoformat(other).toordinal() - day) == 1]
    return out + [r for other, r in plan.fixed.items() if abs(date.fromisoformat(other).toordinal() - day) == 1]


def _best(plan: Plan, picks: Mapping[str, int], iso: str, options: Sequence[int]) -> int:
    """The rule-based choice among ``options`` for one day: a good rank, unlike
    its neighbours, not yet another of the same, and affordable."""
    near = _neighbours(plan, picks, iso)
    week = [plan.cand(n).recipe for other, n in picks.items() if other != iso] + list(plan.fixed.values())

    def score(n: int) -> float:
        c = plan.cand(n)
        r = c.recipe
        value = c.rank
        value += sum(2.0 for o in near if o.protein == r.protein)
        value += sum(1.5 for o in near if r.dish and o.dish == r.dish)
        value += sum(0.6 for o in week if o.protein == r.protein)
        value += sum(0.4 for o in week if o.cuisine == r.cuisine)
        value += sum(0.4 for o in week if r.dish and o.dish == r.dish)
        return value

    return min(options, key=lambda n: (score(n), n))


def pick_by_rules(plan: Plan, picks: Mapping[str, int], iso: str, options: Sequence[int]) -> int:
    """One day's dinner without the model (a swap while the model is down)."""
    return _best(plan, picks, iso, options)


def rules_pick(plan: Plan) -> dict[str, int]:
    """A whole week without the model: the most constrained day first."""
    picks: dict[str, int] = {}
    for d in sorted(plan.dates, key=lambda d: (len(plan.allowed[d.isoformat()]), d)):
        iso = d.isoformat()
        options = _options(plan, picks, iso) or _options(plan, picks, iso, anywhere=True) or plan.allowed[iso]
        picks[iso] = _best(plan, picks, iso, options)
    return picks


def _read_week(plan: Plan, answer: object) -> dict[str, int]:
    picks: dict[str, int] = {}
    for d in plan.dates:
        n = answer.get(WEEKDAYS[d.weekday()].lower()) if isinstance(answer, dict) else None
        if not isinstance(n, int) or isinstance(n, bool) or n not in plan.allowed[d.isoformat()]:
            raise LLMError("the model chose a recipe that is not on the list", invalid=True)
        picks[d.isoformat()] = n
    return picks


async def choose(plan: Plan, model) -> dict[str, int]:
    """The model's pick for every day. One more try after an unusable answer;
    raises LLMError when the model cannot be used."""
    prompt, schema = week_prompt(plan), week_schema(plan)
    for attempt in (1, 2):
        try:
            return _read_week(plan, await model.pick_week(prompt, schema, len(plan.dates)))
        except LLMError as exc:
            if not exc.invalid or attempt == 2:
                raise
            logger.info("week pick unusable (%s); asking once more", exc)
    raise LLMError("the model gave no usable answer", invalid=True)


def _planned_lines(plan: Plan, picks: Mapping[str, int], skip: str) -> str:
    rows = {iso: plan.cand(n).recipe for iso, n in picks.items() if iso != skip}
    rows.update(plan.fixed)
    return "\n".join(
        f"- {iso} ({WEEKDAYS[date.fromisoformat(iso).weekday()]}): {r.title[:60]} "
        f"({r.cuisine or '-'}, {r.dish or 'other'}, {r.protein})" for iso, r in sorted(rows.items())) or "- (nothing yet)"


async def ask_day(plan: Plan, picks: Mapping[str, int], iso: str, options: Sequence[int], why: str, model) -> int:
    """The model's choice among ``options`` for one day. Raises LLMError."""
    listed = sorted(options, key=lambda n: plan.cand(n).rank)[:SWAP_SHORTLIST + 5]
    spent = sum((plan.cand(n).cost or 0.0) for other, n in picks.items() if other != iso) * PAY_FACTOR
    money = max(plan.per_day * 0.5, min(plan.per_day * 1.5, plan.per_day * len(plan.dates) - spent)) \
        if not plan.fixed else plan.per_day
    day = date.fromisoformat(iso)
    prompt = DAY_PROMPT.format(
        header=HEADER, candidates="\n".join(_line(plan.cand(n)) for n in sorted(listed)),
        planned=_planned_lines(plan, picks, iso), date=iso, weekday=WEEKDAYS[day.weekday()], why=why,
        money=f"{money:.0f}")
    schema = {"type": "object", "properties": {"recipe_id": {"type": "integer", "enum": sorted(listed)}},
              "required": ["recipe_id"]}
    answer = await model.pick_day(prompt, schema)
    n = answer.get("recipe_id") if isinstance(answer, dict) else None
    if not isinstance(n, int) or isinstance(n, bool) or n not in listed:
        raise LLMError("the model chose a recipe that is not on the list", invalid=True)
    return n


async def check(plan: Plan, picks: Mapping[str, int], model=None, source: str = "model",
                ) -> tuple[dict[str, int], dict[int, str], list[str]]:
    """Repair duplicates and counts, then keep equal proteins apart.

    Up to MAX_REPAIR_CALLS one-day model calls; whatever is still wrong after
    that (or without a model) is settled by rules, so the result always
    passes ``_violation`` when the candidates allow it. Returns the picks,
    who chose each candidate (by number) and any new warning.
    """
    picks = dict(picks)
    sources = {n: source for n in picks.values()}
    warnings: list[str] = []
    calls = 0
    for _ in range(MAX_REPAIR_CALLS + 2 * len(plan.dates)):
        problem = _violation(plan, picks)
        if problem is None:
            break
        iso, why = problem
        options = _options(plan, picks, iso) or _options(plan, picks, iso, anywhere=True)
        if not options:
            warnings.append("Too few recipes fit this household to fill every day with a different dinner.")
            break
        n = None
        if model is not None and calls < MAX_REPAIR_CALLS:
            calls += 1
            try:
                n = await ask_day(plan, picks, iso, options, why, model)
            except LLMError as exc:
                logger.info("repair call failed (%s); settling by rules", exc)
                model = None
        if n is None:
            n = _best(plan, picks, iso, options)
            sources[n] = "rules"
        else:
            sources[n] = "model"
        picks[iso] = n
    return mix_cuisines(plan, separate(plan, vary(plan, picks), sources), sources), sources, warnings


def _clashes(plan: Plan, picks: Mapping[str, int]) -> float:
    total = 0.0
    for iso in picks:
        r = plan.cand(picks[iso]).recipe
        for other in _neighbours(plan, picks, iso):
            total += (2.0 if other.protein == r.protein else 0.0) + (1.0 if r.dish and other.dish == r.dish else 0.0)
    return total


def vary(plan: Plan, picks: Mapping[str, int]) -> dict[str, int]:
    """Swap dinners between days while that separates equal proteins or dish
    types on consecutive days; only where each is allowed on the other's day."""
    picks = dict(picks)
    for _ in range(10):
        improved = False
        for a, b in combinations(sorted(picks), 2):
            if picks[a] == picks[b] or picks[a] not in plan.allowed[b] or picks[b] not in plan.allowed[a]:
                continue
            swapped = {**picks, a: picks[b], b: picks[a]}
            if _clashes(plan, swapped) < _clashes(plan, picks):
                picks, improved = swapped, True
        if not improved:
            break
    return picks


_MEATS = frozenset(catalog.MEAT_IDS)
MAX_SAME_CUISINE = 2      # dinners of one cuisine in a week, unless wishes ask for more


def separate(plan: Plan, picks: Mapping[str, int], sources: dict[int, str]) -> dict[str, int]:
    """Where two consecutive days still share a meat or fish, replace one of them.

    The model is told to vary the week and mostly does; when it serves chicken
    three days running, swapping days cannot help. The day that no wish or
    count put there gives way to the best-ranked candidate that differs from
    both its neighbours; a pair without such a candidate is left alone.
    """
    picks = dict(picks)
    stuck: set[tuple[str, str]] = set()
    for _ in range(len(plan.dates)):
        days = sorted(picks)
        pair = next(((a, b) for a, b in zip(days, days[1:])
                     if (a, b) not in stuck and date.fromisoformat(b).toordinal() - date.fromisoformat(a).toordinal() == 1
                     and plan.cand(picks[a]).recipe.protein == plan.cand(picks[b]).recipe.protein
                     and plan.cand(picks[a]).recipe.protein in _MEATS), None)
        if pair is None:
            break
        for iso in sorted(pair, key=lambda iso: (iso in plan.wishes or iso in plan.pinned, iso == pair[0])):
            near = {r.protein for r in _neighbours(plan, picks, iso)}
            options = [n for n in _options(plan, picks, iso) if plan.cand(n).recipe.protein not in near]
            if options:
                picks[iso] = _best(plan, picks, iso, options)
                sources[picks[iso]] = "rules"
                break
        else:
            stuck.add(pair)
    return picks



def mix_cuisines(plan: Plan, picks: Mapping[str, int], sources: dict[int, str]) -> dict[str, int]:
    """Where one cuisine fills more than two days, replace the extra ones.

    A wish for one day ("Italian on Friday") tends to pull the model's whole
    week to that cuisine. The days a wish or count put there keep theirs; of
    the others the latest gives way first, to the best-ranked candidate of a
    cuisine the week has less of. Fixed days (a swap) count but never move.
    """
    picks = dict(picks)
    for _ in range(len(plan.dates)):
        kitchens = Counter(plan.cand(n).recipe.cuisine for n in picks.values())
        kitchens.update(r.cuisine for r in plan.fixed.values())
        cuisine, days = max(kitchens.items(), key=lambda kv: kv[1], default=("", 0))
        if days <= MAX_SAME_CUISINE or not cuisine:
            break
        for iso in sorted(picks, reverse=True):
            if plan.cand(picks[iso]).recipe.cuisine != cuisine or iso in plan.wishes or iso in plan.pinned:
                continue
            options = [n for n in _options(plan, picks, iso)
                       if kitchens[plan.cand(n).recipe.cuisine] < MAX_SAME_CUISINE]
            if options:
                picks[iso] = _best(plan, picks, iso, options)
                sources[picks[iso]] = "rules"
                break
        else:
            break
    return picks


# ── Budget ───────────────────────────────────────────────────────────────────

def fit_budget(plan: Plan, picks: Mapping[str, int], total_of: Callable[[Sequence[Recipe]], float | None],
               ) -> tuple[dict[str, int], set[int], float | None]:
    """Make the week fit the budget by replacing its dearest days.

    ``total_of`` prices the real shopping list of a set of recipes (whole
    packs at the cheapest store). Each round replaces the day whose removal
    saves most with the allowed, unused candidate that gives the lowest new
    total. Returns the cheapest week found, the numbers of the candidates
    swapped in, and that week's total (None when prices are unavailable).
    Blocks: run it in a worker thread.
    """
    picks = dict(picks)
    swapped: set[int] = set()
    total = total_of(plan.recipes(picks) + list(plan.fixed.values()))
    if total is None:
        return picks, swapped, None
    rest = list(plan.fixed.values())
    for _ in range(BUDGET_ROUNDS):
        if total <= plan.budget + 0.005:
            break
        savings = []
        for d in plan.dates:
            iso = d.isoformat()
            without = total_of([plan.cand(n).recipe for other, n in picks.items() if other != iso] + rest)
            savings.append((total - (without or 0.0), iso))
        better = None
        for _saving, iso in sorted(savings, reverse=True):
            current = plan.cand(picks[iso])
            options = [n for n in _options(plan, picks, iso) if n != current.n]
            options.sort(key=lambda n: (plan.cand(n).cost is None, plan.cand(n).cost or 0.0, n))
            for n in options[:BUDGET_TRIES]:
                trial = {**picks, iso: n}
                cost = total_of(plan.recipes(trial) + rest)
                if cost is not None and cost < total - 0.005 and (better is None or cost < better[0]):
                    better = (cost, iso, n)
            if better is not None:
                break
        if better is None:
            break
        total, iso, n = better
        picks[iso] = n
        swapped.add(n)
    return picks, swapped, total


# ── Reasons ──────────────────────────────────────────────────────────────────

_PLAIN_APPLIANCES = frozenset({"oven", "hob"})


def _count_reason(count: Mapping) -> str:
    what, low, high = count["what"], int(count["min"]), int(count["max"])
    if low == 1 and high == 1:
        return f"Your one {what} this week"
    if low <= 1:
        return f"The {what} you asked for"
    return f"One of the {_COUNT_WORDS[low]} {what} dinners you asked for"


def reason(recipe: Recipe, *, day: date, wish: str = "", count: Mapping | None = None, limit: int = 0,
           likes: Sequence[str] = (), source: str = "", appliances: Sequence[str] = ()) -> str:
    """Why this dinner is on this day, written from facts only.

    The first fact is the wish, count or limit that put the recipe there when
    there was one; then the cooking time and a special appliance it uses.
    """
    weekday = WEEKDAYS[day.weekday()]
    facts: list[str] = []
    if wish:
        facts.append(f"{wish[:1].upper()}{wish[1:]}, as asked for {weekday}")
    if count:
        facts.append(_count_reason(count))
    if limit and not wish and not count:
        if limit <= 30:
            facts.append(f"A quick {'weekend' if day.weekday() >= 5 else 'weekday'} dinner")
        else:
            facts.append(f"Ready within your {limit} minutes")
    if source == "budget":
        facts.append("Fits your budget after a swap" if not facts else "fits your budget after a swap")
    elif source == "swap" and not facts:
        facts.append("A different dinner, as you asked")
    if len(facts) < 2:
        liked = next((x for x in likes if x not in _EFFORT_MINUTES and matches(recipe, x)), "")
        if liked:
            facts.append(f"You like {liked}" if not facts else f"you like {liked}")
    if not facts:
        kind = recipe.dish or (recipe.protein if recipe.protein not in ("other", "") else "dinner")
        facts.append(f"{recipe.cuisine} {kind}".strip() if recipe.cuisine else kind.capitalize())
    facts.append(f"{recipe.minutes} min")
    special = [a for a in uses(recipe, appliances) if a not in _PLAIN_APPLIANCES]
    if special:
        facts.append("uses your " + catalog.label("appliances", special[0]).lower())
    return " · ".join(facts[:4])
