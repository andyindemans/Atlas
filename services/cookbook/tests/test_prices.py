"""Price matching and cost estimates on a sample cut from the real Checkjebon file."""
from __future__ import annotations

import json
import threading
import unittest
from pathlib import Path
from unittest import mock

from app import prices
from app.prices import DatasetError, PriceIndex, parse_name_size, parse_size

SAMPLE = (Path(__file__).parent / "fixtures" / "prices_sample.json").read_bytes()


def load(raw: bytes = SAMPLE, stores=("ah", "jumbo")) -> PriceIndex:
    # The sample holds a few hundred products per store; the real file thousands.
    with mock.patch.object(prices, "MIN_STORE_PRODUCTS", 100):
        return PriceIndex.from_bytes(raw, stores)


INDEX = load()


class Sizes(unittest.TestCase):
    def test_size_field(self):
        self.assertEqual(parse_size("ca. 320 g").g, 320)
        self.assertEqual(parse_size("1,5 l").ml, 1500)
        self.assertEqual(parse_size("per stuk").piece, 1)
        multi = parse_size("2 x 125 g")
        self.assertEqual((multi.g, multi.multi), (250, True))

    def test_meal_kits_have_no_pack_size(self):
        kit = parse_size("4 pers | 25 min")
        self.assertTrue(kit.servings)
        self.assertIsNone(kit.g)

    def test_size_at_the_end_of_a_name(self):
        name, size = parse_name_size("Jumbo Kipfilet 450 g")
        self.assertEqual(size.g, 450)
        self.assertNotIn("450", name)


class Loading(unittest.TestCase):
    def test_stores(self):
        self.assertEqual(INDEX.stores["ah"].name, "Albert Heijn")
        self.assertEqual(INDEX.stores["jumbo"].name, "Jumbo")
        self.assertGreater(INDEX.stores["ah"].products, 400)

    def test_bad_payloads_are_refused(self):
        for raw in (b"not json", b"{}", b"[]", json.dumps([{"n": "ah", "d": []}]).encode()):
            with self.assertRaises(DatasetError):
                load(raw, ("ah",))

    def test_a_shrunken_store_is_refused(self):
        with self.assertRaises(DatasetError):
            PriceIndex.from_bytes(SAMPLE, ("ah", "jumbo"))   # the real minimum applies here

    def test_bad_rows_do_not_poison_the_index(self):
        data = json.loads(SAMPLE)
        ah = next(s for s in data if s["n"] == "ah")
        ah["d"] += [{"n": "Gratis kipfilet", "l": "x", "p": -1, "s": "1 kg"}, {"n": 7, "p": 1}, "junk",
                    {"n": "Kipfilet van goud", "l": "y", "p": float("1e9"), "s": "1 kg"}]
        index = load(json.dumps(data).encode())
        self.assertEqual(index.estimate("ah", "kipfilet", 600, "g").product, "AH Scharrel kipfilet 3 stuks")


class Estimates(unittest.TestCase):
    def test_whole_packs_and_the_amount_used(self):
        est = INDEX.estimate("ah", "kokosmelk", 400, "ml")
        self.assertEqual((est.status, est.packs, est.pay), ("exact", 1, 2.39))
        self.assertAlmostEqual(est.used, 2.39 * 400 / 500, places=2)
        self.assertLessEqual(est.used, est.pay)
        self.assertTrue(est.url.startswith("https://www.ah.nl/producten/product/"))

    def test_a_spoonful_costs_cents_but_a_pack_at_the_till(self):
        est = INDEX.estimate("ah", "olijfolie", 30, "ml")
        self.assertEqual(est.pay, est.price)
        self.assertLess(est.used, 0.5)

    def test_pieces_against_weight_are_approximate_and_say_why(self):
        est = INDEX.estimate("jumbo", "ui", 3, "piece")
        self.assertEqual(est.status, "approximate")
        self.assertTrue(any("120 g" in note for note in est.notes))

    def test_piece_weight_from_the_caller_wins(self):
        light = INDEX.estimate("jumbo", "ui", 3, "piece", piece_g=50)
        heavy = INDEX.estimate("jumbo", "ui", 3, "piece", piece_g=300)
        self.assertLess(light.used, heavy.used)

    def test_no_amount_assumes_one_pack(self):
        est = INDEX.estimate("ah", "melk", None, "")
        self.assertEqual((est.status, est.packs), ("approximate", 1))
        self.assertEqual(est.used, est.pay)

    def test_nothing_found(self):
        est = INDEX.estimate("ah", "xyzzy", 1, "piece")
        self.assertEqual((est.status, est.product, est.pay, est.alternatives), ("none", "", 0, []))
        self.assertTrue(est.notes)

    def test_fallback_terms(self):
        est = INDEX.estimate("ah", "xyzzy", 600, "g", alt_terms=("kipfilet",))
        self.assertIn("kipfilet", est.product.lower())

    def test_the_plain_ingredient_wins(self):
        # "Komijn Kaas" is cheese and "0% suiker" is not sugar.
        self.assertNotIn("kaas", INDEX.estimate("ah", "komijn", 5, "g").product.lower())
        self.assertEqual(INDEX.estimate("ah", "suiker", 100, "g").product, "AH Kristalsuiker")

    def test_a_chosen_product_is_kept(self):
        auto = INDEX.estimate("ah", "kipfilet", 600, "g")
        self.assertFalse(auto.chosen)
        self.assertEqual(len(auto.alternatives), 5)
        other = next(a for a in auto.alternatives if a["key"] != auto.key)
        chosen = INDEX.estimate("ah", "kipfilet", 600, "g", prefer=other["key"])
        self.assertTrue(chosen.chosen)
        self.assertEqual((chosen.key, chosen.product), (other["key"], other["product"]))
        self.assertIn(other["key"], [a["key"] for a in chosen.alternatives])

    def test_a_choice_that_no_longer_exists_falls_back(self):
        est = INDEX.estimate("ah", "kipfilet", 600, "g", prefer="wi0/gone")
        self.assertFalse(est.chosen)
        self.assertEqual(est.status, "exact")

    def test_to_dict_is_the_api_shape(self):
        d = INDEX.estimate("ah", "kipfilet", 600, "g").to_dict()
        self.assertEqual(set(d), {"status", "product", "key", "size", "price", "packs", "pay", "used", "url",
                                  "notes", "chosen", "alternatives"})
        json.dumps(d)

    def test_concurrent_estimates_agree(self):
        terms = ["kipfilet", "ui", "kokosmelk", "olijfolie", "suiker", "komijn", "eieren", "melk"]
        expected = {t: INDEX.estimate("ah", t, 300, "g").product for t in terms}
        wrong: list[str] = []

        def work():
            for _ in range(25):
                for t in terms:
                    if INDEX.estimate("ah", t, 300, "g").product != expected[t]:
                        wrong.append(t)

        threads = [threading.Thread(target=work) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(wrong, [])


class Implausible(unittest.TestCase):
    def test_far_apart_exact_matches_are_flagged(self):
        ah = INDEX.estimate("ah", "kokosmelk", 400, "ml")
        jumbo = INDEX.estimate("jumbo", "kokosmelk", 400, "ml")
        self.assertIsNone(prices.implausible({"ah": ah, "jumbo": jumbo}))
        cheap = prices.Estimate(**{**jumbo.to_dict(), "pay": 0.5, "used": 0.5})
        warning = prices.implausible({"ah": ah, "jumbo": cheap})
        self.assertIsInstance(warning, str)
        self.assertIn("Jumbo", warning)


if __name__ == "__main__":
    unittest.main()
