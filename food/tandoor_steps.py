"""Give each ingredient of a new recipe to the step that uses it.

Tandoor's import page does this with its Auto Sort button, in the browser, so
a recipe saved through the API comes with everything on the first step. Like
that button, this reads the step texts for each ingredient's name. Unlike it,
"broccoli florets" also finds "broccoli", a food listed twice goes to two steps
when two name it, and what no step names goes last: that is often the rice or
bread it's served with.
"""

from __future__ import annotations

import re
from typing import Any, Optional

# The end of a name that a step often leaves out: "garlic cloves" is "garlic".
FORMS = {"breast", "clove", "crumble", "fillet", "flake", "floret", "leaf", "piece", "slice", "sprig", "stalk",
         "stick", "thigh", "wedge"}
# The end of a name that says too little alone: "the sauce" isn't the soy sauce.
VAGUE = {"mix", "paste", "powder", "sauce", "seasoning", "seed", "spice"}
# How it's bought or cut, which a step may say differently or not at all.
PREP = {"chopped", "coarse", "coarsely", "crumbled", "crushed", "cubed", "diced", "dried", "finely", "fresh",
        "freshly", "grated", "ground", "juiced", "large", "medium", "minced", "of", "optional", "peeled", "pinch",
        "rinsed", "shredded", "sliced", "small", "squeezed", "taste", "to"}
# A step that takes whatever hasn't been named.
REST = re.compile(r"\b(?:all(?: of)?(?: the)?|(?:the )?(?:remaining|rest of the|other)) (?:\w+ )?ingredients\b", re.I)
# Tandoor puts a long description in front of the first step, in italics.
DESCRIPTION = re.compile(r"\A\*[^*]+\*\s*\n\n")


def _words(text: str) -> list[str]:
    out = []
    for w in re.findall(r"[^\W\d_]+", text.lower().replace("’", "'").replace("'s", "")):
        if w == "leaves":
            w = "leaf"
        elif len(w) > 4 and w.endswith(("oes", "shes", "ches")):
            w = w[:-2]
        elif len(w) > 4 and w.endswith("ies"):
            w = w[:-3] + "y"
        elif len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
            w = w[:-1]
        out.append(w)
    return out


def _names(food: str) -> list[list[str]]:
    """The names a food goes by: "cabbage or coleslaw" is either."""
    text = re.sub(r"\([^)]*\)?", " ", food or "").split(",")[0]
    parts = [text] if re.search(r"half (?:and|&) half", text, re.I) else re.split(r"\s(?:or|and)\s|[/&]", text)
    out = []
    for part in parts:
        words = _words(part)
        if words := [w for w in words if w not in PREP] or words:
            # "3 cloves" of nothing in particular: how garlic is often listed.
            out.append(["garlic"] if words == ["clove"] else words)
    return out


def _has(text: list[str], phrase: list[str]) -> bool:
    n = len(phrase)
    return any(text[i:i + n] == phrase for i in range(len(text) - n + 1))


def _without(text: list[str], pairs: set[tuple[str, ...]]) -> list[str]:
    out, i = [], 0
    while i < len(text):
        if tuple(text[i:i + 2]) in pairs:
            i += 2
        else:
            out.append(text[i])
            i += 1
    return out


def _match(name: list[str], text: list[str], others: set[tuple[str, ...]]) -> int:
    """How surely a step names a food: 4 its whole name, 3 all its words, 2
    the word that says what it is, 1 that word but in another ingredient's
    name (the pepper of "bell pepper"), 0 not at all."""
    if _has(text, name):
        return 4 if len(name) > 1 or name[0] in _without(text, others) else 1
    if set(name) <= set(text):
        return 3
    short = list(name)
    while len(short) > 1 and short[-1] in FORMS:
        short.pop()
    if short[-1] not in text or short[-1] in VAGUE:
        return 0
    return 2 if short[-1] in _without(text, others) else 1


def allocate(foods: list[str], steps: list[str]) -> list[Optional[int]]:
    """For each food, the index of the step that uses it, or None."""
    steps = [DESCRIPTION.sub("", s or "") for s in steps]
    texts = [_words(s) for s in steps]
    rest = next((i for i, s in enumerate(steps) if REST.search(s)), None)
    names = [_names(f) for f in foods]
    pairs = {tuple(n[-2:]) for ns in names for n in ns if len(n) > 1}
    used: dict[str, list[int]] = {}
    out: list[Optional[int]] = []
    for ns in names:
        mine = {tuple(n[-2:]) for n in ns}
        scores = [max((_match(n, t, pairs - mine) for n in ns), default=0) for t in texts]
        best = max(scores, default=0)
        if not best:
            out.append(rest)
            continue
        named = [i for i, s in enumerate(scores) if s == best]
        before = used.setdefault(str(ns), [])
        at = next((i for i in named if i not in before), named[-1])
        before.append(at)
        out.append(at)
    return out


def spread(steps: list[dict[str, Any]], chosen: Optional[dict[int, int]] = None) -> list[str]:
    """Move the ingredients of a recipe that isn't saved yet to the steps that
    use them, numbered anew. chosen: {ingredient's place in the list: step's
    index}, where that is already known. A recipe whose steps already share
    the ingredients out is left alone. Returns the names no step has; those go
    on the last step, or stay on the first when they are most of the recipe
    (steps like "mix the sauce ingredients" name nothing)."""
    if len(steps) < 2 or any(s.get("ingredients") for s in steps[1:]):
        return []
    items = steps[0].get("ingredients") or []
    names = [(i.get("food") or {}).get("name") or "" for i in items]
    places = allocate(names, [s.get("instruction") or "" for s in steps])
    for i, step in (chosen or {}).items():
        places[i] = step
    lost = [n for n, at in zip(names, places) if n and at is None]
    other = 0 if 2 * len(lost) > len(items) else len(steps) - 1
    for s in steps:
        s["ingredients"] = []
    for item, at in zip(items, places):
        mine = steps[other if at is None else at]["ingredients"]
        mine.append({**item, "order": len(mine)})
    return lost
