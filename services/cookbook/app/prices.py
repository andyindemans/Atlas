"""Supermarket prices: the Checkjebon list in memory, and what an ingredient costs.

Checkjebon (https://github.com/supermarkt/checkjebon, MIT) publishes one JSON
file with every product of a dozen Dutch supermarkets: a name, a link, a shelf
price and a free-text pack size. ``PriceIndex`` keeps the stores the household
shops at and answers one question: which product covers "600 g kipfilet", how
many packs is that, and what does it cost?

Nothing here does I/O; ``pricefeed`` downloads the file and swaps the index.
The file is third-party data, so every row is validated on its own and a
payload that does not look like a complete price list raises ``DatasetError``:
the caller then keeps the copy it already had.

The match is a heuristic over product names. On ingredients it was never tuned
on it picks the plain ingredient roughly 80-90 % of the time, which is why
every ``Estimate`` lists ``alternatives`` and ``estimate()`` accepts the
product the household picked instead (``prefer``).
"""
from __future__ import annotations

import json
import logging
import math
import re
import threading
import unicodedata
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from functools import lru_cache
from urllib.parse import quote

logger = logging.getLogger(__name__)

# ── Limits ───────────────────────────────────────────────────────────────────

MAX_PAYLOAD_BYTES = 40 * 1024 * 1024   # today's file is 10 MB for 12 stores
MIN_STORE_PRODUCTS = 2_000             # fewer means the upstream scraper broke
MAX_STORE_PRODUCTS = 60_000            # the largest store today has 24k
MAX_NAME_LEN = 200
MAX_LINK_LEN = 300
MAX_TERM_LEN, MAX_TERM_TOKENS = 80, 6  # a term is an ingredient, not a document
MAX_ALT_TERMS = 5
MAX_CACHED_TOKENS = 5_000              # the per-token cache is emptied beyond this
MIN_PRICE, MAX_PRICE = 0.05, 500.0     # euro per pack; rows outside are dropped
MAX_NEED = 1_000_000.0

UNITS = ("g", "ml", "piece")
# Euro per kg, per litre and per piece. A product outside its window is almost
# always a medicine, a non-food or a mis-scraped size, and is never chosen.
_UNIT_PRICE_BOUNDS = {"g": (0.15, 1500.0), "ml": (0.10, 1500.0), "piece": (0.01, 150.0)}
# A parsed size outside these is a parse error rather than a pack.
_SIZE_BOUNDS = {"g": (0.01, 50_000.0), "ml": (1.0, 50_000.0), "piece": (1.0, 2_000.0)}

# The dataset's own display names are "AH" and "Jumbo".
STORE_NAMES = {"ah": "Albert Heijn", "jumbo": "Jumbo"}


class DatasetError(ValueError):
    """The payload is not a usable Checkjebon file; keep the previous copy."""


# ── Size parsing ─────────────────────────────────────────────────────────────

def _unit_table() -> dict[str, tuple[str, float]]:
    table: dict[str, tuple[str, float]] = {}
    for names, unit, factor in (
        ("kgrams kilograms kilogram kilo kg", "g", 1000.0),
        ("grams gramm gram grm gr g", "g", 1.0),
        ("mg", "g", 0.001),
        ("milliliters mililiters milliliter mililiter ml", "ml", 1.0),
        ("centiliters centiliter cl", "ml", 10.0),
        ("deciliters deciliter dl", "ml", 100.0),
        ("liters liter litres litre ltr lt l", "ml", 1000.0),
        ("stuks stuk stk st plakjes plakken tabletten kauwtabletten capsules vaatwascapsules "
         "koffiecups cups sachets zakjes rollen dozen paar doekjes luiers luierbroekjes "
         "wasbeurten bollen blokjes", "piece", 1.0),
    ):
        for name in names.split():
            table[name] = (unit, factor)
    return table


_SIZE_UNITS = _unit_table()
# "6 x 33 cl", "ca. 320 g", "450 Gram", "4x250ML", "3 x 6 Stuks", "1,5 l", "0.150 KG"
_SIZE_RE = re.compile(
    r"(?<![\w.,/+\-])"
    r"(?P<mult>(?:\d{1,3}\s*[x\u00d7]\s*){0,3})"
    r"(?:ca\.?\s*)?"
    r"(?P<num>\d+(?:[.,]\d+)?)\s*"
    r"(?P<unit>" + "|".join(sorted(_SIZE_UNITS, key=len, reverse=True)) + r")"
    r"(?![a-z0-9])\.?",
    re.IGNORECASE,
)
_ONE_PIECE = frozenset({
    "per stuk", "stuk", "per pakket", "pakket", "per set", "set", "per bos", "per bosje", "bos",
    "bosje", "per rol", "per paar", "tros", "per tros", "doos", "per doos", "per zak", "per krop",
    "per bol", "per pak",
})
_PLUS_RE = re.compile(r"^(\d+)\s*\+\s*(\d+)\s*(?:stuks?|st)$", re.IGNORECASE)           # "4 + 2 stuks"
_LOOSE_RE = re.compile(r"^(?:los\s+)?per\s+(?:(\d+(?:[.,]\d+)?)\s*)?(kilo|kg|gram|gr|g)$", re.IGNORECASE)
_SERVINGS_RE = re.compile(r"\b\d+(?:\s*-\s*\d+)?\s*(?:pers\b|personen\b)", re.IGNORECASE)  # "4 pers | 25 min"
# "6 x 750 ml (bullet) Zonder doos": the bullet is U+2022
_NOISE_TAIL_RE = re.compile(r"\s*(?:\u2022|\s-\s)\s*(?:zonder|met)\s+(?:doos|tray|krat).*$", re.IGNORECASE)
_CIRCA_RE = re.compile(r"\bca\.?(?=\s|$)", re.IGNORECASE)
_DIGITS_RE = re.compile(r"\d+")
_SPACES_RE = re.compile(r"\s+")


@dataclass(slots=True)
class Size:
    """What one pack holds. A pack can carry a weight and a piece count at once."""

    g: float | None = None
    ml: float | None = None
    piece: float | None = None
    loose: bool = False       # sold by weight ("los per kilo"): the price is per ``g``
    servings: bool = False    # "4 pers | 25 min": a meal kit, not an ingredient
    multi: bool = False       # written as a multipack ("6 x 33 cl")

    def known(self) -> bool:
        return self.g is not None or self.ml is not None or self.piece is not None


def _number(text: str) -> float:
    return float(text.replace(",", "."))


def _set_amount(size: Size, unit: str, amount: float, *, overwrite: bool = False) -> None:
    lo, hi = _SIZE_BOUNDS[unit]
    if not (math.isfinite(amount) and lo <= amount <= hi):
        return
    if overwrite or getattr(size, unit) is None:
        setattr(size, unit, round(amount, 3))


def _iter_sizes(text: str, *, doses: bool = True) -> Iterator[tuple[tuple[int, int], float, str, bool]]:
    """Yield (span, amount, unit, written as a multipack) for every size in ``text``."""
    for m in _SIZE_RE.finditer(text):
        name = m.group("unit").lower()
        if name == "mg" and not doses:
            continue  # "Ibuprofen 400mg 20 stuks": a dose, not a pack size
        unit, factor = _SIZE_UNITS[name]
        amount = _number(m.group("num")) * factor
        multipliers = _DIGITS_RE.findall(m.group("mult") or "")
        for part in multipliers:
            amount *= int(part)
        yield m.span(), amount, unit, bool(multipliers)


