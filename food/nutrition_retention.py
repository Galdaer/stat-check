"""Cooking losses from the USDA Table of Nutrient Retention Factors, Release 6.

USDA publishes the table (CC0) as a caret-delimited text file. Each line is
one cooking method and one nutrient:

    ~0855~^~05~^~CHICKEN,SIMMERED,WO/DRIPPINGS~^~401~^~Vitamin C, total ascorbic acid~^~...~^~09/1975~

fields: retention code, food group, method description, SR nutrient number,
nutrient name, true retention in percent, date.

"True retention" is the share of a nutrient in the RAW food that is still
there after cooking, so a factor multiplies the raw ingredient's amount
directly. That is exactly how recipe ingredients are stored here (raw grams),
which is why a factor can be applied per ingredient.

The table covers 8 minerals, 16 vitamins and carotenoids, and alcohol. For
this service's nutrient set that means calcium, iron, magnesium, phosphorus,
potassium, sodium, zinc, copper, vitamin C, thiamin, riboflavin, niacin, B6,
folate, choline, B12 and vitamin A. The table has no factors for vitamin A
RAE or folate DFE; vitamin A RE and total folate are the closest columns and
are used for them. Selenium, manganese, pantothenic acid, vitamins D, E and
K, macros and energy have no factors and stay at 100%.

The file is not vendored: nutrition-api downloads it once into Postgres
(RETENTION_URL, override with NUTRITION_RETENTION_URL) when the table is empty.
"""

from __future__ import annotations

import os
from typing import Any, Iterable, Optional
from said import Wrong

RETENTION_URL = os.environ.get(
    "NUTRITION_RETENTION_URL",
    "https://www.ars.usda.gov/ARSUserFiles/80400535/Data/retn/retn06.txt",
)

# USDA SR food group codes, so a method reads as "Poultry" not "05".
FOOD_GROUPS = {
    "01": "Dairy and egg", "02": "Spices and herbs", "04": "Fats and oils",
    "05": "Poultry", "06": "Soups, sauces and gravies", "07": "Sausages and luncheon meats",
    "08": "Breakfast cereals", "09": "Fruits", "10": "Pork", "11": "Vegetables",
    "12": "Nuts and seeds", "13": "Beef", "14": "Beverages", "15": "Fish and shellfish",
    "16": "Legumes", "17": "Lamb, veal and game", "18": "Baked products", "19": "Sweets",
    "20": "Cereal grains and pasta", "21": "Fast foods", "22": "Mixed dishes",
}

# nutrient key -> SR nutrient numbers in the retention table, first found wins.
RETENTION_NUTRIENTS: dict[str, tuple[str, ...]] = {
    "calcium_mg": ("301",),
    "iron_mg": ("303",),
    "magnesium_mg": ("304",),
    "phosphorus_mg": ("305",),
    "potassium_mg": ("306",),
    "sodium_mg": ("307",),
    "zinc_mg": ("309",),
    "copper_mg": ("312",),
    "vit_c_mg": ("401",),
    "thiamin_mg": ("404",),
    "riboflavin_mg": ("405",),
    "niacin_mg": ("406",),
    "b6_mg": ("415",),
    "folate_dfe_ug": ("435", "417"),   # no DFE column; total folate is closest
    "b12_ug": ("418",),
    "choline_mg": ("421",),
    "vit_a_rae_ug": ("320", "392"),    # no RAE column; vitamin A RE is closest
}


def _fields(line: str) -> list[str]:
    return [f.strip().strip("~") for f in line.rstrip("\r\n").split("^")]


def parse_retention_text(text: str) -> list[dict[str, Any]]:
    """Rows {code, food_group, description, factors{nutr_no: percent}}, in
    file order. Malformed lines are skipped; a file with no valid line raises."""
    by_code: dict[str, dict[str, Any]] = {}
    for line in text.splitlines():
        if not line.strip():
            continue
        f = _fields(line)
        if len(f) < 6:
            continue
        code, group, desc, nutr_no, _name, value = f[:6]
        if not code or not nutr_no:
            continue
        try:
            pct = float(value)
        except ValueError:
            continue
        row = by_code.setdefault(
            code, {"code": code, "food_group": group, "description": desc, "factors": {}})
        row["factors"][nutr_no] = pct
    if not by_code:
        raise Wrong("no retention factors found in the file")
    return list(by_code.values())


def factors_for_keys(raw: dict[str, Any]) -> dict[str, float]:
    """SR-numbered percents -> {nutrient key: fraction kept}, only for keys the
    table covers. Percents are clamped to 0-100, since cooking can't add a
    nutrient that wasn't in the raw food."""
    out: dict[str, float] = {}
    for key, numbers in RETENTION_NUTRIENTS.items():
        for n in numbers:
            if n in raw and raw[n] is not None:
                out[key] = max(0.0, min(100.0, float(raw[n]))) / 100.0
                break
    return out


def apply_retention(per_100g: dict[str, float], factors: Optional[dict[str, float]]) -> dict[str, float]:
    """A raw food's nutrients per 100 g, after cooking losses."""
    if not factors:
        return dict(per_100g)
    return {k: v * factors.get(k, 1.0) for k, v in per_100g.items()}


def cooked_foods(foods: dict[int, dict[str, float]], codes: dict[int, str],
                 table: dict[str, dict[str, Any]]) -> dict[int, dict[str, float]]:
    """Per-100 g nutrients for each food, with its cooking method applied.
    `codes` maps food_id to a retention code; `table` maps a code to a row
    with "factors" (SR numbers). Unknown codes leave the food unchanged."""
    out: dict[int, dict[str, float]] = {}
    for fid, nutrients in foods.items():
        row = table.get(codes.get(fid, "")) if codes.get(fid) else None
        # Unchanged foods are passed on as they are, with their estimate marks.
        out[fid] = apply_retention(nutrients, factors_for_keys(row["factors"])) if row else nutrients
    return out


def effective_codes(ingredient_codes: Iterable[tuple[int, Optional[str]]],
                    overrides: Optional[Iterable[dict]] = None) -> dict[int, str]:
    """Food -> retention code for one batch. The recipe's per-ingredient codes
    come first (the first code given for a food wins); each override
    {food_id, retention_code} then sets or, with an empty code, clears it."""
    codes: dict[int, str] = {}
    for fid, code in ingredient_codes:
        if code and int(fid) not in codes:
            codes[int(fid)] = str(code)
    for o in overrides or []:
        fid = int(o["food_id"])
        code = o.get("retention_code")
        if code:
            codes[fid] = str(code)
        else:
            codes.pop(fid, None)
    return codes
