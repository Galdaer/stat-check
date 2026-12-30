"""Three small quests a day, made from what the last full day was short of or
had too much of, and the points and levels they earn.

Rules that matter:
- Never a reason to eat less. A quest to keep sugar or sodium down is won
  only if the day's calories held up as well.
- A nutrient the foods mostly don't report is never a quest: it may not be low.
- Small steps: part of the way to the target, not all of it at once.
- Logging more never costs a point, and a whole day logged earns some even
  when every quest was missed, so leaving a food out never pays. A win is taken
  back only when a correction leaves too little logged for it (undone).
No database or network here.
"""

from __future__ import annotations

import math
from contextvars import ContextVar
from typing import Any, Iterable, Optional

from nutrition_core import NUTRIENT_KEYS, NUTRIENT_LABELS, NUTRIENT_UNITS
from nutrition_dri import MIN_COVERAGE
from nutrition_units import drinks

COUNT = 3
WIN, LOG = 10, 5
LEVELS = 40
# At about 22 points a day the last level takes 40 weeks. The first ones come
# in a day or two and the last ones take over a week each.
STEP, CURVE = 25, 1.5
KCAL_STEP = 300
ENOUGH = 0.9  # this much of a target needs no quest
HELD_UP = 0.9  # of the calories before, for a limit quest to count
LIMIT_STEPS = {"added_sugars_g": 5, "sodium_mg": 100}
# Not worth chasing: they have too much or it follows from calories.
SKIP = {"energy_kcal", "carbs_g", "fat_g", "sat_fat_g", "sugars_g", "added_sugars_g", "sodium_mg"}


def threshold(level: int) -> int:
    """Points needed to reach a level."""
    return round(STEP * (max(level, 1) - 1) ** CURVE)


def level(points: int) -> dict:
    n = 1
    while n < LEVELS and points >= threshold(n + 1):
        n += 1
    last = n == LEVELS
    return {"level": n, "levels": LEVELS, "from": threshold(n), "next": None if last else threshold(n + 1)}


def _unit(key: str) -> str:
    return "calories" if key == "energy_kcal" else "fl oz" if key == "water" else NUTRIENT_UNITS[key].replace("ug", "mcg")


def name(key: str) -> str:
    if key == "water":
        return "water"
    if key == "energy_kcal":
        return "calories"
    label = NUTRIENT_LABELS[key]
    return label if label.startswith("Vitamin") or label[1:2].isupper() or label[1:2].isdigit() else label[0].lower() + label[1:]


def say(v: float) -> str:
    return f"{v:,.0f}" if v >= 10 else f"{v:.1f}".rstrip("0").rstrip(".")


def _nice(v: float, up: bool = True) -> float:
    """Rounded to something easy to aim for."""
    if v <= 0:
        return 0.0
    size = 10 ** math.floor(math.log10(v))
    step = size / 10 if size > 1 else size / 10
    if v >= 100:
        step = size / 20
    return round((math.ceil if up else math.floor)(v / step - (1e-9 if up else -1e-9)) * step, 3)


def _quest(kind: str, key: str, goal: float, was: Optional[float], floor: Optional[float] = None, units: str = "us") -> dict:
    amount = drinks(goal, units) if key == "water" else f"{say(goal)} {_unit(key)}"
    title = {"reach": f"Get {amount} of {name(key)}", "limit": f"Keep {name(key)} to {amount}",
             "build": f"Eat {amount}", "water": f"Drink {amount}"}[kind]
    return {"kind": kind, "key": key, "goal": goal, "was": was, "floor": floor, "title": title, "points": WIN}