def parse_size(text: object) -> Size:
    """Parse the dataset's size field. Never raises; an unknown shape gives an empty Size."""
    size = Size()
    if not isinstance(text, str):
        return size
    text = _SPACES_RE.sub(" ", _NOISE_TAIL_RE.sub("", text.strip()))
    if not text or len(text) > 80:
        return size
    low = text.lower()
    if low in _ONE_PIECE:
        size.piece = 1.0
        return size
    m = _PLUS_RE.match(low)
    if m:
        _set_amount(size, "piece", float(int(m.group(1)) + int(m.group(2))))
        return size
    m = _LOOSE_RE.match(low)
    if m:
        amount = _number(m.group(1)) if m.group(1) else 1.0
        if m.group(2) in ("kilo", "kg"):
            amount *= 1000.0
        _set_amount(size, "g", amount)
        size.loose = size.g is not None
        return size
    if _SERVINGS_RE.search(low):
        size.servings = True
        return size
    for _span, amount, unit, multi in _iter_sizes(text):
        if getattr(size, unit) is None:
            _set_amount(size, unit, amount)
            size.multi = size.multi or (multi and getattr(size, unit) is not None)
    return size


def parse_name_size(name: str) -> tuple[str, Size]:
    """Find the sizes written inside a product name (Jumbo keeps them there).

    Returns the name without them, and the Size. The last weight or volume and
    the last piece count win: "Canderel 300 Stuks 25,5 g" is 300 pieces, 25.5 g.
    """
    size = Size()
    spans: list[tuple[int, int]] = []
    for span, amount, unit, multi in _iter_sizes(name, doses=False):
        _set_amount(size, unit, amount, overwrite=True)
        if unit != "piece":
            size.multi = multi
        spans.append(span)
    if _SERVINGS_RE.search(name):
        size.servings = True
    clean = name
    for start, end in reversed(spans):
        clean = clean[:start] + " " + clean[end:]
    clean = _CIRCA_RE.sub(" ", _SERVINGS_RE.sub(" ", clean))
    return clean, size


# ── Text normalisation ───────────────────────────────────────────────────────

# paprika's, Jumbo's; the class also holds U+2019 and U+00B4, which the names use too
_APOS_S_RE = re.compile(r"(?<=\w)['\u2019`\u00b4]s\b")
_TOKEN_RE = re.compile(r"[a-z0-9]+")
_VOWELS = "aeiou"

_IRREGULAR: dict[str, tuple[str, ...]] = {
    "ei": ("eieren",), "eieren": ("ei",), "ui": ("uien",), "uien": ("ui",),
    "blad": ("bladen", "bladeren"), "bladen": ("blad",), "kind": ("kinderen",),
    "groente": ("groenten",), "groenten": ("groente",), "kip": ("kippen",), "kippen": ("kip",),
    "lasagneblad": ("lasagnebladen",), "lasagnebladen": ("lasagneblad",),
    "aardappel": ("aardappelen", "aardappels"),
    # the shops write "Paprika rood" where a recipe says "rode paprika"
    "wit": ("witte",), "witte": ("wit",), "geel": ("gele",), "gele": ("geel",),
    "rood": ("rode",), "rode": ("rood",), "groen": ("groene",), "groene": ("groen",),
    "zwart": ("zwarte",), "zwarte": ("zwart",), "bruin": ("bruine",), "bruine": ("bruin",),
}
_NO_PLURAL = frozenset({"bloem"})      # "bloemen" are flowers, not flour
_DIMINUTIVE_ENDINGS = ("etjes", "etje", "tjes", "tje", "pjes", "pje", "jes", "je")


def fold(text: str) -> str:
    """Lower-case and strip accents: "Crème fraîche" becomes "creme fraiche"."""
    text = unicodedata.normalize("NFKD", text)
    return "".join(c for c in text if not unicodedata.combining(c)).lower()


def tokenize(text: str) -> list[str]:
    return _TOKEN_RE.findall(_APOS_S_RE.sub("", fold(text)))


def _plural_forms(tok: str) -> set[str]:
    out = {tok}
    out.update(_IRREGULAR.get(tok, ()))
    n = len(tok)
    if n < 3 or tok.isdigit():
        return out
    # plural -> singular
    if n >= 5 and tok.endswith("en") and not tok.endswith("oen"):
        base = tok[:-2]
        out.add(base)                                             # aardappelen -> aardappel
        if base[-1] == base[-2] and base[-1] not in _VOWELS:
            out.add(base[:-1])                                    # kippen -> kip
        elif len(base) >= 3 and base[-1] not in _VOWELS and base[-2] in "aeou" and base[-3] not in _VOWELS:
            out.add(base[:-1] + base[-2] + base[-1])              # tomaten -> tomaat
        if base[-1] == "v":
            out.add(base[:-1] + "f")                              # olijven -> olijf
        if base[-1] == "z":
            out.add(base[:-1] + "s")
        if tok.endswith(("ten", "den", "zen")):
            out.add(tok[:-1])                                     # groenten -> groente
    if n >= 5 and tok[-1] == "s" and tok[-2] in "lrmnekpt":
        out.add(tok[:-1])                                         # aardappels, courgettes, wraps
    if n >= 7 and tok.startswith("ge") and tok[-1] == "e" and tok[-2] in "dt":
        out.add(tok[:-1])                                         # gerookte -> gerookt
    # singular -> plural
    if tok in _NO_PLURAL:
        return out
    if tok[-1] != "s":
        out.add(tok + "s")
    out.add(tok + "en")
    if tok[-1] == "e":
        out.add(tok + "n")                                        # groente -> groenten
    elif n >= 6 and tok.startswith("ge") and tok[-1] in "dt":
        out.add(tok + "e")                                        # gerookt -> gerookte
    if tok[-1] not in _VOWELS and tok[-2] in _VOWELS and tok[-3] not in _VOWELS:
        out.add(tok + tok[-1] + "en")                             # kip -> kippen
    if n >= 4 and tok[-1] not in _VOWELS and tok[-2] == tok[-3] and tok[-2] in "aeou":
        out.add(tok[:-2] + tok[-1] + "en")                        # tomaat -> tomaten
    if tok[-1] == "f":
        out.add(tok[:-1] + "ven")                                 # olijf -> olijven
    return out


@lru_cache(maxsize=4096)
def variants(tok: str) -> frozenset[str]:
    """Surface forms that count as the same word: singular, plural and diminutive.

    ui/uien, tomaat/tomaten, aardappel/aardappelen/aardappels, ei/eieren,
    kip/kippen, olijf/olijven, speklapjes/speklappen. Forms are generated
    rather than stemmed, so "penne" never becomes "pen"; a generated form that
    is no real word simply matches nothing.
    """
    out = _plural_forms(tok)
    for ending in _DIMINUTIVE_ENDINGS:                            # speklapjes -> speklap(pen)
        if tok.endswith(ending) and len(tok) - len(ending) >= 4:
            out |= _plural_forms(tok[: -len(ending)])
    return frozenset(out)


# ── Ranking vocabulary ───────────────────────────────────────────────────────

def _words(text: str) -> frozenset[str]:
    return frozenset(text.split())


_HOUSE_BRANDS = {"ah": ("ah",), "jumbo": ("jumbo",)}
_CONNECTORS = _words("met en in op voor van a la de het uit au aux con di al")

