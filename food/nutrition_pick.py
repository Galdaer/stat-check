"""Picks a Kroger product and a number of packages for each line of the
shopping list, by rules. Nothing here is saved or put in a cart: they look at
it first.

In order: what they picked last time, while it's still sold and fits; then what
is the right kind of food; then their diet; then the lowest price for as much
as the list needs. A bigger package only wins for food that keeps and that
they buy often.

"fits" means Kroger's lists clear it (nutrition_kroger.clears), it is one plain
food, such as limes, or every ingredient on its list is known to be fine, such
as rice with added vitamins. Anything else is "ask": it's offered with what to
check, and never chosen for them. Names and lists can't rule out
cross-contact, so nothing here may say "safe".
"""

from __future__ import annotations

import math
import re
from typing import Any, Callable, Iterable, Mapping, Optional

from nutrition_diet import at, ingredient, said
from nutrition_home import LESS_SALT
from nutrition_kroger import breaks, clears, for_the_list, says_gluten_free
from nutrition_match import read, tokens
from nutrition_suggest import never_match

MOST = 20  # packages, as the cart allows
SPARE, SPARE_CUT = 0.05, 0.2  # 16.5 oz of rice doesn't need a second bag, nor 3 lb of roast a second 2.8 lb one
A_BUNCH_G = 60  # one bunch of cilantro or head of garlic covers this much
GONE = "TEMPORARILY_OUT_OF_STOCK"
FRESH = {"Produce", "Dairy", "Meat & Seafood", "Deli", "Bakery"}
NAMED_SAUCE = re.compile(r"\b(?:tamari|soy|fish|hot|worcestershire|teriyaki|hoisin|oyster|chil[ie]|tomato paste)\b", re.I)
WITH_MORE = re.compile(r"&|\+|\b(?:and|with)\b", re.I)
STORE_BRANDS = re.compile(r"^(?:kroger|simple truth|private selection|smart way|heritage farm|big k)\b", re.I)
# Words that make a product another thing than the plain food, unless the list says them too.
FORMS = set(tokens("dried freeze lightly powder powdered paste puree frozen canned sauce mix kit juice chips crisps minced diced shaker "
                   "seasoned seasoning breaded flavored flavor smoked instant bbq savory homestyle smoothie drink snack soup dip spread "
                   "pouch pouches toddler infant stage jerky pickled marinated candied sweetened spicy dressing salsa bagel cookie "
                   "bar multipack microwaveable ready"))
SIZE = re.compile(r"([\d.]+)\s*-?\s*(fl\.? oz|fluid ounces?|onz|ounces?|oz|lbr|lbs?|pounds?|kg|g|ml|l|liters?|ct|count|each|ea|gal|qt|pt)\b", re.I)
GRAMS = {"onz": 28.35, "ounce": 28.35, "oz": 28.35, "lbr": 453.6, "lb": 453.6, "pound": 453.6, "kg": 1000.0, "g": 1.0}
ML = {"fl oz": 29.57, "fluid ounce": 29.57, "ml": 1.0, "l": 1000.0, "liter": 1000.0, "gal": 3785.0, "qt": 946.0, "pt": 473.0}
PACK = re.compile(r"^\s*(\d+)\s*(?:pk|pack|ct)\s*/\s*(.+)$", re.I)
CONTAINER = re.compile(r"\b(?:cans?|jars?|packages?|pkgs?|bags?|boxe?s?|cartons?|bottles?|bunch(?:es)?|heads?|bulbs?|loaf|loaves|dozen)\b", re.I)
PIECE = re.compile(r"\b(?:cloves?|stalks?|ribs?|sprigs?|slices?|lea(?:f|ves)|pinch(?:es)?|dash(?:es)?|knobs?|inch(?:es)?|strips?|sticks?|wedges?|handfuls?)\b", re.I)


