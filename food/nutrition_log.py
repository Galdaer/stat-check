"""Rules for the food log: which days count, which amounts to question, and
what they log often. No database or network.

A day counts toward averages when they marked it finished, or when breakfast,
lunch and dinner are all logged. Anything less is a day with food missing,
and averaging it would read as eating little.
"""

from __future__ import annotations

import re
from typing import Any, Optional

MAIN_MEALS = ("breakfast", "lunch", "dinner")
RECENT_DAYS = 30
ODD_KCAL = 1200  # one food, with nothing of its own to compare with
ODD_GRAMS = 3000
ODD_TIMES = 2.0  # this many times their own largest helping
ENOUGH_HELPINGS = 3
# A drink by its name, logged with a meal or as a drink: "Oat milk", "Beverages, coffee, brewed".
DRINK = re.compile(r"^(?:alcoholic )?beverages?\b|^(?:coffee|tea|milk|water|juice)\b|"
                   r"\b(?:milk|juice|coffee|espresso|latte|cappuccino|tea|water|soda|cola|lemonade|drink|beverage|smoothie|shake|kombucha|beer|wine|cider|cocoa)$")


def day_counts(meals: list[Optional[str]], marked: Optional[bool]) -> bool:
    """marked: True finished, False "I missed something", None not said."""
    if marked is not None:
        return marked
    had = {(m or "").strip().casefold() for m in meals}
    return all(any(h.startswith(m) for h in had) for m in MAIN_MEALS)


def odd_amount(name: str, unit: str, amount: float, kcal: float, before: list[float],
               most_kcal: float, left: Optional[float] = None) -> Optional[str]:
    """A question to ask before saving, or None. It never changes the amount:
    a big meal is real food. before: their earlier helpings of the same thing."""
    def say(v: float) -> str:
        return f"{v:g} portion{'' if v == 1 else 's'}" if unit == "portions" else f"{round(v):,} g"

    if left is not None and amount > left + 0.01:
        return f"{say(amount)} of {name}? Only {max(left, 0):g} left of what you cooked."
    if len(before) >= ENOUGH_HELPINGS:
        if amount > ODD_TIMES * max(before):
            return f"{say(amount)} of {name}? The most you've logged at once is {say(max(before))}."
        return None
    if before and amount <= max(before):
        return None
    if unit == "g" and amount > ODD_GRAMS:
        return f"{say(amount)} of {name}? That's an unusual amount."
    if kcal > max(ODD_KCAL, most_kcal):
        return f"{say(amount)} of {name}? That's {round(kcal):,} calories from one food."
    return None


def is_drink(name: str) -> bool:
    """"Oat milk (Kroger)" and "Tea, black, brewed" are. "Milk chocolate" and "Coffee cake" aren't."""
    first = re.sub(r"\(.*?\)", " ", name.casefold()).split(",")[0].strip()
    first = re.sub(r"\s+(?:bottles?|cans?|cartons?|jugs?|packs?)$", "", first)
    return bool(DRINK.search(first)) and not re.match(r"(?:coffee|tea|milk|water|juice) \w|(?:lemon|lime) juice$", first)


def is_liquid(name: str, serving: str = "") -> Optional[bool]:
    """Whether to offer fluid ounces: a mL of a drink is close to a gram. False for a powder, None if it can't be told."""
    if re.search(r"\b(?:powder(?:ed)?|scoops?|dry|instant|mix|concentrate|leaf|leaves|tea bags?)\b", f"{name} {serving}".casefold()):
        return False
    return True if is_drink(name) else None


def recent(entries: list[dict], limit_meals: int = 8, limit_foods: int = 20) -> dict:
    """entries: oldest first, each {"day", "meal", "ref", "item", "name",
    "kcal", "protein_g"}. ref says what the food is; item is what logging it
    again needs, None if it can't be (a batch that's gone). A meal is the
    same foods, whatever the amounts; the latest amounts are offered."""
    groups: dict[tuple, list[dict]] = {}
    for e in entries:
        groups.setdefault((e["day"], (e["meal"] or "").strip().casefold()), []).append(e)
    meals: dict[frozenset, dict] = {}
    for (day, meal), got in groups.items():
        # One food is offered below. Drinks and loose snacks aren't a meal.
        if len(got) < 2 or not meal.startswith(MAIN_MEALS):
            continue
        who = frozenset(e["ref"] for e in got)
        count = meals.pop(who)["count"] if who in meals else 0
        meals[who] = {"meal": meal, "last": day, "count": count + 1, "foods": got}
    out = []
    for m in reversed(list(meals.values())):
        if any(e["item"] is None for e in m["foods"]):
            continue
        out.append({"meal": m["meal"], "last": m["last"], "count": m["count"],
                    "names": [e["name"] for e in m["foods"]], "items": [e["item"] for e in m["foods"]],
                    "kcal": round(sum(e["kcal"] for e in m["foods"]))})
    foods: dict[Any, dict] = {}
    for e in entries:
        count = foods.pop(e["ref"])["count"] if e["ref"] in foods else 0
        foods[e["ref"]] = {"name": e["name"], "last": e["day"], "count": count + 1, "item": e["item"],
                           "liquid": is_liquid(e["name"], ((e["item"] or {}).get("serving") or {}).get("description") or ""),
                           "kcal": round(e["kcal"]), "protein_g": round(e["protein_g"], 1)}
    kept = [f for f in reversed(list(foods.values())) if f["item"] is not None]
    kept.sort(key=lambda f: -f["count"])
    drunk = {e["name"] for e in entries if (e["meal"] or "").strip().casefold() == "drink"}
    return {"meals": out[:limit_meals], "foods": kept[:limit_foods],
            "drinks": [f for f in kept if f["name"] in drunk or is_drink(f["name"])][:limit_foods]}