# Words that do not change what the product is.
_NEUTRAL = _words("""
biologisch biologische bio scharrel scharrelkip vrije uitloop vers verse naturel hollandse hollands
nederlandse grootverpakking voordeelverpakking voordeel voordeelpak familiepak xl xxl groot grote
klein kleine extra heel hele basic excellent premium kwaliteit origineel original
classic traditioneel traditionele los losse beter leven ster sterren goede aarde huismerk fijn fijne
grof grove puur pure zak pak fles pot blik doos bak bakje schaal stuks stuk kg gram liter
halfvolle volle mild milde jong belegen ongezouten
eerlijk heerlijk lekker fairtrade duurzaam msc asc terra m l s ml gemengd gemengde
vloeibaar vloeibare houdbaar houdbare light mager magere halfvol vol medium large small kruimig
kruimige vastkokend vastkokende iets ongeklopt ongeklopte gewassen panklaar italiaanse griekse franse
spaanse turkse thaise dop igp vet durum vlugkokend snelkook snelkokend vierge tarwe lang korrel
langkorrel middel middelgrote dikke dunne dun dik zachte zacht stevige romige romig all uovo
""")
# A colour usually names a variety of the same thing (gele uien), sometimes another product.
_COLOURS = _words("wit witte geel gele rood rode groen groene zwart zwarte bruin bruine oranje paars paarse")
# Preparations that keep the ingredient: kipfilet -> kipfiletblokjes.
_CUT_FORMS = _words("""
blokjes blokje reepjes reepje haasjes stukjes stukken plakjes plakken schijfjes schijven ringen
partjes roosjes gesneden gehakt gehakte gesnipperd gesnipperde geraspt geraspte fijngesneden
tips filet filets lapjes julienne gemalen plak flakes korrels
""")
# Light processing: still the ingredient, but not what "fresh" means (canned, dried).
_PROCESSED = _words("""
gepeld gepelde gedroogd gedroogde gezeefd gezeefde geroosterd geroosterde diepvries
vriesvers vriesverse gestoomd gestoomde voorgekookt voorgekookte voorgegaard gevriesdroogd
zongedroogd zongedroogde halfgedroogd ingelegd ingelegde zoetzuur zuur
""")
# An imitation of the ingredient.
_SUBSTITUTE = _words("vegan vega vegetarisch vegetarische plantaardig plantaardige vleesvervanger alternatief smaak")
# Something else that merely contains or tastes of the ingredient.
_PREPARED = _words("""
salade salades maaltijd maaltijden maaltijdsalade soep soepen saus sauzen sausje chips pizza pizzas
burger burgers schotel ovenschotel stamppot sandwich broodje broodjes brood taart taartje koek koekjes
koeken dessert toetje snack snacks kroket kroketten nuggets schnitzel schnitzels spread dip tapenade
pesto chutney jam marmelade pakket verspakket maaltijdpakket roerbak roerbakmix roerbakgroente wok
ragout stoofpot gehaktbal gehaktballen worst worstjes rookworst pate salami gemarineerd gemarineerde
gekruid gekruide gerookt gerookte gegrild gegrilde gebakken gekookt gekookte gepaneerd gepaneerde
krokant krokante friet frites kruidenmix marinade dressing vinaigrette mayonaise ketchup crackers
cracker toast toastjes wafels wafel muesli cruesli granola reep repen bonbons chocolade drop snoep
kauwgom pepermunt yoghurt kwark vla ijs ijsje pudding mousse smoothie sap sapje drank drink drinks
thee rooibos limonade frisdrank siroop bier wijn likeur shot shots groenteshot kant klaar magnetron
stoommaaltijd bowl lunch ontbijt borrel borrelhapje hapje hapjes groentehapje maaltijdhapje tapas
quiche pasteitje pannenkoek pannenkoeken loempia loempias bapao bami nasi cup hummus hoemoes houmous
guacamole tzatziki aioli rub strooisel topping groentetopping vulling gevuld gevulde croutons crouton
stengels sticks nootjes notenmix borrelnoten zoutjes borrelzoutjes popcorn babyvoeding olvarit
maanden rookvlees carpaccio americain leverworst smeerkaas smeerworst zuivelspread roomkaas
kruidenboter knoflookboter cocktail party gourmet fondue barbecue bbq spies spiesjes sate kebab
shoarma gyros doner kapsalon taco tacos burrito tortillachips nacho nachos roti madras tikka masala
korma teriyaki bolognese carbonara pastasaus tomatensaus currysaus sambal ketjap bouillonpoeder
augurken kappertjes blokjessaus oven airfryer snoepgroente snackgroente smaakmaker
woksmaakmaker picos scrocchi borreltoast baguette borek tartelette energy gel rings decoratie
figuren staafjes klontjes rauwkost hutspot stoomgroente soepgroente wokgroente pasta
gyoza dumplings dimsum saucijs saucijzen chipolata
""")
_NONFOOD = _words("""
kattenvoer hondenvoer kat katten kattensnack hond honden hondensnack brokken brokjes kitten puppy
vogelvoer shampoo conditioner douchegel douche deodorant deo zeep handzeep wasmiddel wasverzachter
vaatwas vaatwastabletten afwasmiddel afwas reiniger allesreiniger schoonmaak schoonmaakazijn
ontkalker ontstopper luchtverfrisser geurkaars kaars kaarsen tandpasta tandenborstel mondwater
bodylotion lotion dagcreme nachtcreme handcreme gezichtscreme scrub masker serum parfum
servetten luiers toiletpapier keukenpapier tissues vuilniszakken folie bakpapier plant planten
boeket bloemen tulpen rozen orchidee pers molen schaaltje pan mes snijplank rasp vergiet
speelgoed boek tijdschrift batterijen lamp pleisters vitamine supplement cadeau gift cadeautas
wijntas neusspray spray schuurmiddel gedemineraliseerd
""")
# A product word containing one of these is non-food: "Allesreinigerdoekjes".
_NONFOOD_STEMS = (
    "reinig", "schuurm", "schoonmaak", "wasmiddel", "vaatwas", "afwas", "toilet", "shampoo",
    "douche", "deodor", "tandpasta", "luier", "kattenvoer", "hondenvoer", "luchtverfris",
    "ontkalk", "ontstop", "bleekmiddel", "wasverzacht", "fopspeen", "cadeau",
)
# Heads of Dutch product names. When one follows the matched word the product
# is that thing: "Komijn Kaas" is cheese, "Honing mosterd" is mustard.
_HEAD_NOUNS = _words("""
kaas saus soep salade olie azijn boter brood broodje melk bouillon thee sap siroop jam chips koek
koekjes taart worst burger schotel kruiden poeder puree pesto dressing mayonaise ketchup mosterd
honing yoghurt kwark vla ijs drank bier wijn snoep drop reep noten pinda pindas vlokken
meel zaad zaden pitten friet kroket schnitzel nuggets balletjes ballen wafels crackers sticks
tapenade marinade spread voer pers ham spek salami pate cake muffin biscuit biscuits pannenkoek
""")
# "<specific> <generic>" names where the generic word is harmless: "Feta Kaas".
_HYPERNYM_OK: dict[str, frozenset[str]] = {
    "kaas": _words("feta mozzarella cheddar ricotta mascarpone parmezaanse parmezaan parmigiano reggiano grana "
                   "padano emmentaler gruyere gouda goudse brie halloumi geraspte"),
    "pasta": _words("penne spaghetti tagliatelle fusilli macaroni farfalle lasagne orzo rigatoni currypasta curry"),
    "olie": _words("olijf zonnebloem arachide sesam kokos"),
    "poeder": _words("kerrie paprika knoflook ui chili kurkuma gember kaneel"),
    "kruiden": _words("italiaanse provencaalse"),
}
# Other ingredients: one of these left unmatched in a name means a mixture
# ("Doperwten wortelen", "Kip Kerrie").
_FOOD_NOUNS = _words("""
kip kaas spek ham zalm tonijn garnaal ei tomaat ui knoflook paprika champignon spinazie broccoli
bloemkool wortel prei erwt doperwt boon sperzieboon mais rijst aardappel appel peer banaan citroen
limoen sinaasappel aardbei framboos mango ananas kokos noot pinda amandel cashew walnoot hazelnoot
honing mosterd kerrie curry peper zout kaneel vanille gember basilicum peterselie koriander munt
bieslook dille rozemarijn tijm oregano truffel olijf feta mozzarella room boter melk rund varken
lam kalkoen gehakt bacon tofu linze kikkererwt quinoa couscous bulgur komkommer courgette aubergine
pompoen biet kool sla rucola avocado venkel selderij bleekselderij asperge radijs witlof andijvie
boerenkool spruit zuurkool chili soja sesam komijn kurkuma nootmuskaat laurier kruidnagel anijs
zoethout salmiak karamel koffie cacao vis vlees pomelo cider balsamico zwoerd lasagne
""")
# Packing media of canned goods: "tonijn in water", "ananas op sap".
_PACKING = _words("water olie olijfolie zonnebloemolie sap pekel nat eigen lake")
# "0% suiker", "minder zout", "zonder toegevoegde suiker", "zout arm".
_NEGATORS = _words("0 zonder minder geen weinig laag vrij vrije arm arme toegevoegd toegevoegde")

