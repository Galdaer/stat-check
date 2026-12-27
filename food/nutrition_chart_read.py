"""Reads restaurant allergen charts (PDF) into {item: allergens}.

A blank square looks the same whether the food is clear or the mark wasn't
read, so every reader here has to show it can see the marks: check() wants
the chart's own columns, enough items, and known items to come out right.
Anything else raises Unreadable, and the chain isn't shown."""
from __future__ import annotations

import io
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Iterator, Optional
from said import Said

HEADS = {"milk": ("dairy",), "dairy": ("dairy",), "egg": ("egg",), "eggs": ("egg",), "soy": ("soy",),
         "wheat": ("wheat",), "gluten": ("gluten",), "wheat/gluten": ("wheat", "gluten"),
         "peanut": ("peanut",), "peanuts": ("peanut",), "treenuts": ("tree_nuts",), "treenut": ("tree_nuts",),
         "fish": ("fish",), "shellfish": ("shellfish",), "shellifsh": ("shellfish",), "crustacean": ("shellfish",), "mollusk": ("shellfish",),
         "sesame": ("sesame",), "animalproducts": ("animal",), "meat": ("meat",)}
NUMBERS = {"totalcalories(cal.)": "energy_kcal", "calories": "energy_kcal", "protein(g)": "protein_g",
           "dietaryfiber(g)": "fiber_g", "sodium(mg)": "sodium_mg"}
MAX_PAGES = 60


class Unreadable(Said):
    """The chart isn't laid out the way its reader expects."""


@dataclass
class Item:
    name: str
    section: str = ""
    has: set[str] = field(default_factory=set)      # what the chart marks, "may contain" included
    fried: bool = False                             # in oil it shares with other food
    amounts: dict[str, float] = field(default_factory=dict)


@dataclass
class Read:
    items: dict[str, Item]
    columns: set[str]                               # the allergens the chart has a column for


def text(cell: Optional[str]) -> str:
    return " ".join((cell or "").split())


def heading(cell: str, among: dict[str, Any] = HEADS) -> Any:
    """A column's name; sideways ones come out backwards."""
    plain = re.sub(r"[\s*]+", "", cell or "").casefold()
    return among.get(plain) or among.get(plain[::-1])


def _rows(pdf: Any) -> Iterator[tuple[Any, list[Any], list[str]]]:
    """(page, the row's cell boxes, their words) for every table."""
    for page in pdf.pages:
        for table in page.find_tables():
            for row, words in zip(table.rows, table.extract()):
                yield page, row.cells, [text(w) for w in words]


def _headed(words: list[str]) -> dict[int, tuple[str, ...]]:
    found = {i: h for i, w in enumerate(words) if i and (h := heading(w))}
    return found if len(found) >= 6 else {}


def _add(out: dict[str, Item], item: Item) -> None:
    """The same name twice counts for everything either row marks."""
    old = out.get(item.name)
    if old:
        old.has |= item.has
        old.fried = old.fried or item.fried
        if old.amounts != item.amounts:
            old.amounts = {}
    else:
        out[item.name] = item


def _table(pdf: Any, marks: Callable[[Any, Any, str], Optional[bool]], name_above: bool = False,
           fried: Optional[str] = None) -> Read:
    """A grid of marks. marks(page, box, word): True, False, or None for a
    square that says nothing, which counts as marked."""
    cols: dict[int, tuple[str, ...]] = {}
    seen: set[str] = set()
    out: dict[str, Item] = {}
    section = above = ""
    oil: Optional[int] = None
    for page, boxes, words in _rows(pdf):
        heads = _headed(words)
        if heads:
            cols = heads  # a name can end one page with its marks on the next
            seen |= {a for h in heads.values() for a in h}
            oil = next((i for i, w in enumerate(words) if fried and fried in re.sub(r"\s+", "", w + w[::-1]).casefold()), None)
            if not name_above and words[0].isupper():
                section = words[0].title() if words[0] != "KEY:" else section
            continue
        if not cols:
            continue
        # One box across the whole row is a heading, or the name over its marks.
        alone = sum(b is not None for b in boxes) < 6
        if alone:
            if name_above and words[0] and not words[0].isupper():
                above = words[0]
            elif words[0] and words[0] not in ("PREP", "KEY:"):
                # Only its first line: what follows is about ordering.
                big = re.match(r"[A-Z][A-Z &,'’\-]{3,}(?=\s|$)", words[0])
                section, above = (big[0].strip().title() if big else words[0].split(":")[0][:60]), ""
            continue
        name = above if name_above else words[0]
        above = ""
        if not name:
            if any(words[1:]):
                raise Unreadable("marks without a name")
            continue
        has = {a for i, h in cols.items() if i < len(boxes) and marks(page, boxes[i], words[i]) is not False for a in h}
        cooked = oil is not None and marks(page, boxes[oil], words[oil]) is not False
        _add(out, Item(name, section, has, cooked))
    return Read(out, seen)


