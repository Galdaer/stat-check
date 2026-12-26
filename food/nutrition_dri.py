"""Dietary Reference Intakes by age and sex, and the comparison logic.

Values: National Academies DRIs, as published by Health Canada and read from
its pages by script on 2026-12-26 (canada.ca, dietary reference intakes tables):
- vitamins: .../reference-values-vitamins-dietary-reference-intakes-tables-2005.html
- elements: .../reference-values-elements.html (sodium/potassium 2019)
- macronutrients: .../reference-values-macronutrients-dietary-reference-intakes-tables-2005.html

Adults only: a child's needs aren't guessed at, so under 18 there are no targets.

Upper limits (UL) only flag what food can actually push over. Where the UL
covers supplements/fortified foods only (magnesium, vitamin E, niacin,
folic acid; nutrition_supplements checks those) or only preformed retinol (vitamin A, while FDC reports RAE,
which includes carotenoids), `ul_scope` says so and no food total is
flagged against it. Sodium uses its chronic disease risk reduction level.

Note: FDC niacin is preformed niacin, not niacin equivalents (which add
tryptophan), so niacin reads low against an NE-based RDA.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Mapping, Optional

# key: (kind, ul_scope), in the order of the rows below.
#   kind: "RDA" or "AI"
#   ul_scope: "total" (food counts), "supplements", "preformed", or None
NUTRIENTS: dict[str, tuple[str, Optional[str]]] = {
    "protein_g": ("RDA", None),
    "carbs_g": ("RDA", None),
    "fiber_g": ("AI", None),
    "ala_g": ("AI", None),
    "calcium_mg": ("RDA", "total"),
    "copper_mg": ("RDA", "total"),
    "iron_mg": ("RDA", "total"),
    "magnesium_mg": ("RDA", "supplements"),
    "manganese_mg": ("AI", "total"),
    "phosphorus_mg": ("RDA", "total"),
    "selenium_ug": ("RDA", "total"),
    "zinc_mg": ("RDA", "total"),
    "potassium_mg": ("AI", None),
    "sodium_mg": ("AI", None),
    "vit_a_rae_ug": ("RDA", "preformed"),
    "vit_c_mg": ("RDA", "total"),
    "vit_d_ug": ("RDA", "total"),
    "vit_e_mg": ("RDA", "supplements"),
    "vit_k_ug": ("AI", None),
    "thiamin_mg": ("RDA", None),
    "riboflavin_mg": ("RDA", None),
    "niacin_mg": ("RDA", "supplements"),
    "pantothenic_mg": ("AI", None),
    "b6_mg": ("RDA", "total"),
    "folate_dfe_ug": ("RDA", "supplements"),
    "b12_ug": ("RDA", None),
    "choline_mg": ("AI", "total"),
}

# (who, youngest age): one number per nutrient above. None: none is set.
TARGETS: dict[tuple[str, int], tuple] = {
    ("male", 18): (
        52, 130, 38, 1.6, 1300, 0.89, 11, 410, 2.2, 1250, 55, 11, 3000, 1500, 900, 75, 15, 15, 75,
        1.2, 1.3, 16, 5, 1.3, 400, 2.4, 550),
    ("male", 19): (
        56, 130, 38, 1.6, 1000, 0.9, 8, 400, 2.3, 700, 55, 11, 3400, 1500, 900, 90, 15, 15, 120,
        1.2, 1.3, 16, 5, 1.3, 400, 2.4, 550),
    ("male", 31): (
        56, 130, 38, 1.6, 1000, 0.9, 8, 420, 2.3, 700, 55, 11, 3400, 1500, 900, 90, 15, 15, 120,
        1.2, 1.3, 16, 5, 1.3, 400, 2.4, 550),
    ("male", 51): (
        56, 130, 30, 1.6, 1000, 0.9, 8, 420, 2.3, 700, 55, 11, 3400, 1500, 900, 90, 15, 15, 120,
        1.2, 1.3, 16, 5, 1.7, 400, 2.4, 550),
    ("male", 71): (
        56, 130, 30, 1.6, 1200, 0.9, 8, 420, 2.3, 700, 55, 11, 3400, 1500, 900, 90, 20, 15, 120,
        1.2, 1.3, 16, 5, 1.7, 400, 2.4, 550),
    ("female", 18): (
        46, 130, 26, 1.1, 1300, 0.89, 15, 360, 1.6, 1250, 55, 9, 2300, 1500, 700, 65, 15, 15, 75, 1,
        1, 14, 5, 1.2, 400, 2.4, 400),
    ("female", 19): (
        46, 130, 25, 1.1, 1000, 0.9, 18, 310, 1.8, 700, 55, 8, 2600, 1500, 700, 75, 15, 15, 90, 1.1,
        1.1, 14, 5, 1.3, 400, 2.4, 425),
    ("female", 31): (
        46, 130, 25, 1.1, 1000, 0.9, 18, 320, 1.8, 700, 55, 8, 2600, 1500, 700, 75, 15, 15, 90, 1.1,
        1.1, 14, 5, 1.3, 400, 2.4, 425),
    ("female", 51): (
        46, 130, 21, 1.1, 1200, 0.9, 8, 320, 1.8, 700, 55, 8, 2600, 1500, 700, 75, 15, 15, 90, 1.1,
        1.1, 14, 5, 1.5, 400, 2.4, 425),
    ("female", 71): (
        46, 130, 21, 1.1, 1200, 0.9, 8, 320, 1.8, 700, 55, 8, 2600, 1500, 700, 75, 20, 15, 90, 1.1,
        1.1, 14, 5, 1.5, 400, 2.4, 425),
    ("pregnant", 18): (
        71, 175, 28, 1.4, 1300, 1, 27, 400, 2, 1250, 60, 12, 2600, 1500, 750, 80, 15, 15, 75, 1.4,
        1.4, 18, 6, 1.9, 600, 2.6, 450),
    ("pregnant", 19): (
        71, 175, 28, 1.4, 1000, 1, 27, 350, 2, 700, 60, 11, 2900, 1500, 770, 85, 15, 15, 90, 1.4,
        1.4, 18, 6, 1.9, 600, 2.6, 450),
    ("pregnant", 31): (
        71, 175, 28, 1.4, 1000, 1, 27, 360, 2, 700, 60, 11, 2900, 1500, 770, 85, 15, 15, 90, 1.4,
        1.4, 18, 6, 1.9, 600, 2.6, 450),
    ("breastfeeding", 18): (
        71, 210, 29, 1.3, 1300, 1.3, 10, 360, 2.6, 1250, 70, 13, 2500, 1500, 1200, 115, 15, 19, 75,
        1.4, 1.6, 17, 7, 2, 500, 2.8, 550),
    ("breastfeeding", 19): (
        71, 210, 29, 1.3, 1000, 1.3, 9, 310, 2.6, 700, 70, 12, 2800, 1500, 1300, 120, 15, 19, 90,
        1.4, 1.6, 17, 7, 2, 500, 2.8, 550),
    ("breastfeeding", 31): (
        71, 210, 29, 1.3, 1000, 1.3, 9, 320, 2.6, 700, 70, 12, 2800, 1500, 1300, 120, 15, 19, 90,
        1.4, 1.6, 17, 7, 2, 500, 2.8, 550),
}

UPPER: dict[tuple[str, int], tuple] = {
    ("male", 18): (
        None, None, None, None, 3000, 8, 45, 350, 9, 4000, 400, 34, None, None, 2800, 1800, 100,
        800, None, None, None, 30, None, 80, 800, None, 3000),
    ("male", 19): (
        None, None, None, None, 2500, 10, 45, 350, 11, 4000, 400, 40, None, None, 3000, 2000, 100,
        1000, None, None, None, 35, None, 100, 1000, None, 3500),
    ("male", 31): (
        None, None, None, None, 2500, 10, 45, 350, 11, 4000, 400, 40, None, None, 3000, 2000, 100,
        1000, None, None, None, 35, None, 100, 1000, None, 3500),
    ("male", 51): (
        None, None, None, None, 2000, 10, 45, 350, 11, 4000, 400, 40, None, None, 3000, 2000, 100,
        1000, None, None, None, 35, None, 100, 1000, None, 3500),
    ("male", 71): (
        None, None, None, None, 2000, 10, 45, 350, 11, 3000, 400, 40, None, None, 3000, 2000, 100,
        1000, None, None, None, 35, None, 100, 1000, None, 3500),
    ("female", 18): (
        None, None, None, None, 3000, 8, 45, 350, 9, 4000, 400, 34, None, None, 2800, 1800, 100,
        800, None, None, None, 30, None, 80, 800, None, 3000),
    ("female", 19): (
        None, None, None, None, 2500, 10, 45, 350, 11, 4000, 400, 40, None, None, 3000, 2000, 100,
        1000, None, None, None, 35, None, 100, 1000, None, 3500),
    ("female", 31): (
        None, None, None, None, 2500, 10, 45, 350, 11, 4000, 400, 40, None, None, 3000, 2000, 100,
        1000, None, None, None, 35, None, 100, 1000, None, 3500),
    ("female", 51): (
        None, None, None, None, 2000, 10, 45, 350, 11, 4000, 400, 40, None, None, 3000, 2000, 100,
        1000, None, None, None, 35, None, 100, 1000, None, 3500),
    ("female", 71): (
        None, None, None, None, 2000, 10, 45, 350, 11, 3000, 400, 40, None, None, 3000, 2000, 100,
        1000, None, None, None, 35, None, 100, 1000, None, 3500),
    ("pregnant", 18): (
        None, None, None, None, 3000, 8, 45, 350, 9, 3500, 400, 34, None, None, 2800, 1800, 100,
        800, None, None, None, 30, None, 80, 800, None, 3000),
    ("pregnant", 19): (
        None, None, None, None, 2500, 10, 45, 350, 11, 3500, 400, 40, None, None, 3000, 2000, 100,
        1000, None, None, None, 35, None, 100, 1000, None, 3500),
    ("pregnant", 31): (
        None, None, None, None, 2500, 10, 45, 350, 11, 3500, 400, 40, None, None, 3000, 2000, 100,
        1000, None, None, None, 35, None, 100, 1000, None, 3500),
    ("breastfeeding", 18): (
        None, None, None, None, 3000, 8, 45, 350, 9, 4000, 400, 34, None, None, 2800, 1800, 100,
        800, None, None, None, 30, None, 80, 800, None, 3000),
    ("breastfeeding", 19): (
        None, None, None, None, 2500, 10, 45, 350, 11, 4000, 400, 40, None, None, 3000, 2000, 100,
        1000, None, None, None, 35, None, 100, 1000, None, 3500),
    ("breastfeeding", 31): (
        None, None, None, None, 2500, 10, 45, 350, 11, 4000, 400, 40, None, None, 3000, 2000, 100,
        1000, None, None, None, 35, None, 100, 1000, None, 3500),
}

# Chronic disease risk reduction intake: intake above this is worth cutting.
# The same for every adult group.
CDRR = {"sodium_mg": 2300.0}

# Daily limits, for nutrients where less is better. Added sugar has no DRI:
# these are the American Heart Association's limits (heart.org, "How Much
# Sugar Is Too Much?"). They count added sugar only, not fruit or plain milk.
SUGAR = {"male": 36.0, "female": 25.0}

# Below this share of grams with data, a low total isn't trusted as low.
MIN_COVERAGE = 0.8

# Sodium's AI is a floor almost nobody misses; only its risk level matters.
NO_LOW_FLAG = {"sodium_mg"}

ADULT = 18
STATUS = ("pregnant", "breastfeeding")


@dataclass(frozen=True)
class Reference:
    """What one person's day is compared with. targets has no nutrient without one."""
    name: str
    targets: Mapping[str, float] = field(default_factory=dict)
    upper: Mapping[str, float] = field(default_factory=dict)
    limits: Mapping[str, float] = field(default_factory=dict)

    def assess(self, key: str, amount: float, coverage: float, judge_low: bool,
               own: Optional[tuple[float, Optional[float]]] = None) -> dict:
        """Compare one nutrient amount (a day's total or a daily average)
        against its reference. `judge_low` is False for single days: one day
        below the RDA means little, a 7-day average below it is the signal.
        own: (lowest, highest or None), their own target in place of the reference."""
        target, ul = self.targets.get(key), self.upper.get(key)
        kind, ul_scope = NUTRIENTS.get(key, (None, None))
        if target is None:
            kind = None
        if own:
            kind, target = "own", own[0]
        out: dict = {"target_kind": kind, "target": target, "pct_of_target": None, "flag": None}
        if own and own[1]:
            out["target_high"] = own[1]
        if target:
            out["pct_of_target"] = round(100.0 * amount / target)
        if ul is not None:
            out["upper_limit"] = ul
            out["upper_limit_applies_to"] = ul_scope
        if key in self.limits:
            out["risk_reduction_level"] = self.limits[key]

        if ul is not None and ul_scope == "total" and amount > ul:
            out["flag"] = "over_upper_limit"
        elif key in self.limits and amount > self.limits[key]:
            out["flag"] = "over_risk_level"
        elif judge_low and target and amount < target and key not in NO_LOW_FLAG:
            out["flag"] = "low" if coverage >= MIN_COVERAGE else "low_but_incomplete_data"
        return out