_MEAT_SUFFIX = "vlees"      # "<x>vlees" is the meat of x, and the shop often just says x
_HEADS = _HEAD_NOUNS | {"salade", "voer", "pers", "mix"}
# ... and the plurals and diminutives of those heads that the vocabulary knows: "chipolata|worstjes"
_HEAD_SUFFIXES = tuple(sorted(_HEADS | {w for w in _PREPARED if variants(w) & _HEADS}, key=len, reverse=True))
_FOOD_FORMS = frozenset(form for word in _FOOD_NOUNS for form in variants(word))
_EMPTY: frozenset[str] = frozenset()

# Match quality of one query word against one product word, 0..1.
_Q_EXACT, _Q_VARIANT, _Q_JOINED, _Q_DIMINUTIVE = 1.0, 0.97, 0.97, 0.90
_Q_HEAD_NEUTRAL, _Q_CUT, _Q_HEAD, _Q_MODIFIER, _Q_MODIFIER_BAD = 0.92, 0.88, 0.72, 0.50, 0.15

MIN_SCORE = 50.0            # below this a product is no match
EXACT_SCORE = 78.0          # at or above, with every word matched whole: "exact"
_COST_WINDOW = 5.0          # products this close to the best match compete on price
_COST_CANDIDATES = 8
_SCORE_PRICE = 0.04         # each point below the best match counts as 4 % dearer
_ALIAS_STEP = 3.0           # each later alias of a term starts this many points lower
_PACK_TOLERANCE = 0.10      # a 380 g jar covers a 400 g need
_SEARCH_LIMIT = 40
_ALTERNATIVES = 5

# Recipe words and shop words differ. A listed term is REPLACED by its aliases,
# best first, so the term itself is listed where it should still be searched.
ALIASES: dict[str, tuple[str, ...]] = {
    "kippendijen": ("kipdijfilet", "kippendijen", "kippendijfilet"),
    "kippendij": ("kipdijfilet", "kippendijen", "kippendijfilet"),
    "spekblokjes": ("spekblokjes", "spekreepjes", "gerookte spekblokjes", "gerookte spekreepjes"),
    "ui": ("gele uien", "uien"),
    "wortel": ("winterpeen", "waspeen", "wortelen"),
    "tomaat": ("tomaten", "trostomaten"),
    "passata": ("passata", "tomaten passata", "gezeefde tomaten"),
    "melk": ("halfvolle melk", "melk"),
    "parmezaanse kaas": ("parmigiano reggiano", "parmezaanse kaas", "grana padano"),
    "rijst": ("witte rijst", "rijst"),
    "lasagnebladen": ("lasagnebladen", "lasagne"),
    "noedels": ("noedels", "mie", "noodles"),
    "bloem": ("tarwebloem", "patentbloem"),
    "kippenbouillon": ("kippenbouillon", "kippenbouillonblokjes", "bouillon kip"),
    "kerriepoeder": ("kerriepoeder", "kerrie"),
    "azijn": ("natuurazijn", "witte wijnazijn", "wijnazijn"),
    "suiker": ("kristalsuiker", "suiker"),
    "zout": ("keukenzout", "zout", "zeezout"),
    "peper": ("zwarte peper",),
    "zure room": ("zure room", "sour cream"),
    "mais": ("maiskorrels", "mais"),
    "sinaasappel": ("handsinaasappelen", "sinaasappel"),
    "kokosrasp": ("kokosrasp", "geraspte kokos"),
}

# Grams of ONE piece as a recipe means it.
PIECE_G: dict[str, float] = {
    "ui": 120, "rode ui": 120, "sjalot": 30, "knoflook": 5, "knoflookteen": 5, "teen knoflook": 5,
    "ei": 60, "citroen": 100, "limoen": 70, "sinaasappel": 180, "tomaat": 100, "cherrytomaat": 15,
    "paprika": 160, "puntpaprika": 120, "wortel": 80, "winterpeen": 150, "aardappel": 150,
    "zoete aardappel": 300, "courgette": 300, "aubergine": 300, "prei": 200, "bosui": 15,
    "broccoli": 400, "bloemkool": 800, "komkommer": 350, "avocado": 170, "appel": 150,
    "champignon": 15, "gember": 30, "chilipeper": 15, "rode peper": 15, "kipfilet": 200,
    "kippendij": 100, "kipdijfilet": 100, "zalmfilet": 125, "speklap": 100, "speklapje": 100,
    "tortilla wrap": 60, "wrap": 60, "tortilla": 60, "mozzarella": 125, "lasagneblad": 18,
    "bouillonblokje": 10, "kippenbouillon": 10, "groentebouillon": 10, "runderbouillon": 10,
    "venkel": 250, "selderij": 40, "bleekselderij": 40, "mango": 350, "banaan": 120, "peer": 160,
    "kippenbout": 250,
}
# Grams of ONE "stuk" as the shop sells it, where that differs from the recipe's piece.
SHOP_PIECE_G: dict[str, float] = {
    "knoflook": 50,      # a bulb, not a clove
    "bosui": 100,        # a bunch
    "gember": 150,
    "wortel": 150,       # a winterpeen
    "bleekselderij": 500,  # a whole head; the recipe's piece is a stalk
    "peterselie": 20, "koriander": 20, "basilicum": 20, "munt": 20, "bieslook": 20,
    # A loaf; the recipe's piece is a slice.
    "brood": 800, "volkorenbrood": 800, "witbrood": 800, "casino wit": 800, "roggebrood": 500,
    "stokbrood": 250, "ciabatta": 250,
}


def _alias_index() -> dict[str, tuple[str, ...]]:
    """ALIASES under every singular and plural form of a term's last word."""
    index = dict(ALIASES)
    for term, aliases in ALIASES.items():
        *head, last = term.split()
        for form in sorted(variants(last)):
            index.setdefault(" ".join([*head, form]), aliases)
    return index


_ALIAS_INDEX = _alias_index()

