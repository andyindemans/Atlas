"""Everything the service knows about a recipe that TheMealDB does not say.

The API gives a title, a category, free-text measures and a method: no
servings, cooking time, diet, allergens or equipment. This module derives
them with plain rules, so that filtering never depends on the language
model. The rules were developed against the whole catalogue (793 meals,
December 2026) and hand-checked on samples: allergens from ingredient names
are right about 97% of the time, and every miss in the sample was an
ingredient named only in the method, which is why the method is scanned too.

``build(raw)`` turns one raw meal into a ``Recipe``; ``fits``, ``uses``,
``missing`` and ``matches`` answer the questions the menu planner asks.
"""
from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field

from . import catalog
from .measures import defrac, norm, parse_measure

# Stored next to derived data: bump when a rule changes what a recipe is.
RULES_VERSION = "1"


def ingredients(meal: dict) -> list[tuple[str, str]]:
    """(name, measure) for every filled ingredient slot, in recipe order."""
    out = []
    for i in range(1, 21):
        name = (meal.get(f"strIngredient{i}") or "").strip()
        if name:
            out.append((name, (meal.get(f"strMeasure{i}") or "").strip()))
    return out


def _rx(words: Iterable[str]) -> re.Pattern[str]:
    return re.compile(r"(?<![a-z])(?:" + "|".join(words) + r")(?![a-z])")


# ── Allergens ──
# Each allergen: SAFE phrases are blanked first, then CONTAINS / MAY keyword regexes are searched
# in the normalised ingredient NAME (never in the instructions).

A_SAFE = {
    "gluten": [r"(?:rice|corn|maize|almond|chickpea|gram|cassava|tapioca|potato|coconut|buckwheat|sticky rice|glutinous rice) flour",
               r"corn ?flour", r"buckwheat(?: flour)?", r"glutinous rice", r"rice flour pancakes?",
               r"(?:brown |flat |vermicelli |thin )?rice (?:stick )?noodles?", r"rice vermicelli", r"vermicelli rice noodles",
               r"glass noodles?", r"rice paper(?: sheets)?", r"corn tortillas?", r"hard taco shells?", r"corn arepa",
               r"bread ?fruit", r"gingerbread spice", r"cassava bread", r"gluten[- ]free [a-z ]+", r"tamari",
               r"ginger ale", r"malt(?:ed)? ?(?:ose|itol)"],
    "dairy": [r"coconut (?:milk|cream|butter)", r"cream(?:ed)? coconut", r"unsweetened coconut milk",
              r"(?:almond|soya?|oat|rice|vegetable|plant|cashew) mill?k", r"cream of tartar", r"creamed corn",
              r"(?:peanut|cocoa|almond|cashew|nut|apple|shea) butter", r"butter ?beans?", r"butternut(?: squash)?",
              r"butter(?:head)? lettuce", r"vegan [a-z]+", r"salad cream", r"cream crackers?"],
    "eggs": [r"egg ?plants?", r"flax eggs?", r"vegan [a-z]+", r"custard powder", r"egg[- ]free [a-z]+",
             r"(?:brown |flat |vermicelli |thin )?rice (?:stick )?noodles?", r"vermicelli rice noodles", r"udon noodles",
             r"glass noodles?", r"rice flour pancakes?"],
    "peanuts": [],
    "tree_nuts": [r"water chestnuts?", r"chestnut mushrooms?", r"nutmeg", r"butternut(?: squash)?", r"coconut[a-z]*",
                  r"dough ?nuts?", r"pea ?nuts?(?: butter| oil| brittle| cookies)?", r"ground ?nut oil", r"grape nut cereal",
                  r"pineapple[a-z ]*"],
    "soy": [],
    "fish": [r"shell ?fish", r"craw ?fish", r"cray ?fish", r"cuttle ?fish", r"jelly ?fish"],
    "shellfish": [r"oyster mushrooms?", r"scallions?"],
}
A_CONTAINS = {
    "gluten": ["flour", "wheat", "bread", "breads", "breadcrumbs?", "baguettes?", "ciabatta", "pitt?a", "naan", "buns?",
               "toast", "muffins?", "brioche", "croissants?", "croutons?", "tortillas?", "wraps?", "pasta", "spaghetti",
               "macaroni", "penne", "rigatoni", "fettucc?ine", "linguine", "farfalle", "lasagn[ea]", "tagliatelle",
               "paccheri", "orzo", "cannelloni", "ravioli", "gnocchi", "vermicelli", "noodles?", "udon", "ramen", "soba",
               "couscous", "bulgh?ur", "semolina", "freekeh", "farro", "spelt", "barley", "rye", "seitan", "pastry",
               "filo", "phyllo", "wonton", "egg rolls?", "egg roll wrappers", "dumplings?", "biscuits?", "cookies?",
               "crackers?", "graham", "pretzels?", "oreo", "panko", "beer", "stout", "ale", "lager", "malt", "soy sauce",
               "hoisin", "teriyaki", "doubanjiang", "gochujang", "chilli bean paste", "worcestershire", "gravy",
               "christmas pudding", "tempura", "rice krispies", "grape nut", "mars bar", "knafeh", "sevaiiya",
               "yorkshire pudding", "sponge", "cake", "farine", "matzo", "bagels?", "crumpets?"],
    "dairy": ["milk", "buttermilk", "butter", "(?<!oreo )cream", "creme fraiche", "cheese", "cheddar", "mozz?arella", "parmesan",
              "parmigiano[a-z -]*", "pecorino", "feta", "ricotta", "mascarpone", "gruyere", "brie", "stilton", "gouda",
              "emmentaler?", "manchego", "halloumi", "paneer", "queso", "monterey jack", "colby", "gorgonzola",
              "camembert", "roquefort", "provolone", "burrata", "quark", "fromage frais", "yogh?urt", "ghee", "custard",
              "dulce de leche", "malai", "whey", "curds?", "kefir", "labneh?", "bryndza", "vasterbottensost",
              "panquehue", "toffee[a-z ]*", "fudge", "mars bar", "brioche", "croissants?", "pesto", "ice cream",
              "white chocolate[a-z ]*", "milk chocolate", "caramel", "chive dip", "bechamel", "tzatziki"],
    "eggs": ["eggs?", "yolks?", "mayonnaise", "mayo", "aioli", "meringues?", "meringue nests", "hollandaise",
             "tartare sauce", "brioche", "challah", "mars bar", "christmas pudding", "salad cream"],
    "peanuts": ["peanuts?", "ground ?nut", "monkey nuts", "satay"],
    "tree_nuts": ["almonds?", "marzipan", "frangipane", "amarett[io]", "cashews?", "walnuts?", "pecans?", "pistachios?",
                  "hazel ?nuts?", "hazlenuts?", "filberts?", "macadamias?", "brazil nuts?", "chestnuts?", "pine ?nuts?",
                  "pine kernels?", "praline", "nougat", "nougatine", "nutella", "pesto", "nuts?"],
    "soy": ["soya?", "soy sauce", "soya? beans?", "soybeans?", "tofu", "tempeh", "edamame", "miso", "hoisin", "teriyaki",
            "doubanjiang", "chilli bean paste", "fermented black beans", "gochujang", "kecap", "tamari"],
    "fish": ["fish", "codfish", "saltfish", "monkfish", "swordfish", "salmon", "cod", "haddock", "hake", "mackerel",
             "tuna", "trout", "herrings?", "sardines?", "pilchards?", "anchov(?:y|ies)", "barramundi", "sea ?bass",
             "snapper", "tilapia", "pollock", "halibut", "kippers?", "eel", "bream", "plaice", "turbot", "bonito",
             "dashi", "caviar", "roe", "surimi", "worcestershire", "prahok", "seafood", "thai chilli jam", "bulljaw"],
    "shellfish": ["shell ?fish", "prawns?", "shrimps?", "crabs?", "lobsters?", "crayfish", "crawfish", "langoustines?",
                  "scampi", "mussels?", "clams?", "oysters?", "scallops?", "squid", "calamari", "octopus", "cuttlefish",
                  "conchs?", "cockles?", "whelks?", "snails?", "escargots?", "abalone", "seafood", "thai chilli jam"],
}
A_MAY = {
    "gluten": ["oats?", "oatmeal", "sausages?", "kielbasa", "kabanos", "black pudding", "haggis", "stock cubes?",
               "bouillon[a-z ]*", "stock concentrate", "suet", "mincemeat", "oyster sauce", "doner meat", "falafel",
               "mixed grain", "enchilada sauce", "(?<!potato )(?<!corn )starch"],
    "dairy": ["chocolate[a-z ]*", "digestive biscuits", "maria cookies", "peanut cookies", "naan(?: bread)?",
              "puff pastry", "shortcrust pastry", "[a-z ]*shortcrust pastry", "margarine", "christmas pudding",
              "nougatine", "oreo[a-z ]*", "garlic sauce"],
    "eggs": ["custard", "noodles", "wonton skin", "lasagne sheets", "marzipan", "ice cream", "nougat", "cake",
             "sponge", "garlic sauce", "peanut cookies"],
    "peanuts": ["mixed nuts", "chinese sesame sauce"],
    "tree_nuts": ["mincemeat", "christmas pudding", "turkish delight", "dukkah", "ground mahleb"],
    "soy": ["oyster sauce", "stock cubes?", "bouillon[a-z ]*", "chocolate[a-z ]*", "mars bar", "oreo[a-z ]*",
            "vegan butter", "vegetable shortening"],
    "fish": ["(?:thai )?(?:red|green|panang|massaman|yellow) curry paste", "kimchi", "barbeque sauce", "bbq sauce"],
    "shellfish": ["(?:thai )?(?:red|green|panang|massaman|yellow) curry paste", "kimchi"],
}
ALLERGENS = list(A_CONTAINS)
_A = {a: (re.compile("|".join(A_SAFE[a])) if A_SAFE[a] else None, _rx(A_CONTAINS[a]), _rx(A_MAY[a])) for a in ALLERGENS}


