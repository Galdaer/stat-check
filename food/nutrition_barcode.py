"""What a barcode is: USDA's branded foods first, then Open Food Facts.

Both copy package labels and both can be out of date or wrong, so a lookup
is only ever a draft for them to check against the package. Only the barcode
itself is sent.
"""

from __future__ import annotations

import re
from typing import Any, Callable, Iterable, Mapping, Optional

import requests

from nutrition_core import NUTRIENT_UNITS, parse_fdc_food
from nutrition_diet import DAIRY, FINE, GLUTEN, MARKED_GF, RULES, find
from said import Wrong

OFF_URL = "https://world.openfoodfacts.org/api/v2/product/"
AGENT = {"User-Agent": "nutrition-log/1.0"}
# Open Food Facts gives every weight in grams per 100 g (or 100 ml).
OFF_FIELDS = {
    "energy_kcal": "energy-kcal", "protein_g": "proteins", "fat_g": "fat", "sat_fat_g": "saturated-fat",
    "carbs_g": "carbohydrates", "fiber_g": "fiber", "sugars_g": "sugars", "added_sugars_g": "added-sugars",
    "sodium_mg": "sodium", "potassium_mg": "potassium", "calcium_mg": "calcium", "iron_mg": "iron",
    "vit_d_ug": "vitamin-d",
}
PER_GRAM = {"g": 1.0, "mg": 1e3, "ug": 1e6, "kcal": 1.0}


def _check_digit(body: str) -> str:
    total = sum(int(d) * (3 if i % 2 == 0 else 1) for i, d in enumerate(reversed(body)))
    return str(-total % 10)


def _expand_upc_e(code: str) -> str:
    """The short code on small packages stands for a full 12-digit one."""
    system, d, check = code[0], code[1:7], code[7]
    if d[5] in "012":
        body = d[:2] + d[5] + "0000" + d[2:5]
    elif d[5] == "3":
        body = d[:3] + "00000" + d[3:5]
    elif d[5] == "4":
        body = d[:4] + "00000" + d[4]
    else:
        body = d[:5] + "0000" + d[5]
    return system + body + check


def normalize(code: str) -> str:
    """The 13-digit form, so a code scanned two ways is one food."""
    digits = re.sub(r"[\s-]", "", code or "")
    if not digits.isascii() or not digits.isdigit() or len(digits) not in (8, 12, 13, 14):
        raise Wrong("A food barcode has 8, 12, 13 or 14 digits.")
    if _check_digit(digits[:-1]) != digits[-1]:
        # Eight digits are either a short EAN, right as they are, or a UPC-E.
        full = _expand_upc_e(digits) if len(digits) == 8 and digits[0] in "01" else ""
        if not full or _check_digit(full[:-1]) != full[-1]:
            raise Wrong("That barcode doesn't add up. Check for a mistyped digit.")
        digits = full
    return digits.lstrip("0").zfill(13)


def _named(rule: str, listed: str) -> Optional[str]:
    """The word in the ingredient list that breaks this rule."""
    text = FINE.sub(" ", listed)
    if rule == "gluten":
        found = None if MARKED_GF.search(text) else GLUTEN.search(text)
        return found[0] if found else None
    milk = DAIRY.search(text) if rule in ("dairy", "vegan") else None
    return milk[0] if milk else None if rule == "dairy" else find(rule, listed)


def every_word(ingredients: str, rules: Iterable[str]) -> list[str]:
    """All the words in the list that break these rules, to point them out."""
    text = (ingredients or "").casefold()
    return sorted({m[0] for r in rules if _named(r, text) for t in RULES[r].tests for m in t.has.finditer(t.fine.sub(" ", text))})


def breaks(ingredients: str, allergens: Iterable[str], diet: Mapping[str, str]) -> dict[str, str]:
    """The rules this listing breaks, each with the word that does, or "" for an allergen tag."""
    text, tags = (ingredients or "").casefold(), set(allergens)
    out = {}
    for rule in (r for r in RULES if r in diet):
        word = _named(rule, text)
        if word or tags & set(RULES[rule].tags):
            out[rule] = word or ""
    return out


def warnings(ingredients: str, allergens: Iterable[str], diet: Mapping[str, str]) -> list[str]:
    """What the listing names that this person avoids, strictly or not.
    Nothing found is not a clearance."""
    # Open Food Facts has one tag for every grain with gluten.
    return [f"This listing shows {RULES[rule].noun} ({word})." if word
            else "This listing shows a grain with gluten, which may be wheat." if rule == "wheat"
            else f"This listing shows {RULES[rule].noun}." for rule, word in breaks(ingredients, allergens, diet).items()]


