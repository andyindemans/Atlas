"""Measures as TheMealDB writes them: parsing, unit conversion, scaling, display.

The catalogue has no structured quantities, only free text next to each
ingredient: "1 ½ tbsp", "400g can", "2 x 400g tins", "Juice of 1", "Handful",
"To taste". This module turns that text into

- a Quantity (what was written, plus a gram / millilitre estimate),
- a line a cook wants to read after scaling to the household ("600 g",
  "1½ tbsp", "3 cloves"), and
- a Need for the shopping list (grams, millilitres or pieces).

Weights derived from cups, spoons or piece counts are estimates (expect
30-50% error); exact weights and volumes are converted, never guessed.
"""
from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass, replace

# ── Text helpers ─────────────────────────────────────────────────────────────

_FRACTIONS = {"½": "1/2", "¼": "1/4", "¾": "3/4", "⅓": "1/3", "⅔": "2/3", "⅕": "1/5",
              "⅛": "1/8", "⅜": "3/8", "⅝": "5/8", "⅞": "7/8"}
_QUOTES = str.maketrans({"’": "'", "‘": "'", "“": '"', "”": '"'})


def norm(text: str | None) -> str:
    """Lower-case, strip accents (gruyère -> gruyere), straighten quotes, collapse whitespace."""
    text = unicodedata.normalize("NFKD", (text or "").translate(_QUOTES))
    text = "".join(c for c in text if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", text.lower()).strip()


def defrac(text: str) -> str:
    """Vulgar fractions as ASCII ("1½" -> "1 1/2").

    Must run before norm(): NFKD turns "1½" into "11⁄2", which reads as 5.5.
    """
    for glyph, plain in _FRACTIONS.items():
        text = re.sub(rf"(\d)\s*{glyph}", rf"\1 {plain}", text).replace(glyph, plain)
    return text.replace("⁄", "/")


# ── Tables ───────────────────────────────────────────────────────────────────

_WORD_NUM = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "half": 0.5,
             "couple": 2, "few": 3, "dozen": 12}

# unit as written -> (kind, factor to the base unit: g, ml or one piece)
_UNITS: dict[str, tuple[str, float]] = {
    # mass
    "g": ("mass", 1), "gr": ("mass", 1), "gram": ("mass", 1), "grams": ("mass", 1), "gms": ("mass", 1),
    "gm": ("mass", 1), "kg": ("mass", 1000), "kilo": ("mass", 1000), "kilos": ("mass", 1000),
    "kilogram": ("mass", 1000), "mg": ("mass", 0.001),
    "oz": ("mass", 28.35), "ounce": ("mass", 28.35), "ounces": ("mass", 28.35),
    "lb": ("mass", 453.6), "lbs": ("mass", 453.6), "pound": ("mass", 453.6), "pounds": ("mass", 453.6),
    # A US stick of butter; for celery or cinnamon a stick is a piece (see _parse).
    "stick": ("mass", 113), "sticks": ("mass", 113),
    "knob": ("mass", 15), "knobs": ("mass", 15),
    # volume
    "ml": ("volume", 1), "millilitre": ("volume", 1), "milliliters": ("volume", 1), "cc": ("volume", 1),
    "cl": ("volume", 10), "dl": ("volume", 100),
    "l": ("volume", 1000), "lt": ("volume", 1000), "ltr": ("volume", 1000), "litre": ("volume", 1000),
    "litres": ("volume", 1000), "liter": ("volume", 1000), "liters": ("volume", 1000),
    "tsp": ("volume", 5), "tsps": ("volume", 5), "teaspoon": ("volume", 5), "teaspoons": ("volume", 5),
    "tea spoon": ("volume", 5),
    "tbsp": ("volume", 15), "tbsps": ("volume", 15), "tbs": ("volume", 15), "tbls": ("volume", 15),
    "tblsp": ("volume", 15), "tblsps": ("volume", 15), "tablespoon": ("volume", 15),
    "tablespoons": ("volume", 15), "tbsp.": ("volume", 15), "tb": ("volume", 15),
    "dessertspoon": ("volume", 10), "dsp": ("volume", 10),
    "cup": ("volume", 240), "cups": ("volume", 240),
    "fl oz": ("volume", 29.6), "floz": ("volume", 29.6), "fluid ounce": ("volume", 29.6),
    "fluid ounces": ("volume", 29.6),
    # UK pint: the catalogue is BBC-heavy (a US pint is 473 ml).
    "pint": ("volume", 568), "pints": ("volume", 568), "pt": ("volume", 568),
    "quart": ("volume", 946), "quarts": ("volume", 946), "qt": ("volume", 946), "gallon": ("volume", 3785),
    "dash": ("volume", 0.6), "dashes": ("volume", 0.6), "splash": ("volume", 5), "drizzle": ("volume", 10),
    "glug": ("volume", 15), "drop": ("volume", 0.05), "drops": ("volume", 0.05), "shot": ("volume", 30),
    "glass": ("volume", 200),
    "pinch": ("mass", 0.4), "pinches": ("mass", 0.4), "sprinkling": ("mass", 1), "sprinkle": ("mass", 1),
    "dusting": ("mass", 5), "grinding": ("mass", 0.3),
    # packs with a default size, overridden when the measure carries its own ("400g can")
    "can": ("mass", 400), "cans": ("mass", 400), "tin": ("mass", 400), "tins": ("mass", 400),
    "jar": ("mass", 350), "jars": ("mass", 350), "bottle": ("volume", 500), "carton": ("volume", 500),
    "packet": ("piece", 1), "packets": ("piece", 1), "pack": ("piece", 1), "packs": ("piece", 1),
    "pkg": ("piece", 1), "package": ("piece", 1), "bag": ("piece", 1), "bags": ("piece", 1),
    "sachet": ("piece", 1), "tub": ("piece", 1), "pot": ("piece", 1), "box": ("piece", 1),
    "block": ("piece", 1), "sheet": ("piece", 1), "sheets": ("piece", 1),
    # countables
    "clove": ("piece", 1), "cloves": ("piece", 1), "bunch": ("piece", 1), "bunches": ("piece", 1),
    "handful": ("mass", 30), "handfuls": ("mass", 30), "handfull": ("mass", 30),
    "sprig": ("piece", 1), "sprigs": ("piece", 1), "slice": ("piece", 1), "slices": ("piece", 1),
    "piece": ("piece", 1), "pieces": ("piece", 1), "head": ("piece", 1), "heads": ("piece", 1),
    "bulb": ("piece", 1), "bulbs": ("piece", 1), "stalk": ("piece", 1), "stalks": ("piece", 1),
    "leaf": ("piece", 1), "leaves": ("piece", 1), "rasher": ("piece", 1), "rashers": ("piece", 1),
    "fillet": ("piece", 1), "fillets": ("piece", 1), "strip": ("piece", 1), "strips": ("piece", 1),
    "pod": ("piece", 1), "pods": ("piece", 1), "ear": ("piece", 1), "ears": ("piece", 1),
    "wedge": ("piece", 1), "wedges": ("piece", 1), "cube": ("piece", 1), "cubes": ("piece", 1),
    "rib": ("piece", 1), "ribs": ("piece", 1), "thumb": ("mass", 15), "inch": ("mass", 6), "cm": ("mass", 2.5),
    "whole": ("piece", 1), "large": ("piece", 1), "medium": ("piece", 1), "small": ("piece", 1),
    "big": ("piece", 1), "part": ("piece", 1), "parts": ("piece", 1), "scoop": ("piece", 1),
    "scoops": ("piece", 1),
}
_UNIT_RX = re.compile(
    r"^(" + "|".join(sorted((re.escape(u) for u in _UNITS), key=len, reverse=True)) + r")(?![a-z])\.?")