def ingredient_allergens(name: str) -> dict[str, str]:
    """-> {allergen: 'contains' | 'may'} for one ingredient name."""
    n = norm(name)
    out = {}
    for a, (safe, contains, may) in _A.items():
        t = safe.sub(" ", n) if safe else n
        if contains.search(t):
            out[a] = "contains"
        elif may.search(t):
            out[a] = "may"
    return out


def allergens(meal: dict) -> dict[str, dict[str, list[str]]]:
    res = {a: {"contains": [], "may": []} for a in ALLERGENS}
    for name, _ in ingredients(meal):
        for a, lvl in ingredient_allergens(name).items():
            res[a][lvl].append(name)
    return res


def allergen_flags(meal: dict, strict: bool = True) -> set[str]:
    """set of allergens; strict=True also counts 'may contain' hits."""
    r = allergens(meal)
    return {a for a in ALLERGENS if r[a]["contains"] or (strict and r[a]["may"])}


# ── Protein / diet ──

P_SAFE = re.compile(r"beef tomato(?:es)?|duck sauce|goat'?s?'? cheese|kidney beans?|turkish delight|"
                    r"oyster mushrooms?|scallions?|chicken of the woods|vegan [a-z]+|vegetable stock(?: cubes?)?")
P_MAIN = {
    "chicken": ["chicken[a-z ]*"],
    "beef": ["beef[a-z ]*", "[a-z ]*steak[a-z ]*", "brisket", "oxtail", "veal", "sirloin[a-z ]*", "chuck roast", "hind shank",
             "short ribs?", "doner meat", "ox cheek", "bresaola", "pastrami"],
    "pork": ["pork[a-z ]*", "[a-z ]*bacon[a-z ]*", "[a-z ]*ham", "gammon", "prosciutto", "pancetta", "chorizo", "[a-z ]*sausages?",
             "kielbasa", "[a-z ]*kabanos[a-z ]*", "salami", "pepperoni", "guanciale", "lardons?", "pigs? trotters?", "black pudding",
             "morcilla", "jamon[a-z ]*", "mortadella", "hot dogs?", "frankfurters?", "bratwurst"],
    "lamb": ["lamb[a-z ]*", "mutton", "doner meat"],
    "other_meat": ["turkey[a-z ]*", "duck[a-z ]*", "goose", "goat[a-z ]*", "rabbit", "venison", "quail", "pheasant",
                   "frogs? legs?", "tripe", "shredded meat", "meat"],
    "fish": ["fish[a-z ]*", "[a-z ]*fish", "[a-z ]*salmon", "[a-z ]*cod", "[a-z ]*haddock", "hake", "mackerel", "tuna", "[a-z ]*trout",
             "herrings?", "sardines?", "pilchards?", "anchov(?:y|ies)[a-z ]*", "barramundi", "sea ?bass[a-z ]*", "[a-z ]*snapper",
             "tilapia", "pollock", "halibut", "kippers?", "eel", "bream", "plaice", "turbot", "[a-z ]*bulljaw"],
    "shellfish": ["[a-z ]*prawns?", "[a-z ]*shrimps?", "crabs?[a-z ]*", "lobsters?", "crayfish", "crawfish", "langoustines?", "scampi",
                  "mussels?", "clams?", "oysters?", "scallops?", "[a-z ]*squid", "calamari", "octopus", "cuttlefish",
                  "conchs?", "cockles?", "snails?", "[a-z ]*seafood mix"],
}
# flavourings / fats / stocks: animal-derived but not "the meat on the plate"
P_TRACE = {
    "chicken": [r"chicken (?:stock|broth|bouillon)[a-z ]*"],
    "beef": [r"(?:[a-z ]+ )?beef (?:stock|broth|bouillon|gravy)[a-z ]*", r"suet", r"beef dripping", r"bone marrow"],
    "pork": [r"lard", r"gelatine?(?: leafs?| leaves| powder)?", r"unflavoured gelatin"],
    "lamb": [r"lamb (?:stock|fat)"],
    "other_meat": [r"goose fat", r"duck fat", r"bouillon cubes", r"stock cubes?", r"meat stock"],
    "fish": [r"(?:thai )?fish sauce", r"fish stock", r"worcestershire(?: sauce)?", r"prahok", r"thai chilli jam",
             r"seafood stock", r"dashi", r"bonito[a-z ]*"],
    "shellfish": [r"oyster sauce", r"shrimp (?:paste|stock)", r"dried shrimp", r"seafood stock", r"thai chilli jam",
                  r"(?:thai )?(?:red|green|panang|massaman|yellow) curry paste"],
}
_P_MAIN = {k: _rx(v) for k, v in P_MAIN.items()}
_P_TRACE = {k: re.compile(r"^(?:" + "|".join(v) + r")$") for k, v in P_TRACE.items()}
CATEGORY_PROTEIN = {"Beef": "beef", "Chicken": "chicken", "Pork": "pork", "Lamb": "lamb", "Goat": "other_meat"}
HIDDEN_MEAT = {
    "chicken": r"\bchicken (?:breasts?|thighs?|pieces|legs?|wings?|meat)\b|\bthe chicken\b",
    "beef": r"\bthe (?:beef|steaks?|mince|meat)\b|\bground beef\b|\bminced beef\b",
    "pork": r"\bthe (?:pork|bacon|ham|sausages?|chorizo)\b|\bbacon\b|\bpancetta\b",
    "lamb": r"\bthe lamb\b|\blamb (?:mince|chops?|shoulder|leg)\b",
}
NON_VEGAN = re.compile(r"(?<![a-z])(?:honey|clear honey)(?![a-z])")


