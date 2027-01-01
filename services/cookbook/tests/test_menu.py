"""The menu planner with a fake model: note clean-up, per-day sets, repair, variety, budget, reasons."""
from __future__ import annotations

import asyncio
import json
import unittest
from collections import Counter
from datetime import date, timedelta
from pathlib import Path

from app import analysis, catalog, menu
from app.analysis import matches
from app.llm import LLMError

MEALS = json.loads((Path(__file__).parent / "fixtures" / "meals.json").read_text(encoding="utf-8"))
RECIPES = [r for r in (analysis.build(m) for m in MEALS) if r is not None and analysis.dinner(r)]
ALL_MEATS = list(catalog.MEAT_IDS)
ALL_APPLIANCES = list(catalog.APPLIANCE_IDS)
POOL = [r for r in RECIPES if analysis.fits(r, allergies=[], meats=ALL_MEATS, appliances=ALL_APPLIANCES)]
COSTS = {r.id: 5.0 + int(r.id) % 10 for r in POOL}
MONDAY = date(2026, 12, 14)
WEEK = [MONDAY + timedelta(days=i) for i in range(7)]
WORKDAYS = WEEK[:5]
FRIDAY = WEEK[4].isoformat()


def plan(understood=None, dates=WORKDAYS, pool=POOL, **kw):
    kw.setdefault("people", 4)
    kw.setdefault("budget", 75.0)
    kw.setdefault("appliances", ALL_APPLIANCES)
    kw.setdefault("costs", COSTS)
    kw.setdefault("seed", 7)
    return menu.make_plan(pool, dates, understood, **kw)


def wishes(**kw):
    return {**menu.empty_understood(), **kw}


def titles(p, numbers):
    return [p.cand(n).recipe.title for n in numbers]


class FakeModel:
    """Answers from functions of the schema; records every call."""

    def __init__(self, week=None, day=None):
        self.week, self.day = week, day
        self.week_calls, self.day_calls = [], []

    async def pick_week(self, prompt, schema, days):
        self.week_calls.append((prompt, schema))
        return self.week(schema)

    async def pick_day(self, prompt, schema):
        self.day_calls.append((prompt, schema))
        return self.day(schema)


def first_of_each(schema):
    return {key: spec["enum"][0] for key, spec in schema["properties"].items()}


def first_option(schema):
    return {"recipe_id": schema["properties"]["recipe_id"]["enum"][0]}


def unreachable(_schema):
    raise LLMError("Ollama is not reachable at http://ollama:11434")


def gibberish(_schema):
    raise LLMError("the model did not return valid JSON", invalid=True)


def run(coro):
    return asyncio.run(coro)


def assert_valid(test, p, picks):
    test.assertEqual(sorted(picks), [d.isoformat() for d in p.dates])
    test.assertEqual(len(set(picks.values())), len(picks), "a recipe is used twice")
    for iso, n in picks.items():
        test.assertIn(n, p.allowed[iso])