def package(product: dict) -> dict[str, float]:
    """What one holds: {"g"}, {"ml"} and/or {"ct"}, or {} if its size can't be read."""
    item = (product.get("items") or [{}])[0]
    if (item.get("soldBy") or "").upper() == "WEIGHT":
        lb = (for_the_list(product) or {}).get("about_lb")
        return {"g": lb * 453.6} if lb else {}
    size, times = (item.get("size") or "").casefold().replace("fl. oz", "fl oz"), 1.0
    if many := PACK.match(size):
        inner = SIZE.search(many[2])
        # "12 ct / 24 oz" of eggs is 24 oz in all; "4 ct / 8 fl oz" is four of 8.
        if inner and "ct" in size.split("/")[0] and float(inner[1]) >= float(many[1]) >= 12 and "fl" not in inner[2]:
            return {"ct": float(many[1]), **_measure(inner)}
        size, times = many[2], float(many[1])
    found = SIZE.search(size)
    return {k: v * times for k, v in _measure(found).items()} if found else {}


def _measure(found: re.Match) -> dict[str, float]:
    n, unit = float(found[1]), re.sub(r"\s+", " ", found[2].casefold())
    unit = unit if unit in GRAMS or unit in ML else unit.rstrip("s")
    if n <= 0:
        return {}
    return {"g": n * GRAMS[unit]} if unit in GRAMS else {"ml": n * ML[unit]} if unit in ML else {"ct": n}


def need(amount: str, name: str, weigh: Callable[[str], Optional[float]]) -> dict[str, float]:
    """What the list asks for, adding up "1 cup + 2 tbsp". {"packs"} is a number
    of cans or bunches. {} when it can't be told."""
    out: dict[str, float] = {}
    for part in filter(None, (p.strip() for p in amount.split(" + "))):
        line = read(f"{part} {name}")
        one: dict[str, float] = {}
        if line.grams:
            one["g"] = line.grams
        elif line.ml:
            one["ml"] = line.ml
        elif not line.count:
            return {}
        elif CONTAINER.search(part):
            one["ct" if "dozen" in part.casefold() else "packs"] = line.count * (12 if "dozen" in part.casefold() else 1)
        elif not PIECE.search(f"{part} {name}"):
            one["ct"] = line.count
        if "g" not in one and "packs" not in one and (g := weigh(f"{part} {name}")):
            one["g"] = g
        if not one or out and not set(out) & set(one):
            return {}
        out = {k: out.get(k, 0.0) + v for k, v in one.items() if not out or k in out}
    return out


def packages(want: Mapping[str, float], holds: Mapping[str, float], cut: bool = False) -> Optional[int]:
    """How many cover it, or None when the two can't be compared."""
    if "packs" in want:
        return max(1, math.ceil(want["packs"]))
    pairs = [(want[k], holds[k]) for k in ("ct", "ml", "g") if k in want and k in holds]
    if not pairs:  # an ounce of broth is an ounce either way
        pairs = [(want[a], holds[b]) for a, b in (("g", "ml"), ("ml", "g")) if a in want and b in holds]
    if not pairs:
        return 1 if holds.get("ct") and want.get("g", 1e9) <= A_BUNCH_G else None
    asked, one = pairs[0]
    return max(1, math.ceil(asked / one - (SPARE_CUT if cut else SPARE if "ct" not in want or "ct" not in holds else 0)))


def wanted_words(name: str) -> set[str]:
    return set(read(LESS_SALT.sub(" ", name)).words)


def right_kind(products: list[dict], name: str) -> list[dict]:
    """The ones that are this food, in Kroger's order. Every word has to be
    there, in the same department as the first that has them all: searching
    "baby spinach" also finds baby food with spinach in it."""
    words, said_too = wanted_words(name), set(tokens(name)) | ({"sauce"} if NAMED_SAUCE.search(name) else set())
    out: list[dict] = []
    for p in products:
        has = tokens(p.get("description") or "")
        together = {w for a in words for b in words if a + b in has for w in (a, b)}  # "oatmilk" has both words
        if not words or words - set(has) - together - {"".join(x) for x in zip(has, has[1:])}:
            continue
        if (FORMS & set(has)) - said_too:
            continue
        if WITH_MORE.search(p.get("description") or "") and not WITH_MORE.search(name) and FRESH & set(p.get("categories") or []):
            continue  # chopped cilantro & onions
        if LESS_SALT.search(name) and not LESS_SALT.search(p.get("description") or ""):
            continue
        if out and not set(p.get("categories") or []) & (set(out[0].get("categories") or []) - {"Natural & Organic"}):
            continue
        out.append(p)
    return out