def proteins(meal: dict) -> dict:
    main, trace, why = set(), set(), {}
    for name, _ in ingredients(meal):
        n = P_SAFE.sub(" ", norm(name)).strip()
        if not n:
            continue
        hit_trace = False
        for p, rx in _P_TRACE.items():
            if rx.match(n):
                trace.add(p)
                why.setdefault(p, []).append(name + "*")
                hit_trace = True
        if hit_trace:
            continue
        for p, rx in _P_MAIN.items():
            if rx.search(n):
                main.add(p)
                why.setdefault(p, []).append(name)
    cat = meal.get("strCategory")
    # Category prior only as a fallback, and only when title/instructions confirm it: the ingredient list is
    # sometimes incomplete ("Sushi", "Beef Mandi"), and the category is sometimes wrong ("Vegetable Shepherds Pie" = Beef).
    text = norm((meal.get("strMeal") or "") + " " + (meal.get("strInstructions") or ""))
    uncertain = False
    if not main and cat in CATEGORY_PROTEIN:
        p = CATEGORY_PROTEIN[cat]
        if _P_MAIN[p].search(P_SAFE.sub(" ", text)) or re.search(r"\b(?:meat|ribs?|belly|mince|steaks?)\b", text):
            main.add(p)
            why.setdefault(p, []).append(f"[category {cat} + text]")
        else:
            uncertain = True
    if cat == "Seafood" and not (main & {"fish", "shellfish"}):
        hit = [p for p in ("fish", "shellfish") if _P_MAIN[p].search(P_SAFE.sub(" ", text))] or ["fish"]
        for p in hit:
            main.add(p)
            why.setdefault(p, []).append("[category Seafood + text]")
    if not main:                                             # meat named only in the method ("add the bacon")
        hidden = [p for p in ("chicken", "beef", "pork", "lamb") if re.search(HIDDEN_MEAT[p], P_SAFE.sub(" ", text))]
        if hidden:
            uncertain = True
            why["hidden?"] = hidden
    animals = main | trace
    al = allergen_flags(meal, strict=False)
    honey = any(NON_VEGAN.search(norm(n)) for n, _ in ingredients(meal))
    if not animals:
        diet = "vegan" if not ({"dairy", "eggs"} & al) and not honey else "vegetarian"
    elif animals <= {"fish", "shellfish"}:
        diet = "pescatarian"
    else:
        diet = "meat"
    return {"main": main, "trace": trace - main, "diet": diet, "why": why, "uncertain": uncertain}




# ── Appliances ──

_CLEAN = [
    (r"baking (?:powder|soda|sheets?|trays?|paper|parchment|tins?|dish(?:es)?|pans?|beans|potato(?:es)?)|bicarbonate of soda", " tray "),
    (r"(?:no|without(?: a)?|don'?t need a) (?:mixer|blender|food processor|oven)(?: needed| required)?", " "),
    (r"(?:heat|bring) (?:the |your )?oil to \d{3} ?°? ?[cf]?", " heat oil "),
    (r"turn (?:up|down) the (?:heat|oven|temperature) to \d{3}", " adjust-oven "),
    (r"dutch[- ]oven", " heavy-pot "),
    (r"tomato pur[ee]e|pumpkin pur[ee]e", " "),
    (r"barbe[cq]ue sauce|bbq sauce", " "),
    (r"(?:roast(?:ed)?|toasted) (?:peanuts?|peppers?|red peppers?|garlic|almonds|nuts|cashews|sesame|vegetables|chicken|beef|pork|lamb)", " "),
    (r"(?:fried|crispy fried) (?:onions?|shallots?|eggs?|rice|bread|plantains?)", " "),
    (r"(?:boiled|hard-boiled|hard boiled|soft-boiled) (?:eggs?|potatoes|rice)", " "),
    (r"grilled (?:cheese|peppers?)", " "),
    (r"pan ?cakes?", " "),
    (r"crock[- ]?pots?", " slow-cooker "), (r"instant[- ]?pots?", " pressure-cooker "),
]
APPLIANCE_RX = {
    "oven": r"\bovens?\b|\bpre-?heat(?:ed)? (?:the |your |an? )?oven|\bbak(?:e|es|ed|ing)\b|\broast(?:s|ing)? (?:the|for|in|until|them|it|at|uncovered|covered)\b"
            r"|\broast(?:ing)? (?:tin|tray|pan|dish)\b|\bgas ?(?:mark )?\d\b|\bfan ?\d{3}\b|\d{3} ?° ?[cf]?/? ?(?:fan|gas)|\bbake blind\b|\badjust-oven\b",
    "hob": r"\bsimmer|\bboil(?:s|ed|ing)?\b|\b(?:stir|pan|shallow|deep)?[- ]?fr(?:y|ies|ied|ying)\b|\bsaut[e]|\bsauce ?pan|\bskillet|\bwok\b"
           r"|\b(?:frying|fry|saute|sauce|griddle|grill|heavy|large|small|medium|deep|shallow|same|hot|dry|non-?stick) pan\b"
           r"|\bpot\b|\bheavy-pot\b|\b(?:low|medium|high|moderate|gentle)(?:[- ](?:low|high))? (?:heat|flame)\b|\bover (?:a |the )?(?:heat|flame)\b"
           r"|\bto (?:a|the) boil\b|\bsear(?:ed|ing)?\b|\bstove(?:top)?\b|\bhob\b|\bburner\b|\bgriddle|\bpoach|\bblanch"
           r"|\bheat (?:the |some |a little |up )?(?:[a-z]+ )?(?:oil|butter|ghee)\b|\b(?:from|off) the heat\b|\b(?:reduce|lower|turn (?:up|down)) the heat\b|\bcarameli[sz]e",
    "grill": r"\bgrill(?:s|ed|ing)?\b(?! pan)|\bbroil(?:er|ed|ing)?\b",
    "barbecue": r"\bbarbe[cq]ue[ds]?\b|\bbbq\b|\bcharcoal\b|\bcoals\b|\bsmoker\b",
    "air_fryer": r"\bair[- ]?fr(?:y|yer|yers|ying|ied)\b",
    "microwave": r"\bmicrowav",
    "blender": r"\bblender|\bfood[- ]processor|\bblitz|\bliquidi[sz]e|\bwhi[zs]z|\bblend(?:ed|ing)?\b(?= (?:until|to a|into a|in a|in batches|the soup|the sauce|the mixture|everything|all|it|them|with a|on high|well until))"
               r"|\bpur[e]e(?:d|ing)?\b|\bprocess(?:or)? (?:until|to a)\b|\bpulse\b|\bspice (?:grinder|mill)\b|\bmini chopper",
    "mixer": r"\b(?:stand|electric|hand|handheld) (?:mixer|whisk|beaters?)\b|\bmixer\b",
    "slow_cooker": r"\bslow[- ]?cooker",
    "pressure_cooker": r"\bpressure[- ]?cook",
    "deep_fryer": r"\bdeep[- ]?(?:fat[- ]?)?fr(?:y|yer|ied|ying)\b|\bdeep[- ]?fat\b|\boil for deep",
    "steamer": r"\bsteamer\b|\bsteam(?:ed|ing)? (?:for|until|over)\b|\bbamboo steamer",
    "rice_cooker": r"\brice[- ]cooker",
    "freezer": r"\bfreez(?:e|er|ing)\b|\bfrozen until\b",
}
_AP = {k: re.compile(v) for k, v in APPLIANCE_RX.items()}
HARD = ("oven", "hob", "air_fryer", "slow_cooker", "pressure_cooker")
RARE = ("air_fryer", "slow_cooker", "pressure_cooker")
# the special appliance is offered as an alternative: "or slow cooker", "if using an air-fryer", "you can also use a ..."
ALT_BEFORE = re.compile(r"(?:\bor\b|if (?:you(?:'re| are)? )?using|can also use|i usually|optional(?:ly)?|alternativ\w*|"
                        r"(?:don'?t|do not) have(?: access to)?)[^.;:]{0,45}$")
# soft appliances can be replaced: {appliance: any of these makes the meal cookable}
SUBSTITUTE = {
    "grill": ("grill", "oven", "air_fryer", "barbecue", "hob"),   # UK grill = oven broiler; else griddle pan
    "barbecue": ("barbecue", "grill", "oven", "hob"),
    "deep_fryer": ("deep_fryer", "hob"),
    "blender": ("blender",),
    "mixer": ("mixer",),            # or by hand: treat as never blocking
    "steamer": ("steamer", "hob"),
    "rice_cooker": ("rice_cooker", "hob"),
    "freezer": ("freezer",),
    "microwave": ("microwave", "hob", "oven"),   # in this catalogue the microwave only ever melts / reheats
    "air_fryer": ("air_fryer", "oven", "hob"), "slow_cooker": ("slow_cooker", "hob", "oven"),
    "pressure_cooker": ("pressure_cooker", "hob"),
}


def appliance_text(meal: dict) -> str:
    t = norm(meal.get("strInstructions") or "")
    for pat, rep in _CLEAN:
        t = re.sub(pat, rep, t)
    return t