def never_in(ingredients: str, name: str, never: Iterable[str], match: Callable[[list[str]], Callable[[str], bool]]) -> tuple[list[str], list[str]]:
    """(what to say, the words to point out) for the foods they never eat."""
    parts = [p.strip() for p in re.split(r"[,;:()\[\]{}.]|\band\b", (ingredients or "").casefold()) if p.strip()]
    said, words = [], []
    for food in never:
        found = [p for p in parts if match([food])(p)]
        if found or match([food])(name or ""):
            said.append(f"This {'listing' if found else 'name'} shows {food}, which you never eat.")
            words += found
    return said, words


def _draft(source: str, name: str, serving: str, grams: float, per100: dict[str, float],
           warn: list[str]) -> dict:
    return {"source": source, "name": name[:120], "serving_description": serving[:60],
            "serving_grams": round(grams, 1), "warnings": warn,
            "nutrients_per_serving": {k: float(f"{v * grams / 100:.3g}") for k, v in per100.items()}}


def from_fdc(food: dict, diet: Mapping[str, str]) -> Optional[dict]:
    parsed = parse_fdc_food(food)
    if "energy_kcal" not in parsed["nutrients"]:
        return None
    portion = next((p for p in parsed["portions"] if p.get("grams")), None)
    if portion is None and food.get("servingSize") and str(food.get("servingSizeUnit")).lower() in ("ml", "mlt"):
        portion = {"description": food.get("householdServingFullText") or "1 serving", "grams": food["servingSize"]}
    portion = portion or {"description": "100 g", "grams": 100}
    brand = parsed.get("brand") or ""
    name = parsed["description"]
    if name.isupper():
        name = name.capitalize()
    if brand and brand.casefold() not in name.casefold():
        name = f"{brand.title() if brand.isupper() else brand} {name}"
    return _draft("USDA", name, portion["description"].replace(" (label serving)", "") or "1 serving", float(portion["grams"]),
                  parsed["nutrients"], warnings(food.get("ingredients") or "", [], diet))


def from_off(product: dict, diet: Mapping[str, str]) -> Optional[dict]:
    listed = product.get("nutriments") or {}
    per100: dict[str, float] = {}
    for key, name in OFF_FIELDS.items():
        try:
            per100[key] = float(listed[f"{name}_100g"]) * PER_GRAM[NUTRIENT_UNITS[key]]
        except (KeyError, TypeError, ValueError):
            continue
    name = (product.get("product_name") or "").strip()
    if not name or "energy_kcal" not in per100:
        return None
    try:
        grams = float(product.get("serving_quantity") or 0)
    except (TypeError, ValueError):
        grams = 0.0
    brand = (product.get("brands") or "").split(",")[0].strip()
    if brand and brand.casefold() not in name.casefold():
        name = f"{brand} {name}"
    return _draft("Open Food Facts", name, (product.get("serving_size") or "1 serving") if grams > 0 else "100 g",
                  grams if grams > 0 else 100.0, per100,
                  warnings(product.get("ingredients_text") or "", product.get("allergens_tags") or [], diet))


def ask_off(code: str) -> Optional[dict]:
    r = requests.get(OFF_URL + code, headers=AGENT, timeout=8, params={
        "fields": "product_name,brands,quantity,serving_size,serving_quantity,allergens_tags,ingredients_text,ingredients_text_en,lang,nutriments"})
    if r.status_code == 404:
        return None
    r.raise_for_status()
    data = r.json()
    return data.get("product") if data.get("status") == 1 else None


def _listing(source: str, got: dict) -> dict:
    if source == "USDA":
        return {"source": source, "ingredients": re.sub(r"^\s*ingredients:\s*", "", got.get("ingredients") or "", flags=re.I).strip(), "allergens": []}
    # A list in another language can't be read for the diet, but its tags still can.
    text = got.get("ingredients_text_en") or (got.get("ingredients_text") if got.get("lang", "en") == "en" else "") or ""
    return {"source": source, "ingredients": text.strip(), "allergens": list(got.get("allergens_tags") or [])}


def look_up(code: str, diet: Mapping[str, str], fdc_by_code: Callable[[str], Optional[dict]],
            off: Callable[[str], Optional[dict]] = ask_off) -> tuple[Optional[dict], bool, Optional[dict]]:
    """(draft or None, whether every source asked answered, the ingredient
    listing or None). The second source is asked for whatever the first lacks."""
    answered, draft, listing = True, None, None
    for source, ask, read in (("USDA", fdc_by_code, from_fdc), ("Open Food Facts", off, from_off)):
        try:
            got: Any = ask(code)
        except Exception:  # noqa: BLE001 - one source being down leaves the other
            answered = False
            continue
        if not got:
            continue
        draft = draft or read(got, diet)
        found = _listing(source, got)
        if found["ingredients"] or (found["allergens"] and not listing):
            listing = found
        if draft and listing and listing["ingredients"]:
            break
    if draft and listing:
        draft["warnings"] = warnings(listing["ingredients"], listing["allergens"], diet)
    return draft, answered, listing