class Understand(unittest.TestCase):
    def test_cleaning(self):
        raw = {
            "exclude": [" Mushrooms ", "", "mushrooms", "None"],
            "counts": [{"what": "Soup", "min": 1, "max": 1}, {"what": "pasta", "min": 0, "max": 0}],
            "day_wishes": [{"weekday": "Friday", "wish": "Italian ", "max_minutes": 0},
                           {"weekday": "Sunday", "wish": "stew", "max_minutes": 0},
                           {"weekday": "Monday", "wish": "", "max_minutes": 0},
                           {"weekday": "Someday", "wish": "x", "max_minutes": 0}],
            "max_minutes_weekdays": 30, "max_minutes_weekend": 3,
            "likes": ["Wraps", "wraps", ""],
        }
        got, warnings = menu.understand(raw, WORKDAYS, "no mushrooms, one soup, no pasta")
        self.assertEqual(got["exclude"], ["mushrooms", "pasta"])     # "at most 0" is an exclusion
        self.assertEqual(got["counts"], [{"what": "soup", "min": 1, "max": 1}])
        self.assertEqual([w["weekday"] for w in got["day_wishes"]], ["Friday", "Sunday"])
        self.assertEqual(got["day_wishes"][0]["wish"], "italian")
        self.assertEqual(got["max_minutes_weekdays"], 30)
        self.assertEqual(got["max_minutes_weekend"], 10)             # nobody cooks in 3 minutes
        self.assertEqual(got["likes"], ["wraps"])
        again, _ = menu.understand({**raw, "likes": ["soup", "mushrooms", "wraps"]}, WORKDAYS)
        self.assertEqual(again["likes"], ["wraps"])                  # said once is enough
        self.assertEqual(len(warnings), 1)
        self.assertIn("Sunday is not one of the planned days", warnings[0])

    def test_dutch_words_and_the_paprika_false_friend(self):
        raw = {"exclude": ["vis", "Paprika"], "counts": [{"what": "soep", "min": 1, "max": 1}],
               "day_wishes": [{"weekday": "Friday", "wish": "iets met kip", "max_minutes": 0}], "likes": ["snel"]}
        got, _ = menu.understand(raw, WORKDAYS, "geen vis en geen paprika, een keer soep, vrijdag iets met kip")
        self.assertEqual(got["exclude"], ["fish", "bell pepper"])
        self.assertEqual(got["counts"][0]["what"], "soup")
        self.assertEqual(got["day_wishes"][0]["wish"], "iets met chicken")
        self.assertEqual(got["likes"], ["quick"])
        # In an English note paprika is the spice and stays what it is.
        got, _ = menu.understand({"exclude": ["paprika"]}, WORKDAYS, "no paprika please")
        self.assertEqual(got["exclude"], ["paprika"])

    def test_more_asked_than_days_planned(self):
        got, warnings = menu.understand({"counts": [{"what": "soup", "min": 5, "max": 7}]}, WEEK[:3], "five soups")
        self.assertEqual(got["counts"], [{"what": "soup", "min": 3, "max": 7}])
        self.assertIn("only 3 days are planned", warnings[0])

    def test_garbage_in(self):
        for raw in (None, [], "x", {"exclude": "mushroom", "counts": [1, None], "day_wishes": {"a": 1},
                                    "max_minutes_weekdays": "soon", "likes": None}):
            got, warnings = menu.understand(raw, WORKDAYS)
            self.assertEqual(got, menu.empty_understood())
            self.assertEqual(warnings, [])