def appliances(meal: dict) -> dict:
    t = appliance_text(meal)
    title = norm(meal.get("strMeal") or "")
    found = {k for k, rx in _AP.items() if rx.search(t)}
    title = re.sub(r"crock[- ]?pot", "slow-cooker", re.sub(r"instant[- ]?pot", "pressure-cooker", title))
    optional = set()
    for k in RARE:
        hits = list(_AP[k].finditer(t))
        if _AP[k].search(title):
            found.add(k)
        if hits and any(ALT_BEFORE.search(t[max(0, h.start() - 60):h.start()]) for h in hits):
            optional.add(k)                                 # an alternative is described -> never blocks
    if "deep_fryer" in found and "air_fryer" in found and not re.search(r"\bdeep", t):
        found.discard("deep_fryer")
    return {"required": {k for k in found if k in HARD and k not in optional},
            "soft": {k for k in found if k not in HARD or k in optional},
            "all": found, "no_cook": not (found & {"oven", "hob", "grill", "barbecue", "air_fryer", "microwave",
                                                  "slow_cooker", "pressure_cooker", "deep_fryer", "steamer"})}




# ── Time & difficulty ──

_DUR = re.compile(
    r"(?P<a>\d+(?:[.,]\d+)?|\d+\s+\d/\d|\d/\d|an?|one|two|three|four|five|six|eight|ten|twelve|fifteen|twenty|thirty|forty|"
    r"forty-five|half an?|a few|several|a couple of|couple of)"
    r"(?:\s*(?:-|–|to|or)\s*(?P<b>\d+(?:[.,]\d+)?))?\s*(?:more |further |additional |another |extra )?"
    r"(?P<u>seconds?|secs?|minutes?|mins?|min|hours?|hrs?|hr|days?)\b"
    r"(?:\s*(?:and\s*)?(?P<c>\d+)\s*(?P<cu>minutes?|mins?))?")
_W = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "eight": 8, "ten": 10,
      "twelve": 12, "fifteen": 15, "twenty": 20, "thirty": 30, "forty": 40, "forty-five": 45, "half a": 0.5,
      "half an": 0.5, "a few": 3, "several": 5, "a couple of": 2, "couple of": 2}
STORAGE = re.compile(r"up to \d+ (?:days?|weeks?|months?)|(?:keeps?|store[ds]?|will keep|can be (?:kept|stored|frozen|made|prepared))\b.*"
                     r"(?:days?|weeks?|months?|ahead|advance)|\b(?:a day|days?|week) (?:ahead|in advance|before)\b|leftovers?\b|"
                     r"\bif you use\b|\bto make this recipe\b|\bvariation\b|\bwatch after\b")
HEADER = re.compile(r"(?:ready in|total(?: time)?)\s*:?\s*(?:(\d+)\s*(?:h|hr|hrs|hours?)\s*)?(?:(\d+)\s*(?:m|min|mins|minutes))?")
PASSIVE = re.compile(r"marinat|chill|refrigerat|fridge|freez|\brest\b|resting|\bstand\b|standing|\bcool|soak|\brise\b|rising|"
                     r"\bprove|proof|overnight|set aside|leave (?:it |them |the [a-z ]+)?(?:to|for)|infuse|ferment|brin(?:e|ing)|steep|"
                     r"\bsit\b|to set\b|until set\b|doubled in size|room temperature for|\bdays?\b|pickl")
UNATTENDED = re.compile(r"\bbak|\broast|\boven|simmer|slow[- ]?cook|pressure|brais|\bstew|cover(?:ed)? and cook|air ?fr|"
                        r"\bboil|\bsteam|\bgrill|\bcook (?:for|on low|on high)|\bcook,? covered")


def _f(x: str) -> float:
    x = x.strip()
    if x in _W:
        return _W[x]
    x = x.replace(",", ".")
    if " " in x and "/" in x:
        a, b = x.split()
        return float(a) + int(b[0]) / int(b[2])
    if "/" in x:
        return int(x[0]) / int(x[2])
    return float(x)


def durations(meal: dict) -> list[tuple[float, str, str]]:
    """[(minutes, kind, snippet)] kind in passive | unattended | attended."""
    t = norm(defrac(meal.get("strInstructions") or ""))
    t = re.sub(r"\b(one|two|three|four|five|six) and a half hours?", lambda m: f"{_W[m.group(1)] + 0.5} hours", t)
    t = re.sub(r"\b(\d+) and a half hours?", lambda m: f"{int(m.group(1)) + 0.5} hours", t)
    t = re.sub(r"\b(?:an|1) hour and a half\b|\b1 1/2 hours?\b", "1.5 hours", t)
    t = re.sub(r"\bhalf an hour\b", "30 minutes", t)
    t = re.sub(r"\b(\d+) ?mins?\s*(?:-|to)\s*1 ?(?:hr|hour)\b", r"\1-60 minutes", t)       # "50 mins-1hr"
    t = re.sub(r"\b(\d+) ?(?:min|mins|minutes?) (\d+) ?(?:secs?|seconds?)\b", r"\1 minutes", t)
    t = re.sub(r"\b(\d+) ?(?:-| to ) ?(\d+) ?(hours?|hrs?)\b", r"\1-\2 \3", t)
    out = []
    for sent in re.split(r"(?<=[.!?;])\s+|\n+", t):
        if STORAGE.search(sent):
            continue
        for m in _DUR.finditer(sent):
            if re.search(r"(?:after|every|within|for the first|at least another|up to)\s*(?:about |the |another )?$", sent[:m.start()]):
                continue                                   # "after 2 hours, ..." refers back; "every 5 minutes" is not additive
            lo = _f(m.group("a"))
            hi = float(m.group("b").replace(",", ".")) if m.group("b") else lo
            val = (lo + hi) / 2 if hi >= lo else lo
            u = m.group("u")
            mins = val / 60 if u.startswith("sec") else val * 60 if u.startswith(("hour", "hr")) else \
                val * 1440 if u.startswith("day") else val
            if m.group("c"):
                mins += int(m.group("c"))
            ctx = sent[max(0, m.start() - 90): m.end() + 50]
            kind = "passive" if PASSIVE.search(ctx) else "unattended" if UNATTENDED.search(ctx) else "attended"
            out.append((round(mins, 1), kind, ctx.strip()[-80:]))
        if re.search(r"\bovernight\b", sent) and not _DUR.search(sent):
            out.append((480, "passive", "overnight"))
    return out


def steps(meal: dict) -> list[str]:
    """instruction steps: explicit lines / 'step N' markers, else sentences."""
    raw = (meal.get("strInstructions") or "").replace("\r\n", "\n").strip()
    raw = re.sub(r"(?im)^\s*(?:step\s*\d+\s*[:.)-]?|\d+\s*[.)])\s*", "", raw)
    lines = [l.strip() for l in raw.split("\n") if len(l.strip()) > 12]
    if len(lines) >= 3:
        return lines
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+(?=[A-Z])", raw) if len(s.strip()) > 12]


def time_estimate(meal: dict) -> dict[str, int]:
    d = durations(meal)
    n_ing = len(ingredients(meal))
    prep = min(25, 5 + n_ing)                            # chopping / measuring guess
    h = HEADER.search(norm(meal.get("strInstructions") or "")[:200])
    if h and (h.group(1) or h.group(2)):                 # "Prep:15min > Cook:30min > Ready in:45min"
        tot = int(h.group(1) or 0) * 60 + int(h.group(2) or 0)
        return {"total_min": tot, "cook_min": tot, "active_min": round(min(tot, prep + 0.5 * (tot - prep))),
                "passive_min": 0, "found": -1}
    passive = sum(m for m, k, _ in d if k == "passive")
    unatt = sum(m for m, k, _ in d if k == "unattended")
    att = sum(m for m, k, _ in d if k == "attended")
    if not d:                                            # no stated times at all: 4 min per step
        att = 4 * len(steps(meal))
    active = prep + att + 0.15 * unatt
    total = prep + att + unatt + passive
    return {"total_min": round(total), "cook_min": round(prep + att + unatt), "active_min": round(active),
            "passive_min": round(passive), "found": len(d)}