_NUM = r"\d+(?:[.,]\d+)?"
_QTY_RX = re.compile(
    rf"^(?:(?P<a>\d+)\s*(?:[- ]|\sand\s)\s*(?P<an>\d+)\s*/\s*(?P<ad>\d+)"   # 1 1/2, 2-1/2, 1 and 1/8
    rf"|(?P<n>\d+)\s*/\s*(?P<d>\d+)"                               # 1/2
    rf"|(?P<f>{_NUM}))")                                           # 2, 1.5, 1,5
_HEDGE_RX = re.compile(
    r"^(about|approx\.?|approximately|around|roughly|scant|heaped|heaping|rounded|generous|good|level)\s+")
_UNQUANTIFIED_RX = re.compile(
    r"^(to taste|to serve|to garnish|garnish|for (deep |shallow )?frying|for brushing|for greasing|for dusting|"
    r"to glaze|as required|as needed|as desired|topping|top|optional|some|a little|extra|to decorate|decoration|"
    r"for serving|serve|to fry|fry|greasing|leaves|chopped|sliced|grated|ground|beaten|boiled|steamed|mashed|"
    r"crushed|shredded|diced|minced|fresh|dried|free-range|peeled|cooked|melted|sprigs of fresh|of)\b")
_PREFIX_RX = re.compile(
    r"^(?:the )?(?:grated |finely grated )?((?:juice|zest|rind|peel)(?:\s*(?:and|&|/)\s*(?:juice|zest))?) of\s+(.*)$")
_WORD_QTY_RX = re.compile(r"^(a|an|one|two|three|four|five|six|half|couple|few|dozen)\b(?:\s+(?:a|an|of))?\s*(.*)$")
_PACKED_RX = re.compile(
    rf"^(?:-\s*)?({_NUM})[- ]?(oz|ounces?|g|grams?|ml)\b\.?\s*"
    rf"(cans?|tins?|jars?|packs?|packets?|bags?|bottles?)\b(.*)$")
_RANGE_RX = re.compile(rf"^(?:-|to|or)\s*({_NUM}(?:\s*/\s*\d+)?)\s*(.*)$")
_TIMES_RX = re.compile(r"^(?:x|\*)\s*(?=\d)(.*)$")
_BRACKETED_RX = re.compile(rf"^\(?\s*({_NUM})\s*(oz|ounces?|g|grams?|ml|lb)\.?\s*\)?\s*(.*)$")
_SIZE_WORD_RX = re.compile(
    r"^(?:small|medium|large|big|heaped|level|generous|good|fresh|whole)\s+(?=(?:bunch|bunches|handful|handfuls|"
    r"cloves?|pinch|knob|sprigs?|slices?|cans?|tins?|heads?|bulbs?|stalks?|leaves|leaf|pieces?|cups?|tsp|tbsp|"
    r"glass|fillets?)\b)")