_NOTE_NO_MATCH = "No matching product was found."
_NOTE_ONLY_WEAK = "Only products that look like something else were found; choose one if it fits."
_NOTE_NO_STORE = "This store is not in the price list."
_NOTE_BAD_NEED = "The amount must be a positive number of g, ml or piece."
_NOTE_NO_AMOUNT = "No amount was given; one pack is assumed."
_NOTE_NO_SIZE = "The price list gives no pack size; one piece is assumed."
_NOTE_DENSITY = "Grams and millilitres are treated as equal."
_NOTE_LOOSE = "Sold loose by weight; priced for the amount needed."
_NOTE_NO_CONVERSION = "The pack size cannot be compared with the amount needed; one pack is assumed."
_NOTE_PREFER_GONE = "The product chosen earlier is no longer in the price list."


def _is_other_product(tok: str) -> bool:
    """A (compound) word naming a different product: saus, knoflook|saus, tomaten|soep."""
    if tok in _PREPARED or tok in _NONFOOD:
        return True
    return len(tok) > 6 and tok.endswith(_HEAD_SUFFIXES)


def _piece_weight(term: str, table: Mapping[str, float]) -> float | None:
    """Grams per piece for the longest phrase of ``term`` that the table knows."""
    toks = tokenize(term)[:MAX_TERM_TOKENS]
    for n in range(len(toks), 0, -1):                             # "zoete aardappel" before "aardappel"
        for start in range(len(toks) - n + 1):
            chunk = toks[start:start + n]
            for last in variants(chunk[-1]):
                weight = table.get(" ".join(chunk[:-1] + [last]))
                if weight:
                    return float(weight)
    return None


def _first_weight(terms: Sequence[str], table: Mapping[str, float]) -> float | None:
    for term in terms:
        weight = _piece_weight(term, table)
        if weight:
            return weight
    return None


# ── Data model ───────────────────────────────────────────────────────────────

@dataclass(frozen=True, slots=True)
class StoreInfo:
    id: str
    name: str
    products: int


@dataclass(slots=True)
class Estimate:
    """What covering one shopping need costs at one store.

    ``pay`` is what the till charges (whole packs), ``used`` the share of it
    the recipes actually consume. For a product sold loose by weight ``packs``
    is 1 and ``pay`` is the price of the amount needed; in every other case
    ``pay`` is ``packs`` times ``price``.
    """

    status: str = "none"                    # "exact" | "approximate" | "none"
    product: str = ""                       # the name as the dataset writes it
    key: str = ""                           # the dataset's link value; pass it back as ``prefer``
    size: str = ""                          # "600 g", "3 st", "600 g / 3 st", "per 1 kg", "" when unknown
    price: float = 0.0                      # shelf price of one pack
    packs: int = 0
    pay: float = 0.0
    used: float = 0.0
    url: str = ""                           # the store's product page, or ""
    notes: list[str] = field(default_factory=list)
    chosen: bool = False                    # True when this is the household's own pick
    alternatives: list[dict[str, str | float]] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(slots=True)
class _Product:
    name: str
    link: str
    price: float
    g: float | None
    ml: float | None
    piece: float | None
    loose: bool
    servings: bool
    tokens: tuple[str, ...]       # the folded name without sizes and the house brand
    house: bool

    def amount(self, unit: str) -> float | None:
        return getattr(self, unit)

    def size_text(self) -> str:
        parts = []
        if self.g is not None:
            parts.append(f"{self.g / 1000:g} kg" if self.g >= 1000 else f"{self.g:g} g")
        if self.ml is not None:
            parts.append(f"{self.ml / 1000:g} l" if self.ml >= 1000 else f"{self.ml:g} ml")
        if self.piece is not None:
            parts.append(f"{self.piece:g} st")
        text = " / ".join(parts)
        return f"per {text}" if self.loose and text else text

    def unit_price_ok(self) -> bool:
        for unit in UNITS:
            amount = self.amount(unit)
            if amount:
                lo, hi = _UNIT_PRICE_BOUNDS[unit]
                per = self.price / amount * (1.0 if unit == "piece" else 1000.0)
                return lo <= per <= hi
        return True  # no size: nothing to judge by


@dataclass(slots=True)
class _Store:
    id: str
    name: str
    url_prefix: str
    products: list[_Product] = field(default_factory=list)
    postings: dict[str, list[int]] = field(default_factory=dict)   # word -> product numbers
    bigrams: dict[str, list[int]] = field(default_factory=dict)    # "kip" + "filet" -> product numbers
    by_link: dict[str, int] = field(default_factory=dict)
    rejected: dict[str, int] = field(default_factory=dict)         # reason -> rows dropped

    def url(self, product: _Product) -> str:
        if not self.url_prefix or not product.link:
            return ""
        return self.url_prefix + quote(product.link, safe="/,=-_.~")


@dataclass(slots=True)
class _Match:
    product: _Product
    score: float
    exact: bool
    plain: bool                   # nothing says the product is something else


@dataclass(slots=True)
class _Cover:
    packs: float                  # fractional only for a product sold loose
    used: float                   # share of what is bought that the need consumes, 0..1
    notes: list[str]
    assumed: bool                 # a conversion had to be guessed
    unit_ok: bool
    loose: bool = False


_Hits = dict[str, tuple[float, bool]]


# ── Index ────────────────────────────────────────────────────────────────────

