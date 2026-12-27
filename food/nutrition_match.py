"""Matches a recipe's ingredient lines to USDA foods and grams, by rules.

"2 cloves garlic, minced" becomes Garlic, raw and 6 g. Every guess says
whether it's sure, and they confirm the rest. What they confirmed before, in their
saved recipes, comes first; then the kitchen names below; then the closest
USDA name, which is only ever a suggestion.

Pure functions over plain data; nutrition_service gathers it.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from statistics import median
from typing import Any, Iterable, Optional

from nutrition_match_names import NAMES, PIECES

WEIGHT = {"g": 1.0, "gram": 1.0, "kg": 1000.0, "oz": 28.35, "ounce": 28.35, "lb": 453.6, "pound": 453.6}
VOLUME = {"cup": 236.6, "tbsp": 14.79, "tablespoon": 14.79, "tsp": 4.93, "teaspoon": 4.93, "quart": 946.0, "pint": 473.0,
          "ml": 1.0, "liter": 1000.0, "l": 1000.0, "fl oz": 29.57}
_W = r"(g|grams?|kg|oz|ounces?|lbs?|pounds?)\b"
_V = r"(cups?|tbsps?|tablespoons?|tsps?|teaspoons?|quarts?|pints?|ml|l|liters?|fl oz)\b"
NUM = r"(\d+\s+\d+/\d+|\d+/\d+|\d*\.\d+|\d+)"
# Words that say how a food is cut or bought, not which food it is.
FILLER = set("fresh freshly finely thinly roughly chopped minced diced sliced grated shredded peeled crushed ground large medium small "
             "extra virgin kosher sea fine coarse packed about plus more for to taste optional divided or and of a the with into in "
             "boneless skinless frozen canned can full fat good drained rinsed melted softened cold warm hot room temperature cut trimmed "
             "halved quartered stirred back cubed torn leaf cooking neutral half each per g oz lb cup tbsp tsp all purpose pure raw whole "
             "used assumed total long grain day old recipe gf gluten free kroger scant heaping your favorite choice clove head stalk rib bunch slice stick sprig piece pinch dash knob fillet".split())
GROUND = {"beef", "turkey", "pork", "chicken", "ginger", "lamb"}
# An amount that isn't all eaten, or a range: never sure.
DOUBT = re.compile(r"absorb|assum|half\)|\babout\b|bone|\bcooked\b|\d\s*-\s*\d|to taste|\bor\b", re.I)
NOT_THIS = {"babyfood", "restaurant", "fast", "infant", "creamer", "cereal", "vegetarian", "beverage"}
OPTIONS = 6


def _stem(w: str) -> str:
    if w.endswith("ies") and len(w) > 4:
        return w[:-3] + "y"
    if re.search(r"(?:sh|ch|ss|x|to)es$", w):
        return w[:-2]
    return w[:-1] if w.endswith("s") and not w.endswith(("ss", "us")) and len(w) > 2 else w


def tokens(text: str) -> list[str]:
    return [_stem(w) for w in re.findall(r"[a-zñ]+|\d+%?", text.casefold())]


def _number(text: str) -> float:
    return sum(float(p.split("/")[0]) / (float(p.split("/")[1]) or 1) if "/" in p else float(p) for p in text.split())


@dataclass(frozen=True)
class Line:
    text: str
    grams: Optional[float]  # weighed
    ml: Optional[float]
    count: Optional[float]
    words: tuple[str, ...]  # the food's name
    said: tuple[str, ...]  # every word
    name: tuple[str, ...] = ()  # the name with how it's cut, "diced tomato"

    @property
    def key(self) -> tuple[str, ...]:
        return tuple(sorted(self.words))


def written(ingredient: dict) -> str:
    """A Tandoor ingredient as one line. Imports split some oddly:
    1.25 "lb/" of "570 g gold potatoes" is one amount said twice."""
    amount = ingredient.get("amount") or 0
    unit = (ingredient.get("unit") or "").strip()
    food = (ingredient.get("food") or "").strip().strip(",")
    if unit.endswith("/") or food.startswith("/"):
        food = re.sub(rf"^/?\s*(?:scant\s*)?/?\s*{NUM}\s*{_W}", "", food, flags=re.I).strip()
    note = (ingredient.get("note") or "").strip(" ,")
    return " ".join(x for x in (f"{amount:g}" if amount else "", unit.rstrip("/"), food) if x) + (f", {note}" if note else "")


def read(text: str) -> Line:
    low = text.casefold()
    for sign, plain in (("½", " 1/2"), ("¼", " 1/4"), ("¾", " 3/4"), ("⅓", " 1/3"), ("⅔", " 2/3")):
        low = low.replace(sign, plain)
    low = re.sub(rf"\s(?:/|or)\s*{NUM}\s*{_W}", " ", low.strip())  # "1.5 lb / 750 g"
    low = re.sub(r"(\d\s*(?:tsp|tbsp|cups?|g|oz))\s*(?:\+|plus)\s*(?=\d)", r"\1 ", low)  # "1 tsp + 1 tbsp"
    body = re.sub(r"\([^)]*\)", " ", low)
    grams = ml = None
    for part in (body.split(",")[0], *re.findall(r"\(([^)]*)\)", low)):
        if grams is None and (got := re.findall(rf"{NUM}\s*-?\s*{_W}", part)):
            grams = sum(_number(n) * WEIGHT[_stem(u)] for n, u in got)
        if ml is None and (got := re.findall(rf"{NUM}\s*(?:packed |heaping |scant )?{_V}", part)):
            ml = sum(_number(n) * VOLUME[_stem(u)] for n, u in got)
    first = re.match(rf"\s*{NUM}", body)
    count = _number(first[1]) if first else None
    if (cans := re.match(rf"\s*(\d+)\s+\(?{NUM}\s*-?\s*{_W}[^,]*\b(?:cans?|jars?|packages?|bags?)\b", low)) and grams:
        grams = _number(cans[1]) * _number(cans[2]) * WEIGHT[_stem(cans[3])]
    name = re.sub(rf"{NUM}\s*-?\s*(?:packed |heaping |scant )?(?:{_W}|{_V})?", " ", body)
    name = re.split(r",| plus | \+ | or | from | with ", name)[0]
    every = tokens(name)
    words = tuple(w for w in every if w not in FILLER or (w == "ground" and GROUND & set(every))) or tuple(every)
    if "drained" in low and grams and re.search(r"\bcans?\b", low) and re.search(r"bean|chickpea|lentil", low):
        grams *= 0.6  # the can's weight counts its liquid
    if "kosher" in low and "salt" in low and ml:
        ml *= 0.66  # its flakes pack looser than table salt
    return Line(text, grams, ml, count, words, tuple(tokens(body)), tuple(every))


@dataclass
class Known:
    """What they settled before for one name."""
    foods: Counter = field(default_factory=Counter)
    per_ml: list[float] = field(default_factory=list)
    each: dict[str, list[float]] = field(default_factory=dict)


def _size(line: Line) -> str:
    return next((s for s in ("small", "large") if s in line.said), "medium")


def learn(rows: Iterable[dict]) -> dict[tuple[str, ...], Known]:
    """rows: their saved recipes' ingredients, {"original_text", "food_id", "grams"}."""
    out: dict[tuple[str, ...], Known] = {}
    for r in rows:
        line = read(r.get("original_text") or "")
        if not line.words or DOUBT.search(line.text):
            continue
        k = out.setdefault(line.key, Known())
        k.foods[int(r["food_id"])] += 1
        if line.ml:
            k.per_ml.append(float(r["grams"]) / line.ml)
        elif line.count and not line.grams:
            k.each.setdefault(_size(line), []).append(float(r["grams"]) / line.count)
    return out


