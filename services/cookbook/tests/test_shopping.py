"""Shopping list aggregation, totals and recipe costs against a stub price index."""
from __future__ import annotations

import math
import os
import tempfile
import unittest

os.environ.setdefault("COOKBOOK_DB_URL", f"sqlite:///{tempfile.gettempdir()}/cookbook-test-{os.getpid()}.sqlite")

from app import analysis, shopping  # noqa: E402 - the database URL must be set first
from app.ingredients import Term, lookup  # noqa: E402
from app.prices import Estimate  # noqa: E402

STORES = ("ah", "jumbo")


class StubIndex:
    """Sells everything in packs of 500 g, 500 ml or one piece: 2.00 at AH, 2.20 at Jumbo."""

    def __init__(self, missing=(), missing_at_jumbo=()):
        self.missing, self.missing_at_jumbo = set(missing), set(missing_at_jumbo)
        self.calls = 0

    def estimate(self, store, term, amount, unit, *, alt_terms=(), prefer=None, piece_g=None):
        self.calls += 1
        if term in self.missing or (store == "jumbo" and term in self.missing_at_jumbo):
            return Estimate(notes=["No matching product was found."])
        price = 2.0 if store == "ah" else 2.2
        key = f"{store}/{term}"
        alternatives = [{"key": key, "product": f"{store} {term}", "size": "500 g", "price": price},
                        {"key": key + "-bio", "product": f"{store} bio {term}", "size": "500 g", "price": 9.0}]
        if prefer:
            return Estimate(status="exact", product=f"chosen {prefer}", key=prefer, size="500 g", price=9.0, packs=1,
                            pay=9.0, used=9.0, chosen=True, alternatives=alternatives)
        if amount is None:
            return Estimate(status="approximate", product=f"{store} {term}", key=key, price=price, packs=1, pay=price,
                            used=price, notes=["No amount was given; one pack is assumed."], alternatives=alternatives)
        size = 1 if unit == "piece" else 500
        packs = math.ceil(amount / size)
        pay = round(packs * price, 2)
        return Estimate(status="exact", product=f"{store} {term}", key=key, size=f"{size} {unit}", price=price,
                        packs=packs, pay=pay, used=round(pay * amount / (packs * size), 2), alternatives=alternatives)


def recipe(meal_id: str, title: str, *pairs: tuple[str, str]):
    raw = {"idMeal": meal_id, "strMeal": title, "strCategory": "Chicken", "strArea": "British",
           "strInstructions": "Fry everything in a pan for 20 minutes. Serves 4."}
    for i, (name, measure) in enumerate(pairs, 1):
        raw[f"strIngredient{i}"], raw[f"strMeasure{i}"] = name, measure
    built = analysis.build(raw)
    assert built is not None
    return built


RICE = recipe("1", "Chicken rice", ("Chicken Breast", "500g"), ("Rice", "300g"), ("Onion", "1"),
              ("Olive Oil", "2 tbsp"), ("Salt", "To taste"), ("Water", "500ml"))
SOUP = recipe("2", "Chicken soup", ("chicken breasts", "250g"), ("Onions", "2"), ("onion", "100g"),
              ("Chicken Stock", "1 litre"), ("Unobtainium", "100g"), ("Parsley", "Garnish"))


def meals(*recipes, people=None):
    return [(r, (people or r.servings) / r.servings) for r in recipes]


def by_name(rows):
    return {(row.name if hasattr(row, "name") else row["name"]): row for row in rows}


