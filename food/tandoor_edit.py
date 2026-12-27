"""Change a recipe that is already in Tandoor, in place.

Only what is asked for is sent. Tandoor's PATCH changes a nested entry just
where the entry says so, but it takes every step, ingredient and keyword that
is missing from a list off the recipe, so those go along as bare ids. A food
or unit is sent by name alone: with its id, Tandoor would rename it in every
recipe that uses it.

Written against the source of Tandoor 2.7.9 to 2.7.12 (RecipeSerializer) and
drf-writable-nested 0.7.2.
"""

from __future__ import annotations

import math
from typing import Any, Optional
from said import Missing, Wrong

# Our name: (Tandoor's name, longest text Tandoor keeps)
TEXTS = {"name": ("name", 128), "description": ("description", 512), "servings_text": ("servings_text", 32),
         "source_url": ("source_url", 1024)}
NUMBERS = {"servings": ("servings", 1), "working_time_min": ("working_time", 0),
           "waiting_time_min": ("waiting_time", 0)}
INGREDIENT_KEYS = {"ingredient_id", "amount", "unit", "food", "note", "header", "after", "step_id", "position", "remove"}
STEP_KEYS = {"step_id", "text", "after", "remove"}
Node = dict[str, Any]  # {"id", "raw": as Tandoor has it, "patch": what changes, "items": a step's ingredients}


def _text(value: Any, what: str, longest: int, needed: bool = False) -> str:
    text = str(value if value is not None else "").strip()
    if needed and not text:
        raise Wrong(f"{what} is empty")
    if len(text) > longest:
        raise Wrong(f"{what} is {len(text)} characters; Tandoor keeps {longest} at most")
    return text


def _node(raw: dict) -> Node:
    return {"id": raw["id"], "raw": raw, "patch": {}, "items": [_node(i) for i in raw.get("ingredients") or []]}


def shown_ingredient(i: dict) -> dict:
    """An ingredient the way tandoor_get_recipe shows it."""
    if i.get("is_header"):
        return {"ingredient_id": i.get("id"), "header": i.get("note") or (i.get("food") or {}).get("name")}
    return {"ingredient_id": i.get("id"), "amount": None if i.get("no_amount") else i.get("amount"),
            "unit": (i.get("unit") or {}).get("name"), "food": (i.get("food") or {}).get("name"),
            "note": i.get("note") or None}


def _shown_step(s: dict) -> dict:
    return {"step_id": s["id"], "text": s.get("instruction") or ""}


def _check(entry: Any, allowed: set[str], id_key: str, text_key: str, seen: set[int]) -> dict:
    entry = {text_key: entry} if isinstance(entry, str) else dict(entry)
    if unknown := sorted(entry.keys() - allowed):
        raise Wrong(f"unknown: {', '.join(unknown)} (use {', '.join(sorted(allowed))})")
    if entry.get(id_key) is not None:
        entry[id_key] = int(entry[id_key])
        if entry[id_key] in seen:
            raise Wrong(f"{id_key} {entry[id_key]} is in the list twice")
        seen.add(entry[id_key])
    elif entry.get("remove"):
        raise Wrong(f"remove needs a {id_key}")
    return entry


def _amount(value: Any) -> dict:
    if value is None:
        return {"amount": 0, "no_amount": True}
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        raise Wrong(f"amount must be a number, or null for 'to taste' (got {value!r})")
    return {"amount": value, "no_amount": False}


def _ingredient_patch(entry: dict, raw: Optional[dict]) -> dict:
    """What to send for one ingredient: the fields that differ from raw, or
    for a new one (raw None) all the fields Tandoor needs."""
    header = bool(raw and raw.get("is_header")) if raw else "header" in entry
    if header != ("header" in entry) and entry.keys() & {"header", "food", "amount", "unit"}:
        raise Wrong("a header has only a header text, and an ingredient has none; remove it and add the other kind")
    out: dict[str, Any] = {}
    if header:
        out = {"note": _text(entry["header"], "header", 256, needed=True)} if "header" in entry else {}
        return out if raw else {**out, "food": None, "unit": None, "amount": 0, "is_header": True}
    if raw is None or "food" in entry:
        out["food"] = {"name": _text(entry.get("food"), "food", 128, needed=True)}
    if raw is None or "unit" in entry:
        unit = _text(entry.get("unit"), "unit", 128)
        out["unit"] = {"name": unit} if unit else None
    if raw is None or "amount" in entry:
        out.update(_amount(entry.get("amount")))
    if raw is None or "note" in entry:
        out["note"] = _text(entry.get("note"), "note", 256)
    if raw is None:
        return out
    now = shown_ingredient(raw)
    same = {"food": lambda v: v["name"] == now["food"], "unit": lambda v: (v or {}).get("name") == now["unit"],
            "note": lambda v: (v or None) == now["note"]}
    if out.get("no_amount") == (now["amount"] is None) and (
            out["no_amount"] or float(out["amount"]) == float(now["amount"])):
        out.pop("amount"), out.pop("no_amount")
    return {k: v for k, v in out.items() if k not in same or not same[k](v)}


