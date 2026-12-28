"""What the meal plan still needs from the pantry and the fridge, so the Eat
tab can say "save this" before it's eaten.

Pure functions. A need is {"food", "amount" (text), "meal", "name", "date"}.
Pantry amounts and recipe amounts rarely share a unit, so there are three
answers: enough for both, not enough, or can't tell. Guesses always lean
toward saving the food.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Any, Iterable, Optional

from nutrition_suggest import ALWAYS_THERE, covers, words

GRAMS = {"g": 1.0, "gram": 1.0, "kg": 1000.0, "kilogram": 1000.0, "oz": 28.35, "ounce": 28.35, "lb": 453.6, "pound": 453.6}
ML = {"ml": 1.0, "l": 1000.0, "liter": 1000.0, "cup": 236.6, "tbsp": 14.8, "tablespoon": 14.8, "tsp": 4.9, "teaspoon": 4.9,
      "fl oz": 29.6, "pint": 473.0, "quart": 946.0}
ONE = {"", "piece", "whole", "small", "medium", "large"}
LEFTOVERS = re.compile(r"\bleftovers?\b|\blast of it\b", re.I)
AMOUNT = re.compile(r"^\s*(?P<a>\d+\s+\d+/\d+|\d+/\d+|\d*\.?\d+)\s*(?P<unit>fl\.? ?oz|[a-z]+)?", re.I)
Measure = tuple[str, float]


def measure(amount: float, unit: Optional[str]) -> Optional[Measure]:
    """("g" | "ml" | "count", how much), None for a bunch, a can or a container."""
    u = re.sub(r"[.\s]+", " ", (unit or "").casefold()).strip()
    for name in (u, u[:-1] if u.endswith("s") else u):
        if name in GRAMS:
            return "g", amount * GRAMS[name]
        if name in ML:
            return "ml", amount * ML[name]
        if name in ONE:
            return "count", amount
    return None


def read(text: str) -> Optional[Measure]:
    """"1/3 cup" -> ("ml", 78.9)"""
    m = AMOUNT.match(text or "")
    if not m:
        return None
    parts = [float(p.split("/")[0]) / float(p.split("/")[1]) if "/" in p else float(p)
             for p in m["a"].split() if not p.endswith("/0")]
    return measure(sum(parts), m["unit"])


def _spare(have: list[dict], uses: Iterable[Optional[Measure]], helping: dict[str, float]) -> Optional[float]:
    """What's left of the stock after these uses; None when they can't be
    compared. A recipe's cup against a weighed pantry counts as water, which
    is heavier than nearly any food, so it never promises too much."""
    stock = [measure(float(p["amount"]), p.get("unit")) for p in have]
    kinds = {s[0] for s in stock if s}
    if None in stock or len(kinds) != 1:
        return None
    kind, left = kinds.pop(), sum(s[1] for s in stock if s)
    for use in uses:
        if use is None or not (use[0] == kind or (kind == "g" and use[0] == "ml")):
            return None
        left -= use[1]
    if kind == "g" and "ml" in helping:
        return left - helping["ml"]
    return left - helping[kind] if kind in helping else None


def coming(meals: list[dict], needs: dict[int, list[dict]], cooked: set[int]) -> list[dict]:
    """What each planned meal not eaten yet still takes from the pantry. A
    dish is cooked once however often it's planned; one that's cooked already
    takes nothing more. Sides named only in the title count as well."""
    out: list[dict] = []
    seen: set[int] = set()
    for m in meals:
        if m.get("food_id"):  # a plain food takes itself, and its name isn't a list of sides
            if not m.get("eaten"):
                out.append({"meal": m["meal"], "name": m["name"], "date": m["date"], "tandoor_id": None, "food": m["name"],
                            "amount": f"{m['grams'] * float(m.get('servings') or 1):g} g"})
            continue
        tid = m.get("tandoor_id")
        done = tid in cooked or tid in seen or bool(LEFTOVERS.search(f"{m['name']} {m.get('note') or ''}"))
        if tid:
            seen.add(tid)
        if m.get("eaten"):
            continue
        base = {"meal": m["meal"], "name": m["name"], "date": m["date"], "tandoor_id": tid}
        listed = [] if done else [{**base, "food": n["food"], "amount": n["amount"]} for n in needs.get(tid or 0, [])]
        title = [t.strip() for t in re.split(r"\s*[+,&]\s*|\s+with\s+", LEFTOVERS.sub("", m["name"])) if t.strip()]
        for t in title[1:] if done or listed else title:
            got = AMOUNT.match(t)
            listed.append({**base, "food": t, "amount": got["a"] if got else ""})
        out += [n for n in listed if words(n["food"]) and " ".join(words(n["food"])) not in ALWAYS_THERE]
    return out


def _plain(name: str) -> str:
    """"Chicken Thigh" -> "chicken thigh"; MSG and Ka'Chava stay."""
    return " ".join(w if w.isupper() or "'" in w else w.lower() for w in name.split())


