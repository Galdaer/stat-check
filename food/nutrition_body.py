"""What the scale says a body is made of: the latest reading, what each number
was before, and how a change in weight splits up.

A home scale estimates all of it from a small current through the feet. The
levels can be well off (Frija-Masson 2021, 10.2196/22487), while changes over
months follow a lab's more closely, give or take about 2 points of body fat
(Siedler 2022, British Journal of Nutrition). So changes are only given over
two weeks or more, and in plain "the scale puts" words.
"""

from datetime import date, timedelta
from typing import Optional

from nutrition_units import weight

# Field, name, unit, and whether it's one of the few to show first.
PARTS = [
    ("body_fat_pct", "Body fat", "%", True), ("muscle_mass_lb", "Muscle and water", "lb", True),
    ("body_water_pct", "Body water", "%", True), ("bone_mass_lb", "Bone", "lb", True),
    ("muscle_rate_pct", "Muscle rate", "%", False), ("skeletal_muscle_pct", "Skeletal muscle", "%", False), ("protein_pct", "Protein", "%", False),
    ("subcutaneous_fat_pct", "Fat under the skin", "%", False), ("visceral_fat", "Fat around organs", "rating", False),
    ("bmi", "BMI", "", False), ("bmr_kcal", "Calories at rest", "kcal", False), ("body_age", "Body age", "years", False),
    ("heart_rate_bpm", "Heart rate on the scale", "bpm", False), ("cardiac_index", "Cardiac index (L/min/m²)", "", False),
]
FIELDS = [k for k, *_ in PARTS]
APART = timedelta(days=14)  # less than this is mostly water and food


def body(rows: list[dict], units: str = "us") -> Optional[dict]:
    """units is for the sentence; the numbers stay as the scale's. From the scale's readings, oldest first: {"day", "time", "weight_lb", "body"}."""
    full = [r for r in rows if r.get("body", {}).get("body_fat_pct") is not None]
    if not full:
        return None
    now = full[-1]
    old = next((r for r in reversed(full) if now["day"] - r["day"] >= APART), None)
    return {
        "date": now["day"].isoformat(), "time": now.get("time"), "before": old and old["day"].isoformat(),
        "parts": [{"key": k, "label": name, "unit": unit, "main": main, "value": now["body"][k],
                   "before": old["body"].get(k) if old else None}
                  for k, name, unit, main in PARTS if now["body"].get(k) is not None],
        "split": split(old, now, units) if old else None,
        "history": {k: [{"date": d.isoformat(), "value": v} for d, v in
                        {r["day"]: r["body"][k] for r in full if r["body"].get(k) is not None}.items()] for k in FIELDS},
    }


def split(old: dict, now: dict, units: str = "us") -> Optional[str]:
    """How much of a change in weight the scale puts down to fat."""
    change = now["weight_lb"] - old["weight_lb"]
    if abs(change) < 2 or None in (old["body"].get("muscle_mass_lb"), now["body"].get("muscle_mass_lb")):
        return None
    fat = now["weight_lb"] * now["body"]["body_fat_pct"] / 100 - old["weight_lb"] * old["body"]["body_fat_pct"] / 100
    lean = now["body"]["muscle_mass_lb"] - old["body"]["muscle_mass_lb"]

    def said(v: float, what: str) -> str:
        return f"no change in {what}" if abs(v) < 0.05 else f"{weight(abs(v), units)} {'less' if v < 0 else 'more'} {what}"
    return (f"You weigh {said(change, 'than on')} {_when(old['day'], now['day'])}. "
            f"The scale puts that at about {said(fat, 'fat')} and {said(lean, 'muscle and water')}.")


def _when(d: date, now: date) -> str:
    return f"{d:%B} {d.day}" + ("" if d.year == now.year else f", {d.year}")