def _inside(shape: dict, box: Any) -> bool:
    x, y = (shape["x0"] + shape["x1"]) / 2, (shape["top"] + shape["bottom"]) / 2
    return box[0] < x < box[2] and box[1] < y < box[3]


def lettered(mark: str) -> Callable[[Any, Any, str], Optional[bool]]:
    """Squares with a letter in them, or nothing. Any other text is a mark."""
    def look(_page: Any, _box: Any, word: str) -> Optional[bool]:
        return False if not word else True if word.casefold() == mark.casefold() else None
    return look


def drawn(page: Any, box: Any, word: str) -> Optional[bool]:
    """Squares with a drawn dot or cross, or words such as "may contain"."""
    if box is None:
        return None
    return bool(word) or any(_inside(c, box) and c["x1"] - c["x0"] < 12 for c in page.curves)


def colored(page: Any, box: Any, _word: str) -> Optional[bool]:
    """A green or a red circle in every square; an empty one means "not verified"."""
    if box is None:
        return None
    for c in page.curves:
        rgb: tuple[float, ...] = tuple(c.get("non_stroking_color") or ())
        if len(rgb) == 3 and _inside(c, box):
            return False if rgb[1] > rgb[0] + 0.15 else True if rgb[0] > rgb[1] + 0.3 else None
    return None


def _line(words: list[dict], like: dict) -> list[dict]:
    mid = (like["top"] + like["bottom"]) / 2
    return sorted((w for w in words if w["upright"] and w["top"] < mid < w["bottom"]), key=lambda w: w["x0"])


def by_position(pdf: Any) -> Read:
    """No grid: sideways headings, and marks and numbers under them."""
    out: dict[str, Item] = {}
    seen: set[str] = set()
    for page in pdf.pages:
        words = page.extract_words(extra_attrs=["upright"])
        columns: dict[int, list[dict]] = {}
        for w in (w for w in words if not w["upright"]):
            columns.setdefault(round((w["x0"] + w["x1"]) / 2), []).append(w)
        heads: dict[int, tuple[str, ...]] = {}
        numbers: dict[int, str] = {}
        first = min((w["top"] for w in words if not w["upright"]), default=0)
        for x, ws in columns.items():
            name = "".join(w["text"][::-1] for w in sorted((w for w in ws if w["top"] < first + 120), key=lambda w: -w["top"]))
            if heading(name):
                heads[x] = heading(name)
            elif heading(name, NUMBERS):
                numbers[x] = heading(name, NUMBERS)
        if len(heads) < 6 or len(numbers) < 4:
            continue
        seen |= {a for h in heads.values() for a in h}
        left = min(list(heads) + list(numbers))
        section, done = "", set()
        for w in sorted((w for w in words if w["upright"]), key=lambda w: (w["top"], w["x0"])):
            row = _line(words, w)
            if not row or (key := round(row[0]["top"])) in done:
                continue
            done.add(key)
            name = " ".join(r["text"] for r in row if r["x1"] < left - 30)
            rest = [r for r in row if r["x0"] > left - 40 and r["x1"] >= left - 30]
            if name and not rest and name.isupper():
                section = name.title()
            amounts: dict[str, float] = {}
            has: set[str] = set()
            for r in rest:
                at = (r["x0"] + r["x1"]) / 2
                if re.fullmatch(r"[Xx]+", r["text"]):
                    # Two marks can run together, so one covers every column under it.
                    near = [x for x in heads if r["x0"] - 9 < x < r["x1"] + 9] or [min(heads, key=lambda x: abs(x - at))]
                    has |= {a for x in near for a in heads[x]}
                elif re.fullmatch(r"[\d,.]+", r["text"]):
                    x = min(numbers, key=lambda x: abs(x - at))
                    if abs(x - at) < 14:
                        amounts[numbers[x]] = float(r["text"].replace(",", ""))
            if name and "energy_kcal" in amounts:
                _add(out, Item(name.rstrip("*® ").strip(), section, has, amounts=amounts))
    return Read(out, seen)


