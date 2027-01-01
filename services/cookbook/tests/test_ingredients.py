"""The English -> Dutch ingredient dictionary and its lookup."""
from __future__ import annotations

import atexit
import os
import tempfile
import unittest

# One throwaway database per test process, shared by every test module and removed at exit.
_DB_FILE = f"{tempfile.gettempdir()}/cookbook-test-{os.getpid()}.sqlite"
os.environ.setdefault("COOKBOOK_DB_URL", f"sqlite:///{_DB_FILE}")
atexit.register(lambda: os.path.exists(_DB_FILE) and os.remove(_DB_FILE))

from app import ingredients  # noqa: E402 - the database URL must be set first
from app.database import SessionLocal, init_db  # noqa: E402
from app.ingredients import Term, lookup  # noqa: E402


class Dictionary(unittest.TestCase):
    def test_size_and_shape(self):
        # 948 entries in the file; "gruyère" and "tomato purée" fold onto their plain spellings.
        self.assertEqual(ingredients.size(), 946)
        term = lookup("chicken breast")
        self.assertTrue(term.known)
        self.assertEqual(term.source, "dictionary")
        self.assertFalse(term.pantry)
        self.assertTrue(term.nl)

    def test_pantry_and_nothing_to_buy(self):
        self.assertTrue(lookup("olive oil").pantry)
        water = lookup("Water")
        self.assertTrue(water.known)
        self.assertEqual(water.nl, "")

    def test_piece_weight_and_fallback_terms(self):
        stock = lookup("chicken stock")
        self.assertEqual(stock.piece_g, 10)
        self.assertIn("bouillon kip", stock.alt)


class Normalisation(unittest.TestCase):
    def test_case_and_whitespace(self):
        self.assertEqual(lookup("  Chicken   BREAST "), lookup("chicken breast"))

    def test_accents(self):
        self.assertEqual(lookup("Gruyère"), lookup("gruyere"))

    def test_singular_and_plural(self):
        self.assertTrue(lookup("leek").known)
        self.assertEqual(lookup("leeks"), lookup("leek"))
        self.assertEqual(lookup("Chicken Breasts"), lookup("chicken breast"))

    def test_prefixes_are_dropped_only_when_needed(self):
        self.assertEqual(lookup("freshly chopped leek"), lookup("leek"))
        self.assertEqual(lookup("large ripe leeks"), lookup("leek"))
        # "dried oregano" and "ground cumin" have entries of their own and keep them.
        self.assertTrue(lookup("ground cumin").known)

    def test_text_after_a_comma_or_bracket_is_ignored(self):
        self.assertEqual(lookup("leek, finely sliced"), lookup("leek"))
        self.assertEqual(lookup("leek (white part)"), lookup("leek"))
        # ... unless the dictionary has the name exactly as written.
        self.assertTrue(lookup("Hispi (sweetheart) Cabbage").known)

    def test_unknown(self):
        term = lookup("unobtainium shavings")
        self.assertIs(term, ingredients.UNKNOWN)
        self.assertFalse(term.known)
        self.assertEqual(term.nl, "")

    def test_a_prefix_alone_is_not_an_ingredient(self):
        self.assertIs(lookup("fresh"), ingredients.UNKNOWN)
        self.assertIs(lookup(""), ingredients.UNKNOWN)


class Learned(unittest.TestCase):
    def test_learned_terms_fill_gaps_only(self):
        learned = {"unobtainium shavings": Term(nl="vlokken", source="model"), "leek": Term(nl="fout", source="model")}
        self.assertEqual(lookup("Unobtainium shavings", learned).nl, "vlokken")
        self.assertEqual(lookup("chopped unobtainium shaving", learned).nl, "vlokken")
        self.assertNotEqual(lookup("leek", learned).nl, "fout")   # the dictionary wins

    def test_table_round_trip(self):
        init_db()
        db = SessionLocal()
        try:
            ingredients.remember(db, "Unobtainium Shavings, grated", "vlokken", False)
            ingredients.remember(db, "mystery root", "", False)
            db.commit()
            learned = ingredients.load_learned(db)
        finally:
            db.close()
        self.assertEqual(learned["unobtainium shavings"].nl, "vlokken")
        self.assertEqual(learned["unobtainium shavings"].source, "model")
        # Asked before, nothing usable: known as such, so it is not asked again.
        self.assertEqual(lookup("mystery root", learned).source, "asked")
        self.assertIsNot(lookup("mystery root", learned), ingredients.UNKNOWN)


if __name__ == "__main__":
    unittest.main()
