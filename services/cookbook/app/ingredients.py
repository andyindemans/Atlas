"""English recipe ingredient -> what a Dutch shopper searches for.

``ingredients_nl.json`` is a hand-checked dictionary of every ingredient name
in the recipe catalogue: the Dutch supermarket term, whether it is a pantry
staple, the weight of one piece where recipes count pieces, and fallback
terms. A name that is not in it (a recipe added upstream later) may have a
term the model suggested earlier; those live in the ``ingredient_terms``
table and are passed in as ``learned``.
"""
from __future__ import annotations

import json
import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy.orm import Session

from .database import IngredientTerm
from .measures import norm

logger = logging.getLogger(__name__)

_PATH = Path(__file__).with_name("ingredients_nl.json")


@dataclass(frozen=True)
class Term:
    """How one ingredient name goes on the shopping list.

    ``nl`` is "" when there is nothing to search for (water, or a name nobody
    knows yet). ``known`` is True for a dictionary entry; ``source`` says where
    the term came from: "dictionary", "model", "asked" (the model was asked
    before and had nothing usable) or "" (nobody was asked yet).
    """

    nl: str = ""
    pantry: bool = False
    piece_g: float | None = None
    alt: tuple[str, ...] = ()
    known: bool = False
    source: str = ""
    note: str = ""


UNKNOWN = Term()


def _load() -> dict[str, Term]:
    entries = json.loads(_PATH.read_text(encoding="utf-8"))
    out: dict[str, Term] = {}
    for name, entry in entries.items():
        piece = entry.get("piece_g")
        out[norm(name)] = Term(
            nl=str(entry.get("nl") or "").strip(), pantry=bool(entry.get("pantry")),
            piece_g=float(piece) if isinstance(piece, (int, float)) and piece > 0 else None,
            alt=tuple(str(a).strip() for a in entry.get("alt") or () if str(a).strip()),
            known=True, source="dictionary", note=str(entry.get("note") or "").strip(),
        )
    return out


_DICTIONARY = _load()

# ── Normalisation ────────────────────────────────────────────────────────────

# Words in front of a name that say how it is cut, kept or sized, not what it is.
_PREFIXES = frozenset("""
fresh freshly dried dry chopped finely roughly sliced diced minced grated shredded crushed ground whole
large small medium big ripe frozen cooked raw organic boneless skinless peeled trimmed toasted roasted
melted softened cold warm hot baby mixed extra thinly thickly lean good quality
""".split())
_TAIL_RX = re.compile(r"\s*[,(].*$")   # "onion, finely chopped", "tomatoes (tinned)"


def key(name: str) -> str:
    """The normalised form a name is stored and looked up under."""
    return _TAIL_RX.sub("", norm(name)).strip(" .;:-")


def _number_forms(name: str) -> list[str]:
    """The name with its last word in the other number: tomatoes <-> tomato."""
    forms = []
    if name.endswith("ies") and len(name) > 4:
        forms.append(name[:-3] + "y")
    if name.endswith(("ches", "shes", "oes", "sses", "xes")) and len(name) > 4:
        forms.append(name[:-2])
    if name.endswith("ves") and len(name) > 4:
        forms += [name[:-3] + "f", name[:-3] + "fe"]
    if name.endswith("s") and not name.endswith(("ss", "us")) and len(name) > 3:
        forms.append(name[:-1])
    if not name.endswith("s"):
        forms += [name + "s", name + "es"]
        if name.endswith("y") and len(name) > 3:
            forms.append(name[:-1] + "ies")
    return forms


def _find(name: str, table: Mapping[str, Term]) -> Term | None:
    if name in table:
        return table[name]
    for form in _number_forms(name):
        if form in table:
            return table[form]
    return None


def lookup(name: str, learned: Mapping[str, Term] | None = None) -> Term:
    """The Term for an English ingredient name; ``UNKNOWN`` when nobody knows it.

    Tried in order: the name as written, the name without what follows a
    comma or bracket, its singular or plural, then the same after dropping
    leading words such as "fresh", "dried" or "chopped" one at a time. The
    dictionary wins over a term the model suggested.
    """
    tables = (_DICTIONARY, learned) if learned else (_DICTIONARY,)
    whole = norm(name)   # a few names carry their own comma or brackets
    for table in tables:
        if whole in table:
            return table[whole]
    words = key(name).split()
    while words:
        candidate = " ".join(words)
        for table in tables:
            found = _find(candidate, table)
            if found is not None:
                return found
        if len(words) == 1 or words[0] not in _PREFIXES:
            break
        words = words[1:]
    return UNKNOWN


def size() -> int:
    return len(_DICTIONARY)


# ── Terms the model suggested ────────────────────────────────────────────────

def load_learned(db: Session) -> dict[str, Term]:
    """Every stored suggestion by normalised name, including the empty ones."""
    return {
        row.name: Term(nl=row.term, pantry=bool(row.pantry), source="model" if row.term else "asked")
        for row in db.query(IngredientTerm).all()
    }


def remember(db: Session, name: str, nl: str, pantry: bool) -> None:
    """Store (or replace) the model's answer for a name; the caller commits."""
    k = key(name)[:200]
    if not k:
        return
    row = db.get(IngredientTerm, k)
    if row is None:
        row = IngredientTerm(name=k)
        db.add(row)
    row.term, row.pantry, row.source = nl.strip()[:80], bool(pantry), "model"