def _number(nodes: list[Node]) -> None:
    for order, n in enumerate(nodes):
        n["patch"].pop("order", None)  # from an earlier placing
        if n["raw"].get("order") != order:
            n["patch"]["order"] = order


def _place(nodes: list[Node], node: Node, after: Optional[int]) -> None:
    """Put a node after the one with this id (0: first, None: last), and
    number them all, since Tandoor sorts by number."""
    at = len(nodes) if after is None else 0
    if after:
        at = next(i for i, n in enumerate(nodes) if n["id"] == after) + 1
        while at < len(nodes) and nodes[at].get("after") == after:  # keep several in the order given
            at += 1
    elif after == 0:
        while at < len(nodes) and nodes[at].get("after") == 0:
            at += 1
    node["after"] = after
    nodes.insert(at, node)
    _number(nodes)


def _put_at(step: Node) -> None:
    """Puts the ones that say where they go there, counted from 0 in the step
    as it ends up, with the others around them in the order they had."""
    placed = sorted((n for n in step["items"] if n.get("position") is not None), key=lambda n: n["position"])
    items = [n for n in step["items"] if n.get("position") is None]
    for n in placed:
        items.insert(n["position"], n)
    if [id(n) for n in items] != [id(n) for n in step["items"]]:
        step["items"], step["touched"] = items, True
        _number(items)


def _edit_ingredients(steps: list[Node], entries: list, was: dict, gone: set[int]) -> None:
    where = {i["id"]: (s, i) for s in steps for i in s["items"]}
    seen: set[int] = set()
    checked = [_check(e, INGREDIENT_KEYS, "ingredient_id", "food", seen) for e in entries]
    removed = []
    for e in checked:
        iid, after = e.get("ingredient_id"), e.get("after")
        if after and int(after) not in where:
            raise Wrong(f"after: this recipe has no ingredient {after}")
        if e.get("step_id") is not None and int(e["step_id"]) not in {s["id"] for s in steps}:
            raise Wrong(f"step_id: this recipe has no step {e['step_id']}")
        if iid is None:
            node: Node = {"id": None, "raw": {}, "patch": _ingredient_patch(e, None), "items": []}
            step: Optional[Node] = steps[0] if steps else None
            if after:
                step = where[int(after)][0]
            elif e.get("step_id") is not None:
                step = next(s for s in steps if s["id"] == int(e["step_id"]))
            if step is None:
                raise Wrong("this recipe has no steps to hold ingredients; add a step first")
            step["touched"], node["position"] = True, e.get("position")
            _place(step["items"], node, int(after) if after is not None else None)
            continue
        if iid not in where:
            raise Missing(f"This recipe has no ingredient {iid}")
        if after is not None:
            raise Wrong("after is for new ingredients")
        step, node = where[iid]
        to = next((s for s in steps if s["id"] == int(e["step_id"])), step) if e.get("step_id") is not None else step
        if e.get("remove"):
            removed.append((step, node))
            gone.add(iid)
        else:
            patch, node["position"] = _ingredient_patch(e, node["raw"]), e.get("position")
            if not patch and to is step:
                continue
            node["patch"].update(patch)
        step["touched"] = True
        old = shown_ingredient(node["raw"])
        if to is not step and not e.get("remove"):  # the same ingredient, listed under the other step
            step["items"].remove(node)
            _place(to["items"], node, None)
            to["touched"], old["step_id"] = True, step["id"]
        was.setdefault("ingredients", []).append(old)
    for step, node in removed:  # last, so "after" can name one that goes away
        step["items"].remove(node)
    for step in steps:
        _put_at(step)


def _edit_steps(steps: list[Node], entries: list, was: dict, gone: set[int]) -> bool:
    mine = {s["id"]: s for s in steps}
    seen: set[int] = set()
    removed, changed = [], False
    for e in [_check(e, STEP_KEYS, "step_id", "text", seen) for e in entries]:
        sid, after = e.get("step_id"), e.get("after")
        if after and int(after) not in mine:
            raise Wrong(f"after: this recipe has no step {after}")
        if sid is None:
            text = _text(e.get("text"), "step text", 100_000, needed=True)
            _place(steps, {"id": None, "raw": {}, "patch": {"instruction": text}, "items": []},
                   int(after) if after is not None else None)
            changed = True
            continue
        if sid not in mine:
            raise Missing(f"This recipe has no step {sid}")
        if after is not None:
            raise Wrong("after is for new steps")
        node = mine[sid]
        if e.get("remove"):
            removed.append(node)
            gone.add(sid)
        else:
            text = _text(e.get("text"), "step text", 100_000, needed=True)
            if text == (node["raw"].get("instruction") or "").strip():
                continue
            node["patch"]["instruction"] = text
        was.setdefault("steps", []).append(_shown_step(node["raw"]))
        changed = True
    for node in removed:
        at = steps.index(node)
        steps.remove(node)
        if not steps:
            raise Wrong("a recipe needs at least one step")
        # Its ingredients are still in the recipe: they move to the step
        # before it, or to the next one when it was the first.
        if node["items"]:
            other = steps[max(at - 1, 0)]
            for item in node["items"]:
                _place(other["items"], item, None)
            other["touched"] = True
    return changed