def named(pdf: Any) -> Read:
    """Allergens written after "Contains:" beside each name."""
    order = ("weight", "energy_kcal", "fat_kcal", "fat", "sat", "trans", "chol", "sodium_mg", "carbs", "fiber_g", "sugar", "protein_g")
    every = {"milk": "dairy", "egg": "egg", "soy": "soy", "wheat": "wheat", "sesame": "sesame", "fish": "fish",
             "peanut": "peanut", "tree nut": "tree_nuts", "shellfish": "shellfish"}
    out: dict[str, Item] = {}
    section, told = "", 0
    kept: dict[int, list[dict]] = {}

    def words_on(page: Any) -> list[dict]:
        if page.page_number not in kept:
            kept[page.page_number] = page.extract_words()
        return kept[page.page_number]
    for page, boxes, words in _rows(pdf):
        if words[0] and not any(words[1:]):
            section = words[0].title()
        if len(words) != 13 or not re.fullmatch(r"[\d.]+", words[1]) or not boxes[1]:
            continue
        top, bottom = boxes[1][1], boxes[1][3]
        beside = [w for w in words_on(page) if w["x1"] < boxes[1][0] + 2 and top < (w["top"] + w["bottom"]) / 2 < bottom]
        said = " ".join(w["text"] for w in sorted(beside, key=lambda w: (round(w["top"]), w["x0"])))
        # Symbols can come before the name: a dagger is the shared fryer.
        symbols = re.match(r"(?:[•*†]\s*|u\s+)*", said)[0]  # type: ignore[index]
        dagger, said = "†" in symbols, said[len(symbols):]
        name = re.split(r"\s*(?:Contains?:|May contain|†|\bu\b|•|(?:Egg|Milk), )", said)[0].strip(" *")
        if not name:
            raise Unreadable(f"a row without its name: {said[:40]!r}")
        told += "Contains:" in said
        rest = said[len(name):].casefold()
        numbers = {k: float(v) for k, v in zip(order, words[1:]) if re.fullmatch(r"[\d.]+", v)}
        # What follows a dagger is in the oil, not the food: that's a shared fryer.
        inside, _, oil = rest.partition("†")
        _add(out, Item(name, section, {a for w, a in every.items() if w in inside}, dagger or bool(oil),
                       {k: v for k, v in numbers.items() if k in ("energy_kcal", "protein_g", "fiber_g", "sodium_mg")}))
    if told < 20:
        raise Unreadable("hardly any row says what it contains")
    return Read(out, set(every.values()))


READERS: dict[str, Callable[[Any], Read]] = {
    "colored": lambda pdf: _table(pdf, colored),
    "x": lambda pdf: _table(pdf, lettered("X")),
    "y_below": lambda pdf: _table(pdf, lettered("Y"), name_above=True, fried="fried"),
    "drawn": lambda pdf: _table(pdf, drawn, fried="fried"),
    "position": by_position,
    "named": named,
}


def read(data: bytes, reader: str) -> Read:
    if not data.startswith(b"%PDF"):
        raise Unreadable("that isn't a PDF")
    import pdfplumber

    try:
        with pdfplumber.open(io.BytesIO(data)) as pdf:
            if len(pdf.pages) > MAX_PAGES:
                raise Unreadable("too many pages")
            return READERS[reader](pdf)
    except Unreadable:
        raise
    except Exception as e:  # a damaged or odd file, whatever it trips over
        raise Unreadable(f"couldn't be read ({type(e).__name__})") from None


def about(data: bytes) -> tuple[Optional[datetime], str]:
    """When a PDF was made, if it says, and the letters on its first pages."""
    import pdfplumber

    try:
        with pdfplumber.open(io.BytesIO(data)) as pdf:
            if len(pdf.pages) > MAX_PAGES:
                raise Unreadable("too many pages")
            when = re.search(r"D:(\d{8})", str(pdf.metadata.get("ModDate") or pdf.metadata.get("CreationDate") or ""))
            made = datetime.strptime(when[1], "%Y%m%d").replace(tzinfo=timezone.utc) if when else None
            words = "".join(p.extract_text() or "" for p in pdf.pages[:2])
    except Exception:  # damaged, or no real date; the readers say the rest
        return None, ""
    return made, re.sub(r"[^a-z]", "", words.casefold())


def check(got: Read, columns: set[str], at_least: int, known: dict[str, set[str]]) -> None:
    """known: items and exactly what they're marked with."""
    if got.columns != columns:
        raise Unreadable(f"its columns changed: {sorted(got.columns ^ columns)}")
    if len(got.items) < at_least:
        raise Unreadable(f"only {len(got.items)} items were found")
    for name, has in known.items():
        item = got.items.get(name)
        if item is None:
            raise Unreadable(f"{name} isn't on it any more")
        if item.has != has:
            raise Unreadable(f"{name} came out as {sorted(item.has)}, not {sorted(has)}")
    for column in columns:
        share = sum(column in i.has for i in got.items.values()) / len(got.items)
        if share > 0.95:
            raise Unreadable(f"nearly everything is marked {column}")