class Collect(unittest.TestCase):
    def test_lines_merge_by_dutch_term(self):
        lines, unknown = shopping.collect(meals(RICE, SOUP))
        rows = by_name(lines)
        chicken = rows["Chicken breast"]
        self.assertEqual((chicken.amount, chicken.unit), (750.0, "g"))
        self.assertEqual(chicken.term, lookup("chicken breast").nl)
        self.assertEqual(chicken.used_in, ["Chicken rice", "Chicken soup"])
        self.assertEqual(unknown, ["Unobtainium"])
        self.assertEqual(len([l for l in lines if l.term == chicken.term]), 1)

    def test_scaled_to_the_household(self):
        half = by_name(shopping.collect(meals(RICE, people=RICE.servings / 2))[0])
        self.assertEqual(half["Chicken breast"].amount, 250.0)
        self.assertEqual(half["Rice"].amount, 150.0)
        self.assertEqual(half["Onion"].amount, 0.5)
        self.assertEqual(shopping.amount_label(0.5, "piece"), "1")     # nobody buys half an onion

    def test_pieces_and_grams_of_one_thing_become_grams(self):
        each = lookup("onion").piece_g
        self.assertTrue(each)
        onion = by_name(shopping.collect(meals(RICE, SOUP))[0])["Onion"]
        self.assertEqual((onion.amount, onion.unit), (3 * each + 100.0, "g"))
        self.assertIn(f"1 piece ≈ {round(each)} g assumed", onion.notes)

    def test_pantry_water_and_garnish(self):
        lines, _ = shopping.collect(meals(RICE, SOUP))
        rows = by_name(lines)
        self.assertNotIn("Water", rows)                                 # nothing to buy
        self.assertTrue(rows["Olive oil"].pantry)
        self.assertTrue(rows["Salt"].pantry)
        self.assertEqual((rows["Salt"].amount, rows["Salt"].unit), (None, ""))
        self.assertFalse(lookup("parsley").pantry)
        self.assertTrue(rows["Parsley"].pantry)                         # only ever "garnish": not a shopping decision
        flags = [l.pantry for l in lines]
        self.assertEqual(flags, sorted(flags))                          # shop items first, staples last

    def test_stock_is_bought_as_cubes(self):
        stock = by_name(shopping.collect(meals(SOUP))[0])["Chicken stock"]
        self.assertEqual((stock.amount, stock.unit), (2.0, "piece"))
        self.assertEqual(stock.piece_g, 10)
        self.assertIn("One stock cube per 500 ml", stock.notes)

    def test_unknown_names_stay_on_the_list(self):
        line = by_name(shopping.collect(meals(SOUP))[0])["Unobtainium"]
        self.assertEqual((line.term, line.amount, line.unit, line.source), ("", 100.0, "g", ""))
        learned = {"unobtainium": Term(nl="onbekendium", source="model")}
        lines, unknown = shopping.collect(meals(SOUP), learned)
        line = by_name(lines)["Unobtainium"]
        self.assertEqual((line.term, line.source), ("onbekendium", "model"))
        self.assertEqual(unknown, [])
        # Asked before without a usable answer: on the list, and not asked again.
        lines, unknown = shopping.collect(meals(SOUP), {"unobtainium": Term(source="asked")})
        self.assertEqual(by_name(lines)["Unobtainium"].term, "")
        self.assertEqual(unknown, [])

    def test_amount_labels(self):
        label = shopping.amount_label
        self.assertEqual(label(600, "g"), "600 g")
        self.assertEqual(label(453, "g"), "455 g")
        self.assertEqual(label(1200, "g"), "1.2 kg")
        self.assertEqual(label(2000, "ml"), "2 l")
        self.assertEqual(label(400, "ml"), "400 ml")
        self.assertEqual(label(7, "g"), "7 g")
        self.assertEqual(label(3, "piece"), "3")
        self.assertEqual(label(2.25, "piece"), "3")
        self.assertEqual(label(None, ""), "")