def _steps_body(steps: list[Node]) -> list[dict]:
    def bare(n: Node) -> dict:
        return {**({"id": n["id"]} if n["id"] else {}), **n["patch"]}
    return [{**bare(s), **({"ingredients": [bare(i) for i in s["items"]]} if s.get("touched") or not s["id"] else {})}
            for s in steps]


def _lost(before: dict, after: dict, gone_steps: set[int], gone_ingredients: set[int]) -> dict:
    """What the recipe had and no longer has, though nobody took it out."""
    out: dict[str, list] = {}
    fine_s = gone_steps | {s["id"] for s in after.get("steps") or []}
    fine_i = gone_ingredients | {i["id"] for s in after.get("steps") or [] for i in s.get("ingredients") or []}
    steps = [_shown_step(s) for s in before.get("steps") or [] if s["id"] not in fine_s]
    ingredients = [shown_ingredient(i) for s in before.get("steps") or [] for i in s.get("ingredients") or []
                   if i["id"] not in fine_i]
    if steps:
        out["steps"] = steps
    if ingredients:
        out["ingredients"] = ingredients
    return out


def edit_recipe(client, recipe_id: int, *, add_keywords: Optional[list[str]] = None,
                remove_keywords: Optional[list[str]] = None, ingredients: Optional[list] = None,
                steps: Optional[list] = None, **details: Any) -> dict:
    """Change a recipe in place. details are the keys of TEXTS and NUMBERS;
    ingredients and steps list only what changes: {"ingredient_id", new
    values}, {"ingredient_id", "remove": True}, or a new one without an id.
    Everything is checked before anything is written. Returns what the changed
    parts were before, so an edit can be put back."""
    given = {k: v for k, v in details.items() if v is not None}
    if not (given or add_keywords or remove_keywords or ingredients or steps):
        raise Wrong("nothing to change")
    path = f"recipe/{int(recipe_id)}/"
    before = client.request("GET", path)
    body: dict[str, Any] = {}
    was: dict[str, Any] = {}

    for key, value in given.items():
        if key in TEXTS:
            field, longest = TEXTS[key]
            new: Any = _text(value, key, longest, needed=key == "name")
            if key == "source_url" and new and not new.startswith(("http://", "https://")):
                raise Wrong("source_url must start with http:// or https://")
        else:
            field, least = NUMBERS[key]
            if isinstance(value, bool) or float(value) != int(value) or value < least:
                raise Wrong(f"{key} must be a whole number, {least} or more")
            new = int(value)
        old = before.get(field)
        if new != (old if old is not None else ""):
            body[field], was[key] = new, old

    old_words = before.get("keywords") or []
    drop = {str(k).strip().casefold() for k in remove_keywords or []}
    words = [k for k in old_words if k["name"].casefold() not in drop]
    have = {k["name"].casefold() for k in words}
    for word in add_keywords or []:
        name = _text(word, "keyword", 64, needed=True)
        if name.casefold() not in have:
            have.add(name.casefold())
            words.append({"name": name})
    if words != old_words:
        # Only id and name: the rest of a keyword isn't this recipe's to write.
        body["keywords"] = [{"id": k["id"], "name": k["name"]} if "id" in k else k for k in words]
        was["keywords"] = [k["name"] for k in old_words]

    nodes = [_node(s) for s in before.get("steps") or []]
    gone_steps: set[int] = set()
    gone_ingredients: set[int] = set()
    if ingredients:
        _edit_ingredients(nodes, ingredients, was, gone_ingredients)
    changed = _edit_steps(nodes, steps, was, gone_steps) if steps else False
    if changed or any(s.get("touched") for s in nodes):
        body["steps"] = _steps_body(nodes)

    if not body:
        return {"changed": False, "was": {}}
    client.request("PATCH", path, json=body)
    out: dict[str, Any] = {"changed": True, "was": was}
    if lost := _lost(before, client.request("GET", path), gone_steps, gone_ingredients):
        out["lost"] = lost
    return out