def plain(product: dict, name: str, strict: list[str]) -> bool:
    """One whole food and nothing else, going by its list and its names."""
    listed = ((product.get("nutritionInformation") or [{}])[0].get("ingredientStatement") or "").split(":")[0].strip(" .")
    if listed and re.search(r"[,;(&]|\band\b", listed, re.I):
        return False
    shelves = set(product.get("categories") or [])
    if not listed and "Produce" not in shelves and not ("Meat & Seafood" in shelves and (product.get("temperature") or {}).get("indicator") == "Refrigerated"):
        return False  # Kroger files some spice jars under meat, too
    return all(ingredient(t, "", strict)["verdict"] == "ok" for t in (name, listed or name, product.get("description") or ""))


# What's added to food in small amounts, and the oils a "vegetable oil" is made of, by their full names.
ADDED = re.compile("(?:" + "|".join((
    r"(?:reduced )?iron", r"(?:ferric|ferrous) (?:phosphate|orthophosphate|sulfate|fumarate)", r"niacin(?:amide)?", r"thiamine?(?: (?:mono)?(?:nitrate|hydrochloride))?", "riboflavin",
    "folic acid", "folate", r"(?:ascorbic|citric|lactic|malic|phosphoric|sorbic) acid", r"vitamin [a-e]\d{0,2}(?: palmitate)?", r"(?:mixed )?tocopherols", "zinc oxide",
    "pyridoxine hydrochloride", "cyanocobalamin", r"calcium (?:carbonate|chloride|phosphate|sulfate)", r"potassium (?:chloride|sorbate|salt|iodate|iodide)", "dextrose", "iodized salt",
    r"sodium (?:bicarbonate|benzoate|citrate|acid pyrophosphate|phosphates?|erythorbate|ascorbate|nitrite)", r"(?:xanthan|guar|gellan|locust bean|carob bean|acacia) gum", "pectin", "agar",
    r"annatto(?: (?:color|extract))?", r"(?:high oleic |hydrogenated |expeller pressed )?(?:vegetable|soybean|soy bean|cottonseed|canola|rapeseed|palm|palm kernel|sunflower|safflower|corn)(?: oil)?(?: blend)?")) + ")", re.I)
# Can be made from barley or wheat, or stand for a mix, without the list saying so.
VAGUE = re.compile(r"\b(?:yeast|starch|dextrins?|flavou?rs?|flavou?rings?|seasonings?|spices?|enzymes?|cultures?|oats?|oatmeal|malt)\b", re.I)
NAMED_STARCH = re.compile(r"\b(?:corn|potato|tapioca|rice|cassava|arrowroot|pea)\s+starch(?:es)?\b", re.I)
# How a list is worded, not what's in it.
WORDING = re.compile(r"^\s*ingredients?\s*:|\bcured\s+with\b|\((?:to|for)\s[^)]*\)|\bto\s+prevent\s+separation\b|\bcontains?\s+one\s+or\s+more\s+of(?:\s+the\s+following)?\b"
                     r"|\b(?:contains?\s+)?(?:less\s+than\s+)?\d+(?:\.\d+)?\s*%(?:\s+or\s+less)?(?:\s+of(?:\s+the\s+following)?)?|\bless\s+than\s+(?=\d)", re.I)


def known_list(product: dict, strict: list[str]) -> bool:
    """Is every single thing on its ingredient list known to be fine?"""
    text = WORDING.sub(" , ", (product.get("nutritionInformation") or [{}])[0].get("ingredientStatement") or "")
    parts = [" ".join(x.split()).strip(" .*") for x in re.split(r"[,;:()\[\]{}&]|\band/or\b|\band\b|\bor\b|\.\s", text, flags=re.I)]
    parts = [x for x in parts if x]
    return bool(parts) and all(ADDED.fullmatch(x) or not VAGUE.search(NAMED_STARCH.sub(" ", x)) and ingredient(x, "", strict)["verdict"] == "ok" for x in parts)