TECHNIQUES = {
    "dough/yeast": r"\bknead|\bprove\b|\bproof|\byeast\b|\bdough\b.*\b(?:rise|rest)",
    "pastry": r"\bpastry\b|\bblind\b|\broll out\b",
    "deep-fry": r"\bdeep[- ]?fr",
    "emulsion/custard": r"\bbain[- ]marie|double boiler|\btemper\b|\bcustard\b|hollandaise|\bemulsif",
    "whisked whites": r"stiff peaks|soft peaks|\bmeringue\b|fold in the egg whites",
    "caramel": r"\bcaramel\b(?! sauce)",
    "butchery": r"\bdebone|\bfillet the\b|\bbutterfly\b|\btruss\b|\bjoint the\b",
    "stuff/shape": r"\bstuff(?:ed|ing)? (?:the|each)|\bfold (?:the|each)|\bseal the edges|\bpleat|\bwrap each|\broll (?:each|them) (?:up|into)",
    "long marinade": r"marinat.*(?:overnight|\d+ hours)",
}


def difficulty(meal: dict) -> dict:
    st, n = steps(meal), len(ingredients(meal))
    t = norm(meal.get("strInstructions") or "")
    tech = [k for k, rx in TECHNIQUES.items() if re.search(rx, t)]
    te = time_estimate(meal)
    score = (n > 9) + (n > 14) + (len(st) > 6) + (len(st) > 11) + min(2, len(tech)) + (te["active_min"] > 60)
    return {"level": 1 if score <= 1 else 2 if score <= 3 else 3, "score": score, "steps": len(st),
            "n_ingredients": n, "techniques": tech}


# ── Dinner main ──

MAIN_CATS = {"Beef", "Chicken", "Pork", "Lamb", "Goat", "Seafood", "Pasta"}
MAYBE_CATS = {"Vegetarian", "Vegan", "Miscellaneous"}
# last word of the dish name (parentheticals and "with ..." tails removed)
CONDIMENT_LAST = re.compile(r"(?:salsa|sauce|dip|pickle|jam|oil|dressing|chutney|relish|recipe)$")
SIDE_LAST = re.compile(r"(?:bread|breads|flatbreads?|buns?|slaw|sauerkraut|hummus|ezme|fries|mash|puree|porridge|cake|puddings?|"
                       r"bravas|peppers|grills|tomaquet|rice|beans|peas)$")
STARCH_OR_PULSE = re.compile(r"noodle|pasta|couscous|quinoa|bulgur|lentil|chickpea|beans|macaroni|penne|rice")
LIGHT_NAME = re.compile(r"soup|stew|stamppot|chowder|bisque|dumpling|pierogi|burek|borek|kedgeree|shakshuka|snert|kotlety|"
                        r"omelette|hotpot|curry|\bpie\b|arepas?|tacos|egg rolls|hete bliksem|kumpir|saltfish|sardines|"
                        r"turnovers|english breakfast|lahsa|bolani|dolma|stuffed (?:grape|vine|potatoes)|corba|placky")


def _head(name: str) -> str:
    n = norm(re.sub(r"\([^)]*\)", " ", name))
    n = re.split(r"\s+(?:with|in|on|con|en|alla|al|a la|-|–)\s+", n)[0]
    return re.sub(r"\s+recipe$", "", n.strip(" ,.-"))


def dinner_tier(meal: dict) -> tuple[str, str]:
    """-> ('main' | 'light' | 'no', reason).  'light' = soups, stamppot, dumplings ... filed under Side/Starter/Breakfast."""
    cat, name = meal.get("strCategory"), (meal.get("strMeal") or "").strip()
    head, n_ing = _head(name), len(ingredients(meal))
    if cat == "Dessert":
        return "no", "category Dessert"
    if cat in ("Side", "Starter", "Breakfast"):
        if LIGHT_NAME.search(norm(name)) and n_ing >= 5:
            return "light", f"category {cat}, name looks like a meal"
        return "no", f"category {cat}"
    if CONDIMENT_LAST.search(head) or (cat in MAYBE_CATS and re.search(r"\([^)]*\b(?:jam|sauce|salsa|oil|pickle|dip)\)", norm(name))):
        return "no", "condiment by name"
    p = proteins(meal)
    has_protein = bool(p["main"])
    if "salad" in head:
        if has_protein or any(STARCH_OR_PULSE.search(norm(n)) for n, _ in ingredients(meal)):
            return "main", "main-course salad (protein or starch)"
        return "no", "side salad"
    if cat in MAIN_CATS and has_protein:
        return "main", f"category {cat}"
    if SIDE_LAST.search(head) and not has_protein and not head.startswith("stuffed"):
        return "no", "side/bread/sweet by name"
    if n_ing < 4:
        return "no", "fewer than 4 ingredients"
    return "main", f"category {cat}" + ("" if cat in MAIN_CATS else " (name not side-like)")




# ── Servings ──

_SERV = re.compile(
    r"\b(?:serves|serving|feeds|enough for|makes enough for)\s*:?\s*(\d+)(?:\s*(?:-|to)\s*(\d+))?\b(?!\s*(?:minutes|mins|hours|g\b|ml\b|°))"
    r"|\b(\d+)(?:\s*(?:-|to)\s*(\d+))?\s*(?:servings|portions|people|persons)\b"
    r"|\((\d+) (?:tbsp|tsp|cups?|tablespoons?|teaspoons?) for (\d+)(?: servings)?\)"
    r"|\bdivide (?:the [a-z ]+ )?(?:between|among|into) (\d+|two|three|four|six|eight) (?:plates|bowls|servings|portions|people)")
_WN = {"two": 2, "three": 3, "four": 4, "six": 6, "eight": 8}


def servings_hint(meal: dict) -> tuple[int | None, str]:
    """-> (n | None, snippet). Explicit hints exist in only a few % of meals; None means 'assume 4'."""
    t = norm(meal.get("strInstructions") or "")
    m = _SERV.search(t)
    if not m:
        return None, ""
    g = m.groups()
    snippet = t[max(0, m.start() - 30): m.end() + 20]
    if g[0]:
        n = (int(g[0]) + int(g[1] or g[0])) / 2
    elif g[2]:
        n = (int(g[2]) + int(g[3] or g[2])) / 2
    elif g[4]:
        n = 2          # HelloFresh style "(2 TBSP for 4)": the base recipe is for 2
    else:
        n = _WN.get(g[6]) or int(g[6])
    return (int(round(n)) if 1 <= n <= 24 else None), snippet


# ── Method-text allergen scan + servings estimate ──

_METHOD_FP = re.compile(r"fish (?:slice|out)|butter knife|ice cream scoop|(?:wal)?nut[- ]sized|nut[- ]brown|nut cracker|"
                        r"egg[- ](?:shaped|sized|timer)|bread knife|milk pan|butterfly|cream(?:ed|ing)? (?:the|together)|"
                        r"until creamy|creamy|\bgravy\b|cake (?:tin|pan)|bread ?board|pastry brush|toast(?:ed|ing)?\b")


def method_allergens(meal: dict) -> dict[str, str]:
    """Allergens named only in the instructions (ingredient list incomplete, optional toppings, serving suggestions).
    -> {allergen: snippet}. Lower precision than the ingredient scan: show as 'check the method'."""
    t = _METHOD_FP.sub(" ", norm(meal.get("strInstructions") or ""))
    have = allergen_flags(meal, strict=True)
    out = {}
    for a, (safe, contains, _may) in _A.items():
        if a in have:
            continue
        tt = safe.sub(" ", t) if safe else t
        m = contains.search(tt)
        if m:
            out[a] = tt[max(0, m.start() - 40): m.end() + 30].strip()
    return out


_MEAT_G = re.compile(r"chicken|beef|pork|lamb|steak|mince|fish|salmon|cod|prawn|shrimp|sausage|bacon|turkey|duck|haddock|"
                     r"hake|squid|goat|veal|oxtail|brisket|chorizo|ham|tuna|trout|mussels|clams")
_NOT_MEAT_G = re.compile(r"stock|sauce|oil|paste|flour|vinegar|wine|broth|bouillon|cube|fat|gravy")


def servings_estimate(meal: dict, default: int = 4) -> tuple[int, str]:
    """explicit hint > meat mass / 150 g > default. -> (n, source)"""
    n, _ = servings_hint(meal)
    if n and n <= 12:
        return n, "hint"
    g = 0.0
    for name, meas in ingredients(meal):
        nn = norm(name)
        if _MEAT_G.search(nn) and not _NOT_MEAT_G.search(nn):
            g += parse_measure(meas, name).grams or 0
    if g >= 250:
        return max(2, min(8, round(g / 150))), "meat-mass"
    return default, "default"


