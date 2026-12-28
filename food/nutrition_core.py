"""Pure nutrition math for nutrition-api: no database, no network.

Everything here works on plain dicts so it can be unit-tested without
Postgres, FastAPI or the USDA API:

- NUTRIENTS: the tracked nutrient set, each mapped to the FoodData Central
  (FDC) nutrient ids/numbers it can come from, in priority order.
- parse_fdc_food(): turns an FDC food JSON (API detail, search hit, or the
  fdc.nal.usda.gov portal format) into nutrients per 100 g + portion weights.
- Totals: amounts plus per-nutrient "coverage" - how many of the grams eaten
  came from foods that actually report that nutrient. A low vitamin K total
  with 30% coverage means missing data, not a low intake.
- batch_ingredients() / portion_totals(): a recipe scaled into a batch, with
  per-batch swaps, divided into portions.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Iterable, Optional
from said import Wrong

# key, label, unit, FDC nutrient ids (priority order), FDC nutrient numbers.
# Ids and numbers were checked against an SR Legacy food's JSON on
# fdc.nal.usda.gov (2026-12-19). Foundation Foods stopped reporting energy as
# id 1008 in Oct 2020 and report Atwater energy instead: 2048 (specific
# factors, preferred) and 2047 (general factors), per FDC's Foundation Foods
# documentation. ALA: 1404 is the n-3 isomer where analyzed; 1270 (all 18:3,
# nearly all ALA in food) is the fallback most SR Legacy foods carry.
NUTRIENTS: list[tuple[str, str, str, tuple[int, ...], tuple[str, ...]]] = [
    ("energy_kcal", "Energy", "kcal", (1008, 2048, 2047), ("208", "958", "957")),
    ("protein_g", "Protein", "g", (1003,), ("203",)),
    ("fat_g", "Fat", "g", (1004,), ("204",)),
    ("sat_fat_g", "Saturated fat", "g", (1258,), ("606",)),
    ("carbs_g", "Carbohydrate", "g", (1005,), ("205",)),
    ("fiber_g", "Fiber", "g", (1079,), ("291",)),
    ("sugars_g", "Sugars", "g", (2000,), ("269",)),
    ("added_sugars_g", "Added sugar", "g", (1235,), ("539",)),
    ("sodium_mg", "Sodium", "mg", (1093,), ("307",)),
    ("potassium_mg", "Potassium", "mg", (1092,), ("306",)),
    ("calcium_mg", "Calcium", "mg", (1087,), ("301",)),
    ("iron_mg", "Iron", "mg", (1089,), ("303",)),
    ("magnesium_mg", "Magnesium", "mg", (1090,), ("304",)),
    ("zinc_mg", "Zinc", "mg", (1095,), ("309",)),
    ("phosphorus_mg", "Phosphorus", "mg", (1091,), ("305",)),
    ("selenium_ug", "Selenium", "ug", (1103,), ("317",)),
    ("copper_mg", "Copper", "mg", (1098,), ("312",)),
    ("manganese_mg", "Manganese", "mg", (1101,), ("315",)),
    ("vit_a_rae_ug", "Vitamin A (RAE)", "ug", (1106,), ("320",)),
    ("vit_c_mg", "Vitamin C", "mg", (1162,), ("401",)),
    ("vit_d_ug", "Vitamin D", "ug", (1114,), ("328",)),
    ("vit_e_mg", "Vitamin E", "mg", (1109,), ("323",)),
    ("vit_k_ug", "Vitamin K", "ug", (1185,), ("430",)),
    ("thiamin_mg", "Thiamin (B1)", "mg", (1165,), ("404",)),
    ("riboflavin_mg", "Riboflavin (B2)", "mg", (1166,), ("405",)),
    ("niacin_mg", "Niacin (B3)", "mg", (1167,), ("406",)),
    ("pantothenic_mg", "Pantothenic acid (B5)", "mg", (1170,), ("410",)),
    ("b6_mg", "Vitamin B6", "mg", (1175,), ("415",)),
    ("folate_dfe_ug", "Folate (DFE)", "ug", (1190,), ("435",)),
    ("b12_ug", "Vitamin B12", "ug", (1178,), ("418",)),
    ("choline_mg", "Choline", "mg", (1180,), ("421",)),
    ("ala_g", "Omega-3 ALA", "g", (1404, 1270), ("851", "619")),
    ("epa_g", "Omega-3 EPA", "g", (1278,), ("629",)),
    ("dha_g", "Omega-3 DHA", "g", (1272,), ("621",)),
]

NUTRIENT_KEYS = [n[0] for n in NUTRIENTS]
NUTRIENT_UNITS = {n[0]: n[2] for n in NUTRIENTS}
NUTRIENT_LABELS = {n[0]: n[1] for n in NUTRIENTS}

_MASS_FACTORS = {"g": 1.0, "mg": 1e-3, "ug": 1e-6}


def normalize_unit(unit: Optional[str]) -> str:
    u = (unit or "").strip().lower().replace("µ", "u").replace("μ", "u")
    return {"mcg": "ug", "kcal": "kcal", "kj": "kj"}.get(u, u)


def convert_amount(value: float, from_unit: Optional[str], to_unit: str) -> Optional[float]:
    """Convert between g/mg/ug; kcal stays kcal. None when the units can't
    be converted (IU, kJ), so a wrong-unit value is dropped, not mis-scaled."""
    src, dst = normalize_unit(from_unit), normalize_unit(to_unit)
    if src == dst:
        return float(value)
    if src in _MASS_FACTORS and dst in _MASS_FACTORS:
        return float(value) * _MASS_FACTORS[src] / _MASS_FACTORS[dst]
    return None


def _nutrient_fields(entry: dict) -> tuple[Optional[int], Optional[str], Optional[str], Optional[float]]:
    """(id, number, unit, amount) from any of FDC's foodNutrients shapes:
    API full ({nutrient:{id,number,unitName}, amount}), API search hit
    ({nutrientId, nutrientNumber, unitName, value}), abridged ({number,
    unitName, amount}) and the portal JSON ({nutrient:{id, number,
    nutrientUnit:{name}}, value})."""
    nested = entry.get("nutrient") or {}
    nid = entry.get("nutrientId", nested.get("id"))
    number = entry.get("nutrientNumber", entry.get("number", nested.get("number")))
    unit = (
        entry.get("unitName")
        or nested.get("unitName")
        or (nested.get("nutrientUnit") or {}).get("name")
    )
    amount = entry.get("amount", entry.get("value"))
    try:
        nid = int(nid) if nid is not None else None
    except (TypeError, ValueError):
        nid = None
    try:
        amount = float(amount) if amount is not None else None
    except (TypeError, ValueError):
        amount = None
    return nid, (str(number) if number is not None else None), unit, amount


def extract_nutrients(food_nutrients: Iterable[dict]) -> dict[str, float]:
    """Tracked nutrients per 100 g from an FDC foodNutrients list."""
    by_id: dict[int, tuple[Optional[str], float]] = {}
    by_number: dict[str, tuple[Optional[str], float]] = {}
    for entry in food_nutrients or []:
        nid, number, unit, amount = _nutrient_fields(entry)
        if amount is None:
            continue
        if nid is not None:
            by_id.setdefault(nid, (unit, amount))
        if number:
            by_number.setdefault(number, (unit, amount))

    out: dict[str, float] = {}
    for key, _label, unit, ids, numbers in NUTRIENTS:
        candidates = [by_id[i] for i in ids if i in by_id]
        candidates += [by_number[n] for n in numbers if n in by_number]
        for src_unit, amount in candidates:
            converted = convert_amount(amount, src_unit or unit, unit)
            if converted is not None:
                out[key] = round(converted, 6)
                break
    return out


def extract_portions(food: dict) -> list[dict]:
    """[{description, grams}] household measures from an FDC food."""
    portions: list[dict] = []
    for p in (food.get("foodPortions") or food.get("foodMeasures") or []):
        grams = p.get("gramWeight")
        if not grams:
            continue
        measure = p.get("measureUnit") or {}
        unit_name = measure.get("name") or measure.get("abbreviation") or ""
        if unit_name == "undetermined":
            unit_name = ""
        desc = (
            p.get("portionDescription")
            or p.get("disseminationText")
            or " ".join(
                str(x) for x in (p.get("amount") or p.get("value"), unit_name, p.get("modifier"))
                if x not in (None, "")
            )
        )
        portions.append({"description": desc.strip() or "portion", "grams": float(grams)})
    serving = food.get("servingSize")
    if serving and str(food.get("servingSizeUnit")).strip().lower() in ("g", "grm", "ml", "mlt"):  # a drink's mL count as grams
        desc = food.get("householdServingFullText") or "1 serving"
        portions.append({"description": f"{desc} (label serving)", "grams": float(serving)})
    return portions


def parse_fdc_food(food: dict) -> dict:
    """{fdc_id, description, data_type, brand, nutrients (per 100 g), portions}.

    FDC reports foodNutrients per 100 g for every data type, Branded
    included (the per-serving label values are in labelNutrients, unused).
    """
    return {
        "fdc_id": int(food["fdcId"]),
        "description": (food.get("description") or "").strip(),
        "data_type": food.get("dataType") or food.get("foodType") or "",
        "brand": (food.get("brandOwner") or food.get("brandName") or "").strip() or None,
        "nutrients": extract_nutrients(food.get("foodNutrients") or []),
        "portions": extract_portions(food),
    }


_DATA_TYPE_RANK = {"Foundation": 0, "SR Legacy": 1, "Survey (FNDDS)": 2, "Branded": 3}
# Words that mark a prepared dish; ranked last unless the query asks for them.
_DISH_WORDS = ("breaded", "fried", "sauce", "soup", "salad", "sandwich", "with",
               "babyfood", "dried", "canned", "imitation", "restaurant")


def search_words(query: str) -> list[str]:
    """Lower-case words with plural endings cut, for matching at word starts."""
    words = []
    for w in re.findall(r"[a-z0-9]+", query.lower()):
        if len(w) > 4 and w.endswith("ies"):
            w = w[:-3]
        elif len(w) > 4 and w.endswith("oes"):
            w = w[:-2]
        elif len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
            w = w[:-1]
        words.append(w)
    return words


def rank_foods(rows: list[dict], words: list[str]) -> list[dict]:
    """Best match first: whole words, then words named early in the
    description, then plain (raw, whole) foods, then fuller data types,
    then short names."""
    def key(row: dict) -> tuple:
        desc = row["description"].lower()
        tokens = re.findall(r"[a-z0-9]+", desc)
        head = re.findall(r"[a-z0-9]+", ",".join(desc.split(",")[:2]))
        partial = sum(not any(t in (w, w + "s", w + "es", w + "y", w + "ies") for t in tokens)
                      for w in words)
        late = sum(not any(t.startswith(w) for t in head) for w in words)
        dish = sum(d in tokens and d not in words for d in _DISH_WORDS)
        # USDA files some foods under a group ("Crustaceans, shrimp, raw"),
        # so look for the food's own name in either of the first two parts.
        parts = [search_words(p) for p in desc.split(",")[:2]]
        named = next((i for i, p in enumerate(parts) if p and set(p) <= set(words)), 2)
        plain = -(("raw" in tokens) + ("whole" in tokens))
        return (partial, late, dish, named == 2, plain, named,
                _DATA_TYPE_RANK.get(row.get("data_type", ""), 9), len(desc), desc)
    return sorted(rows, key=key)


@dataclass
class Totals:
    """Nutrient amounts for some quantity of food, plus coverage bookkeeping:
    covered_grams[k] = grams eaten from foods that report nutrient k."""

    amounts: dict[str, float] = field(default_factory=dict)
    covered_grams: dict[str, float] = field(default_factory=dict)
    grams: float = 0.0
    # The part of an amount that is a guess from a similar food (nutrition_fill).
    guessed: dict[str, float] = field(default_factory=dict)

    def add(self, other: "Totals", factor: float = 1.0) -> None:
        for k, v in other.amounts.items():
            self.amounts[k] = self.amounts.get(k, 0.0) + v * factor
        for k, v in other.covered_grams.items():
            self.covered_grams[k] = self.covered_grams.get(k, 0.0) + v * factor
        for k, v in other.guessed.items():
            self.guessed[k] = self.guessed.get(k, 0.0) + v * factor
        self.grams += other.grams * factor

    def scaled(self, factor: float) -> "Totals":
        out = Totals()
        out.add(self, factor)
        return out

    def coverage(self, key: str) -> float:
        if self.grams <= 0:
            return 0.0
        return min(1.0, self.covered_grams.get(key, 0.0) / self.grams)

    def as_dict(self, digits: int = 2) -> dict:
        return {
            "grams": round(self.grams, 1),
            "nutrients": {
                k: {
                    "amount": round(self.amounts.get(k, 0.0), digits),
                    "unit": NUTRIENT_UNITS[k],
                    "coverage": round(self.coverage(k), 2),
                }
                for k in NUTRIENT_KEYS
            },
        }


def food_totals(per_100g: dict[str, float], grams: float) -> Totals:
    """Totals for `grams` of a food whose nutrients are given per 100 g."""
    t = Totals(grams=float(grams))
    for k, v in per_100g.items():
        if k in NUTRIENT_UNITS:
            t.amounts[k] = v * grams / 100.0
            t.covered_grams[k] = float(grams)
            if k in getattr(per_100g, "guessed", ()):
                t.guessed[k] = t.amounts[k]
    return t


def batch_ingredients(
    recipe_ingredients: Iterable[tuple[int, float]],
    scale: float = 1.0,
    adjustments: Optional[Iterable[dict]] = None,
) -> list[tuple[int, float]]:
    """Final (food_id, grams) for one cooking of a recipe.

    Recipe grams are multiplied by `scale` and summed per food. Each
    adjustment {food_id, grams} then sets that food's total grams in the
    batch: 0 drops it (skipped yogurt), a new food adds it (tamari added),
    another value replaces the scaled amount.
    """
    if scale <= 0:
        raise Wrong("scale must be greater than 0")
    order: list[int] = []
    grams: dict[int, float] = {}
    for food_id, g in recipe_ingredients:
        if food_id not in grams:
            order.append(food_id)
            grams[food_id] = 0.0
        grams[food_id] += float(g) * scale
    for adj in adjustments or []:
        food_id, g = int(adj["food_id"]), float(adj["grams"])
        if g < 0:
            raise Wrong("adjustment grams can't be negative")
        if food_id not in grams:
            order.append(food_id)
        grams[food_id] = g
    return [(f, grams[f]) for f in order if grams[f] > 0]


def portion_totals(
    ingredients: Iterable[tuple[int, float]],
    foods: dict[int, dict[str, float]],
    portions: float,
) -> Totals:
    """Totals for ONE portion of a batch. `foods` maps food_id to its
    nutrients per 100 g; a food missing from it counts as grams with no data."""
    if portions <= 0:
        raise Wrong("portions must be greater than 0")
    batch = Totals()
    for food_id, g in ingredients:
        batch.add(food_totals(foods.get(food_id, {}), g))
    return batch.scaled(1.0 / portions)


def per_100g_from_serving(nutrients_per_serving: dict[str, Any], serving_grams: float) -> dict[str, float]:
    """A label or supplement facts panel (per serving) as per-100 g values,
    so custom foods share the same math as FDC foods. Unknown keys raise."""
    if serving_grams <= 0:
        raise Wrong("serving_grams must be greater than 0")
    unknown = sorted(set(nutrients_per_serving) - set(NUTRIENT_UNITS))
    if unknown:
        raise Wrong(f"unknown nutrient keys: {', '.join(unknown)}")
    return {
        k: float(v) * 100.0 / serving_grams
        for k, v in nutrients_per_serving.items()
        if v is not None
    }
