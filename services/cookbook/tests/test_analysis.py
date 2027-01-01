"""Derived recipe facts on a fixture of real TheMealDB meals chosen for their traps."""
from __future__ import annotations

import json
import unittest
from pathlib import Path

from app import analysis, catalog

MEALS = json.loads((Path(__file__).parent / "fixtures" / "meals.json").read_text(encoding="utf-8"))
RECIPES = {r.title: r for r in (analysis.build(m) for m in MEALS) if r}
ALL_MEATS = list(catalog.MEAT_IDS)
DEFAULT_KITCHEN = list(catalog.DEFAULT_APPLIANCES)


def recipe(title: str) -> analysis.Recipe:
    return RECIPES[title]


def fits(title: str, *, allergies=(), meats=ALL_MEATS, appliances=DEFAULT_KITCHEN) -> bool:
    return analysis.fits(recipe(title), allergies=allergies, meats=meats, appliances=appliances)


class Build(unittest.TestCase):
    def test_every_fixture_meal_builds(self):
        self.assertEqual(len(RECIPES), len(MEALS))

    def test_unusable_input(self):
        self.assertIsNone(analysis.build({}))
        self.assertIsNone(analysis.build({"idMeal": "1", "strMeal": "Nothing in it"}))
        self.assertIsNone(analysis.build("not a meal"))

    def test_tiers(self):
        self.assertEqual(recipe("Spaghetti alla Carbonara").tier, "main")
        self.assertEqual(recipe("Snert (Dutch Split Pea Soup)").tier, "light")
        self.assertEqual(recipe("Chocolate Gateau").tier, "no")
        self.assertFalse(analysis.dinner(recipe("Chocolate Gateau")))

    def test_dish_types(self):
        expected = {
            "Egg Drop Soup": "soup", "Thai Green Curry": "curry", "Pad Thai": "noodles", "Fish pie": "pie",
            "Spanish Tortilla": "omelette", "Lamb Tagine": "stew", "Kung Pao Chicken": "stir-fry",
            "Salmon Prawn Risotto": "risotto", "Paella": "rice", "Chilli prawn linguine": "pasta",
            # Words that merely look like a dish: "kapsa" in kapsalon, "croque" in croquetas.
            "Kapsalon": "", "Ham croquetas": "",
        }
        for title, dish in expected.items():
            self.assertEqual(recipe(title).dish, dish, title)

    def test_links_and_steps_are_clean(self):
        for r in RECIPES.values():
            self.assertTrue(all(u == "" or u.startswith("https://") for u in (r.image, r.source_url, r.video_url)))
            self.assertTrue(all(step.strip() == step and "\n" not in step for step in r.steps))
        self.assertNotIn("search_text", recipe("Paella").to_dict())


class Steps(unittest.TestCase):
    def build(self, method: str) -> list[str]:
        raw = {"idMeal": "1", "strMeal": "Test", "strIngredient1": "Flour", "strIngredient2": "Water",
               "strInstructions": method}
        return analysis.build(raw).steps

    def test_a_numbering_is_dropped(self):
        steps = self.build("1 Preheat the oven to 230C.\r\n2 Add the sugar to the water.\r\n3 Knead for 10 minutes.")
        self.assertEqual(steps, ["Preheat the oven to 230C.", "Add the sugar to the water.", "Knead for 10 minutes."])

    def test_amounts_at_the_start_of_a_step_stay(self):
        steps = self.build("2 tbsp of oil go into the pan first.\r\nFry the onions until soft.\r\n3 minutes later add the rice.")
        self.assertTrue(steps[0].startswith("2 tbsp"))
        self.assertTrue(steps[2].startswith("3 minutes"))


class Diet(unittest.TestCase):
    def test_category_is_not_trusted(self):
        # Filed under Vegetarian by the API, with pork in the ingredient list.
        self.assertEqual(recipe("Eggplant Adobo").diet, "meat")
        self.assertIn("pork", recipe("Eggplant Adobo").proteins_main)
        # Filed under Beef, without any meat.
        self.assertEqual(recipe("Vegetable Shepherds Pie").diet, "vegetarian")

    def test_stock_and_sauces_are_traces(self):
        self.assertEqual(recipe("Egg Drop Soup").diet, "meat")
        self.assertEqual(recipe("Egg Drop Soup").proteins_main, [])
        self.assertEqual(recipe("Yaki Udon").diet, "pescatarian")

    def test_vegan_and_vegetarian(self):
        self.assertEqual(recipe("Vegan Lasagna").diet, "vegan")
        self.assertEqual(recipe("Spanish Tortilla").diet, "vegetarian")


class Allergens(unittest.TestCase):
    def test_hidden_sources(self):
        soy_sauce = recipe("Teriyaki Chicken Casserole").allergens
        self.assertEqual(soy_sauce["gluten"], {"level": "contains", "because": "soy sauce"})
        self.assertEqual(soy_sauce["soy"]["level"], "contains")

    def test_levels(self):
        self.assertEqual(recipe("Thai Green Curry").allergens["shellfish"]["level"], "may")
        # The egg is only in the method ("add 1 egg"), not in the ingredient list.
        self.assertEqual(recipe("Egg Drop Soup").allergens["eggs"]["level"], "method")

    def test_look_alikes_are_not_flagged(self):
        self.assertNotIn("dairy", recipe("Thai Green Curry").allergens)       # coconut milk
        self.assertNotIn("tree_nuts", recipe("Thai Green Curry").allergens)   # coconut
        self.assertEqual(recipe("Beef Rendang").allergens, {})

    def test_only_known_ids(self):
        for r in RECIPES.values():
            self.assertLessEqual(set(r.allergens), set(catalog.ALLERGEN_IDS))