def note(product: dict, diet: Mapping[str, str]) -> Optional[str]:
    """Said beside one that fits by its ingredients alone."""
    if "gluten" not in at(diet, "strict") or says_gluten_free(product) or FRESH & set(product.get("categories") or []):
        return None
    return "No gluten in the ingredients, but it isn't labeled gluten-free, so traces are possible."


def pet_check(product: dict, avoid: Iterable[str]) -> Optional[list[str]]:
    """The same for a pet, which has its own foods to stay away from and none of theirs."""
    avoid = list(avoid)
    if not avoid:
        return []
    facts, bad = (product.get("nutritionInformation") or [{}])[0], [(a, never_match([a])) for a in avoid]
    listed = " ".join((facts.get("ingredientStatement") or "").split())
    held = " , ".join(a.get("name") or "" for a in product.get("allergens") or [] if (a.get("levelOfContainmentName") or "").casefold() in ("contains", "may contain"))
    # One thing at a time: "chicken" and "meal" from two different things aren't chicken meal.
    parts = [product.get("description") or "", *re.split(r"[,;()\[\]]", listed), *held.split(" , ")]
    if any(hit(x) for x in parts if x.strip() for _, hit in bad):
        return None
    return [] if listed else [f"Kroger doesn't list its ingredients, so check the package for {' or '.join(avoid)}."]


def card(product: dict, diet: Mapping[str, str], ask: list[str]) -> Optional[dict]:
    """A product as a list of choices shows it, with what those are sorted and narrowed by."""
    shown = for_the_list(product)
    return shown and {**shown, "own_brand": bool(STORE_BRANDS.match(product.get("brand") or "")), "labeled": says_gluten_free(product),
                      "note": None if ask else note(product, diet)}


def check(product: dict, name: str, diet: Mapping[str, str], avoid: Optional[Iterable[str]] = None) -> Optional[list[str]]:
    """What they'd have to check, [] when nothing is, None when it breaks a strict rule.
    avoid: it's for a pet, and this is what the pet can't have."""
    if avoid is not None:
        return pet_check(product, avoid)
    strict = at(diet, "strict")
    if any(breaks(product, r) for r in strict):
        return None
    if not strict or clears(product, diet) or plain(product, name, strict) or known_list(product, strict):
        return []
    return [f"Kroger doesn't clearly say it has no {said(strict)}. Check the label."]


def _keeps(product: dict) -> bool:
    return (product.get("temperature") or {}).get("indicator") == "Frozen" or not FRESH & set(product.get("categories") or [])


def _each(row: dict) -> Optional[float]:
    """Its price for one gram, ml or piece."""
    size = next((row["holds"][k] for k in ("g", "ml", "ct") if k in row["holds"]), None)
    return row["product"]["cost"] / size if size else None


def _measure_of(row: dict) -> Optional[str]:
    return next((k for k in ("g", "ml", "ct") if k in row["holds"]), None)


def look(products: list[dict], q: str, amount: str, diet: Mapping[str, str], never: Callable[[str], bool],
         weigh: Callable[[str], Optional[float]], avoid: Optional[Iterable[str]] = None) -> tuple[list[dict], int]:
    """What their own search found, in Kroger's order, each with what to check, and how many were left out
    for their diet or the foods they never eat. It's for them to choose, so it can be any kind of food."""
    want, out, left = need(amount, q, weigh), [], 0
    for p in products:
        shown = for_the_list(p)
        stock = ((p.get("items") or [{}])[0].get("inventory") or {}).get("stockLevel")
        if not shown or not shown["cost"] or stock == GONE:
            continue
        ask = None if never(shown["name"]) else check(p, q, diet, avoid)
        if ask is None:
            left += 1
            continue
        out.append({"product": card(p, diet, ask), "packages": min(packages(want, package(p), shown["by_weight"]) or 1, MOST), "check": ask})
    return out, left