_PACK_SIZE_RX = re.compile(rf"({_NUM})\s*(g|kg|ml|l|oz|lb)\b")
_STATED_MASS_RX = re.compile(rf"\(\s*({_NUM})\s*(g|grams?|kg|ml)\s*\)")
_STATED_METRIC_RX = re.compile(rf"\(\s*({_NUM})\s*(g|grams?|kg|ml|milliliters?|millilitres?|l)\s*\)")
_METRIC_ALIASES = {"grams": "g", "gram": "g", "milliliters": "ml", "milliliter": "ml", "millilitres": "ml",
                   "millilitre": "ml"}
_LEAFY_BUNCH_RX = re.compile(
    r"kale|spinach|chard|callaloo|greens|broccoli|asparagus|pak|bok|choi|morning glory|radish|spring onion|"
    r"scallion|watercress")

_SIZED_PACKS = frozenset({"can", "cans", "tin", "tins", "jar", "jars", "bottle", "carton"})
_LOOSE_PACKS = frozenset({"can", "cans", "tin", "tins", "jar", "packet", "pack", "bag", "pot", "tub"})
_VAGUE_MASS = frozenset({"handful", "handfuls", "handfull", "pinch", "pinches", "knob", "knobs", "thumb", "inch",
                         "cm", "sprinkling", "sprinkle", "dusting", "grinding"})
_VAGUE_VOLUME = frozenset({"dash", "dashes", "splash", "drizzle", "glug", "drop", "drops", "shot", "glass"})

# Average weight in grams of ONE piece, for a bare count ("2", "1 large chopped").
_PIECE_G: dict[str, float] = {
    "onion": 150, "onions": 150, "red onions": 150, "shallots": 30, "challots": 30, "spring onions": 15,
    "scallions": 15, "leek": 200, "garlic": 5, "garlic clove": 5, "garlic bulb": 50, "carrots": 80, "carrot": 80,
    "potatoes": 170, "sweet potatoes": 250, "tomato": 120, "tomatoes": 120, "plum tomatoes": 80,
    "cherry tomatoes": 15, "red pepper": 160, "green pepper": 160, "yellow pepper": 160, "red chilli": 15,
    "green chilli": 15, "chilli": 15, "scotch bonnet": 12, "jalapeno": 15, "cucumber": 350, "courgettes": 250,
    "zucchini": 250, "aubergine": 300, "egg plants": 300, "celery": 40, "lemon": 100, "lemons": 100, "lime": 65,
    "orange": 180, "apples": 180, "banana": 120, "avocado": 170, "mango": 300, "egg": 55, "eggs": 55,
    "egg yolks": 18, "egg white": 33, "chicken breast": 170, "chicken breasts": 170, "chicken thighs": 110,
    "chicken legs": 250, "chicken drumsticks": 110, "chicken wings": 90, "chicken": 1400, "duck legs": 250,
    "lamb shanks": 400, "pork chops": 200, "sausages": 65, "bacon": 30, "bay leaf": 0.2, "bay leaves": 0.2,
    "cinnamon stick": 4, "star anise": 1, "cloves": 0.1, "cardamom": 0.2, "ginger": 15, "lemongrass": 20,
    "cabbage": 900, "lettuce": 400, "fennel bulb": 250, "fennel": 250, "beetroot": 120, "mushrooms": 15,
    "corn on the cob": 250, "plantain": 250, "pita bread": 60, "baguette": 250, "bread": 35, "tortillas": 45,
    "butternut squash": 1000, "pumpkin": 1500, "swede": 600, "celeriac": 700, "broccoli": 350, "salmon": 150,
    "anchovy fillet": 4, "vanilla pod": 3, "kaffir lime leaves": 0.3, "lime leaves": 0.3,
}
# Grams per unit for count units whose weight does not depend much on the ingredient.
_UNIT_PIECE_G: dict[str, float] = {
    "clove": 5, "cloves": 5, "bunch": 25, "bunches": 25, "sprig": 1, "sprigs": 1, "leaf": 0.5, "leaves": 0.5,
    "rasher": 30, "rashers": 30, "slice": 30, "slices": 30, "stalk": 40, "stalks": 40,
}
# A bare count whose words name a part ("12 florets", "2 fresh kaffir leaves") weighs the part, not the whole.
_PART_WORD_RX = re.compile(r"\b(leaves|leaf|florets?)\b")
_PART_WORD_G = {"leaves": 0.5, "leaf": 0.5, "floret": 15, "florets": 15}
# g per ml, to turn cups and spoons into a weight. First match wins; liquids are 1.0. The flag marks
# dry goods whose cup weight is dependable enough to show and to shop by (flour, sugar, rice, butter).
_DENSITY: tuple[tuple[re.Pattern[str], float, bool], ...] = tuple((re.compile(pattern), d, dry) for pattern, d, dry in (
    (r"milk|cream|stock|broth|water|wine|vinegar|juice|sauce|ketchup|puree|paste|yog|passata|beer|cider|sherry|"
     r"brandy|\brum\b|mirin|sake|extract|essence|custard$", 1.0, False),
    (r"oil", 0.92, False),
    (r"honey|syrup|treacle|molasses|jam", 1.4, False),
    (r"flour|cornstarch|starch|cocoa|cacao|icing sugar|powdered sugar|custard powder", 0.53, True),
    (r"sugar", 0.85, True),
    (r"rice|lentil|quinoa|bulgur|couscous|barley", 0.8, True),
    # Beans and peas may be dried, tinned or fresh: too uncertain to present as a weight.
    (r"beans|peas|chickpea", 0.8, False),
    (r"butter(?!nut)|ghee|lard|shortening|margarine", 0.95, True),
    (r"oats|breadcrumbs|coconut|parmesan|cheese|cheddar|mozzarella|feta|queso|almonds|nuts|peanut|cashew|walnut|"
     r"pecan|pistachio|raisin|sultana|currants", 0.45, True),
    (r"salt", 1.2, False),
    (r"spinach|parsley|coriander|cilantro|basil|mint|dill|lettuce|rocket|kale|chives|thyme", 0.12, False),
    (r"sprouts", 0.42, False),
    (r"onion|carrot|celery|pepper|tomato|mushroom|potato|cabbage|squash|pumpkin|corn|berries|fruit", 0.6, False),
))