class PerDaySets(unittest.TestCase):
    def test_no_wishes(self):
        p = plan()
        self.assertEqual([c.n for c in p.candidates], list(range(1, len(p.candidates) + 1)))
        self.assertTrue(all(c.recipe.tier == "main" for c in p.candidates))   # light meals only on request
        self.assertEqual(p.warnings, [])
        for d in WORKDAYS:
            self.assertEqual(len(p.allowed[d.isoformat()]), len(p.candidates))

    def test_exclusion(self):
        p = plan(wishes(exclude=["mushroom", "pork"]))
        self.assertTrue(p.candidates)
        for c in p.candidates:
            self.assertFalse(matches(c.recipe, "mushroom"), c.recipe.title)
            self.assertFalse(matches(c.recipe, "pork"), c.recipe.title)

    def test_weekday_time_limit(self):
        p = plan(wishes(max_minutes_weekdays=30), dates=WEEK)
        for d in WEEK:
            iso = d.isoformat()
            slowest = max(p.cand(n).recipe.minutes for n in p.allowed[iso])
            if d.weekday() < 5:
                self.assertLessEqual(slowest, 30)
                self.assertEqual(p.limits[iso], 30)
            else:
                self.assertGreater(slowest, 30)
                self.assertNotIn(iso, p.limits)

    def test_a_limit_that_leaves_nothing_is_dropped_with_a_warning(self):
        p = plan(wishes(max_minutes_weekdays=10))
        self.assertEqual(p.limits, {})
        self.assertTrue(any("time limit was dropped" in w for w in p.warnings))

    def test_weekday_wish(self):
        p = plan(wishes(day_wishes=[{"weekday": "Friday", "wish": "italian", "max_minutes": 0}]))
        friday = [p.cand(n).recipe for n in p.allowed[FRIDAY]]
        self.assertGreaterEqual(len(friday), 2)
        self.assertTrue(all(r.cuisine == "Italian" for r in friday))
        self.assertEqual(p.wishes, {FRIDAY: "italian"})
        chatty = plan(wishes(day_wishes=[{"weekday": "Friday", "wish": "something with chicken", "max_minutes": 0}]))
        self.assertEqual(chatty.wishes, {FRIDAY: "chicken"})
        self.assertTrue(p.reason(FRIDAY, p.allowed[FRIDAY][0]).startswith("Italian, as asked for Friday · "))
        self.assertIn("only ids", menu.week_prompt(p))

    def test_a_wish_beats_the_time_limit(self):
        p = plan(wishes(max_minutes_weekdays=20, day_wishes=[{"weekday": "Friday", "wish": "curry", "max_minutes": 0}]))
        self.assertTrue(all(p.cand(n).recipe.dish == "curry" for n in p.allowed[FRIDAY]))
        self.assertNotIn(FRIDAY, p.limits)
        self.assertTrue(any("gave way to the wish on Friday" in w for w in p.warnings))

    def test_a_wish_nobody_can_check_goes_to_the_model_as_text(self):
        p = plan(wishes(day_wishes=[{"weekday": "Friday", "wish": "something festive", "max_minutes": 0}]))
        self.assertEqual(p.soft, {FRIDAY: "something festive"})
        self.assertEqual(p.wishes, {})
        self.assertTrue(any("festive" in w for w in p.warnings))
        self.assertIn('wish: "something festive"', menu.week_prompt(p))

    def test_quick_on_a_day_is_a_time_limit(self):
        p = plan(wishes(day_wishes=[{"weekday": "Friday", "wish": "something quick", "max_minutes": 0}]))
        self.assertEqual(p.limits, {FRIDAY: 30})
        self.assertEqual(p.reason(FRIDAY, p.allowed[FRIDAY][0]).split(" · ")[0], "A quick weekday dinner")

    def test_exactly_one_soup_is_reserved_for_one_day(self):
        count = {"what": "soup", "min": 1, "max": 1}
        p = plan(wishes(counts=[count]))
        self.assertEqual(len(p.pinned), 1)
        soup_day = next(iter(p.pinned))
        for d in WORKDAYS:
            iso = d.isoformat()
            dishes = {p.cand(n).recipe.dish for n in p.allowed[iso]}
            if iso == soup_day:
                self.assertEqual(dishes, {"soup"})
            else:
                self.assertNotIn("soup", dishes)
        self.assertEqual(p.reason(soup_day, p.allowed[soup_day][0]).split(" · ")[0], "Your one soup this week")
        self.assertIn("- soup: exactly 1 dinner(s) this week", menu.week_prompt(p))

    def test_a_count_nothing_matches_is_reported(self):
        p = plan(wishes(counts=[{"what": "kangaroo", "min": 1, "max": 1}]))
        self.assertEqual(p.pinned, {})
        self.assertTrue(any("kangaroo" in w for w in p.warnings))

    def test_shortlist_keeps_what_the_constraints_need(self):
        und = wishes(counts=[{"what": "soup", "min": 1, "max": 1}],
                     day_wishes=[{"weekday": "Friday", "wish": "italian", "max_minutes": 0}])
        p = plan(und, size=12)
        self.assertLessEqual(len(p.candidates), 14)
        for d in WORKDAYS:
            self.assertGreaterEqual(len(p.allowed[d.isoformat()]), 2)
        self.assertTrue(all(p.cand(n).recipe.cuisine == "Italian" for n in p.allowed[FRIDAY]))
        self.assertEqual(titles(plan(und, size=12), range(1, len(p.candidates) + 1)),
                         titles(p, range(1, len(p.candidates) + 1)))   # same seed, same list

    def test_a_big_set_is_not_starved_by_a_smaller_one_inside_it(self):
        chicken = [r for r in POOL if r.protein == "chicken"]
        self.assertGreaterEqual(len(chicken), 4)
        allowed = {"fri": chicken, "sat": POOL, "sun": POOL}
        chosen = menu._shortlist(allowed, 8, lambda r: 0.0, [])
        self.assertEqual(len(chosen), 8)
        self.assertEqual(sum(1 for r in chosen.values() if r.protein == "chicken"), 3)   # one day of three
        p = plan(wishes(day_wishes=[{"weekday": "Friday", "wish": "chicken", "max_minutes": 0}]), dates=WEEK[4:], size=8)
        saturday = {p.cand(n).recipe.protein for n in p.allowed[WEEK[5].isoformat()]}
        self.assertGreaterEqual(len(saturday - {"chicken"}), 2)

    def test_recently_eaten_recipes_wait(self):
        recent = {r.id for r in POOL if r.tier == "main"}
        recent = set(sorted(recent)[:6])
        p = plan(recent=recent)
        self.assertFalse(recent.intersection(c.recipe.id for c in p.candidates))

    def test_swap_plan_respects_the_rest_of_the_week(self):
        soup = next(r for r in POOL if r.dish == "soup")
        others = [r for r in POOL if r.dish != "soup" and r.tier == "main"][:3]
        fixed = {WEEK[i].isoformat(): r for i, r in enumerate([soup, *others])}
        taken = {r.id for r in fixed.values()} | {POOL[-1].id}
        p = plan(wishes(counts=[{"what": "soup", "min": 1, "max": 1}]), dates=[WEEK[4]], fixed=fixed, taken=taken,
                 size=menu.SWAP_SHORTLIST)
        self.assertFalse(taken.intersection(c.recipe.id for c in p.candidates))
        self.assertFalse(any(p.cand(n).recipe.dish == "soup" for n in p.allowed[FRIDAY]))   # the week has its soup
        self.assertEqual(p.pinned, {})
        # Without a soup elsewhere, the swapped day must bring it.
        p = plan(wishes(counts=[{"what": "soup", "min": 1, "max": 1}]), dates=[WEEK[4]],
                 fixed={WEEK[i].isoformat(): r for i, r in enumerate(others)}, size=menu.SWAP_SHORTLIST)
        self.assertEqual({p.cand(n).recipe.dish for n in p.allowed[FRIDAY]}, {"soup"})

    def test_max_cost(self):
        p = plan(dates=[WEEK[4]], max_cost=8.0, size=menu.SWAP_SHORTLIST)
        self.assertTrue(all(COSTS[p.cand(n).recipe.id] <= 8.0 for n in p.allowed[FRIDAY]))


