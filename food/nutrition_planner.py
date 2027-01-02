"""A week of meals from the recipes someone already has, worked out by rules.

It fills the empty meals, never the planned ones, and only proposes: nothing
is saved here. Many weeks are tried and scored on the day's targets, sodium,
what's in the pantry, what has to be used soon, foods that were asked for,
variety and how often they'd have to cook. The same seed gives the same week.

Pure functions over plain data; nutrition_service gathers it.
"""

from __future__ import annotations

import math
import random
import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Callable, Optional, Sequence

FREEZER = date.min  # "cooked" then: it comes out of the freezer
KEEP_DAYS = 3  # USDA: cooked leftovers keep 3 to 4 days in the fridge
SHARE = {"breakfast": 0.25, "lunch": 0.30, "dinner": 0.35, "snack": 0.10}  # of a day's food
MAIN_KCAL = 200
TRIES = 2600
LOW = 0.7  # a nutrient below this share of its target is worth saying

_NEVER = {"sauce", "dip", "beverage", "drink", "condiment", "seasoning", "dressing", "marinade"}
_TREAT = {"dessert", "cookies", "snack", "snacks", "candy", "cake"}
_MAIN = {"main", "mains", "main course", "main dish", "entree", "entrée", "dinner", "lunch", "supper"}


@dataclass(eq=False)
class Dish:
    id: int
    name: str
    amounts: dict[str, float]  # a serving
    makes: float
    kinds: set[str]  # breakfast, main, side, snack
    parts: list[str] = field(default_factory=list)  # ingredients, as written
    missing: dict[str, str] = field(default_factory=dict)  # food key -> name to buy
    soon: list[str] = field(default_factory=list)  # pantry foods to use soon
    asked: set[str] = field(default_factory=set)  # foods they asked for that are in it
    favorite: bool = False
    left: int = 0  # portions cooked already that nothing on the plan needs
    until: Optional[date] = None
    check: list[str] = field(default_factory=list)
    frozen: int = 0  # portions in the freezer that nothing on the plan needs


@dataclass(eq=False)
class Drink:
    """Something in the pantry to have a glass of."""
    food_id: int
    name: str
    amounts: dict[str, float]  # a glass
    glasses: int
    until: Optional[date] = None  # its use-by date
    check: list[str] = field(default_factory=list)


GLASS_G, GLASSES = 240.0, 2  # a cup, and the most on one day
WORTH_IT = 0.03  # of a day's score; less than this isn't worth a line on the plan


@dataclass(frozen=True)
class Meal:
    main: Optional[Dish] = None
    servings: int = 1
    side: Optional[Dish] = None
    side_servings: int = 1


def kinds(keywords: Sequence[str], amounts: dict[str, float], sauce: bool = False) -> set[str]:
    """What a recipe can be on a plan, from its Tandoor keywords and size."""
    words = {re.sub(r"\s+", " ", k.casefold()).strip() for k in keywords}
    kcal, protein = amounts.get("energy_kcal", 0.0), amounts.get("protein_g", 0.0)
    main = bool(words & _MAIN)
    if sauce or words & _NEVER:
        return set()
    if "breakfast" in words:
        return {"breakfast"}
    if words & _TREAT and not main:
        return {"snack"}
    # A bowl of fried rice is dinner even where its author called it a side.
    if (any("side" in w for w in words) and not main and not (kcal >= 400 and protein >= 12)) or kcal < MAIN_KCAL:
        return {"side"}
    return {"main"}


def _fits(dish: Dish, meal: str) -> bool:
    slot = meal.casefold()
    return slot in dish.kinds if slot in ("breakfast", "snack") else "main" in dish.kinds


def share(meal: str) -> float:
    return SHARE.get(meal.casefold(), 0.25)