# ── Cuisine ──

# TheMealDB mixes demonyms and country names in strArea and leaves it empty
# for a quarter of the meals; strCountry is always filled.
_DEMONYM = {
    "Afghanistan": "Afghan", "Albania": "Albanian", "Algeria": "Algerian", "Andorra": "Andorran", "Angola": "Angolan",
    "Antigua and Barbuda": "Antiguan", "Argentina": "Argentinian", "Armenia": "Armenian", "Aruba": "Aruban",
    "Australia": "Australian", "Austria": "Austrian", "Azerbaijan": "Azerbaijani", "Bahamas": "Bahamian",
    "Bangladesh": "Bangladeshi", "Barbados": "Barbadian", "Belgium": "Belgian", "Botswana": "Botswanan",
    "Brazil": "Brazilian", "Bulgaria": "Bulgarian", "Cambodia": "Cambodian", "Canada": "Canadian",
    "Cayman Islands": "Caymanian", "Chile": "Chilean", "China": "Chinese", "Colombia": "Colombian",
    "Costa Rica": "Costa Rican", "Croatia": "Croatian", "Cuba": "Cuban", "Denmark": "Danish", "Dominica": "Dominican",
    "Egypt": "Egyptian", "Estonia": "Estonian", "France": "French", "Greece": "Greek", "India": "Indian",
    "Ireland": "Irish", "Italy": "Italian", "Jamaica": "Jamaican", "Japan": "Japanese", "Kenya": "Kenyan",
    "Laos": "Lao", "Malaysia": "Malaysian", "Mexico": "Mexican", "Morocco": "Moroccan", "Netherlands": "Dutch",
    "Norway": "Norwegian", "Philippines": "Filipino", "Poland": "Polish", "Portugal": "Portuguese", "Russia": "Russian",
    "Saudi Arabia": "Saudi", "Slovakia": "Slovak", "Spain": "Spanish", "Syria": "Syrian", "Thailand": "Thai",
    "Tunisia": "Tunisian", "Turkey": "Turkish", "Ukraine": "Ukrainian", "United Kingdom": "British",
    "United States": "American", "Uruguay": "Uruguayan", "Venezuela": "Venezuelan", "Vietnam": "Vietnamese",
}
# What people ask for when they do not name a country ("something Asian").
_REGIONS = {
    "asian": {"Chinese", "Vietnamese", "Thai", "Japanese", "Indian", "Malaysian", "Filipino", "Cambodian", "Lao",
              "Bangladeshi"},
    "oriental": {"Chinese", "Vietnamese", "Thai", "Japanese", "Malaysian", "Filipino", "Cambodian", "Lao"},
    "mediterranean": {"Italian", "Spanish", "Greek", "French", "Turkish", "Portuguese", "Croatian", "Moroccan",
                      "Tunisian", "Algerian", "Egyptian", "Syrian"},
    "middle eastern": {"Turkish", "Syrian", "Saudi", "Egyptian", "Afghan", "Armenian", "Azerbaijani"},
    "north african": {"Moroccan", "Tunisian", "Algerian", "Egyptian"},
    "african": {"Moroccan", "Tunisian", "Algerian", "Egyptian", "Kenyan", "Angolan", "Botswanan"},
    "latin": {"Mexican", "Colombian", "Venezuelan", "Argentinian", "Brazilian", "Chilean", "Uruguayan", "Cuban",
              "Costa Rican"},
    "south american": {"Colombian", "Venezuelan", "Argentinian", "Brazilian", "Chilean", "Uruguayan"},
    "caribbean": {"Jamaican", "Dominican", "Barbadian", "Caymanian", "Aruban", "Antiguan", "Bahamian", "Cuban"},
    "scandinavian": {"Norwegian", "Danish"},
    "eastern european": {"Polish", "Russian", "Ukrainian", "Bulgarian", "Slovak", "Croatian", "Estonian", "Albanian"},
}
_REGIONS["latin american"] = _REGIONS["latin"]
_REGIONS["nordic"] = _REGIONS["scandinavian"]


def _cuisine(meal: dict) -> str:
    country = (meal.get("strCountry") or "").strip()
    area = (meal.get("strArea") or "").strip()
    return _DEMONYM.get(country) or _DEMONYM.get(area) or area or country


# ── Dish type ──

# Read from the title only, most specific first: "chicken noodle soup" is a
# soup, "curry with rice" a curry. An unsure dish stays "" rather than wrong,
# because "one soup this week" is enforced on this.
_DISH_RULES: tuple[tuple[str, re.Pattern[str]], ...] = tuple((dish, re.compile(rx)) for dish, rx in (
    ("pizza", r"\bpizzas?\b"),
    ("burger", r"burgers?\b|sloppy joe"),
    ("tacos", r"\btacos?\b|tostadas?|nachos"),
    ("sandwich", r"sandwich|banh mi(?! bowls?)|toastie|panini|hot dogs?|cubano|croque[- ]?(?:monsieur|madame)|po'? ?boy"),
    ("soup", r"\bsoups?\b|\bbroth\b|chowder|bisque|\bsnert\b|corba|borscht|\bpho\b|ramen|laksa|minestrone|gazpacho"
             r"|\bshchi\b|rasam|potage|\bcaldo\b|\bsopa\b|zuppa|harira|egg drop"),
    ("salad", r"\bsalads?\b"),
    ("skewers", r"skewers?|kebabs?|kabobs?|satay|souvlaki|yakitori|brochettes?|\bshish\b|shashlik"),
    ("stew", r"\bstews?\b|goulash|tagine|tajine|ragout|hot ?pot|daube|bourguignon|stroganoff?|con carne|gumbo"
             r"|carbonn?ade|estofado|pot roast|cassoulet|feijoada|coq au vin|\bbraised\b|pepperpot|stifado"),
    ("curry", r"curr(?:y|ies)\b|masala|korma|vindaloo|madras|jalfrezi|rendang|\bdh?al\b|balti\b|tikka|bhuna"
              r"|rogan josh|dopiaza|massaman|panang"),
    ("risotto", r"risotto"),
    ("pasta", r"pasta|spaghetti|lasagn|penne|rigatoni|fettucc?ine|linguine|carbonara|bolognese|macaroni|tagliatelle"
              r"|ravioli|cannelloni|gnocchi|\borzo\b|farfalle|pappardelle|mac (?:and|&|n) cheese|\bziti\b|paccheri"
              r"|arrabiata|alfredo|puttanesca"),
    ("noodles", r"noodles?\b|pad thai|chow mein|lo mein|\budon\b|japchae|pancit|dan dan|pad see ew|yakisoba"
                r"|mee goreng|\bbami\b"),
    ("pie", r"\bpies?\b|quiche|\btarts?\b|\btarte\b|flamiche|\bpast(?:y|ies)\b|empanadas?|wellington|turnovers?"
            r"|b[uo]rek|pithivier|galette|en croute|calzone"),
    ("dumplings", r"dumplings?|pierogi|gyoza|wontons?|\bmomos?\b|pelmeni|potstickers?"),
    ("omelette", r"omelet(?:te)?s?\b|frittata|spanish tortilla|tortilla espanola|tortilla de patatas"),
    ("wrap", r"\bwraps?\b|burritos?|fajitas?|quesadillas?|shawarma|\bgyros?\b|\bdoner\b|enchiladas?"),
    ("stir-fry", r"stir[- ]?fr(?:y|ied)|kung pao|sweet (?:and|&) sour|szechuan|sichuan|general tso|chop suey"
                 r"|\bwok\b|black bean sauce|\bmapo\b"),
    ("rice", r"\brice\b|paella|pilaf|pilau|biryani|jambalaya|kedgeree|\bnasi\b|gallo pinto|congee|jollof|\barroz\b"
             r"|\bmandi\b|\bka[bp]sa\b|donburi|katsudon|\bpoke\b|bibimbap|sushi|\bplov\b"),
    ("traybake", r"tray ?bake|sheet[- ]pan|one[- ]pan|one[- ]tray"),
    ("casserole", r"casserole|\bbake\b|gratin|moussaka|parmigiana|toad in the hole"),
    ("roast", r"\broast(?:ed)?\b|rotisserie"),
))
# Shapes that make a dish pasta even when the title only names the sauce.
_PASTA_SHAPE_RX = re.compile(r"spaghetti|penne|rigatoni|fettucc?ine|linguine|macaroni|tagliatelle|farfalle|pappardelle"
                             r"|lasagne|fusilli|paccheri|\bpasta\b")