class PriceIndex:
    """The wanted stores' products, searchable by ingredient term.

    An index is immutable once built, apart from one cache that is guarded by
    a lock, so ``estimate()`` may be called from several threads at once and a
    newer index can replace this one by plain assignment.
    """

    def __init__(self) -> None:
        self.stores: dict[str, StoreInfo] = {}
        self._stores: dict[str, _Store] = {}
        # (store, query word) -> product word -> (quality, matched as a whole word).
        # A published entry is never changed again, so readers need no lock on it.
        self._hits: dict[tuple[str, str], _Hits] = {}
        self._hits_lock = threading.Lock()

    # ── Construction ─────────────────────────────────────────────────────────

    @classmethod
    def from_bytes(cls, raw: bytes, stores: Sequence[str]) -> PriceIndex:
        """Validate and index a downloaded file. Blocks for about 1.5 s: run it in a thread.

        Raises ``DatasetError`` when the payload is not a complete price list
        for every store in ``stores``.
        """
        if len(raw) > MAX_PAYLOAD_BYTES:
            raise DatasetError(f"the payload is larger than {MAX_PAYLOAD_BYTES // (1024 * 1024)} MB")
        try:
            data = json.loads(raw)
        except (ValueError, RecursionError) as exc:
            raise DatasetError(f"the payload is not JSON: {exc}") from None
        return cls._from_json(data, stores)

    @classmethod
    def _from_json(cls, data: object, stores: Sequence[str]) -> PriceIndex:
        if not isinstance(data, list):
            raise DatasetError("the top level is not a list")
        index = cls()
        wanted = tuple(stores)
        for entry in data:
            if not isinstance(entry, dict):
                continue
            sid = entry.get("n")
            if not isinstance(sid, str) or sid not in wanted or sid in index._stores:
                continue
            items = entry.get("d")
            if not isinstance(items, list):
                raise DatasetError(f"store {sid}: the product list is missing")
            if not MIN_STORE_PRODUCTS <= len(items) <= MAX_STORE_PRODUCTS:
                raise DatasetError(f"store {sid}: {len(items)} products is outside the plausible range")
            prefix = entry.get("u")
            if not (isinstance(prefix, str) and prefix.startswith("https://") and len(prefix) < 200):
                prefix = ""  # prices still work, the links are left out
            display = entry.get("c")
            name = STORE_NAMES.get(sid) or (display.strip()[:40] if isinstance(display, str) else "") or sid
            store = _Store(id=sid, name=name, url_prefix=prefix)
            for item in items:
                reason = _add_product(store, item)
                if reason:
                    store.rejected[reason] = store.rejected.get(reason, 0) + 1
            if len(store.products) < MIN_STORE_PRODUCTS:
                raise DatasetError(f"store {sid}: only {len(store.products)} usable products")
            index._stores[sid] = store
        missing = [sid for sid in wanted if sid not in index._stores]
        if missing:
            raise DatasetError(f"stores missing from the payload: {', '.join(missing)}")
        for sid in wanted:
            store = index._stores[sid]
            index.stores[sid] = StoreInfo(id=sid, name=store.name, products=len(store.products))
            logger.info("price list: %s has %d products (%d rows dropped)",
                        sid, len(store.products), sum(store.rejected.values()))
        return index

    # ── Search ───────────────────────────────────────────────────────────────

    def _token_hits(self, store: _Store, q: str) -> _Hits:
        """Product words that match one query word, with how well they match."""
        key = (store.id, q)
        with self._hits_lock:
            cached = self._hits.get(key)
        if cached is not None:
            return cached
        vocab = store.postings
        forms = variants(q)
        out: _Hits = {}
        for form in forms:
            if form in vocab:
                out[form] = (_Q_EXACT if form == q else _Q_VARIANT, True)
        stem = q[:-len(_MEAT_SUFFIX)] if q.endswith(_MEAT_SUFFIX) else ""
        if len(stem) >= 4 and stem not in _HEAD_NOUNS:            # not "soepvlees" -> soup
            for form in variants(stem):                           # "shoarmavlees" is sold as "shoarma"
                if form in vocab and form not in out:
                    out[form] = (_Q_CUT, False)
        if len(q) >= 4:  # "ui" and "ei" only match whole words
            scan = sorted((form for form in forms if len(form) >= 4), key=len, reverse=True)
            for tok in vocab:
                if tok in out:
                    continue
                for form in scan:
                    extra = len(tok) - len(form)
                    if extra < 2:
                        continue
                    if tok.endswith(form):                        # compound head: tros|tomaten
                        out[tok] = (_Q_HEAD_NEUTRAL if tok[:extra] in _NEUTRAL else _Q_HEAD, False)
                        break
                    if tok.startswith(form):                      # kipfilet|blokjes, knoflook|saus
                        rest = tok[len(form):]
                        if rest in _DIMINUTIVE_ENDINGS:
                            out[tok] = (_Q_DIMINUTIVE, True)
                        elif rest in _CUT_FORMS:
                            out[tok] = (_Q_CUT, False)
                        elif rest in _HEAD_NOUNS or _is_other_product(rest):
                            out[tok] = (_Q_MODIFIER_BAD, False)
                        else:
                            out[tok] = (_Q_MODIFIER, False)
                        break
        with self._hits_lock:
            if len(self._hits) >= MAX_CACHED_TOKENS:
                self._hits.clear()
            self._hits[key] = out
        return out

    @staticmethod
    def _queries(term: str) -> list[tuple[list[str], float]]:
        """The word lists to search for a term, each with its starting penalty."""
        base = tokenize(term[:MAX_TERM_LEN])[:MAX_TERM_TOKENS]
        queries: list[tuple[list[str], float]] = []
        seen: set[tuple[str, ...]] = set()

        def add(tokens: list[str], penalty: float) -> None:
            if not tokens or tuple(tokens) in seen:
                return
            seen.add(tuple(tokens))
            queries.append((tokens, penalty))
            for i in range(len(tokens) - 1):                      # "kip filet" -> "kipfilet"
                joined = tokens[:i] + [tokens[i] + tokens[i + 1]] + tokens[i + 2:]
                if tuple(joined) not in seen:
                    seen.add(tuple(joined))
                    queries.append((joined, penalty + 1.0))

        aliases = _ALIAS_INDEX.get(" ".join(base))
        if aliases:
            for rank, alias in enumerate(aliases):
                add(tokenize(alias), _ALIAS_STEP * rank)
        else:
            add(base, 0.0)
        return queries[:12]

    def _search(self, store: _Store, term: str, limit: int = _SEARCH_LIMIT) -> list[_Match]:
        """Products for a Dutch ingredient term, best first."""
        best: dict[int, _Match] = {}
        for qtoks, penalty in self._queries(term):
            hits = [self._token_hits(store, q) for q in qtoks]
            joined = [{form for form in variants(q) if form in store.bigrams} for q in qtoks]
            id_sets: list[set[int]] = []
            for word_hits, word_joined in zip(hits, joined):
                ids: set[int] = set()
                for tok in word_hits:
                    ids.update(store.postings[tok])
                for bigram in word_joined:
                    ids.update(store.bigrams[bigram])
                id_sets.append(ids)
            candidates = set.intersection(*id_sets) if id_sets else set()
            partial = False
            if not candidates and len(qtoks) > 1:
                candidates = set.union(*id_sets)                  # a descriptor is dropped: "verse gember"
                partial = True
            qforms: set[str] = set()
            for q in qtoks:
                qforms |= variants(q)
            for pid in candidates:
                match = _score(store.products[pid], qtoks, hits, joined, qforms, partial)
                if match is None:
                    continue
                match.score = round(match.score - penalty, 2)
                if match.score < MIN_SCORE:
                    continue
                old = best.get(pid)
                if old is None or match.score > old.score:
                    best[pid] = match
        ranked = sorted(best.values(), key=lambda m: (-m.score, len(m.product.name), m.product.price))
        return ranked[:limit]

    # ── Cost ─────────────────────────────────────────────────────────────────

    def estimate(self, store: str, term: str, amount: float | None, unit: str, *,
                 alt_terms: Sequence[str] = (), prefer: str | None = None,
                 piece_g: float | None = None) -> Estimate:
        """The cheapest way to cover ``amount unit`` of ``term`` among the best plain matches.

        ``term`` is a Dutch supermarket search term ("kipfilet"); ``alt_terms``
        are tried in order when it finds nothing, and a product found that way
        is at most "approximate". ``unit`` is "g", "ml" or "piece". With
        ``amount`` None the need is unquantified: one pack is assumed, ``used``
        equals ``pay`` and the status is at most "approximate".

        ``prefer`` is the ``key`` of a product the household chose earlier. It
        is used when this store still sells it (``chosen`` is then True);
        otherwise a note says so and the automatic pick is returned.
        ``piece_g`` is the weight in grams of one piece as the recipe means it,
        when the caller knows better than the built-in table.

        Never raises for bad input: the answer is then a "none" estimate whose
        ``notes`` say why.
        """
        st = self._stores.get(store) if isinstance(store, str) else None
        if st is None:
            return Estimate(notes=[_NOTE_NO_STORE])
        if amount is not None and not _valid_need(amount, unit):
            return Estimate(notes=[_NOTE_BAD_NEED])
        need = float(amount) if amount is not None else None

        if isinstance(alt_terms, str):
            alt_terms = (alt_terms,)
        terms = [t.strip()[:MAX_TERM_LEN] for t in (term, *tuple(alt_terms)[:MAX_ALT_TERMS])
                 if isinstance(t, str) and t.strip()]
        ranked: list[_Match] = []
        found = 0
        for i, candidate in enumerate(terms):
            matches = [m for m in self._search(st, candidate) if m.product.unit_price_ok()]
            acceptable = any(m.plain for m in matches)
            if matches and (not ranked or acceptable):
                ranked, found = matches, i
            if acceptable:
                break
        # Only a plain match is picked automatically; the others stay on offer as alternatives.
        plain = [m for m in ranked if m.plain]
        by_alt = bool(plain) and found > 0

        # The recipe's piece belongs to the term asked for, the shop's piece to the one found.
        asked = terms[:1]
        matched = terms[found:found + 1] if by_alt else []
        piece_w = _positive(piece_g) or _first_weight(asked + matched, PIECE_G)
        shop_w = _first_weight(matched + asked, SHOP_PIECE_G)

        notes: list[str] = []
        pid = st.by_link.get(prefer) if isinstance(prefer, str) and prefer else None
        if pid is not None:
            product = st.products[pid]
            cover = _cover(product, need, unit, piece_w, shop_w) if need is not None else None
            est = _priced(st, product, cover, "exact", need is None)
            est.chosen = True
        else:
            if isinstance(prefer, str) and prefer:
                notes.append(_NOTE_PREFER_GONE)
            if not plain:
                notes.append(_NOTE_ONLY_WEAK if ranked else _NOTE_NO_MATCH)
                return Estimate(notes=notes, alternatives=_alternatives(ranked, None))
            match, cover = _cheapest(plain, need, unit, piece_w, shop_w)
            product = match.product
            est = _priced(st, product, cover, "exact" if match.exact and not by_alt else "approximate", need is None)
            if by_alt:
                notes.append(f"Nothing was found for “{terms[0]}”; this is a match for “{terms[found]}”.")
        est.notes = notes + est.notes
        est.alternatives = _alternatives(ranked, product)
        return est


