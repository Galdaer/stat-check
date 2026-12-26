"""Nutrients a package label leaves out, estimated from a similar USDA food.

A US label has to list only some nutrients. A missing one may be close to
nothing or may just not be stated, so it can't be read as zero. Packaged
foods they added are compared with USDA's generic foods: same name once the
brand is dropped, and much the same protein, fat and calories apart from
sugar. Only what the label doesn't say is filled in, and what's filled in is
marked, so the apps can call it an estimate. No match leaves it unknown.

USDA's own foods have gaps too. STAND_INS and NAMED are matches checked by
hand, used first; every other food is matched by itself (nutrition_alike), so
nobody has to look after this list.
No database or network here.
"""

from __future__ import annotations

import re
from typing import Callable, Optional

from nutrition_core import NUTRIENT_KEYS

# Never guessed: a match is judged on some, and the rest depend on the recipe.
FROM_LABEL = {"energy_kcal", "protein_g", "fat_g", "carbs_g", "sugars_g", "added_sugars_g", "sodium_mg"}
KEYS = [k for k in NUTRIENT_KEYS if k not in FROM_LABEL]
GENERIC = ("Foundation", "SR Legacy", "Survey (FNDDS)")
# What a product adds or takes out makes another food's vitamins a bad guess.
ALTERED = re.compile(r"\b(?:fortified|enriched|protein|vitamins?|meal replacement|shake|supplement|multivitamin|"
                     r"electrolytes?|energy)\b", re.I)
OTHER_KIND = re.compile(r"\b(?:diet|decaffeinated|green|dry|powder|mix|unprepared|infant|babyfood|alcohol\w*|"
                        r"long island|low calorie)\b", re.I)

# A dairy-free food never borrows from dairy, whose vitamins are not in it.
PLANT = re.compile(r"\b(?:(?:dairy|milk)[\s-]*free|non-?dairy|vegan|plant[\s-]*based|almond|soy|oat|coconut|cashew)\b", re.I)
DAIRY = re.compile(r"\b(?:yogurt|cheese|milk|cream|creams|whey|kefir)\b|^butter\b", re.I)
# USDA food -> the same or nearly the same food with fewer gaps.
STAND_INS = {
    2710515: 173227, 2710517: 173227,  # iced tea, sweetened or not -> brewed black tea
    2709937: 169252,  # mushrooms, cooked
    170554: 2707590,  # chia seeds
    167793: 171688, 168201: 171688, 168204: 171688,  # apples with skin: Fuji, Red Delicious, Gala
    170173: 170172,  # coconut milk, canned -> raw
    167902: 167810,  # ground pork -> mixed cuts
    173694: 175142,  # sea bass, cooked -> raw
    171186: 171604,  # sriracha -> red chili sauce
}
# The same for packaged foods whose names the search can't match.
NAMED = [
    (re.compile(r"\bsambal oelek\b", re.I), 171604),
    (re.compile(r"(?=.*\bno sugar added\b)(?=.*\bchocolate\b)(?=.*\bice cream\b)", re.I), 169633),
    (re.compile(r"(?=.*\b(?:dairy[\s-]*free|vegan|almond)\b)(?=.*\byogurt\b)", re.I), 2707570),
]


def stand_in(food: dict) -> Optional[int]:
    """The USDA food picked by hand to fill this one's gaps."""
    if int(food["id"]) in STAND_INS:
        return STAND_INS[int(food["id"])]
    if food.get("data_type") not in ("Custom", "Branded"):
        return None
    return next((i for name, i in NAMED if name.search(food["description"])), None)


class Filled(dict):
    """Amounts per 100 g, some of them estimates."""
    guessed: frozenset[str] = frozenset()
    like: str = ""


def names(description: str) -> list[list[str]]:
    """The product's name with words dropped from the front, longest first:
    brands come first. At least two words stay."""
    text = re.sub(r"\([^)]*\)", " ", description.casefold()).replace("'", "")
    w = re.findall(r"[a-z]+", text)
    return [w[i:] for i in range(max(len(w) - 1, 0))]


def close(a: dict[str, float], b: dict[str, float]) -> bool:
    """Alike apart from how much sugar was put in, which brings no vitamins."""
    def near(x: float, y: float, least: float) -> bool:
        return abs(x - y) <= max(least, 0.25 * max(x, y))

    if any(k not in n for n in (a, b) for k in ("energy_kcal", "protein_g", "fat_g")):
        return False
    rest = [max(n["energy_kcal"] - 4 * n.get("sugars_g", 0.0), 0.0) for n in (a, b)]
    return near(rest[0], rest[1], 12) and near(a["protein_g"], b["protein_g"], 1) and near(a["fat_g"], b["fat_g"], 1)


def gaps(food: dict) -> list[str]:
    return [k for k in KEYS if k not in food["nutrients"]]


def similar(food: dict, search: Callable[[list[str]], list[dict]]) -> Optional[dict]:
    """The USDA food that fills the most of this one's gaps, or None."""
    name = food["description"]
    if ALTERED.search(name):
        return None
    missing = gaps(food)
    for words in names(name):
        found = [f for f in search(words) if f["data_type"] in GENERIC and close(food["nutrients"], f["nutrients"])
                 and not (PLANT.search(name) and DAIRY.search(f["description"]) and not PLANT.search(f["description"]))
                 and {m.casefold() for m in OTHER_KIND.findall(f["description"])}
                 <= {m.casefold() for m in OTHER_KIND.findall(name)}]
        if found:
            # min keeps the first of equals, so the search's own order decides.
            return min(found, key=lambda f: sum(k not in f["nutrients"] for k in missing))
    return None


def fill(food: dict, like: Optional[dict]) -> dict:
    if like is None:
        return food
    add = {k: like["nutrients"][k] for k in gaps(food) if k in like["nutrients"]}
    if not add:
        return food
    out = Filled({**food["nutrients"], **add})
    before = food["nutrients"]
    out.guessed = frozenset(add) | getattr(before, "guessed", frozenset())
    out.like = getattr(before, "like", "") or like["description"]
    return {**food, "nutrients": out}


def is_product(food: dict) -> bool:
    return food.get("data_type") in ("Custom", "Branded")


def altered(food: dict) -> bool:
    """A product with vitamins put in. Only its own label knows them."""
    return is_product(food) and bool(ALTERED.search(food["description"]))