def must(diet: Mapping[str, str], avoid: Optional[Iterable[str]]) -> set[str]:
    """What a product was held to, to tell whether their OK still stands."""
    return set(at(diet, "strict")) if avoid is None else {f"pet: {a.casefold()}" for a in avoid}


def choose(line: dict, products: list[dict], diet: Mapping[str, str], never: Callable[[str], bool],
           weigh: Callable[[str], Optional[float]], rules: Mapping[str, Any], avoid: Optional[Iterable[str]] = None) -> dict:
    """line: {"name", "amount", "usual": upc or None, "ok_for": the strict rules they
    picked that one under, "bought": times}.
    rules: {"bulk_percent", "bulk_extra", "store_brand"}.
    -> {"status": "picked" | "ask" | "none", "product", "packages", "why", "check" (its label), "number" (when that's a guess), "others"}."""
    want = need(line["amount"], line["name"], weigh)
    kind = {p["productId"] for p in right_kind(products, line["name"])}
    rows = []
    for p in products:
        shown, usual = for_the_list(p), p["productId"] == line.get("usual")
        stock = ((p.get("items") or [{}])[0].get("inventory") or {}).get("stockLevel")
        if not shown or not shown["cost"] or stock == GONE or never(shown["name"]) or not (usual or p["productId"] in kind):
            continue
        ask = check(p, line["name"], diet, avoid)
        if ask is None:
            continue
        n = packages(want, holds := package(p), shown["by_weight"])
        rows.append({"product": card(p, diet, ask), "holds": holds, "raw": p, "usual": usual, "sure": n is not None and n <= MOST, "low": stock == "LOW",
                     "packages": min(n or 1, MOST), "check": [] if usual and must(diet, avoid) <= set(line.get("ok_for") or []) else ask, "total": round(shown["cost"] * min(n or 1, MOST), 2)})
    if not rows:
        return {"status": "none", "product": None, "packages": 1, "why": [], "check": [], "number": None, "others": []}
    order = {id(r): n for n, r in enumerate(rows)}
    fits = [r for r in rows if not r["check"]]
    pool = fits or rows
    if rules.get("store_brand"):
        pool = [r for r in pool if STORE_BRANDS.match(r["raw"].get("brand") or "")] or pool
    # With no amount to go by, one of each is the same purchase only by weight.
    best = next((r for r in rows if r["usual"]), None) or min(pool, key=lambda r: (not r["sure"] and bool(want), r["total"], order[id(r)]))
    why = ["Your usual"] if best["usual"] else []
    if (line.get("bought") or 0) >= 2 and _keeps(best["raw"]) and (now := _each(best)):
        like = [r for r in fits if r is not best and _measure_of(r) == _measure_of(best) and (each := _each(r))
                and (not best["usual"] or r["raw"].get("brand") == best["raw"].get("brand"))
                and r["holds"][_measure_of(r)] > best["holds"][_measure_of(best)]
                and each <= now * (1 - rules["bulk_percent"] / 100) and 0 < r["total"] - best["total"] <= rules["bulk_extra"]]
        if like:
            big = min(like, key=lambda r: _each(r) or 0)
            why = [f"Bigger package, {round(100 * (1 - (_each(big) or 0) / now))}% cheaper for the same amount. You buy this often"]
            best = big
    if best["product"]["price"] < best["product"]["regular"] - .004:
        why.append("On sale")
    if not why and len(pool) > 1 and not best["check"]:
        why.append("Lowest price for the amount you need" if want and best["sure"] else "Lowest price for one")
    number = None
    if not best["sure"]:
        number = ("Couldn't work out how many you need, so check the number." if line["amount"] else "No amount on your list, so check the number.")
    if best["low"]:
        why.append("Low in stock")
    others = sorted((r for r in rows if r is not best), key=lambda r: (bool(r["check"]), r["total"], order[id(r)]))[:4]
    return {"status": "ask" if best["check"] else "picked", "product": best["product"], "packages": best["packages"], "why": why, "check": best["check"], "number": number,
            "others": [{"product": r["product"], "packages": r["packages"], "check": r["check"]} for r in others]}