class Matcher:
    """foods: USDA's generic foods, {"id", "description"}."""

    def __init__(self, foods: Iterable[dict]):
        self.foods = [(int(f["id"]), f["description"], frozenset(tokens(f["description"])),
                       frozenset(tokens(f["description"].split(",")[0]))) for f in foods]
        self.words = {f[0]: f[2] for f in self.foods}
        by_name: dict[str, int] = {}
        for fid, name, _all, _head in sorted(self.foods, key=lambda f: len(f[1]), reverse=True):
            by_name[name.casefold()] = fid
        self.names: dict[tuple[str, ...], int] = {}
        self.absent: list[str] = []
        for kitchen, usda in NAMES.items():
            hits = [n for n in by_name if n.startswith(usda.casefold())]
            if hits:
                self.names[tuple(sorted(tokens(kitchen)))] = by_name[min(hits, key=len)]
            else:
                self.absent.append(kitchen)

    def close(self, line: Line, limit: int = OPTIONS) -> list[int]:
        """USDA foods with these words in their names, the likeliest first."""
        want = line.words
        ranked = []
        for fid, _name, have, head in self.foods:
            hit = sum(w in have for w in want)
            if hit:
                ranked.append((3 * hit / len(want) + 1.2 * (want[-1] in head) + 0.5 * (want[0] in head) + 0.6 * ("raw" in have)
                               - 0.05 * len(have) - 0.8 * bool(have & NOT_THIS - set(want)), -fid, fid))
        return [fid for *_, fid in sorted(ranked, reverse=True)[:limit]]

    def food(self, line: Line, known: dict[tuple[str, ...], Known]) -> tuple[Optional[int], str, list[int]]:
        """(food, "yours" | "name" | "part" | "close" | "none", others to offer)."""
        if not line.words:
            return None, "none", []
        others = self.close(line)
        if mine := known.get(line.key):
            fid = mine.foods.most_common(1)[0][0]
            return fid, "yours", [*[f for f in mine.foods if f != fid], *[f for f in others if f != fid]][:OPTIONS]
        for name in (line.name, line.words):  # "diced tomato" is a can, "tomato" isn't
            for start in range(len(name)):  # "red bell pepper", then "bell pepper", then "pepper"
                fid = self.names.get(tuple(sorted(name[start:])))
                if fid:
                    return fid, "name" if set(name[:start]) <= FILLER | self.words[fid] else "part", [f for f in others if f != fid]
        return (others[0], "close", others[1:]) if others else (None, "none", [])