# ── Loading one row ──────────────────────────────────────────────────────────

def _add_product(store: _Store, item: object) -> str | None:
    """Validate one dataset row and index it; returns the reason when it is dropped."""
    if not isinstance(item, dict):
        return "not-an-object"
    name = item.get("n")
    if not isinstance(name, str):
        return "name-not-a-string"
    name = " ".join(name.split())
    if not name or len(name) > MAX_NAME_LEN:
        return "name-empty-or-too-long"
    price = item.get("p")
    if isinstance(price, bool) or not isinstance(price, (int, float)):
        return "price-not-a-number"
    try:
        price = float(price)
    except OverflowError:  # a 400-digit JSON integer
        return "price-out-of-range"
    if not math.isfinite(price) or not MIN_PRICE <= price <= MAX_PRICE:
        return "price-out-of-range"
    link = item.get("l")
    # The link is appended to the store's URL prefix, so it must stay a relative path.
    if not isinstance(link, str) or len(link) > MAX_LINK_LEN or "://" in link or link.startswith("/") \
            or any(c.isspace() for c in link):
        link = ""
    size_text = item.get("s")
    size = parse_size(size_text.strip()[:80]) if isinstance(size_text, str) else Size()
    clean, name_size = parse_name_size(name)
    for unit in ("g", "ml"):
        # Jumbo: "Alpro Sojadrink 3 x 250 ml" with size "250 ml" and the price of the three.
        # When both give the same unit and disagree, the one written as a multipack wins.
        a, b = getattr(size, unit), getattr(name_size, unit)
        if a and b and name_size.multi and not size.multi and b > 1.25 * a:
            setattr(size, unit, b)
    for unit in UNITS:
        if getattr(size, unit) is None and getattr(name_size, unit) is not None:
            # A weight in the name next to a volume in the size field is the same pack
            # described twice: keep the field and only add what it cannot know (a count).
            if unit != "piece" and (size.g is not None or size.ml is not None):
                continue
            setattr(size, unit, getattr(name_size, unit))
    tokens = tokenize(clean)
    house = False
    for brand in _HOUSE_BRANDS.get(store.id, ()):
        if tokens and tokens[0] == brand:
            house = True
            tokens = tokens[1:]
    if not tokens:
        return "name-without-words"
    # "N pers" marks a meal kit only in the size field: in a name it is a serving
    # hint on a plain product ("Jumbo Witlof - 2-3 Personen - 500g").
    product = _Product(name=name, link=link, price=round(price, 2), g=size.g, ml=size.ml, piece=size.piece,
                       loose=size.loose, servings=size.servings, tokens=tuple(tokens), house=house)
    pid = len(store.products)
    store.products.append(product)
    if link:
        store.by_link.setdefault(link, pid)
    for tok in dict.fromkeys(tokens):
        store.postings.setdefault(tok, []).append(pid)
    for joined in dict.fromkeys(a + b for a, b in zip(tokens, tokens[1:])):
        store.bigrams.setdefault(joined, []).append(pid)
    return None


# ── Scoring one product ──────────────────────────────────────────────────────

def _score(p: _Product, qtoks: list[str], hits: list[_Hits], joined: list[set[str]],
           qforms: set[str], partial: bool) -> _Match | None:
    """How well a product's name answers the query words; None when it does not."""
    toks = p.tokens
    matched: set[int] = set()
    quals: list[float] = []
    whole = True
    missing = 0
    for q, word_hits, word_joined in zip(qtoks, hits, joined):
        best_q, best_whole, best_pos = 0.0, False, ()
        for i, tok in enumerate(toks):
            hit = word_hits.get(tok)
            if hit and hit[0] > best_q:
                best_q, best_whole, best_pos = hit[0], hit[1], (i,)
        if word_joined and best_q < _Q_JOINED:
            for i in range(len(toks) - 1):
                if toks[i] + toks[i + 1] in word_joined:
                    best_q, best_whole, best_pos = _Q_JOINED, True, (i, i + 1)
                    break
        if not best_pos:
            if q not in _NEUTRAL and q not in _CUT_FORMS:
                return None                                       # "zure room" must not become "kookroom"
            missing += 1
            continue
        quals.append(best_q)
        whole = whole and best_whole
        matched.update(best_pos)
    if not matched or (missing and not partial):
        return None
    score = 100.0 * sum(quals) / len(quals) - 28.0 * missing
    first, last = min(matched), max(matched)
    soft = 0.0  # the small penalties, capped together
    hard = 0.0  # the single worst "this is another product" penalty
    connector_before = connector_after = False
    for i, tok in enumerate(toks):
        if i in matched or tok in qforms:
            continue  # a penalty word the query itself asks for is not penalised
        if tok in _CONNECTORS:
            if 0 < i < first:
                connector_before = True
            elif i > last and not (i + 1 < len(toks) and toks[i + 1] in _PACKING):
                connector_after = True
            continue
        if i > last and tok in _PACKING and toks[i - 1] in _CONNECTORS:
            soft += 1.0                                           # "in water", "op sap"
            continue
        if _HYPERNYM_OK.get(tok, _EMPTY) & qforms:
            soft += 1.0                                           # "Feta Kaas", "Penne Pasta"
        elif tok in _NONFOOD or any(stem in tok for stem in _NONFOOD_STEMS):
            hard = max(hard, 60.0)
        elif tok in _SUBSTITUTE:
            hard = max(hard, 40.0)
        elif tok in _PREPARED:
            hard = max(hard, 30.0)
        elif (i > first and tok in _HEAD_NOUNS) or _is_other_product(tok):
            hard = max(hard, 30.0)                                # "Komijn Kaas", "tomatensoep"
        elif tok in _PROCESSED:
            soft += 12.0
        elif tok in _FOOD_FORMS:
            soft += 12.0                                          # a second ingredient: a mixture
        elif tok in _NEUTRAL or tok.isdigit() or len(tok) == 1:
            soft += 1.0
        elif tok in _COLOURS:
            soft += 3.0
        elif tok == "mix":
            soft += 4.0                                           # "Paprika Mix 3 Stuks" is fine
        elif tok == "gezouten":
            soft += 3.0                                           # cooking wants the unsalted one
        elif tok in _CUT_FORMS:
            soft += 6.0
        elif i < first:
            soft += 4.0 if i == 0 and not p.house else 7.0        # a brand, or a variety: "Roma tomaten"
        else:
            soft += 10.0                                          # after the noun: a flavour, dish or form
    for i in matched:                                             # "0% suiker", "suiker toegevoegd"
        if any(tok in _NEGATORS for tok in toks[max(0, i - 2):i] + toks[i + 1:i + 2]):
            hard = max(hard, 45.0)
            break
    score -= min(soft, 30.0) + hard
    if connector_before:
        score -= 35.0                                             # "gehakt met ui": ui is a side note
    elif connector_after:
        score -= 10.0                                             # "kipfilet met kruiden"
    if p.servings:
        score -= 40.0                                             # a meal kit
    if p.house:
        score += 6.0
    if first == 0:
        score += 3.0
    score -= 0.08 * sum(len(tok) + 1 for tok in toks)
    # A word that only matched as the modifier of another head ("wijn" in "wijnazijn")
    # names a different product, however well the other words fit.
    plain = not (hard or connector_before or p.servings) and min(quals) > _Q_MODIFIER_BAD
    return _Match(product=p, score=round(score, 2), exact=whole and not missing and score >= EXACT_SCORE,
                  plain=plain)