# What is poured and sold by volume. Anything else measured in cups or spoons
# (chopped vegetables, herbs, beans, spices) is bought by weight.
_LIQUID_RX = re.compile(
    r"milk|cream|stock|broth|water|wine|vinegar|juice|sauce|ketchup|puree|paste|yog|passata|beer|cider|sherry|"
    r"brandy|\brum\b|mirin|sake|extract|essence|custard$|oil|honey|syrup|treacle|molasses|liqueur|vodka|whisk|"
    r"\bgin\b|tequila|vermouth|\bport\b|marsala|madeira|cointreau|marnier|stout|\bale\b|lager|lemonade|\bcola\b|"
    r"\bsoda\b|coffee|espresso|\btea\b|kefir|fromage frais|creme fraiche|mayonnaise|mustard|dressing|"
    r"marinade|gravy|salsa|pesto|tahini|harissa|sriracha|tabasco|food colou?ring")


def _density(name: str) -> tuple[float, bool]:
    """(g per ml, whether it is a dry good worth weighing) for an ingredient name."""
    for pattern, density, dry in _DENSITY:
        if pattern.search(name):
            return density, dry
    return 1.0, False


# ── Parsing ──────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Quantity:
    """One parsed measure.

    ``kind`` is None for unquantified text ("to taste", "garnish", ""): treat
    the line as a pantry item. ``grams`` is exact for mass units and stated
    weights and an estimate otherwise; ``approx`` marks the estimate. ``unit``
    is the unit as written, lower-case, "" for a bare count.
    """

    qty: float | None
    unit: str
    kind: str | None  # "mass" | "volume" | "piece" | None
    grams: float | None
    ml: float | None
    approx: bool
    note: str


@dataclass
class _Parsed:
    """The working form behind Quantity, with what scaling and display need."""

    qty: float | None = None
    unit: str = ""
    kind: str | None = None
    grams: float | None = None
    ml: float | None = None
    approx: bool = False
    prefix: str = ""      # "juice", "zest and juice"
    rest: str = ""        # the words after the unit: "minced", "can", "(100g) chopped"
    low: float | None = None   # the ends of a written range ("3-4"); qty is their mean
    high: float | None = None
    stated: bool = False  # the weight or volume is written in the measure, not looked up
    dry: bool = False     # a dry good measured by volume: its weight is the useful number
    worded: bool = False  # no digit in the quantity: "Pinch", "a handful", "Juice of one"

    @property
    def note(self) -> str:
        return f"{self.prefix} {self.rest}".strip()


def _number(match: re.Match[str]) -> float:
    if match.group("a"):
        return float(match.group("a")) + int(match.group("an")) / int(match.group("ad"))
    if match.group("n"):
        return int(match.group("n")) / int(match.group("d"))
    return float(match.group("f").replace(",", "."))


def _times(inner: _Parsed, count: float, rest: str) -> _Parsed:
    """``count`` packs of the parsed pack size: "2 x 400g tins", "1 (12 oz.)"."""
    return replace(
        inner,
        qty=None if inner.qty is None else inner.qty * count,
        grams=None if inner.grams is None else round(inner.grams * count, 2),
        ml=None if inner.ml is None else round(inner.ml * count, 2),
        rest=rest,
        stated=True,
    )


