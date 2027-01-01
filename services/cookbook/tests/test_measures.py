"""Measure parsing, scaling and shopping needs, on measures as TheMealDB writes them."""
from __future__ import annotations

import unittest

from app.measures import parse_measure, scale_measure, to_need


class ParseMeasure(unittest.TestCase):
    def test_metric_and_imperial_mass(self):
        self.assertEqual(parse_measure("400g can", "tomatoes").grams, 400)
        self.assertEqual(parse_measure("175g/6oz", "digestive biscuits").grams, 175)
        self.assertAlmostEqual(parse_measure("1 lb", "Ground Beef").grams, 453.6, places=1)
        self.assertEqual(parse_measure("3 rashers (100g) chopped dry-cured", "Bacon").grams, 100)

    def test_vulgar_and_mixed_fractions(self):
        # NFKD would turn "1½" into "11/2": the fraction has to be read first.
        self.assertEqual(parse_measure("1 ½ tbsp", "Soy Sauce").qty, 1.5)
        self.assertEqual(parse_measure("2-1/2 cups", "Flour").qty, 2.5)
        self.assertEqual(parse_measure("1/2 cup", "Onion").ml, 120)

    def test_counts_are_pieces(self):
        q = parse_measure("2 large", "Onion")
        self.assertEqual((q.qty, q.kind), (2, "piece"))
        self.assertTrue(q.approx)
        self.assertEqual(parse_measure("4", "Eggs").kind, "piece")
        self.assertEqual(parse_measure("Juice of 1", "Lime").qty, 1)

    def test_unquantified(self):
        for measure in ("To taste", "", "Garnish", "To serve"):
            q = parse_measure(measure, "Salt")
            self.assertIsNone(q.qty, measure)
            self.assertIsNone(q.kind, measure)


class ScaleMeasure(unittest.TestCase):
    def test_scaled_text_reads_like_a_recipe(self):
        cases = [
            ("1 tsp", "Parsley", 1.5, "1½ tsp"),
            ("2 large", "Onion", 1.5, "3 large"),
            ("400g can", "tomatoes", 0.5, "200 g"),
            ("1 lb", "Ground Beef", 1.5, "675 g"),
            ("4", "Eggs", 0.5, "2"),
            ("500ml", "Milk", 1.5, "750 ml"),
            ("2 cloves minced", "Garlic", 0.5, "1 clove minced"),
        ]
        for measure, name, factor, expected in cases:
            self.assertEqual(scale_measure(measure, name, factor), expected, (measure, factor))

    def test_text_without_a_quantity_is_kept(self):
        self.assertEqual(scale_measure("To taste", "Salt", 2.5), "To taste")
        self.assertEqual(scale_measure("", "Salt", 2.5), "")

    def test_factor_one_keeps_the_amount(self):
        self.assertEqual(scale_measure("3 cloves", "Garlic", 1), "3 cloves")


class ToNeed(unittest.TestCase):
    def test_units(self):
        need = to_need("400g can", "tomatoes", 2)
        self.assertEqual((need.amount, need.unit), (800, "g"))
        need = to_need("500ml", "Milk", 0.5)
        self.assertEqual((need.amount, need.unit), (250, "ml"))
        need = to_need("2 large", "Onion", 2)
        self.assertEqual((need.amount, need.unit), (4, "piece"))

    def test_unquantified_has_no_need(self):
        self.assertIsNone(to_need("To taste", "Salt", 2))
        self.assertIsNone(to_need("", "Pepper", 1))


if __name__ == "__main__":
    unittest.main()