def when(day: str, today: date) -> str:
    d = date.fromisoformat(day)
    return {0: "today", 1: "tomorrow"}.get((d - today).days, f"on {d:%A}")


def said(need: dict, today: date) -> str:
    return f"{need['name']}, {need['meal'].casefold()} {when(need['date'], today)}"


def keep(food: str, helping: dict[str, float], pantry: list[dict], needs: list[dict], today: date,
         besides: Optional[int] = None, staples: bool = True) -> Optional[dict]:
    """What to say before a helping of this food goes to something else: None, or
    {"note", "short"}. helping: its size, {"g": 182, "count": 1}.
    short: eating it leaves the plan without. besides: the
    dish being weighed up, whose own need doesn't count against it.
    staples: also speak up about dry goods whose amount can't be compared."""
    have = [p for p in pantry if p["amount"] > 0 and covers(p, food)]
    wanted = [n for n in needs if (besides is None or n.get("tandoor_id") != besides) and any(covers(p, n["food"]) for p in have)]
    if not wanted:
        return None
    first = min(wanted, key=lambda n: n["date"])
    others = len({(n["name"], n["date"], n["meal"]) for n in wanted}) - 1
    for_ = said(first, today) + (f", and {others} other meal{'s' if others > 1 else ''}" if others else "")
    left, food = _spare(have, [read(n["amount"]) for n in wanted], helping), _plain(have[0]["food"])
    if left is None:
        if not staples and not any("fridge" in p["location"].casefold() or "freezer" in p["location"].casefold() for p in have):
            return None
        return {"note": f"Leave enough {food} for {for_}.", "short": True}
    if left < 0:
        return {"note": f"Save the {food} for {for_}.", "short": True}
    return {"note": f"There's enough {food} for this and for {for_}.", "short": False}


def portions_kept(meals: list[dict], today: date) -> dict[int, dict[str, Any]]:
    """By batch: portions the plan still counts on, today's apart from later."""
    out: dict[int, dict[str, Any]] = {}
    for m in meals:
        if m.get("eaten") or not m.get("batch_id") or not m.get("left"):
            continue
        row = out.setdefault(int(m["batch_id"]), {"today": [], "later": [], "portions": 0.0})
        row["today" if m["date"] == today.isoformat() else "later"].append(m)
        if m["date"] != today.isoformat():
            row["portions"] += float(m.get("log_portions") or 1)
    return out


def holds(today: date, meals: list[dict], needs: dict[int, list[dict]], pantry: list[dict], snacks: dict[str, tuple],
          batches: list[dict], recipes: list[dict]) -> dict[str, dict]:
    """{card key: {"note", "short"}} for what the plan still counts on.
    meals: nutrition_service.week()'s. snacks: nutrition_suggest.SNACKS."""
    out: dict[str, dict] = {}
    waiting = coming(meals, needs, {m["tandoor_id"] for m in meals if m.get("left") and m["tandoor_id"]})
    kept = portions_kept(meals, today)
    for b in batches:
        row = kept.get(int(b["batch_id"]))
        if not row:
            continue
        if row["today"]:
            out[b["key"]] = {"note": f"On today's plan: {row['today'][0]['meal'].casefold()}.", "short": False}
            continue
        first = row["later"][0]
        n, for_ = round(row["portions"], 2), f"{first['meal'].casefold()} {when(first['date'], today)}"
        if b["left"] - n < min(1, b["left"]) - 0.1:
            out[b["key"]] = {"note": f"Save this for {for_}. All that's left is on your plan.", "short": True}
        else:
            out[b["key"]] = {"note": f"Leave {n:g} portion{'' if n == 1 else 's'} for your plan, starting with {for_}.", "short": False}
    for key, (_id, grams, _title) in snacks.items():
        mine = [n for n in waiting if n["date"] == today.isoformat() and words(n["food"]) == tuple(key.split())
                and n["food"] in n["name"] and not n["tandoor_id"]]
        got = {"note": f"On today's plan: {mine[0]['meal'].casefold()}.", "short": False} if mine else \
            keep(key, {"g": grams, "count": 1}, pantry, waiting, today)
        if got:
            out[f"snack:{key}"] = got
    planned: dict[int, dict] = {}
    for m in meals:
        if m["tandoor_id"] and not m.get("eaten"):
            planned.setdefault(m["tandoor_id"], m)
    for r in recipes:
        ref = r["key"].removeprefix("recipe:t")
        tid = int(ref) if ref.isdigit() else None
        if tid in planned:
            m = planned[tid]
            out.setdefault(r["key"], {"note": f"On your plan: {m['meal'].casefold()} {when(m['date'], today)}.", "short": False})
            continue
        for i, (name, _note) in enumerate(r["ingredients"]):
            use = ("g", r["grams"][i]) if r.get("grams") else read(name)
            got = keep(name, {use[0]: use[1]} if use else {}, pantry, waiting, today, besides=tid, staples=False)
            if got and got["short"]:  # "there's enough" on every recipe would bury the ones that matter
                out.setdefault(r["key"], got)
                break
    return out