def choose(day: Optional[list[dict]], kcal_target: Optional[float], gaining: bool, water_oz: Optional[float],
           recent: Iterable[str] = (), units: str = "us", glucose: bool = False) -> list[dict]:
    """day: the last full day as _assessed gives it, None without one.
    glucose: they track it, so no quest ever pushes less sugar."""
    got = {n["key"]: n for n in day or []}
    kcal = got["energy_kcal"]["amount"] if "energy_kcal" in got else None
    out: list[dict] = []
    if gaining and kcal and kcal_target and kcal < 0.97 * kcal_target:
        out.append(_quest("build", "energy_kcal", min(kcal_target, math.ceil((kcal + KCAL_STEP) / 50) * 50), kcal))
    # What calories must reach for a limit to count: near the day before's,
    # or the target if that was lower.
    floor = round(HELD_UP * min(kcal, kcal_target or kcal)) if kcal else None
    limits = []
    for key, step in LIMIT_STEPS.items():
        if glucose and key == "added_sugars_g":
            continue
        n = got.get(key)
        most = (n or {}).get("risk_reduction_level")
        if n is None or not most or n["coverage"] < MIN_COVERAGE:
            continue
        a = n["amount"]
        goal = max(most, math.floor(0.75 * a / step) * step) if a > most else most
        limits.append((a / most, _quest("limit", key, float(goal), a, floor)))
    limits.sort(key=lambda x: -x[0])
    out += [q for share, q in limits[:1] if share > 1]
    old = list(recent)
    low = []
    for key, n in got.items():
        target = n.get("target")
        if key in SKIP or key not in NUTRIENT_KEYS or not target or n["coverage"] < MIN_COVERAGE:
            continue
        share = n["amount"] / target
        if share < ENOUGH:
            low.append((key in old, share, _quest("reach", key, min(target, _nice(n["amount"] + 0.15 * target)), n["amount"])))
    low.sort(key=lambda x: (x[0], x[1]))
    out += [q for _, _, q in low]
    if water_oz:
        out.append(_quest("water", "water", round(water_oz), None, units=units))
    out += [q for _, q in limits if q not in out]
    return out[:COUNT]


def won(q: dict, amounts: dict[str, float], complete: bool, over: bool) -> Optional[bool]:
    """True won, False missed, None still open. over: the day is past or
    marked finished, so nothing more is coming. Reaching a goal counts at once."""
    a = amounts.get(q["key"], 0.0)
    if q["kind"] == "log":
        return True if complete and over else (False if over else None)
    if q["kind"] == "limit":
        if not over:
            return None
        return complete and a <= q["goal"] and amounts.get("energy_kcal", 0.0) >= (q["floor"] or 0.0)
    if round(a, 2) >= q["goal"]:
        return True
    return False if over else None


def undone(q: dict, amounts: dict[str, float]) -> bool:
    """Whether a won quest no longer stands, such as after a drink logged twice was
    removed. Only too little undoes it: going over a limit with something
    logged later doesn't, or it would pay to leave that out."""
    if q["kind"] == "log":
        return False
    key, least = ("energy_kcal", q["floor"] or 0.0) if q["kind"] == "limit" else (q["key"], q["goal"])
    return round(amounts.get(key, 0.0), 2) < least


def also_needs(q: dict, amounts: Optional[dict[str, float]]) -> str:
    """The calories a limit quest needs too, in words. amounts: the day so
    far, None for a day that hasn't begun."""
    if q["kind"] != "limit" or not q["floor"] or q["status"] == "won":
        return ""
    least, had = f"at least {q['floor']:,.0f} calories", (amounts or {}).get("energy_kcal", 0.0)
    if q["status"] == "missed":
        if (amounts or {}).get(q["key"], 0.0) > q["goal"] or had >= q["floor"]:
            return ""
        return (f"You stayed under the limit, but this also needs {least}, so that eating less isn't what wins it. "
                f"Today has {had:,.0f}. If you eat or log more, it's checked again.")
    return f"It also needs {least} that day" + (f": {had:,.0f} so far." if amounts is not None else ".")


def progress(points: int, reward: Optional[dict], spent: int) -> dict:
    out: dict[str, Any] = {"points": points, **level(points), "purse": max(points - spent, 0), "reward": None}
    if reward:
        out["reward"] = {**reward, "ready": out["purse"] >= reward["cost"]}
    return out


# While a request from the phone app is answered, the list its wins go in.
# None for everyone else: Claude and Home Assistant hear from Butler.
APP_WINS: ContextVar[Optional[list]] = ContextVar("app_wins", default=None)


def announcement(titles: list[str], up_to: Optional[int]) -> str:
    """What Butler says aloud. Nothing about amounts or health."""
    n = len(titles)
    text = "Quest complete." if n == 1 else f"{n} quests complete." if n else ""
    if up_to:
        text += f" Your castle has reached level {up_to}."
    return text.strip()