def _parse(measure: str, ingredient: str) -> _Parsed:
    out = _Parsed()
    s = norm(defrac(measure or "")).replace("–", "-").replace("—", "-")
    s = _HEDGE_RX.sub("", s)

    # "juice of 1", "zest and juice of 1", "grated zest of 2", "the juice and zest of one"
    m = _PREFIX_RX.match(s)
    if m:
        out.prefix, s = m.group(1), m.group(2)
    if not s or _UNQUANTIFIED_RX.match(s):
        out.rest = s
        return out

    qty: float | None = None
    m = _WORD_QTY_RX.match(s)
    if m:
        qty, s, out.worded = float(_WORD_NUM[m.group(1)]), m.group(2), True
    else:
        m = _QTY_RX.match(s)
        if m:
            qty, s = _number(m), s[m.end():].lstrip()
            if re.match(r"(?:st|nd|rd|th)\b", s):
                # "3rd" is an ordinal, not a count; nothing sensible to scale.
                out.rest = norm(measure)
                return out
            r = _PACKED_RX.match(s)
            if r:  # "1 - 14-ounce can", "2 400g cans": count x pack size
                return _times(_parse(f"{r.group(1)} {r.group(2)}", ingredient), qty, (r.group(3) + r.group(4)).strip())
            r = _RANGE_RX.match(s)
            if r and not re.match(r"^(?:to|or)\s*(taste|serve)", s):
                text = r.group(1).replace(" ", "")
                if "/" in text:
                    high = int(text.split("/")[0]) / int(text.split("/")[1])
                else:
                    high = float(text.replace(",", "."))
                if high > qty:
                    out.low, out.high, qty = qty, high, (qty + high) / 2
                s, out.approx = r.group(2), True
            r = _TIMES_RX.match(s)
            if r:  # "2 x 400g tins"
                inner = _parse(r.group(1), ingredient)
                if inner.qty is not None:
                    return _times(inner, qty, inner.rest)
            r = _BRACKETED_RX.match(s)
            if r and s.startswith("("):  # "1 (12 oz.) can"
                return _times(_parse(f"{r.group(1)} {r.group(2)}", ingredient), qty, r.group(3))
    s = _SIZE_WORD_RX.sub("", s.strip(" .,-"))
    unit, rest = "", s
    um = _UNIT_RX.match(s)
    if um:
        unit, rest = um.group(1), s[um.end():].strip(" .,-/")
    if qty is None and not unit:
        out.rest = s
        return out
    if qty is None:
        qty, out.worded = 1.0, True  # "Pinch", "Handful", "Bunch", "Dash", "Knob"
    out.qty, out.unit, out.rest = qty, unit, rest
    name = norm(ingredient)

    if not unit or _UNITS[unit][0] == "piece":
        size = _PACK_SIZE_RX.search(rest)
        if size and (not unit or unit in _LOOSE_PACKS):  # "1 pack 250g": the stated size wins
            inner = _parse(f"{size.group(1)}{size.group(2)}", ingredient)
            out.kind, out.stated = inner.kind, True
            out.grams = inner.grams * qty if inner.grams else inner.grams
            out.ml = inner.ml * qty if inner.ml else inner.ml
            return out
        out.kind = "piece"
        weight = _STATED_MASS_RX.search(rest)
        if weight:  # "3 rashers (100g)"
            inner = _parse(weight.group(1) + weight.group(2)[0].replace("k", "kg"), ingredient)
            out.grams, out.stated = inner.grams, True
            return out
        per = _UNIT_PIECE_G.get(unit)
        if unit in ("bunch", "bunches") and _LEAFY_BUNCH_RX.search(name):
            per = 200
        if "egg" in name and "yolk" in rest:
            per = 18
        if "egg" in name and "white" in rest:
            per = 33
        part = _PART_WORD_RX.search(rest)
        if part:
            per = _PART_WORD_G[part.group(1)]
        if per is None:
            per = _PIECE_G.get(name)
        if unit in ("head", "heads", "bulb", "bulbs") and "garlic" in name:
            per = _PIECE_G["garlic bulb"]  # the bare-count weight of garlic is one clove
        if unit in ("clove", "cloves") and "garlic" not in name:
            per = _PIECE_G.get(name)  # "2 cloves" of the spice
        if per is not None:
            out.grams, out.approx = round(qty * per, 1), True
        return out

    kind, factor = _UNITS[unit]
    metric = _STATED_METRIC_RX.search(rest)
    if metric and unit not in ("g", "kg", "ml", "l"):  # "12 ounces (340g)", "1 cup (240 milliliters)"
        inner = _parse(metric.group(1) + _METRIC_ALIASES.get(metric.group(2), metric.group(2)), ingredient)
        # A pack's bracket is its own size ("2 cans (400g)"); elsewhere it restates the total.
        packs = qty if unit in _SIZED_PACKS else 1
        out.kind, out.stated = inner.kind, True
        out.grams = None if inner.grams is None else inner.grams * packs
        out.ml = None if inner.ml is None else inner.ml * packs
        return out
    if unit in ("stick", "sticks") and "butter" not in name and "margarine" not in name:
        out.kind = "piece"  # celery, cinnamon, lemongrass
        if _PIECE_G.get(name):
            out.grams, out.approx = round(qty * _PIECE_G[name], 1), True
        return out
    if unit in _SIZED_PACKS:
        out.approx = True
    out.kind = kind
    if kind == "mass":
        out.grams = round(qty * factor, 2)
        if unit in _VAGUE_MASS:
            out.approx = True
    else:
        density, out.dry = _density(name)
        out.ml = round(qty * factor, 2)
        out.grams = round(out.ml * density, 1)
        if density != 1.0 or unit in ("cup", "cups", "dash", "splash", "drizzle", "glug"):
            out.approx = True
    return out