class Pricing(unittest.TestCase):
    def setUp(self):
        self.index = StubIndex()
        self.pricer = shopping.Pricer(self.index, STORES)
        self.lines, _ = shopping.collect(meals(RICE, SOUP))

    def test_items(self):
        rows = by_name(self.pricer.items(self.lines))
        chicken = rows["Chicken breast"]
        self.assertEqual(chicken["amount_label"], "750 g")
        self.assertFalse(chicken["have"])
        self.assertEqual(chicken["stores"]["ah"]["packs"], 2)
        self.assertEqual(chicken["stores"]["ah"]["pay"], 4.0)
        self.assertEqual(chicken["stores"]["ah"]["used"], 3.0)
        self.assertEqual(chicken["stores"]["jumbo"]["pay"], 4.4)
        self.assertEqual(len(chicken["stores"]["ah"]["alternatives"]), 2)
        self.assertTrue(rows["Olive oil"]["have"])                       # pantry staples start ticked
        unknown = rows["Unobtainium"]["stores"]["ah"]
        self.assertEqual((unknown["status"], unknown["pay"], unknown["alternatives"]), ("none", 0.0, []))
        self.assertIn("No Dutch name is known for this ingredient.", unknown["notes"])

    def test_totals_leave_out_what_is_in_the_house(self):
        items = self.pricer.items(self.lines)
        totals = {t["store"]: t for t in shopping.totals(items, STORES)}
        to_buy = [i for i in items if not i["have"]]
        self.assertEqual(sorted(i["name"] for i in to_buy), ["Chicken breast", "Onion", "Rice", "Unobtainium"])
        self.assertEqual(totals["ah"]["pay"], 2 * 2.0 + 2.0 + 2.0)      # 750 g, 460 g and 300 g in 500 g packs
        self.assertEqual(totals["ah"]["priced"], 3)
        self.assertEqual(totals["ah"]["unpriced"], 1)
        self.assertEqual(totals["ah"]["name"], "Albert Heijn")
        self.assertLess(totals["ah"]["used"], totals["ah"]["pay"])
        by_name(items)["Rice"]["have"] = True
        self.assertEqual({t["store"]: t for t in shopping.totals(items, STORES)}["ah"]["pay"], 6.0)

    def test_earlier_ticks_are_kept_by_term(self):
        have = {lookup("rice").nl: True, lookup("olive oil").nl: False, "?unobtainium": True}
        rows = by_name(self.pricer.items(self.lines, have))
        self.assertTrue(rows["Rice"]["have"])
        self.assertFalse(rows["Olive oil"]["have"])
        self.assertTrue(rows["Unobtainium"]["have"])
        self.assertFalse(rows["Chicken breast"]["have"])

    def test_budget_is_judged_on_the_cheapest_store(self):
        items = self.pricer.items(self.lines)
        # One of four items without a price: too many gaps for a verdict.
        self.assertIsNone(shopping.budget_verdict(shopping.totals(items, STORES), 75))
        by_name(items)["Unobtainium"]["have"] = True
        totals = shopping.totals(items, STORES)
        self.assertEqual(shopping.budget_verdict(totals, 75),
                         {"amount": 75, "store": "ah", "total": 8.0, "over": 0, "within": True})
        verdict = shopping.budget_verdict(totals, 5.5)
        self.assertEqual((verdict["over"], verdict["within"]), (2.5, False))

    def test_a_store_with_too_many_gaps_does_not_judge_the_budget(self):
        gappy = [{"store": "ah", "pay": 5.0, "used": 4.0, "priced": 3, "unpriced": 2},
                 {"store": "jumbo", "pay": 9.0, "used": 8.0, "priced": 5, "unpriced": 0}]
        self.assertEqual(shopping.judged_total(gappy), ("jumbo", 9.0))
        gappy[1]["priced"], gappy[1]["unpriced"] = 0, 5
        self.assertIsNone(shopping.judged_total(gappy))
        self.assertIsNone(shopping.budget_verdict(gappy, 75))

    def test_the_households_own_product(self):
        term = lookup("rice").nl
        pricer = shopping.Pricer(self.index, STORES, choices={("ah", term): "ah/special-rice"})
        rice = by_name(pricer.items(self.lines))["Rice"]
        self.assertTrue(rice["stores"]["ah"]["chosen"])
        self.assertEqual(rice["stores"]["ah"]["key"], "ah/special-rice")
        self.assertFalse(rice["stores"]["jumbo"]["chosen"])

    def test_a_model_term_is_never_more_than_approximate(self):
        lines, _ = shopping.collect(meals(SOUP), {"unobtainium": Term(nl="onbekendium", source="model")})
        match = by_name(self.pricer.items(lines))["Unobtainium"]["stores"]["ah"]
        self.assertEqual(match["status"], "approximate")
        self.assertIn(shopping.NOTE_MODEL_TERM, match["notes"])

    def test_estimates_are_remembered(self):
        self.pricer.items(self.lines)
        calls = self.index.calls
        self.pricer.items(self.lines)
        self.assertEqual(self.index.calls, calls)
        self.assertEqual(self.pricer.total(meals(RICE)), 6.0)   # three packs at AH
        calls = self.index.calls
        self.assertEqual(self.pricer.total(meals(RICE)), 6.0)
        self.assertEqual(self.index.calls, calls)

    def test_without_prices_the_list_is_still_a_list(self):
        pricer = shopping.Pricer(None, STORES)
        items = pricer.items(self.lines)
        self.assertEqual(len(items), len(self.lines))
        self.assertTrue(all(i["stores"]["ah"]["status"] == "none" for i in items))
        self.assertIn("Prices are not available right now.", items[0]["stores"]["ah"]["notes"])
        self.assertIsNone(pricer.total(meals(RICE)))
        self.assertIsNone(shopping.budget_verdict(shopping.totals(items, STORES), 75))


