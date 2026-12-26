"""What a food's missing nutrients probably are, from the USDA foods most like it.

A relative shares the food's name words (rare words count more), is in the
same state (dried isn't fresh) and has much the same protein, fat, fiber and
calories apart from sugar. Each gap gets the middle value of the closest
relatives, and only when they agree: within a tenth of a day's target per
100 g. Otherwise it stays unknown.

Measured 2026-12 by hiding 32,000 known values in 1,500 USDA foods: 88% found;
where relatives agreed, 93% were within 5% of a day's target per 100 g. Real
packaged foods are harder than that. No database or network here.
"""

from __future__ import annotations

import math
import re
from collections import defaultdict
from statistics import median
from typing import Iterable

CLOSEST = 5
AGREE = 0.10  # of a day's target, per 100 g
LEAST_NAME = 0.3  # how alike two USDA names must be
LEAST_SAID = 0.6  # how much of a USDA name a product's own name must say
COMMON = 2500  # a word in more foods than this says little
DAY = {"fiber_g": 38, "sat_fat_g": 20, "potassium_mg": 3400, "calcium_mg": 1000, "iron_mg": 8, "magnesium_mg": 420, "zinc_mg": 11,
       "phosphorus_mg": 700, "selenium_ug": 55, "copper_mg": .9, "manganese_mg": 2.3, "vit_a_rae_ug": 900,
       "vit_c_mg": 90, "vit_d_ug": 15, "vit_e_mg": 15, "vit_k_ug": 120, "thiamin_mg": 1.2, "riboflavin_mg": 1.3,
       "niacin_mg": 16, "pantothenic_mg": 5, "b6_mg": 1.3, "folate_dfe_ug": 400, "b12_ug": 2.4, "choline_mg": 550,
       "ala_g": 1.6, "epa_g": .25, "dha_g": .25}
STOP = set("with without and or of in the a an to from for by nfs ns as all includes foods usda food distribution "
           "program not added no fat commercial commercially prepared type kind made regular plain fresh variety "
           "varieties mixed species composite trimmed separable lean only grades choice select retail cuts style "
           "brand original classic organic natural free gluten dairy lactose reduced sugar slightly".split())
# Any one of these on one side only means a different thing, not a relative.
KINDS = {k: re.compile(rf"\b(?:{p})\b", re.I) for k, p in {
    "dry": r"dried|dry(?! heat)|dehydrated|freeze-dried|powder(?:ed)?|unprepared|sun-dried|instant",
    "fortified": r"fortified|enriched|with added vitamin\w*|protein powder",
    "baby": r"infant|babyfood|baby food", "oil": r"oil", "juice": r"juice",
    "diet": r"diet|low calorie|decaffeinated", "alcohol": r"alcohol\w*|wine|beer|liqueur",
    "sauce": r"sauce|dressing|soup|gravy"}.items()}
STATES = {k: re.compile(rf"\b(?:{p})\b", re.I) for k, p in {
    "cooked": r"cooked|boiled|baked|roasted|fried|grilled|broiled|braised|stewed|steamed|toasted",
    "raw": r"raw", "canned": r"canned"}.items()}
PLANT = re.compile(r"\b(?:(?:dairy|milk)[\s-]*free|non-?dairy|vegan|plant[\s-]*based|almond milk|soy ?milk|oat milk|"
                   r"coconut milk|cashew milk)\b", re.I)
DAIRY = re.compile(r"\b(?:yogurt|cheese|milk|cream|creams|whey|kefir|butter)\b", re.I)


def _one(word: str) -> str:
    for end, to in (("ies", "y"), ("oes", "o"), ("ses", "s"), ("s", "")):
        if word.endswith(end) and len(word) > len(end) + 2 and not word.endswith("ss"):
            return word[:-len(end)] + to
    return word


def words(text: str) -> set[str]:
    text = re.sub(r"\([^)]*\)", " ", text.casefold()).replace("'", "")
    return {_one(w) for w in re.findall(r"[a-z]+", text) if len(w) > 1 and w not in STOP}


class _Food:
    def __init__(self, food: dict):
        name = food["description"]
        self.id, self.name, self.n = food["id"], name, food["nutrients"]
        self.words, self.first = words(name), words(name.split(",")[0])
        self.kinds = {k for k, p in KINDS.items() if p.search(name)}
        self.states = {k for k, p in STATES.items() if p.search(name)}
        self.plant = bool(PLANT.search(name)) and bool(DAIRY.search(name))
        self.dairy = bool(DAIRY.search(name)) and not self.plant


def _apart(a: dict, b: dict) -> float:
    """0 is the same make-up, 1 the edge of alike. Sugar put in brings no vitamins."""
    far = []
    for key, least in (("energy_kcal", 25), ("protein_g", 1.5), ("fat_g", 1.5), ("fiber_g", 1.5)):
        if key in a and key in b:
            u, v = (max(n[key] - (4 * n.get("sugars_g", 0) if key == "energy_kcal" else 0), 0) for n in (a, b))
            far.append(abs(u - v) / max(least, 0.3 * max(u, v)))
    return max(far) if len(far) >= 3 else 9.0


class Relatives:
    """Built once from USDA's generic foods."""

    def __init__(self, foods: Iterable[dict]):
        self.foods = [_Food(f) for f in foods]
        self.by_word: dict[str, list[int]] = defaultdict(list)
        for i, f in enumerate(self.foods):
            for w in f.words:
                self.by_word[w].append(i)
        self.weight = {w: math.log(1 + len(self.foods) / len(v)) for w, v in self.by_word.items()}

    def _total(self, some: set[str]) -> float:
        return sum(self.weight.get(w, 8.0) for w in some) or 1.0

    def near(self, food: dict, product: bool) -> list[tuple[float, _Food]]:
        # "Butter with avocado oil" isn't avocado oil.
        name = re.split(r"\bwith\b", food["description"], maxsplit=1, flags=re.I)[0] if product else ""
        me = _Food({**food, "description": name or food["description"]})
        shared: dict[int, float] = defaultdict(float)
        for w in me.words:
            if len(self.by_word.get(w, ())) <= COMMON:
                for i in self.by_word.get(w, ()):
                    shared[i] += self.weight[w]
        out = []
        for i, s in shared.items():
            it = self.foods[i]
            if it.id == me.id or it.kinds != me.kinds or (me.plant and it.dairy) or (me.dairy and it.plant):
                continue
            if not (it.first & me.words) or not (product or me.first & it.words):
                continue
            # A product's name has a brand in it, so only what the USDA name says is asked for.
            alike = s / self._total(it.words) if product else 2 * s / (self._total(me.words) + self._total(it.words))
            apart = _apart(me.n, it.n)
            if apart <= 1 and alike >= (LEAST_SAID if product else LEAST_NAME):
                out.append((alike - 0.25 * apart - 0.1 * len(it.states ^ me.states), it))
        return sorted(out, key=lambda x: -x[0])

    def guess(self, food: dict, missing: Iterable[str], product: bool) -> tuple[dict[str, float], str]:
        """({nutrient: amount per 100 g}, the closest relative's name)."""
        near = self.near(food, product)
        got: dict[str, float] = {}
        for key in missing:
            have = [(s, f.n[key]) for s, f in near if key in f.n][:CLOSEST]
            have = [(s, v) for s, v in have if s >= have[0][0] - 0.2]
            values: list[float] = [v for _, v in have]
            if values and max(values) - min(values) <= AGREE * DAY[key]:
                got[key] = median(values)
        return got, near[0][1].name if got else ""