def parse_measure(measure: str, ingredient: str) -> Quantity:
    """Parse one measure string; ``ingredient`` picks piece weights and densities."""
    p = _parse(measure, ingredient)
    return Quantity(qty=p.qty, unit=p.unit, kind=p.kind, grams=p.grams, ml=p.ml, approx=p.approx, note=p.note)


# ── Display ──────────────────────────────────────────────────────────────────

_GLYPHS = {0.125: "⅛", 0.25: "¼", 0.333: "⅓", 0.5: "½", 0.667: "⅔", 0.75: "¾"}

_TSP = frozenset({"tsp", "tsps", "teaspoon", "teaspoons", "tea spoon"})
_TBSP = frozenset({"tbsp", "tbsps", "tbs", "tbls", "tblsp", "tblsps", "tablespoon", "tablespoons", "tbsp.", "tb"})
_SPOONS = _TSP | _TBSP | {"dessertspoon", "dsp"}
_METRIC = frozenset({"g", "gr", "gram", "grams", "gms", "gm", "kg", "kilo", "kilos", "kilogram", "mg", "ml",
                     "millilitre", "milliliters", "cc", "cl", "dl", "l", "lt", "ltr", "litre", "litres", "liter",
                     "liters"})
_EXACT_MASS = frozenset({"g", "gr", "gram", "grams", "gms", "gm", "kg", "kilo", "kilos", "kilogram", "mg", "oz",
                         "ounce", "ounces", "lb", "lbs", "pound", "pounds", "stick", "sticks"})
_EXACT_VOLUME = frozenset({"ml", "millilitre", "milliliters", "cc", "cl", "dl", "l", "lt", "ltr", "litre",
                           "litres", "liter", "liters", "cup", "cups", "fl oz", "floz", "fluid ounce",
                           "fluid ounces", "pint", "pints", "pt", "quart", "quarts", "qt", "gallon"})

# count unit as written -> (singular, plural) as shown
_UNIT_FORMS: dict[str, tuple[str, str]] = {}
for _one, _many in (
    ("clove", "cloves"), ("bunch", "bunches"), ("sprig", "sprigs"), ("slice", "slices"), ("piece", "pieces"),
    ("head", "heads"), ("bulb", "bulbs"), ("stalk", "stalks"), ("leaf", "leaves"), ("rasher", "rashers"),
    ("fillet", "fillets"), ("strip", "strips"), ("pod", "pods"), ("ear", "ears"), ("wedge", "wedges"),
    ("cube", "cubes"), ("rib", "ribs"), ("stick", "sticks"), ("packet", "packets"), ("pack", "packs"),
    ("package", "packages"), ("bag", "bags"), ("sachet", "sachets"), ("tub", "tubs"), ("pot", "pots"),
    ("box", "boxes"), ("block", "blocks"), ("sheet", "sheets"), ("can", "cans"), ("tin", "tins"),
    ("jar", "jars"), ("bottle", "bottles"), ("carton", "cartons"), ("handful", "handfuls"),
    ("pinch", "pinches"), ("dash", "dashes"), ("splash", "splashes"), ("drizzle", "drizzles"),
    ("glug", "glugs"), ("drop", "drops"), ("shot", "shots"), ("glass", "glasses"), ("knob", "knobs"),
    ("sprinkling", "sprinklings"), ("sprinkle", "sprinkles"), ("dusting", "dustings"),
    ("grinding", "grindings"), ("thumb", "thumbs"), ("inch", "inches"), ("scoop", "scoops"),
    ("part", "parts"), ("dessertspoon", "dessertspoons"),
):
    _UNIT_FORMS[_one] = _UNIT_FORMS[_many] = (_one, _many)
_UNIT_FORMS.update({"handfull": ("handful", "handfuls"), "handfulls": ("handful", "handfuls"),
                    "pkg": ("pack", "packs"), "dsp": ("dessertspoon", "dessertspoons")})

# Units nobody halves: "1½ cloves" or "½ pinch" helps no cook.
_WHOLE_UNITS = frozenset({"clove", "sprig", "leaf", "rasher", "slice", "pod", "strip", "cube", "sheet", "ear",
                          "scoop", "drop", "pinch", "dash", "splash", "drizzle", "glug", "sprinkling", "sprinkle",
                          "dusting", "grinding", "knob", "thumb", "handful", "stalk", "wedge", "rib", "fillet",
                          "shot", "sachet", "stick"})
# Ingredients counted whole when the measure is a bare number.
_WHOLE_ITEMS_RX = re.compile(
    r"\b(?:eggs?|yolks?|bay lea(?:f|ves)|garlic(?: cloves?)?|cloves|cardamom|star anise|cinnamon|stock cubes?|"
    r"bouillon cubes?|tortillas?|wraps?|buns?|rolls?|pitt?a|taco shells?|sausages?|anchov(?:y|ies)|prawns?|"
    r"shrimps?|scallops?|mussels?|clams?|sardines?|thighs?|drumsticks?|wings|chops?|shanks?|fillets?|"
    r"lime leaves|curry leaves|vanilla pod|skewers?)\b")
_PACK_WORDS = frozenset({"can", "cans", "tin", "tins", "jar", "jars", "pack", "packs", "packet", "packets",
                         "bottle", "bottles", "carton", "cartons", "bag", "bags"})