def _row(table: Mapping[tuple[str, int], tuple], who: str, age: int) -> tuple[int, dict[str, float]]:
    """The group's youngest age, and its numbers. Pregnancy past 50 uses the oldest group given."""
    start = max(a for w, a in table if w == who and a <= age)
    return start, {k: float(v) for k, v in zip(NUTRIENTS, table[(who, start)]) if v is not None}


def _ages(start: int) -> str:
    return {18: "18", 19: "19 to 30", 31: "31 to 50", 51: "51 to 70", 71: "over 70"}[start]


def reference(sex: Optional[str], age: Optional[int], status: Optional[str] = None) -> Reference:
    """The reference for a person. Without a sex it takes the higher target
    and the lower limit of the two, so nothing short is missed; without an
    age, 31 to 50."""
    if age is not None and age < ADULT:
        return Reference("under 18, so no targets")
    at = 31 if age is None else age
    if status in STATUS and sex == "female":
        start, targets = _row(TARGETS, status, at)
        return Reference(f"{status}, {_ages(start)}", targets, _row(UPPER, status, at)[1], {**CDRR, "added_sugars_g": SUGAR["female"]})
    known = [sex] if sex in SUGAR else list(SUGAR)
    rows = [_row(TARGETS, w, at) for w in known]
    ups = [_row(UPPER, w, at)[1] for w in known]
    name = f"{sex if sex in SUGAR else 'any adult'}, {_ages(rows[0][0])}"
    return Reference(name, {k: max(t[k] for _, t in rows) for k in rows[0][1]}, {k: min(u[k] for u in ups) for k in ups[0]},
                     {**CDRR, "added_sugars_g": min(SUGAR[w] for w in known)})