class Planner:
    """slots: [(day, meal)] to fill. fixed: by day, (what's planned adds, the
    meals it covers). targets: a day's; kcal None when nobody knows it."""

    def __init__(self, dishes: list[Dish], slots: list[tuple[date, str]], fixed: dict[date, tuple[dict[str, float], list[str]]],
                 targets: dict[str, float], kcal: Optional[float], sodium: float, asked: Sequence[str] = (), seed: int = 0):
        self.slots, self.fixed, self.targets, self.kcal, self.sodium = slots, fixed, targets, kcal, sodium
        self.asked, self.dice = list(asked), random.Random(seed)
        self.choices = [[d for d in dishes if _fits(d, meal)] for _day, meal in slots]
        self.sides = [d for d in dishes if "side" in d.kinds]
        self.days = sorted({d for d, _ in slots})
        self.of_day = {d: min(1.0, sum(share(m) for m in [*(m for x, m in slots if x == d), *fixed.get(d, ({}, []))[1]])) for d in self.days}

    # one week -------------------------------------------------------------
    def totals(self, week: list[Meal]) -> dict[date, dict[str, float]]:
        out = {d: dict(self.fixed.get(d, ({}, []))[0]) for d in self.days}
        for (d, _meal), m in zip(self.slots, week):
            for dish, n in ((m.main, m.servings), (m.side, m.side_servings)):
                if dish:
                    for k, v in dish.amounts.items():
                        out[d][k] = out[d].get(k, 0.0) + v * n
        return out

    def cooking(self, week: list[Meal]) -> tuple[dict[tuple[int, int], date], int, float]:
        """({(slot, dish id): the day it was cooked}, times they cook, servings
        nobody eats in time). A pot already in the fridge is used first."""
        pots: dict[int, list] = {}
        ice: dict[int, int] = {}
        when: dict[tuple[int, int], date] = {}
        times, waste = 0, 0.0
        for i, ((day, _meal), m) in enumerate(zip(self.slots, week)):
            for dish, n in ((m.main, m.servings), (m.side, m.side_servings)):
                if not dish:
                    continue
                if dish.id not in pots and dish.left and dish.until:
                    pots[dish.id] = [dish.until - timedelta(days=KEEP_DAYS), dish.left]
                pot = pots.get(dish.id)
                fresh = pot is not None and pot[1] >= n and (day - pot[0]).days <= KEEP_DAYS
                if not fresh and ice.setdefault(dish.id, dish.frozen) >= n:
                    ice[dish.id] -= n
                    when[(i, dish.id)] = FREEZER
                    continue
                if pot is None or not fresh:
                    waste += pot[1] if pot else 0
                    times += 1
                    # Twice the recipe when one doesn't make enough.
                    pot = pots[dish.id] = [day, dish.makes * math.ceil(n / dish.makes)]
                pot[1] -= n
                when[(i, dish.id)] = pot[0]
        return when, times, waste + sum(p[1] for p in pots.values())

    def cooked(self, week: list[Meal], when: dict[tuple[int, int], date]) -> dict[int, Dish]:
        """The dishes that need ingredients: cooked on one of these days."""
        first = self.slots[0][0]
        return {d.id: d for i, m in enumerate(week) for d in (m.main, m.side) if d and when[(i, d.id)] >= first}

    def day_score(self, d: date, got: dict[str, float]) -> float:
        part = self.of_day[d]
        out = 3 * sum(min(got.get(k, 0.0) / (t * part), 1.0) for k, t in self.targets.items()) / max(len(self.targets), 1)
        if self.kcal:
            out -= 5 * min(abs(got.get("energy_kcal", 0.0) / (self.kcal * part) - 1), 1.0)
        return out - 4 * max(0.0, got.get("sodium_mg", 0.0) / (self.sodium * part) - 1)

    def drinks(self, totals: dict[date, dict[str, float]], on_hand: Sequence[Drink]) -> dict[date, list[Drink]]:
        """Glasses that fill what the meals leave short. Adds them to totals."""
        left, out = {id(x): x.glasses for x in on_hand}, {}
        for d, got in totals.items():
            for _ in range(GLASSES):
                now = self.day_score(d, got)
                best = max(((self.day_score(d, {k: got.get(k, 0.0) + x.amounts.get(k, 0.0) for k in {*got, *x.amounts}}) - now, -i, x)
                            for i, x in enumerate(on_hand) if left[id(x)] > 0 and (x.until is None or x.until >= d)), default=None, key=lambda b: b[:2])
                if best is None or best[0] < WORTH_IT:
                    break
                x = best[2]
                left[id(x)] -= 1
                out.setdefault(d, []).append(x)
                for k, v in x.amounts.items():
                    got[k] = got.get(k, 0.0) + v
        return out

    def score(self, week: list[Meal]) -> float:
        out = sum(self.day_score(d, got) for d, got in self.totals(week).items())
        when, times, waste = self.cooking(week)
        out -= 0.25 * times + 0.06 * min(waste, 30)
        mains = [m.main for m in week if m.main]
        used = {d.id: d for m in week for d in (m.main, m.side) if d}
        cooks = self.cooked(week, when)
        out -= sum(0.5 * max(0, sum(x.id == i for x in mains) - 2) for i in {x.id for x in mains})
        # Plain rice can come back all week; a bowl of the same vegetables can't.
        sides = [m.side for m in week if m.side and len(m.side.parts) > 1]
        out -= sum(0.7 * max(0, sum(x.id == i for x in sides) - 2) for i in {x.id for x in sides})
        by_day: dict[date, list[int]] = {}
        for (d, _), m in zip(self.slots, week):
            out -= 0 if m.main else 3
            for dish in (x for x in (m.main, m.side) if x):
                out -= 0.8 * (dish.id in by_day.setdefault(d, []))
                by_day[d].append(dish.id)
        out -= 0.08 * len({k for d in cooks.values() for k in d.missing})
        out += 0.3 * len({f for d in used.values() for f in d.soon}) + 0.15 * sum(d.favorite for d in used.values())
        out += 0.4 * sum(1 for d in used.values() if d.left or d.frozen)
        out += 4 * len({f for d in used.values() for f in d.asked})
        return out

    # the search -----------------------------------------------------------
    def _any(self, i: int) -> Meal:
        if not self.choices[i]:
            return Meal()
        meal = self.slots[i][1].casefold()
        side = self.dice.choice(self.sides) if self.sides and meal not in ("breakfast", "snack") and self.dice.random() < 0.5 else None
        most = 4 if meal in ("breakfast", "snack") else 2
        return Meal(self.dice.choice(self.choices[i]), self.dice.randint(1, most), side,
                    self.dice.randint(1, 3 if side and side.amounts.get("energy_kcal", 0) < 150 else 2))

    def _change(self, i: int, was: Meal) -> Meal:
        if not was.main or self.dice.random() < 0.5:
            return self._any(i)
        new = self._any(i)
        return Meal(was.main, new.servings, new.side, new.side_servings) if self.dice.random() < 0.6 else \
            Meal(new.main, new.servings, was.side, was.side_servings)

    def best(self) -> list[Meal]:
        """Keeps every change that scores better, from three starts, so one
        poor start doesn't decide the week."""
        top: tuple[float, list[Meal]] = (-math.inf, [])
        for _ in range(3):
            week = [self._any(i) for i in range(len(self.slots))]
            now = self.score(week)
            for _step in range(TRIES // 3):
                i = self.dice.randrange(len(week))
                tried = [*week[:i], self._change(i, week[i]), *week[i + 1:]]
                if self.dice.random() < 0.25 and len(week) > 1:  # the same dish again, as leftovers
                    j = self.dice.randrange(len(week))
                    if week[i].main in self.choices[j]:
                        tried = [*week[:j], week[i], *week[j + 1:]]
                s = self.score(tried)
                if s > now:
                    week, now = tried, s
            if now > top[0]:
                top = (now, week)
        return top[1]


def _and(names: list[str]) -> str:
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def propose(planner: Planner, label: Callable[[str], str], drinks: Sequence[Drink] = ()) -> dict:
    """The best week, ready to show and to save. label names a nutrient."""
    p = planner
    if not p.slots:
        return {"meals": [], "days": [], "buy": [], "uses": [], "not_found": [], "empty": [], "low": []}
    week = p.best()
    when, _times, _waste = p.cooking(week)
    meals: list[dict] = []
    for i, ((day, meal), m) in enumerate(zip(p.slots, week)):
        for dish, n in ((m.main, m.servings), (m.side, m.side_servings)):
            if not dish:
                continue
            cooked = when[(i, dish.id)]
            again = [d for j, (d, _) in enumerate(p.slots) if when.get((j, dish.id)) == cooked and d > day]
            note = "From your freezer. Move it to the fridge the day before." if cooked == FREEZER else "" if cooked == day else "Leftovers, already in your fridge." if dish.left and cooked < p.slots[0][0] else f"Leftovers from {cooked:%A}."
            if cooked == day and again and not any(x["tandoor_id"] == dish.id and x["date"] == day.isoformat() for x in meals):
                note = f"Cook it once: it also covers {_and(list(dict.fromkeys(f'{d:%A}' for d in again)))}."
            meals.append({"date": day.isoformat(), "meal": meal, "tandoor_id": dish.id, "name": dish.name, "servings": n, "note": note,
                          "side": dish is m.side, "kcal": round(dish.amounts.get("energy_kcal", 0) * n),
                          "protein_g": round(dish.amounts.get("protein_g", 0) * n), "check": dish.check})
    used = [d for m in week for d in (m.main, m.side) if d]
    totals, whole = p.totals(week), sum(p.of_day.values())
    for day, glasses in p.drinks(totals, drinks).items():
        first = next(meal for d, meal in p.slots if d == day)
        for x in {id(g): g for g in glasses}.values():
            n = sum(g is x for g in glasses)
            meals.append({"date": day.isoformat(), "meal": first, "tandoor_id": None, "food_id": x.food_id, "grams": GLASS_G, "name": x.name, "servings": n,
                          "note": "", "side": True, "kcal": round(x.amounts.get("energy_kcal", 0) * n), "protein_g": round(x.amounts.get("protein_g", 0) * n), "check": x.check})
    meals.sort(key=lambda m: m["date"])
    gets = {k: sum(t.get(k, 0.0) for t in totals.values()) / (t_ * whole) for k, t_ in p.targets.items()}
    buy: dict[str, str] = {}
    for d in p.cooked(week, when).values():
        buy.update(d.missing)
    return {
        "meals": meals,
        "days": [{"date": d.isoformat(), "kcal": round(t.get("energy_kcal", 0)), "protein_g": round(t.get("protein_g", 0)),
                  "sodium_mg": round(t.get("sodium_mg", 0)), "aim_kcal": p.kcal and round(p.kcal * p.of_day[d]), "most_sodium_mg": round(p.sodium * p.of_day[d])} for d, t in totals.items()],
        "buy": sorted(buy.values(), key=str.casefold), "uses": sorted({f for d in used for f in d.soon}),
        "not_found": [f for f in p.asked if not any(f in d.asked for d in used)],
        "empty": sorted({meal for (_, meal), c in zip(p.slots, p.choices) if not c}),
        "low": [{"label": label(k), "percent": round(100 * v)} for k, v in sorted(gets.items(), key=lambda x: x[1]) if v < LOW][:4],
    }