_SPOON_LIMIT_ML = 120  # 8 tablespoons
_ABOUT = "\u2248 "


def _half_up(value: float, step: float) -> float:
    return math.floor(value / step + 0.5) * step


def _plain(value: float) -> str:
    return f"{value:.2f}".rstrip("0").rstrip(".")


def _fraction(value: float) -> str:
    """A number with its fraction as a glyph where one exists: 1.5 -> "1½"."""
    whole = math.floor(value + 1e-9)
    glyph = _GLYPHS.get(round(value - whole, 3))
    if glyph:
        return f"{whole}{glyph}" if whole else glyph
    return _plain(value)


def _metric(amount: float, small: str, big: str, exact: bool) -> tuple[str, str]:
    """Grams or millilitres as a cook reads them: 5 g steps, then 10, 25 and 50."""
    if exact:
        return (_plain(amount / 1000), big) if amount >= 1000 else (_plain(amount), small)
    step = 1 if amount < 10 else 5 if amount < 250 else 10 if amount < 500 else 25 if amount < 1000 else 50
    rounded = max(1.0, _half_up(amount, step))
    return (_plain(rounded / 1000), big) if rounded >= 1000 else (_plain(rounded), small)


def _spoons(ml: float) -> tuple[str, str]:
    """Teaspoons below a tablespoon, tablespoons up to 8, millilitres beyond."""
    tsp, tbsp = ml / 5, ml / 15
    if ml > _SPOON_LIMIT_ML:
        return _metric(ml, "ml", "l", False)
    if ml >= 14:
        halves = _half_up(tbsp, 0.5)
        # 4 or 5 teaspoons sit between tablespoon halves: keep them as teaspoons.
        if ml >= 30 or abs(halves - tbsp) <= 0.05 * tbsp:
            return _fraction(halves), "tbsp"
        return _fraction(_half_up(tsp, 0.5)), "tsp"
    if tsp < 0.1875:
        return "⅛", "tsp"
    return _fraction(_half_up(tsp, 0.25 if tsp < 2 else 0.5)), "tsp"


def _count(value: float, whole: bool) -> float:
    """Quarters below one, halves up to four, whole numbers beyond."""
    if whole:
        return max(1.0, _half_up(value, 1))
    if value < 0.875:
        return max(0.25, _half_up(value, 0.25))
    return _half_up(value, 0.5 if value < 4 else 1)


def _style(p: _Parsed) -> str:
    if p.kind == "mass" and (p.stated or p.unit in _EXACT_MASS):
        return "mass"
    if p.kind == "volume" and p.unit in _SPOONS:
        return "spoon"
    if p.dry and not p.stated and p.unit in ("cup", "cups"):
        return "dry"  # a cup of flour: shown as its approximate weight
    if p.kind == "volume" and (p.stated or p.unit in _EXACT_VOLUME):
        return "volume"
    return "count"


def _unit_word(unit: str, count: float) -> str:
    forms = _UNIT_FORMS.get(unit)
    if not forms:
        return unit  # "large", "whole", "cm"
    return forms[0] if count <= 1 else forms[1]


def _tail(p: _Parsed, style: str, count: float) -> str:
    """The words after the unit worth repeating: "minced", "finely chopped"."""
    note = re.sub(r"\([^)]*\d[^)]*\)", " ", p.rest)
    note = re.sub(r"^(?:sized?|of)\b|\bof$", " ", note.strip(" ,;/"))
    note = " ".join(note.split()).strip(" ,;/")
    if not note or re.search(r"\d", note):
        return ""  # "/6oz", "cut into 3cm cubes": stale once the amount changes
    words = note.split()
    if style != "count":
        return "" if note in _PACK_WORDS else note
    if words[-1] in _UNIT_FORMS and len(words) <= 2 and p.unit not in _UNIT_FORMS and p.unit != "cm":
        words[-1] = _unit_word(words[-1], count)  # the note is the unit: "2 tubs" halved is "1 tub"
    return " ".join(words)


def _amount(p: _Parsed, style: str, value: float, exact: bool, whole: bool) -> tuple[str, str, float]:
    """``value`` (in the parsed unit) as (number, unit, count) text for one style."""
    share = value / p.qty if p.qty else 1.0
    if style == "mass":
        number, unit = _metric((p.grams or 0.0) * share, "g", "kg", exact and p.unit in _METRIC)
        return number, unit, 2
    if style == "dry":
        number, unit = _metric((p.grams or 0.0) * share, "g", "kg", False)
        return f"{_ABOUT}{number}", unit, 2
    if style == "volume":
        number, unit = _metric((p.ml or 0.0) * share, "ml", "l", exact and p.unit in _METRIC)
        return number, unit, 2
    if style == "spoon":
        if exact:
            unit = "tsp" if p.unit in _TSP else "tbsp" if p.unit in _TBSP else _unit_word(p.unit, value)
            return _fraction(value), unit, 2
        ml = value * _UNITS[p.unit][1]
        if p.dry and ml > _SPOON_LIMIT_ML:  # more butter or sugar than spoons can count: weigh it
            number, unit = _metric((p.grams or 0.0) * share, "g", "kg", False)
            return f"{_ABOUT}{number}", unit, 2
        number, unit = _spoons(ml)
        return number, unit, 2
    count = value if exact else _count(value, whole)
    return _fraction(count), _unit_word(p.unit, count), count