# ── Costing ──────────────────────────────────────────────────────────────────

def _valid_need(amount: object, unit: object) -> bool:
    return (unit in UNITS and not isinstance(amount, bool) and isinstance(amount, (int, float))
            and 0 < amount < MAX_NEED)


def _positive(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if 0 < value < 100_000 else None


def _cover(p: _Product, need: float, unit: str, piece_w: float | None, shop_w: float | None) -> _Cover | None:
    """How many packs of ``p`` cover the need; None when the units cannot be bridged.

    ``piece_w`` is the weight of a piece as the recipe means it, ``shop_w`` of a
    piece as the shop sells it where that differs (a garlic bulb, not a clove).
    """
    notes: list[str] = []
    pieces = p.piece
    if p.g is None and p.ml is None and pieces is None:
        pieces = 1.0  # "Jumbo Komkommer" has no size anywhere: it is sold per piece
        notes.append(_NOTE_NO_SIZE)
    pack: float | None = None
    unit_ok = True
    if unit in ("g", "ml"):
        other = "ml" if unit == "g" else "g"
        weight = shop_w or piece_w
        if p.amount(unit):
            pack = p.amount(unit)
        elif p.amount(other):
            pack = p.amount(other)
            notes.append(_NOTE_DENSITY)
        elif pieces and weight:
            pack = pieces * weight
            notes.append(f"Sold per piece; one piece is taken as about {weight:g} g.")
    elif pieces and not (shop_w and piece_w and shop_w != piece_w):
        pack = pieces
    elif piece_w and (p.g or p.ml):
        need *= piece_w
        pack = p.g or p.ml
        notes.append(f"One piece is taken as about {piece_w:g} g.")
        unit_ok = p.g is not None  # a piece of produce is not sold by the litre
    elif piece_w and shop_w and pieces:
        need *= piece_w
        pack = pieces * shop_w
        notes.append(f"A piece in the recipe is taken as about {piece_w:g} g, "
                     f"a piece in the shop as about {shop_w:g} g.")
    if not pack or pack <= 0:
        return None
    if p.loose:
        return _Cover(packs=need / pack, used=1.0, notes=notes + [_NOTE_LOOSE], assumed=bool(notes),
                      unit_ok=unit_ok, loose=True)
    packs = max(1, math.ceil(need / pack - _PACK_TOLERANCE))
    return _Cover(packs=float(packs), used=min(1.0, need / (packs * pack)), notes=notes, assumed=bool(notes),
                  unit_ok=unit_ok)


def _cheapest(ranked: list[_Match], need: float | None, unit: str, piece_w: float | None,
              shop_w: float | None) -> tuple[_Match, _Cover | None]:
    """Pick among the matches close to the best one: the lowest bill wins.

    Match quality is not traded for pennies: every point below the best match
    makes a product count as ``_SCORE_PRICE`` dearer in the comparison. The
    cover is None when no pack size could be compared with the need.
    """
    top = ranked[0].score
    pool = [m for m in ranked if m.score >= top - _COST_WINDOW][:_COST_CANDIDATES]
    options: list[tuple[bool, float, float, int]] = []
    covers: list[_Cover | None] = []
    for i, m in enumerate(pool):
        cover = _cover(m.product, need, unit, piece_w, shop_w) if need is not None else None
        covers.append(cover)
        if need is not None and cover is None:
            continue
        pay = round((cover.packs if cover else 1.0) * m.product.price, 2)
        weighted = pay * (1.0 + _SCORE_PRICE * (top - m.score))
        options.append((cover is not None and not cover.unit_ok, weighted, -m.score, i))
    if not options:
        return pool[0], None
    winner = min(options)[3]
    return pool[winner], covers[winner]


def _priced(store: _Store, p: _Product, cover: _Cover | None, status: str, unquantified: bool) -> Estimate:
    est = Estimate(status=status, product=p.name, key=p.link, size=p.size_text(), price=p.price, url=store.url(p))
    if cover is None:
        est.packs = 1
        est.pay = est.used = p.price
        est.status = "approximate"
        est.notes = [_NOTE_NO_AMOUNT if unquantified else _NOTE_NO_CONVERSION]
        return est
    est.packs = 1 if cover.loose else int(cover.packs)
    est.pay = round(cover.packs * p.price, 2)
    est.used = min(est.pay, round(est.pay * cover.used, 2))
    est.notes = list(cover.notes)
    if cover.assumed:
        est.status = "approximate"
    return est


def _alternatives(ranked: list[_Match], picked: _Product | None) -> list[dict[str, str | float]]:
    """The best few products for the swap control, always holding the picked one."""
    products = [m.product for m in ranked[:_ALTERNATIVES]]
    if picked is not None and all(p is not picked for p in products):
        products = products[:_ALTERNATIVES - 1] + [picked]
    return [{"key": p.link, "product": p.name, "size": p.size_text(), "price": p.price} for p in products]


# ── Cross-store sanity ───────────────────────────────────────────────────────

IMPLAUSIBLE_GAP = 0.40      # one store this much below the other for the same need


def implausible(estimates_by_store: Mapping[str, Estimate]) -> str | None:
    """A soft warning when two confident estimates for one need are far apart.

    House-brand prices of the two stores are normally within a few percent, so
    a store that is 40 % or more below the other for the same need has usually
    matched a different product or carries a mis-scraped price. Estimates that
    are not "exact" already tell the user to look. Returns None when there is
    nothing to say, and when the household chose every product itself.
    """
    exact = [(sid, est) for sid, est in estimates_by_store.items() if est.status == "exact" and est.pay > 0]
    if len(exact) < 2 or all(est.chosen for _sid, est in exact):
        return None
    cheap_id, cheap = min(exact, key=lambda pair: pair[1].pay)
    dear_id, dear = max(exact, key=lambda pair: pair[1].pay)
    gap = 1.0 - cheap.pay / dear.pay
    if gap < IMPLAUSIBLE_GAP - 1e-9:
        return None
    return (f"{STORE_NAMES.get(cheap_id, cheap_id)} is {round(gap * 100)}% cheaper than "
            f"{STORE_NAMES.get(dear_id, dear_id)} for this item: check the product")