class PromptAndSchema(unittest.TestCase):
    def test_schema_is_the_per_day_sets(self):
        p = plan(wishes(max_minutes_weekdays=30), dates=WEEK)
        schema = menu.week_schema(p)
        self.assertEqual(list(schema["properties"]),
                         ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"])
        self.assertEqual(schema["required"], list(schema["properties"]))
        for d in WEEK:
            self.assertEqual(schema["properties"][menu.WEEKDAYS[d.weekday()].lower()]["enum"], p.allowed[d.isoformat()])

    def test_prompt_lists_every_candidate_once(self):
        p = plan()
        prompt = menu.week_prompt(p)
        for c in p.candidates:
            self.assertEqual(prompt.count(f"\n{c.n} | "), 1)
        self.assertIn("WEEKLY BUDGET: 75 euro for 5 dinners (about 15 euro per dinner).", prompt)
        self.assertIn("- 2026-12-14 (Monday)", prompt)
        self.assertIn('{"monday": <id>, "tuesday": <id>', prompt)

    def test_the_list_shrinks_until_the_prompt_fits(self):
        sizes = []

        def build(size):
            sizes.append(size)
            return plan(size=size)

        menu.plan_for_model(build, lambda prompt, tokens: len(sizes) >= 3, size=60)
        self.assertEqual(sizes, [60, 50, 40])
        sizes.clear()
        menu.plan_for_model(build, lambda prompt, tokens: False, size=60)
        self.assertEqual(sizes[-1], 20)   # never below a usable list


class Choosing(unittest.TestCase):
    def test_the_model_picks_inside_the_sets(self):
        p = plan(wishes(day_wishes=[{"weekday": "Friday", "wish": "italian", "max_minutes": 0}]))
        model = FakeModel(week=lambda s: {k: v["enum"][i % len(v["enum"])] for i, (k, v) in
                                           enumerate(s["properties"].items())})
        picks = run(menu.choose(p, model))
        self.assertEqual(len(model.week_calls), 1)
        for iso, n in picks.items():
            self.assertIn(n, p.allowed[iso])

    def test_one_retry_after_an_unusable_answer(self):
        p = plan()
        answers = iter([gibberish, first_of_each])
        model = FakeModel(week=lambda s: next(answers)(s))
        run(menu.choose(p, model))
        self.assertEqual(len(model.week_calls), 2)
        model = FakeModel(week=gibberish)
        with self.assertRaises(LLMError):
            run(menu.choose(p, model))
        self.assertEqual(len(model.week_calls), 2)

    def test_no_retry_when_the_model_is_down(self):
        model = FakeModel(week=unreachable)
        with self.assertRaises(LLMError):
            run(menu.choose(plan(), model))
        self.assertEqual(len(model.week_calls), 1)

    def test_an_id_outside_the_list_is_an_unusable_answer(self):
        for bad in (lambda s: {k: 999 for k in s["properties"]}, lambda s: {}, lambda s: {k: "1" for k in s["properties"]},
                    lambda s: [1, 2, 3]):
            model = FakeModel(week=bad)
            with self.assertRaises(LLMError) as caught:
                run(menu.choose(plan(), model))
            self.assertTrue(caught.exception.invalid)
            self.assertEqual(len(model.week_calls), 2)


class Checking(unittest.TestCase):
    def test_duplicates_are_repaired_by_the_model(self):
        p = plan()
        model = FakeModel(week=first_of_each, day=first_option)
        picks = run(menu.choose(p, model))
        self.assertEqual(len(set(picks.values())), 1)            # the fake picked one recipe five times
        fixed, sources, warnings = run(menu.check(p, picks, model))
        assert_valid(self, p, fixed)
        self.assertEqual(len(model.day_calls), menu.MAX_REPAIR_CALLS)   # four repairs needed, three by the model
        self.assertEqual(sorted(sources.values()).count("rules"), 1)
        self.assertEqual(warnings, [])
        prompt, schema = model.day_calls[0]
        self.assertIn("This recipe was already used earlier in the week.", prompt)
        self.assertNotIn(picks[WORKDAYS[0].isoformat()], schema["properties"]["recipe_id"]["enum"])

    def test_repairs_fall_back_to_rules_when_the_model_fails(self):
        p = plan()
        picks = {d.isoformat(): p.allowed[d.isoformat()][0] for d in WORKDAYS}
        for day in (unreachable, gibberish, lambda s: {"recipe_id": -1}):
            model = FakeModel(day=day)
            fixed, sources, _ = run(menu.check(p, picks, model))
            assert_valid(self, p, fixed)
            self.assertEqual(len(model.day_calls), 1)            # the first failure ends the model's part
            self.assertEqual(sorted(sources.values()).count("rules"), 4)

    def test_without_a_model_rules_settle_everything(self):
        p = plan()
        picks = {d.isoformat(): p.allowed[d.isoformat()][0] for d in WORKDAYS}
        fixed, sources, _ = run(menu.check(p, picks, None, source="rules"))
        assert_valid(self, p, fixed)
        self.assertEqual(set(sources.values()), {"rules"})

    def test_a_count_above_its_maximum_is_repaired(self):
        count = {"what": "pasta", "min": 0, "max": 1}
        p = plan(wishes(counts=[count]))
        pasta = [c.n for c in p.candidates if matches(c.recipe, "pasta")]
        other = [c.n for c in p.candidates if not matches(c.recipe, "pasta")]
        self.assertGreaterEqual(len(pasta), 2)
        isos = [d.isoformat() for d in WORKDAYS]
        picks = dict(zip(isos, [pasta[0], pasta[1], *other[:3]]))
        model = FakeModel(day=first_option)
        fixed, _, _ = run(menu.check(p, picks, model))
        assert_valid(self, p, fixed)
        self.assertEqual(sum(1 for n in fixed.values() if matches(p.cand(n).recipe, "pasta")), 1)
        prompt, schema = model.day_calls[0]
        self.assertIn("The week already has enough pasta", prompt)
        # The repair's choices cannot break the count again.
        self.assertFalse(set(schema["properties"]["recipe_id"]["enum"]) & set(pasta))

    def test_variety_pass(self):
        p = plan()
        by_protein = {}
        for c in p.candidates:
            by_protein.setdefault(c.recipe.protein, []).append(c.n)
        a, b = [ns for ns in by_protein.values() if len(ns) >= 2][:2]
        isos = [d.isoformat() for d in WORKDAYS[:4]]
        picks = dict(zip(isos, [a[0], a[1], b[0], b[1]]))        # AABB: two clashes
        varied = menu.vary(p, picks)
        self.assertEqual(sorted(varied.values()), sorted(picks.values()))
        proteins = [p.cand(varied[iso]).recipe.protein for iso in isos]
        self.assertTrue(all(x != y for x, y in zip(proteins, proteins[1:])), proteins)

    def test_three_days_of_chicken_are_broken_up(self):
        p = plan(dates=WEEK[4:])
        chicken = [c.n for c in p.candidates if c.recipe.protein == "chicken"][:3]
        isos = [d.isoformat() for d in WEEK[4:]]
        fixed, sources, _ = run(menu.check(p, dict(zip(isos, chicken)), None, source="model"))
        assert_valid(self, p, fixed)
        proteins = [p.cand(fixed[iso]).recipe.protein for iso in isos]
        self.assertEqual((proteins[0], proteins[2]), ("chicken", "chicken"))
        self.assertNotEqual(proteins[1], "chicken")
        self.assertEqual(sources[fixed[isos[1]]], "rules")

    def test_a_wished_day_keeps_its_dinner_when_proteins_clash(self):
        p = plan(wishes(day_wishes=[{"weekday": "Saturday", "wish": "chicken", "max_minutes": 0}]), dates=WEEK[4:])
        saturday = WEEK[5].isoformat()
        chicken = [c.n for c in p.candidates if c.recipe.protein == "chicken"]
        picks = {WEEK[4].isoformat(): next(n for n in chicken if n != p.allowed[saturday][0]),
                 saturday: p.allowed[saturday][0], WEEK[6].isoformat(): next(
                     c.n for c in p.candidates if c.recipe.protein == "pork")}
        fixed, _, _ = run(menu.check(p, picks, None))
        self.assertEqual(fixed[saturday], picks[saturday])
        self.assertNotEqual(p.cand(fixed[WEEK[4].isoformat()]).recipe.protein, "chicken")

    def test_variety_pass_respects_the_sets(self):
        p = plan(wishes(day_wishes=[{"weekday": "Friday", "wish": "italian", "max_minutes": 0}]))
        picks = menu.rules_pick(p)
        assert_valid(self, p, menu.vary(p, picks))


class Cuisines(unittest.TestCase):
    def crowded(self, p):
        """Picks for the first days that all share the best-stocked cuisine."""
        by_cuisine: dict[str, list[int]] = {}
        for c in p.candidates:
            by_cuisine.setdefault(c.recipe.cuisine, []).append(c.n)
        cuisine, numbers = max(by_cuisine.items(), key=lambda kv: len(kv[1]))
        self.assertGreaterEqual(len(numbers), 3, "the fixture needs three dinners of one cuisine")
        days = [d.isoformat() for d in p.dates]
        picks = dict(zip(days, numbers[:3]))
        others = [c.n for c in p.candidates if c.recipe.cuisine != cuisine]
        picks.update(zip(days[3:], others))
        return cuisine, picks

    def count(self, p, picks, cuisine):
        return sum(p.cand(n).recipe.cuisine == cuisine for n in picks.values())

    def test_a_third_dinner_of_one_cuisine_is_replaced(self):
        p = plan()
        for iso in p.allowed:
            p.allowed[iso] = [c.n for c in p.candidates]
        cuisine, picks = self.crowded(p)
        self.assertEqual(self.count(p, picks, cuisine), 3)
        sources: dict[int, str] = {}
        mixed = menu.mix_cuisines(p, picks, sources)
        assert_valid(self, p, mixed)
        self.assertEqual(self.count(p, mixed, cuisine), menu.MAX_SAME_CUISINE)
        self.assertEqual(list(sources.values()), ["rules"])
        # The latest of the three gave way; the first two stayed.
        days = sorted(picks)
        self.assertEqual([mixed[d] for d in days[:2]], [picks[d] for d in days[:2]])

    def test_days_a_wish_put_there_stay(self):
        p = plan()
        for iso in p.allowed:
            p.allowed[iso] = [c.n for c in p.candidates]
        cuisine, picks = self.crowded(p)
        for iso in sorted(picks)[:3]:
            p.wishes[iso] = cuisine.lower()
        self.assertEqual(menu.mix_cuisines(p, picks, {}), picks)

    def test_a_varied_week_is_left_alone(self):
        p = plan()
        picks = menu.rules_pick(p)
        if max(Counter(p.cand(n).recipe.cuisine for n in picks.values()).values()) <= menu.MAX_SAME_CUISINE:
            self.assertEqual(menu.mix_cuisines(p, picks, {}), picks)


class Rules(unittest.TestCase):
    def test_rules_pick_is_valid_and_repeatable(self):
        und = wishes(counts=[{"what": "soup", "min": 1, "max": 1}], max_minutes_weekdays=45,
                     day_wishes=[{"weekday": "Friday", "wish": "italian", "max_minutes": 0}])
        p = plan(und, dates=WEEK)
        picks = menu.rules_pick(p)
        assert_valid(self, p, picks)
        self.assertEqual(picks, menu.rules_pick(plan(und, dates=WEEK)))
        recipes = p.recipes(picks)
        self.assertEqual(sum(1 for r in recipes if r.dish == "soup"), 1)
        self.assertEqual(p.cand(picks[FRIDAY]).recipe.cuisine, "Italian")
        self.assertGreaterEqual(len({r.protein for r in recipes}), 4)

    def test_a_tiny_pool_still_fills_the_week(self):
        p = plan(pool=POOL[:3])
        picks = menu.rules_pick(p)
        self.assertEqual(len(picks), 5)
        fixed, _, warnings = run(menu.check(p, picks, None, source="rules"))
        self.assertEqual(len(fixed), 5)
        self.assertTrue(any("Too few recipes" in w for w in warnings))


class Budget(unittest.TestCase):
    def total(self, recipes):
        return sum(COSTS[r.id] for r in recipes) * 1.5

    def test_over_budget_weeks_get_cheaper(self):
        p = plan(budget=45.0)
        dear = sorted(p.candidates, key=lambda c: -COSTS[c.recipe.id])[:5]
        picks = dict(zip([d.isoformat() for d in WORKDAYS], [c.n for c in dear]))
        before = self.total(p.recipes(picks))
        self.assertGreater(before, 45.0)
        fixed, swapped, total = menu.fit_budget(p, picks, self.total)
        assert_valid(self, p, fixed)
        self.assertLess(total, before)
        self.assertAlmostEqual(total, self.total(p.recipes(fixed)))
        self.assertTrue(swapped)
        self.assertTrue(swapped <= set(fixed.values()) | {c.n for c in p.candidates})
        self.assertLessEqual(len(swapped), menu.BUDGET_ROUNDS)

    def test_within_budget_nothing_changes(self):
        p = plan(budget=500.0)
        picks = menu.rules_pick(p)
        fixed, swapped, total = menu.fit_budget(p, picks, self.total)
        self.assertEqual(fixed, picks)
        self.assertEqual(swapped, set())
        self.assertLessEqual(total, 500.0)

    def test_the_cheapest_week_is_kept_when_the_budget_cannot_be_met(self):
        p = plan(budget=10.0)
        fixed, _, total = menu.fit_budget(p, menu.rules_pick(p), self.total)
        assert_valid(self, p, fixed)
        self.assertGreater(total, 10.0)

    def test_wishes_survive_the_budget(self):
        und = wishes(counts=[{"what": "soup", "min": 1, "max": 1}],
                     day_wishes=[{"weekday": "Friday", "wish": "italian", "max_minutes": 0}])
        p = plan(und, budget=30.0)
        fixed, _, _ = menu.fit_budget(p, menu.rules_pick(p), self.total)
        assert_valid(self, p, fixed)
        self.assertEqual(sum(1 for r in p.recipes(fixed) if r.dish == "soup"), 1)
        self.assertEqual(p.cand(fixed[FRIDAY]).recipe.cuisine, "Italian")

    def test_no_prices_no_change(self):
        p = plan(budget=10.0)
        picks = menu.rules_pick(p)
        self.assertEqual(menu.fit_budget(p, picks, lambda recipes: None), (picks, set(), None))


class Reasons(unittest.TestCase):
    def setUp(self):
        self.by_title = {r.title: r for r in RECIPES}

    def test_facts_only(self):
        tacos = self.by_title["Crock Pot Chicken Baked Tacos"]
        text = menu.reason(tacos, day=WEEK[5], appliances=ALL_APPLIANCES)
        self.assertEqual(text, f"Mexican tacos · {tacos.minutes} min · uses your slow cooker")
        self.assertNotIn("slow cooker", menu.reason(tacos, day=WEEK[5], appliances=["oven", "hob"]))

    def test_the_cause_comes_first(self):
        carbonara = self.by_title["Spaghetti alla Carbonara"]
        self.assertEqual(menu.reason(carbonara, day=WEEK[4], wish="italian", limit=30),
                         f"Italian, as asked for Friday · {carbonara.minutes} min")
        self.assertEqual(menu.reason(carbonara, day=WEEK[0], limit=30).split(" · ")[0], "A quick weekday dinner")
        self.assertEqual(menu.reason(carbonara, day=WEEK[6], limit=30).split(" · ")[0], "A quick weekend dinner")
        self.assertEqual(menu.reason(carbonara, day=WEEK[0], limit=45).split(" · ")[0], "Ready within your 45 minutes")
        self.assertEqual(menu.reason(carbonara, day=WEEK[0], count={"what": "pasta", "min": 2, "max": 7}).split(" · ")[0],
                         "One of the two pasta dinners you asked for")
        self.assertEqual(menu.reason(carbonara, day=WEEK[0], source="budget").split(" · ")[0],
                         "Fits your budget after a swap")
        self.assertEqual(menu.reason(carbonara, day=WEEK[0], source="swap").split(" · ")[0],
                         "A different dinner, as you asked")
        self.assertEqual(menu.reason(carbonara, day=WEEK[0], likes=["quick", "pasta"]).split(" · ")[0], "You like pasta")
        self.assertEqual(menu.reason(carbonara, day=WEEK[4], wish="italian", source="budget").split(" · ")[:2],
                         ["Italian, as asked for Friday", "fits your budget after a swap"])


if __name__ == "__main__":
    unittest.main()