def scale_measure(measure: str, ingredient: str, factor: float) -> str:
    """The measure as a cook wants to read it after scaling by ``factor``.

    Weights and volumes come out metric ("1 lb" -> "450 g", "1 cup" of stock
    -> "240 ml"), a cup of a dry good becomes its approximate weight ("1 cup" of
    flour -> "≈ 125 g"), spoons stay spoons ("1½ tbsp"), counts keep their unit
    ("3 cloves", "2 large"). Rounding follows the kitchen: quarters and halves
    for small counts, whole numbers for things nobody halves (eggs, cloves,
    pinches), 5 g steps for small weights and coarser steps above. At factor 1
    metric amounts and counts are shown as written. Unquantified text
    ("to taste") and anything that cannot be parsed is returned as it is.
    """
    original = " ".join((measure or "").split())
    p = _parse(measure, ingredient)
    if p.qty is None or not factor > 0 or not math.isfinite(factor):
        return original
    style = _style(p)
    exact = factor == 1
    if exact and style == "count":
        return original
    whole = _unit_word(p.unit, 1) in _WHOLE_UNITS or (
        not _UNIT_FORMS.get(p.unit) and bool(_WHOLE_ITEMS_RX.search(norm(ingredient))))

    number, unit, count = _amount(p, style, p.qty * factor, exact, whole)
    if p.low is not None and p.high is not None:
        low, low_unit, _ = _amount(p, style, p.low * factor, exact, whole)
        high, high_unit, count = _amount(p, style, p.high * factor, exact, whole)
        if low_unit == high_unit and low != high:
            number, unit = f"{low}-{high.removeprefix(_ABOUT)}", high_unit
    if style == "count" and p.worded and count == 1 and not p.prefix:
        return original  # "Pinch" halved is still "Pinch"
    text = " ".join(part for part in (number, unit, _tail(p, style, count)) if part)
    if p.prefix:
        return f"{p.prefix.capitalize()} of {text}"
    return text


# ── Shopping ─────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Need:
    """What one ingredient line asks of the shopping list.

    ``unit`` is "g", "ml" or "piece". ``approx`` marks a guess: a range, a
    vague unit ("handful", "splash") or a weight looked up per piece. For
    pieces, ``grams`` carries the typical weight of that many when one is
    known (always an estimate), so a shop that sells by weight can be matched.
    """

    amount: float
    unit: str
    approx: bool
    grams: float | None = None


# One of these is a part of what the shop sells, so a count of them is a weight.
_PART_UNITS = frozenset({"clove", "cloves", "sprig", "sprigs", "leaf", "leaves", "rasher", "rashers", "slice",
                         "slices", "stalk", "stalks"})
_BY_WEIGHT_RX = re.compile(r"chicken|duck|lamb|pork|sausage|bacon|salmon|anchov")
_LIGHT_PIECE_G = 50


def to_need(measure: str, ingredient: str, factor: float) -> Need | None:
    """The scaled amount for the shopping list, or None when unquantified.

    Mass becomes grams and what is poured stays millilitres; everything else
    measured by volume (a cup of flour, a spoon of cumin, half a cup of chopped
    onion) becomes an approximate weight, because that is how it is sold. Counted things stay pieces
    ("2 onions", "1 bunch"), except where a piece is not what a shop sells:
    cloves, sprigs, slices and rashers, meat and fish counted by the piece, and
    anything lighter than 50 g each (chillies, mushrooms, bay leaves) become
    an approximate weight. Amounts are not rounded for the cook: sum first.
    """
    p = _parse(measure, ingredient)
    if p.qty is None or p.kind is None or not factor > 0 or not math.isfinite(factor):
        return None
    ranged = p.low is not None
    if p.kind == "mass" and p.grams is not None:
        vague = not p.stated and (p.unit in _VAGUE_MASS or p.unit in _SIZED_PACKS)
        return Need(round(p.grams * factor, 1), "g", ranged or vague)
    if p.kind == "volume" and p.dry and not p.stated and p.grams is not None:
        return Need(round(p.grams * factor, 1), "g", True)
    if p.kind == "volume" and not p.stated and p.grams is not None and not _LIQUID_RX.search(norm(ingredient)):
        return Need(round(p.grams * factor, 1), "g", True)
    if p.kind == "volume" and p.ml is not None:
        vague = not p.stated and (p.unit in _VAGUE_VOLUME or p.unit in _SIZED_PACKS)
        return Need(round(p.ml * factor, 1), "ml", ranged or vague)
    if p.grams is not None:
        if p.stated:
            return Need(round(p.grams * factor, 1), "g", ranged)
        each = p.grams / p.qty
        if p.unit in _PART_UNITS or each < _LIGHT_PIECE_G or _BY_WEIGHT_RX.search(norm(ingredient)):
            return Need(round(p.grams * factor, 1), "g", True)
        return Need(round(p.qty * factor, 2), "piece", ranged, grams=round(p.grams * factor, 1))
    return Need(round(p.qty * factor, 2), "piece", ranged)