class RecipeCost(unittest.TestCase):
    def test_what_the_dinner_uses_at_the_cheapest_store(self):
        pricer = shopping.Pricer(StubIndex(), STORES)
        # 500 g chicken (2.00), 300 g rice (1.20) and one onion (2.00); oil, salt and water do not count.
        self.assertEqual(pricer.recipe_cost(RICE, 1.0), 5.2)
        self.assertEqual(pricer.recipe_cost(RICE, 0.5), 2.6)

    def test_too_few_prices_means_no_cost(self):
        chicken, rice = lookup("chicken breast").nl, lookup("rice").nl
        self.assertIsNone(shopping.Pricer(StubIndex(missing=(chicken, rice)), STORES).recipe_cost(RICE, 1.0))
        self.assertIsNone(shopping.Pricer(None, STORES).recipe_cost(RICE, 1.0))
        # A store that misses most of the recipe is not "the cheapest".
        pricer = shopping.Pricer(StubIndex(missing_at_jumbo=(chicken, rice)), STORES)
        self.assertEqual(pricer.recipe_cost(RICE, 1.0), 5.2)

    def test_what_a_store_lacks_counts_at_the_other_stores_price(self):
        chicken = lookup("chicken breast").nl

        class CheapButNoChicken(StubIndex):
            def estimate(self, store, term, amount, unit, **kw):
                est = super().estimate("jumbo" if store == "ah" else "ah", term, amount, unit, **kw)   # Jumbo is the cheap one
                return Estimate() if (store, term) == ("jumbo", chicken) else est

        # Jumbo: rice 1.20 + onion 2.00 + AH's chicken 2.20 = 5.40; AH: 2.20 + 1.32 + 2.20 = 5.72.
        self.assertEqual(shopping.Pricer(CheapButNoChicken(), STORES).recipe_cost(RICE, 1.0), 5.4)

    def test_costs_are_cached_per_household_size(self):
        shopping._COSTS.clear()
        index = StubIndex()
        pricer = shopping.Pricer(index, STORES)
        first = shopping.recipe_costs([RICE, SOUP], 4, pricer)
        calls = index.calls
        self.assertEqual(shopping.recipe_costs([RICE, SOUP], 4, shopping.Pricer(index, STORES)), first)
        self.assertEqual(index.calls, calls)
        self.assertNotEqual(shopping.recipe_costs([RICE], 8, pricer)["1"], first["1"])
        shopping._COSTS.clear()


class Suggestions(unittest.TestCase):
    def test_only_terms_a_store_sells_are_accepted(self):
        index = StubIndex(missing=("komkomter",))
        got = shopping.accept_suggestions(index, ["Cucumber relish", "Mystery", "Blank"],
                                          [{"nl": " Komkommer  Relish ", "pantry": False},
                                           {"nl": "komkomter", "pantry": True}, {"nl": "", "pantry": True}], STORES)
        self.assertEqual(got, {"Cucumber relish": ("komkommer relish", False), "Mystery": ("", False),
                               "Blank": ("", False)})
        self.assertEqual(shopping.accept_suggestions(None, ["x"], [{"nl": "iets"}], STORES), {"x": ("", False)})


if __name__ == "__main__":
    unittest.main()