def _dish(meal: dict, title: str) -> str:
    for dish, rx in _DISH_RULES:
        if rx.search(title):
            return dish
    if meal.get("strCategory") == "Pasta":
        return "pasta"
    return ""


# ── Appliance needs ──

# The rules name what the method uses; the household owns the eight
# appliances of ``catalog``. Each need becomes an "any of these" group.
_HARD_GROUP = {
    "oven": ("oven",), "hob": ("hob",), "air_fryer": ("airfryer",), "slow_cooker": ("slowcooker",),
    "pressure_cooker": ("pressurecooker",),
}
_SOFT_GROUP = {
    "air_fryer": ("airfryer", "oven", "hob"), "slow_cooker": ("slowcooker", "hob", "oven"),
    "pressure_cooker": ("pressurecooker", "hob"),
    # A British "grill" is the oven's top element; a barbecue recipe works under it or in a griddle pan.
    "grill": ("oven", "airfryer", "hob"), "barbecue": ("oven", "hob"),
    "deep_fryer": ("deepfryer", "hob"), "steamer": ("hob",), "rice_cooker": ("hob",),
    "microwave": ("microwave", "hob", "oven"),
    # Nothing in a kitchen stands in for a blender.
    "blender": ("blender",),
}
_APPLIANCE_ORDER = {a: i for i, a in enumerate(catalog.APPLIANCE_IDS)}


def _requirements(found: dict) -> list[list[str]]:
    groups: set[tuple[str, ...]] = set()
    for key in found["all"]:
        group = _HARD_GROUP.get(key) if key in found["required"] else _SOFT_GROUP.get(key)
        if group:
            groups.add(group)
    # "oven or air fryer or hob" says nothing once the oven itself is required.
    kept = [g for g in groups if not any(o != g and set(o) < set(g) for o in groups)]
    return [list(g) for g in sorted(kept, key=lambda g: (_APPLIANCE_ORDER[g[0]], len(g), g))]


# ── Recipe ──

_LAND_MEATS = frozenset({"chicken", "beef", "pork", "lamb"})
_PROTEIN_ORDER = ("beef", "lamb", "pork", "chicken", "other_meat", "fish", "shellfish")
_STAPLE_RX = re.compile(r"(?<![a-z])(?:salt|pepper|oil|water|sugar|flour|butter|stock|garlic|onions?)(?![a-z])")
_ZERO_WIDTH = dict.fromkeys(map(ord, "​‌‍﻿"))
_STEP_NOISE_RX = re.compile(r"watch after ad|^advertisement$", re.I)
_STEP_NUMBER_RX = re.compile(r"(\d{1,2})[.):]?\s+(?=\S)")
_TIME_LABELS = ((30, "≤ 30 min"), (60, "31–60 min"), (120, "1–2 hours"))


@dataclass(frozen=True)
class Ingredient:
    name: str
    measure: str


@dataclass
class Recipe:
    """One meal of the catalogue with everything derived from it."""

    id: str
    title: str
    category: str
    country: str
    cuisine: str
    tags: list[str]
    tier: str                      # main | light | no
    dish: str                      # soup, stew, curry, pasta ... or ""
    proteins_main: list[str]
    proteins_trace: list[str]
    protein: str                   # the one class shown on a card
    diet: str                      # vegan | vegetarian | pescatarian | meat
    uncertain: bool                # the ingredient list and the text disagree about meat
    allergens: dict[str, dict[str, str]]
    requirements: list[list[str]]
    methods: list[str]             # what the method mentions: "oven", "grill", "barbecue", "slow cooker" ...
    minutes: int
    active_minutes: int
    passive_minutes: int
    time_label: str
    difficulty: int
    servings: int
    servings_assumed: bool
    ingredients: list[Ingredient]
    key_ingredients: list[str]
    steps: list[str]
    image: str
    source_url: str
    video_url: str
    search_text: str = field(default="", repr=False)

    def to_dict(self) -> dict:
        d = asdict(self)
        d.pop("search_text")
        return d


def _https(url: object) -> str:
    url = str(url or "").strip()
    return url if url.startswith("https://") and " " not in url else ""


def _time_label(minutes: int) -> str:
    return next((label for limit, label in _TIME_LABELS if minutes <= limit), "over 2 hours")


def _display_protein(meal: dict, found: dict) -> str:
    if found["diet"] in ("vegan", "vegetarian"):
        return found["diet"]
    main = found["main"]
    if not main:
        return "other"                       # only a stock, a fat or a sauce is animal
    by_category = CATEGORY_PROTEIN.get(meal.get("strCategory") or "")
    pick = by_category if by_category in main else next(p for p in _PROTEIN_ORDER if p in main)
    return "other" if pick == "other_meat" else pick


def _allergens(meal: dict) -> dict[str, dict[str, str]]:
    listed, method = allergens(meal), method_allergens(meal)
    out: dict[str, dict[str, str]] = {}
    for allergen in catalog.ALLERGEN_IDS:
        hit = listed.get(allergen) or {}
        if hit.get("contains"):
            out[allergen] = {"level": "contains", "because": hit["contains"][0]}
        elif hit.get("may"):
            out[allergen] = {"level": "may", "because": hit["may"][0]}
        elif allergen in method:
            out[allergen] = {"level": "method", "because": "…" + method[allergen][:70].strip() + "…"}
    return out


def _steps(meal: dict) -> list[str]:
    text = (meal.get("strInstructions") or "").translate(_ZERO_WIDTH)
    out = [" ".join(s.split()) for s in steps({"strInstructions": text})]
    out = [s for s in out if not _STEP_NOISE_RX.search(s)]
    # "1 Preheat the oven", "2 Add the sugar": the page numbers the steps itself.
    # Only a run that counts 1, 2, 3 is a numbering; "2 tbsp of oil" is not.
    numbers = [_STEP_NUMBER_RX.match(s) for s in out]
    if len(out) >= 3 and all(m and int(m.group(1)) == i for i, m in enumerate(numbers, 1)):
        out = [s[m.end():] for s, m in zip(out, numbers)]
    return out


def build(raw: dict) -> Recipe | None:
    """The Recipe for one raw TheMealDB meal; None when it is unusable."""
    if not isinstance(raw, dict):
        return None
    rid = str(raw.get("idMeal") or "").strip()
    title = " ".join(str(raw.get("strMeal") or "").split())
    pairs = ingredients(raw)
    if not rid or not title or len(pairs) < 2:
        return None
    ntitle = norm(title)
    found, gear, timing = proteins(raw), appliances(raw), time_estimate(raw)
    servings, source = servings_estimate(raw)
    cuisine, country = _cuisine(raw), (raw.get("strCountry") or "").strip()
    dish = _dish(raw, ntitle)
    protein = _display_protein(raw, found)
    tags = [t.strip() for t in (raw.get("strTags") or "").split(",") if t.strip()]
    key: list[str] = []
    for name, _ in pairs:
        if not _STAPLE_RX.search(norm(name)) and name.lower() not in (k.lower() for k in key):
            key.append(name)
    minutes = max(5, timing["cook_min"])
    thumb = str(raw.get("strMealThumb") or "").strip()
    category = (raw.get("strCategory") or "").strip()
    return Recipe(
        id=rid, title=title, category=category, country=country, cuisine=cuisine, tags=tags,
        tier=dinner_tier(raw)[0], dish=dish,
        proteins_main=sorted(found["main"]), proteins_trace=sorted(found["trace"]), protein=protein,
        diet=found["diet"], uncertain=bool(found["uncertain"]),
        allergens=_allergens(raw), requirements=_requirements(gear),
        methods=sorted(k.replace("_", " ") for k in gear["all"] if k not in ("mixer", "freezer")),
        minutes=minutes, active_minutes=min(minutes, max(5, timing["active_min"])),
        passive_minutes=timing["passive_min"], time_label=_time_label(minutes),
        difficulty=difficulty(raw)["level"], servings=servings, servings_assumed=source != "hint",
        ingredients=[Ingredient(name, measure) for name, measure in pairs], key_ingredients=key[:5],
        steps=_steps(raw), image=thumb if thumb.startswith("https://") else "",
        source_url=_https(raw.get("strSource")), video_url=_https(raw.get("strYoutube")),
        search_text=" | ".join((ntitle, norm(cuisine), norm(country), norm(category), dish, protein,
                                norm(" ".join(tags)), "; ".join(norm(name) for name, _ in pairs))),
    )