def grams(line: Line, food: dict, known: Optional[Known] = None) -> tuple[Optional[float], str]:
    """(grams, "stated" | "yours" | "measured" | "guess" | "none") of this food in the line."""
    if line.grams:
        return line.grams, "stated"
    portions = food.get("portions") or []
    if line.ml:
        if known and known.per_ml:
            return line.ml * median(known.per_ml), "yours"
        for unit in ("cup", "tbsp", "tablespoon", "tsp", "teaspoon"):
            fits = [p for p in portions if re.search(rf"\b{unit}", p["description"].casefold())
                    and not ("whipped" in p["description"].casefold() and "whipped" not in line.said)]
            if fits:
                p = max(fits, key=lambda p: len(set(line.said) & set(tokens(p["description"]))))
                n = re.match(NUM, p["description"])
                return line.ml / VOLUME[unit] * float(p["grams"]) / (_number(n[1]) if n else 1), "measured"
        return line.ml * (0.92 if "oil" in line.words else 1.0), "guess"
    if not line.count:
        return None, "none"
    if known and known.each.get(_size(line)):
        return line.count * median(known.each[_size(line)]), "yours"
    said = line.said
    for name in sorted(PIECES, key=lambda n: -len(n.split())):
        piece = tokens(name)
        if any(list(said[i:i + len(piece)]) == piece for i in range(len(said))):
            small, medium, large = PIECES[name]
            return line.count * {"small": small, "large": large}.get(_size(line), medium), "measured"
    each = [p for p in portions if not re.search(r"cup|oz|lb|tbsp|tsp|serving", p["description"].casefold())]
    if each:
        p = next((p for p in each if _size(line) in p["description"].casefold()), each[0])
        n = re.match(NUM, p["description"])
        return line.count * float(p["grams"]) / (_number(n[1]) if n else 1), "guess"
    return None, "none"


def sure(line: Line, how: str, weighed: str, usda: str) -> bool:
    low, usda = line.text.casefold(), usda.casefold()
    if how != "yours" and (re.search(r"\bcan(?:ned|s)?\b", low) and "canned" not in usda
                           or re.search(r"gluten[\s-]*free|\bgf\b", low) and "wheat" in usda
                           or re.search(r"(?:dairy[\s-]*free|vegan|plant)\b", low) and re.search(r"butter|milk|cheese|cream|yogurt", usda)):
        return False  # what the line says and what USDA's food is don't agree
    return how in ("yours", "name") and weighed in ("stated", "yours", "measured") and not DOUBT.search(line.text)


def match(texts: list[str], matcher: Matcher, known: dict[tuple[str, ...], Known], get: Any) -> list[dict]:
    """get(ids) -> {id: food with portions}. One row per line, in order."""
    lines = [read(t) for t in texts]
    found = [matcher.food(x, known) for x in lines]
    foods = get(sorted({f for fid, _, others in found for f in ([fid] if fid else []) + others}))
    out = []
    for line, (fid, how, others) in zip(lines, found):
        food = foods.get(fid) if fid else None
        g, weighed = grams(line, food, known.get(line.key) if how == "yours" else None) if food else (line.grams, "none")
        water = line.words == ("water",) or line.words[-2:] == ("ice", "water")
        out.append({"text": line.text, "food_id": fid if food else None, "description": food["description"] if food else None,
                    "grams": None if g is None else round(g, 1), "sure": food is not None and sure(line, how, weighed, food["description"]),
                    "yours": how == "yours", "skip": water or (g is None and line.count is None),
                    "options": [{"food_id": o, "description": foods[o]["description"]} for o in others if o in foods]})
    return out