class Kitchen(unittest.TestCase):
    def test_requirements_use_catalogue_ids(self):
        for r in RECIPES.values():
            for group in r.requirements:
                self.assertTrue(group and set(group) <= set(catalog.APPLIANCE_IDS), r.title)

    def test_hard_and_soft_needs(self):
        self.assertEqual(recipe("Teriyaki Chicken Casserole").requirements, [["oven"], ["hob"]])
        self.assertIn(["blender"], recipe("Broccoli & Stilton soup").requirements)
        self.assertIn(["slowcooker"], recipe("Crock Pot Chicken Baked Tacos").requirements)
        self.assertIn(["pressurecooker"], recipe("Jamaican Curry Goat").requirements)
        # "Under the grill" can be the oven, an air fryer or a griddle pan.
        self.assertEqual(recipe("Salmon Prawn Risotto").requirements, [["oven", "airfryer", "hob"]])

    def test_fits_the_kitchen(self):
        self.assertTrue(fits("Teriyaki Chicken Casserole"))
        self.assertFalse(fits("Teriyaki Chicken Casserole", appliances=["hob"]))
        self.assertFalse(fits("Broccoli & Stilton soup"))
        self.assertTrue(fits("Broccoli & Stilton soup", appliances=["hob", "blender"]))
        self.assertTrue(fits("Salmon Prawn Risotto", appliances=["airfryer"]))

    def test_uses_and_missing(self):
        r = recipe("Teriyaki Chicken Casserole")
        self.assertEqual(analysis.uses(r, ["hob", "oven", "blender"]), ["oven", "hob"])
        self.assertEqual(analysis.missing(r, ["hob"]), ["oven"])
        self.assertEqual(analysis.missing(r, ["hob", "oven"]), [])


class Household(unittest.TestCase):
    def test_allergy_at_any_level_excludes(self):
        self.assertFalse(fits("Teriyaki Chicken Casserole", allergies=["soy"]))
        self.assertFalse(fits("Thai Green Curry", allergies=["shellfish"]))      # may contain
        self.assertFalse(fits("Egg Drop Soup", allergies=["eggs"]))              # method only
        self.assertTrue(fits("Thai Green Curry", allergies=["dairy", "tree_nuts"]))

    def test_meats(self):
        self.assertFalse(fits("Spaghetti alla Carbonara", meats=["chicken", "beef"]))
        self.assertTrue(fits("Kung Pao Chicken", meats=["chicken"]))
        self.assertFalse(fits("Pad Thai", meats=["chicken", "beef", "pork", "lamb"]))
        # Goat has no tile: it needs all four land meats.
        self.assertTrue(fits("Jamaican Curry Goat", appliances=["hob", "pressurecooker"]))
        self.assertFalse(fits("Jamaican Curry Goat", meats=["chicken", "beef", "lamb"],
                              appliances=["hob", "pressurecooker"]))

    def test_vegetarian_household(self):
        self.assertTrue(fits("Spanish Tortilla", meats=[]))
        self.assertTrue(fits("Vegan Lasagna", meats=[]))
        self.assertFalse(fits("Egg Drop Soup", meats=[]))             # chicken stock
        self.assertFalse(fits("Yaki Udon", meats=[]))                 # fish in the sauce
        self.assertFalse(fits("Mutabbaq", meats=[]))                  # meat named only in the method


class Wishes(unittest.TestCase):
    def assertMatches(self, title: str, *terms: str):
        for term in terms:
            self.assertTrue(analysis.matches(recipe(title), term), (title, term))

    def assertNoMatch(self, title: str, *terms: str):
        for term in terms:
            self.assertFalse(analysis.matches(recipe(title), term), (title, term))

    def test_ingredients_singular_plural_and_pairs(self):
        self.assertMatches("Mushroom soup with buckwheat", "mushroom", "Mushrooms", "soup", "soups")
        self.assertMatches("Eggplant Adobo", "aubergine", "eggplant")
        self.assertNoMatch("Paella", "mushroom", "soup")

    def test_cuisines_and_regions(self):
        self.assertMatches("Spaghetti alla Carbonara", "italian", "Italy", "mediterranean", "pasta")
        self.assertMatches("Pad Thai", "thai", "asian", "noodles")
        self.assertNoMatch("Spaghetti alla Carbonara", "asian")

    def test_diets_and_proteins(self):
        self.assertMatches("Vegan Lasagna", "vegetarian", "vegan")
        self.assertMatches("Fish pie", "fish", "seafood")
        self.assertNoMatch("Fish pie", "vegetarian", "chicken")
        self.assertNoMatch("Yaki Udon", "fish")            # a sauce does not make it a fish dish

    def test_rice_is_the_grain_not_the_vinegar(self):
        self.assertMatches("Paella", "rice")
        self.assertNoMatch("Air Fryer Egg Rolls", "rice")

    def test_methods_and_noise(self):
        self.assertMatches("Crock Pot Chicken Baked Tacos", "slow cooker", "tacos")
        self.assertMatches("BBQ Pork Sloppy Joes", "bbq", "burger")
        self.assertNoMatch("Paella", "", "  ", "quick")


if __name__ == "__main__":
    unittest.main()