def dinner(recipe: Recipe) -> bool:
    return recipe.tier in ("main", "light")


def fits(recipe: Recipe, *, allergies: Iterable[str], meats: Iterable[str], appliances: Iterable[str]) -> bool:
    """Whether a household with these allergies, meats and appliances can cook it.

    An allergen counts at any level, also "may contain" and "only named in the
    method": a wrong exclusion costs one recipe, a wrong inclusion a reaction.
    """
    if any(a in recipe.allergens for a in allergies):
        return False
    allowed = set(meats)
    if not allowed:
        if recipe.diet not in ("vegan", "vegetarian") or recipe.uncertain:
            return False
    else:
        for p in recipe.proteins_main:
            # Turkey, duck, goat or rabbit have no tile of their own.
            if not (_LAND_MEATS <= allowed if p == "other_meat" else p in allowed):
                return False
        # Stock and sauces pass, lard and gelatine do not: people who skip pork mean it.
        if "pork" in recipe.proteins_trace and "pork" not in allowed:
            return False
        if recipe.uncertain and not _LAND_MEATS <= allowed:
            return False
    owned = set(appliances)
    return all(owned.intersection(group) for group in recipe.requirements)


def uses(recipe: Recipe, appliances: Iterable[str]) -> list[str]:
    """The owned appliances this recipe would be cooked with, in catalogue order."""
    owned = set(appliances)
    picked = {next((a for a in group if a in owned), None) for group in recipe.requirements}
    return sorted((a for a in picked if a), key=_APPLIANCE_ORDER.__getitem__)


def missing(recipe: Recipe, appliances: Iterable[str]) -> list[str]:
    """One appliance per need that nothing owned can cover."""
    owned = set(appliances)
    out = {group[0] for group in recipe.requirements if not owned.intersection(group)}
    return sorted(out, key=_APPLIANCE_ORDER.__getitem__)


# ── Wishes ──

_SYNONYMS: dict[str, tuple[str, ...]] = {}
for _group in (
    ("aubergine", "eggplant"), ("courgette", "zucchini"), ("coriander", "cilantro"), ("prawn", "shrimp"),
    ("spring onion", "scallion", "green onion"), ("beetroot", "beet"), ("sweetcorn", "corn"),
    ("chickpea", "garbanzo"), ("chili", "chilli", "chile", "chillie", "chilie"),
    ("bell pepper", "red pepper", "green pepper", "yellow pepper", "capsicum"),
    ("mince", "minced", "minced meat", "ground meat", "ground beef", "ground pork", "ground lamb"),
    ("rocket", "arugula"), ("swede", "rutabaga"),
    ("cheese", "cheddar", "mozzarella", "parmesan", "feta", "ricotta", "gruyere", "halloumi", "paneer", "gouda",
     "brie", "mascarpone", "pecorino", "gorgonzola", "stilton"),
):
    for _word in _group:
        _SYNONYMS[_word] = _group
_HEAT = ("chilli", "chili", "chile", "cayenne", "jalapeno", "sriracha", "harissa", "scotch bonnet", "habanero",
         "curry paste", "hot sauce", "gochujang", "sambal", "tabasco")
_DIET_TERMS = {"vegetarian": ("vegetarian", "vegan"), "veggie": ("vegetarian", "vegan"),
               "meatless": ("vegetarian", "vegan"), "meat free": ("vegetarian", "vegan"), "vegan": ("vegan",),
               "meat": ("meat",), "pescatarian": ("pescatarian",)}
_PROTEIN_TERMS = {"chicken": {"chicken"}, "beef": {"beef"}, "pork": {"pork"}, "lamb": {"lamb"}, "fish": {"fish"},
                  "shellfish": {"shellfish"}, "seafood": {"fish", "shellfish"}}
_DISH_TERMS = {"stir fry": "stir-fry", "stirfry": "stir-fry", "wok": "stir-fry", "noodle": "noodles",
               "taco": "tacos", "skewer": "skewers", "kebab": "skewers", "dumpling": "dumplings",
               "omelet": "omelette", "one pan": "traybake", "tray bake": "traybake", "oven dish": "casserole"}
_DISHES = frozenset(dish for dish, _ in _DISH_RULES)
_METHOD_TERMS = {"bbq": "barbecue", "barbecue": "barbecue", "grill": "grill", "grilled": "grill", "oven": "oven",
                 "slow cooker": "slow cooker", "slowcooker": "slow cooker", "air fryer": "air fryer",
                 "airfryer": "air fryer", "pressure cooker": "pressure cooker", "microwave": "microwave",
                 "deep fried": "deep fryer", "deep fryer": "deep fryer", "steamed": "steamer"}
_WORD_RX_CACHE: dict[tuple[str, ...], re.Pattern[str]] = {}


def _singular(term: str) -> str:
    if term.endswith("ies") and len(term) > 4:
        return term[:-3] + "y"
    if term.endswith(("ches", "shes", "oes")) and len(term) > 4:
        return term[:-2]
    if term.endswith("s") and not term.endswith(("ss", "us")) and len(term) > 3:
        return term[:-1]
    return term


def _words_rx(words: tuple[str, ...]) -> re.Pattern[str]:
    rx = _WORD_RX_CACHE.get(words)
    if rx is None:
        alternatives = "|".join(re.escape(w) for w in sorted(words, key=len, reverse=True))
        rx = _WORD_RX_CACHE[words] = re.compile(r"(?<![a-z])(?:" + alternatives + r")(?:s|es)?(?![a-z])")
    return rx


def matches(recipe: Recipe, term: str) -> bool:
    """Whether an English wish word applies to this recipe.

    Understood: diets ("vegetarian", "vegan", "meat"), proteins ("chicken",
    "fish", "seafood"), dish types ("soup", "pasta", "stir fry", "wraps"),
    cuisines and regions ("italian", "asian"), cooking methods ("bbq", "slow
    cooker"), "spicy", "nuts", and any ingredient or title word, singular or
    plural, with the usual British/American pairs (courgette/zucchini).
    Words about effort or mood ("quick", "cheap", "special") are not handled.
    """
    t = " ".join(norm(term).replace("-", " ").split()).strip(" .,!?'\"")
    if not t:
        return False
    key = _singular(t)
    if key in _DIET_TERMS:
        return recipe.diet in _DIET_TERMS[key]
    if key in _PROTEIN_TERMS:
        return bool(_PROTEIN_TERMS[key].intersection(recipe.proteins_main))
    if key in _REGIONS:
        return recipe.cuisine in _REGIONS[key]
    if key in ("nut", "nuts"):
        return "tree_nuts" in recipe.allergens or "peanuts" in recipe.allergens
    if key in ("spicy", "hot"):
        return bool(_words_rx(_HEAT).search(recipe.search_text))
    if key in _METHOD_TERMS:
        return _METHOD_TERMS[key] in recipe.methods
    dish = _DISH_TERMS.get(key, key)
    if dish in _DISHES:
        if recipe.dish == dish:
            return True
        if dish == "pasta":
            return bool(_PASTA_SHAPE_RX.search(recipe.search_text))
        if dish == "wrap":
            return bool(_words_rx(("tortilla", "wrap")).search(recipe.search_text))
        if dish in ("rice", "noodles"):
            # An ingredient that is rice ("basmati rice"), not one made from it ("rice vinegar").
            names = recipe.search_text.rsplit(" | ", 1)[-1].split("; ")
            return any(re.search(r"(?<![a-z])%ss?$" % key, name) for name in names)
        # Elsewhere the word in an ingredient ("cream of mushroom soup") does not make the dish one.
        return bool(_words_rx((key,)).search(recipe.search_text.split(" | ", 1)[0]))
    words = _SYNONYMS.get(key) or _SYNONYMS.get(t) or tuple({t, key})
    return bool(_words_rx(tuple(words)).search(recipe.search_text))
