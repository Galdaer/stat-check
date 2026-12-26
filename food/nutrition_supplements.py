"""Vitamins and other supplements: what they take, and whether they took it.

Kept apart from the food log. A tablet has no food weight, so in the log it
would distort how complete the food data looks, and taking one would make a
day look like food was logged. Amounts are for one serving, in this service's
units, copied from the label; dose() turns them into what they take in a day.
No database or network here.
"""

from __future__ import annotations

import math
import re
from typing import Any, Iterable, Optional

from nutrition_core import NUTRIENT_LABELS, NUTRIENT_UNITS, NUTRIENTS

# In the order labels use. Anything with calories, such as a protein powder,
# belongs in the food log, where its calories count. Fiber is allowed: a dose
# of capsules has about 5 kcal.
WITH_CALORIES = {"energy_kcal", "protein_g", "fat_g", "sat_fat_g", "carbs_g", "sugars_g", "added_sugars_g"}
_KEYS = [n[0] for n in NUTRIENTS if n[0] not in WITH_CALORIES]
_FIRST = [k for k in _KEYS if k.startswith(("vit_", "thiamin", "riboflavin", "niacin", "b6", "folate", "b12", "pantothenic"))]
KEYS = _FIRST + [k for k in _KEYS if k not in _FIRST]
CHOICES = [{"key": k, "label": NUTRIENT_LABELS[k], "unit": NUTRIENT_UNITS[k]} for k in KEYS]
MOST_G = 100.0  # of one nutrient in a serving; more is a typing mistake
_GRAMS = {"g": 1.0, "mg": 1e-3, "ug": 1e-6}

# Folate is given as DFE, but its upper limit is for folic acid itself, and
# 1 ug of folic acid in a supplement is 1.7 ug DFE taken with food.
UL_SHARE = {"folate_dfe_ug": 1 / 1.7}


_COUNT = re.compile(r"\s*(\d+(?:\.\d+)?)\s*(.*)")


def dose(s: dict) -> tuple[float, str]:
    """Label servings in a day, and the day's dose in words. take and times
    are how many they take and how often; without them it's one serving."""
    m = _COUNT.match(s["serving"])
    count, unit = (float(m[1]), m[2].strip()) if m else (1.0, s["serving"])
    count = count or 1.0
    take, times = float(s.get("take") or count), int(s.get("times") or 1)
    if take == 1:
        unit = re.sub(r"(?<=[a-z])s$", "", unit)
    elif re.fullmatch(r"[a-z]*(?:tablet|capsule|softgel|gumm(?:y|ie)|pill|drop|lozenge|caplet)", unit, re.I):
        unit = "gummies" if unit.casefold() == "gummy" else unit + "s"
    often = {1: "a day", 2: "twice a day"}.get(times, f"{times} times a day")
    return take * times / count, f"{take:g} {unit or 'servings'}{',' if times > 1 else ''} {often}"


def day_amounts(s: dict) -> dict[str, float]:
    return {k: round(v * dose(s)[0], 4) for k, v in s["nutrients"].items()}


def clean(name: str, serving: str, nutrients: dict[str, Any], also: str) -> dict:
    name, serving, also = (" ".join((x or "").split()) for x in (name, serving, also))
    if not name:
        raise ValueError("give the supplement a name")
    got: dict[str, float] = {}
    for key, value in nutrients.items():
        if key in WITH_CALORIES:
            raise ValueError(f"{NUTRIENT_LABELS[key]} belongs in the food log: add this as a food instead")
        if key not in KEYS:
            raise ValueError(f"there is no nutrient called {key}")
        if value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
            raise ValueError(f"{NUTRIENT_LABELS[key]} should be a plain number")
        if value * _GRAMS[NUTRIENT_UNITS[key]] > MOST_G:
            raise ValueError(f"{NUTRIENT_LABELS[key]} looks too high. Check the unit on the label")
        if value > 0:
            got[key] = float(value)
    if not got and not also:
        raise ValueError("enter at least one amount from the label")
    return {"name": name[:80], "serving": serving[:40] or "1 serving", "nutrients": got, "also": also[:300]}


def total(taken: Iterable[dict]) -> dict[str, float]:
    out: dict[str, float] = {}
    for t in taken:
        for k, v in t["amounts"].items():
            out[k] = out.get(k, 0.0) + v
    return out


def over_limit(key: str, amount: float, limit: Optional[float], scope: Optional[str]) -> bool:
    """For limits that don't count food: magnesium, vitamin E, niacin and
    folic acid from supplements, and vitamin A as retinol (all of a
    supplement's is taken as retinol, so this can only warn early)."""
    return limit is not None and scope in ("supplements", "preformed") and amount * UL_SHARE.get(key, 1.0) > limit
