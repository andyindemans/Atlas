"""The fixed option lists of the cookbook: allergens, meats and appliances.

The ids are part of every interface (stored settings, derived recipe data,
API payloads, the kitchen model), so they never change meaning; the labels are
what the page shows. The order here is the order the page lists them in.
"""
from __future__ import annotations

from collections.abc import Iterable

ALLERGENS: tuple[tuple[str, str], ...] = (
    ("gluten", "Gluten"),
    ("dairy", "Dairy"),
    ("eggs", "Eggs"),
    ("peanuts", "Peanuts"),
    ("tree_nuts", "Tree nuts"),
    ("soy", "Soy"),
    ("fish", "Fish"),
    ("shellfish", "Shellfish"),
)

# None selected means a vegetarian household.
MEATS: tuple[tuple[str, str], ...] = (
    ("chicken", "Chicken"),
    ("beef", "Beef"),
    ("pork", "Pork"),
    ("lamb", "Lamb"),
    ("fish", "Fish"),
    ("shellfish", "Shellfish"),
)

APPLIANCES: tuple[tuple[str, str], ...] = (
    ("oven", "Oven"),
    ("hob", "Hob"),
    ("microwave", "Microwave"),
    ("airfryer", "Air fryer"),
    ("blender", "Blender"),
    ("slowcooker", "Slow cooker"),
    ("pressurecooker", "Pressure cooker"),
    ("deepfryer", "Deep fryer"),
)

ALLERGEN_IDS: tuple[str, ...] = tuple(i for i, _ in ALLERGENS)
MEAT_IDS: tuple[str, ...] = tuple(i for i, _ in MEATS)
APPLIANCE_IDS: tuple[str, ...] = tuple(i for i, _ in APPLIANCES)

# The kitchen a new household starts with.
DEFAULT_APPLIANCES: tuple[str, ...] = ("oven", "hob", "microwave")

_LISTS: dict[str, tuple[tuple[str, str], ...]] = {
    "allergens": ALLERGENS,
    "meats": MEATS,
    "appliances": APPLIANCES,
}
_NOUNS = {"allergens": "allergen", "meats": "meat", "appliances": "appliance"}


# ── Helpers ──────────────────────────────────────────────────────────────────

def options() -> dict[str, list[dict[str, str]]]:
    """All three lists as ``{"allergens": [{"id": ..., "label": ...}, ...], ...}``."""
    return {kind: [{"id": i, "label": label} for i, label in items] for kind, items in _LISTS.items()}


def label(kind: str, item_id: str) -> str:
    """The display label of one id; the id itself when it is not on the list."""
    return dict(_LISTS[kind]).get(item_id, item_id)


def validate(kind: str, values: Iterable[str]) -> list[str]:
    """The given ids in list order without duplicates.

    ``kind`` is "allergens", "meats" or "appliances". Raises ValueError with a
    sentence fit for an API error when a value is not a known id.
    """
    known = dict(_LISTS[kind])
    chosen = set()
    for value in values:
        if not isinstance(value, str) or value not in known:
            raise ValueError(f"Unknown {_NOUNS[kind]}: {str(value)[:40]!r}.")
        chosen.add(value)
    return [i for i in known if i in chosen]


def keep_known(kind: str, values: Iterable[str]) -> list[str]:
    """Like validate(), but silently drops what is not on the list.

    For values read back from storage, which may predate a change to the lists.
    """
    known = dict(_LISTS[kind])
    chosen = {v for v in values if isinstance(v, str) and v in known}
    return [i for i in known if i in chosen]
