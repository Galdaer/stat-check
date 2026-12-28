"""Leaving Tandoor: copy its recipes, pictures, meal plan and pantry into the
built-in ones (recipe_book.py), compare the two, and only then switch.

Tandoor is only ever read. Every copy remembers which Tandoor row it came
from, so copying again brings the same rows up to date, and switching can be
taken back. Until the switch nothing uses the copy.

    python main.py tandoor copy      make or renew the copy, then compare
    python main.py tandoor compare   what differs right now
    python main.py tandoor switch    copy, compare, and use the copy from now on
    python main.py tandoor back      use Tandoor again
"""

from __future__ import annotations

from datetime import date
from typing import Any, Callable, Optional

import tandoor_plan as plan
from recipe_book import FAVORITES, FIRST_ID, MEAL_TIMES, PLACES, Book
from said import Wrong
from tandoor_client import favorite_book_ids, get, page

FROM = "from_tandoor"  # on a copied row: Tandoor's id for it
SOURCE = "recipes_from"  # the setting: "own" once switched
PAGE = {"page_size": 200}
RECIPE = ("name", "description", "servings", "servings_text", "source_url", "working_time", "waiting_time", "created_at")
STEP = ("id", "instruction", "order", "name", "time", "show_as_header")
ITEM = ("id", "amount", "note", "order", "is_header", "no_amount", "original_text")
EVER = date(1970, 1, 1), date(9999, 12, 31)


def using_own(store: Any) -> bool:
    return store.food_settings().get(SOURCE) == "own"


def _named(x: Optional[dict]) -> Optional[dict]:
    return {k: x[k] for k in ("name", "plural_name") if x.get(k)} if x else None


class Move:
    def __init__(self, client: Any, store: Any, say: Callable[[str], None] = lambda _: None):
        self.client, self.store, self.book, self.say = client, store, Book(store), say
        self.left_out: list[str] = []

    def _copied(self, kind: str) -> dict[int, dict]:
        return {r[FROM]: r for r in self.store.book_rows(kind) if r.get(FROM)}

    def _renew(self, kind: str, rows: dict[int, dict]) -> dict[int, int]:
        """Each row by Tandoor's id for it, added or brought up to date. One
        that's gone from Tandoor goes from the copy. {Tandoor's id: ours}"""
        had = self._copied(kind)
        for old in had.keys() - rows.keys():
            self.store.book_drop(kind, had[old]["id"])
        out = {}
        for theirs, data in rows.items():
            data = {**data, FROM: theirs}
            if theirs not in had:
                out[theirs] = self.store.book_add(kind, data)["id"]
                continue
            out[theirs] = had[theirs]["id"]
            if {k: v for k, v in had[theirs].items() if k != "id"} != data:
                self.store.book_put(kind, out[theirs], data)
        return out

    # copying ---------------------------------------------------------------
    def copy(self) -> dict:
        if using_own(self.store):
            raise Wrong("Your recipes are kept here already, so there is nothing to copy")
        self.left_out = []
        full = [self.client.request("GET", f"recipe/{r['id']}/") for r in self.client.list("recipe/", PAGE)]
        kinds = self.client.list("meal-type/", PAGE)
        self.store.set_food_setting(MEAL_TIMES, [
            {"id": n, "name": t["name"], "order": n, "time": t.get("time") or plan.DEFAULT_MEAL_TIME}
            for n, t in enumerate(sorted(kinds, key=lambda t: (t.get("order") or 0, t["id"])), 1)])
        types = self._renew("property-type", {t["id"]: {k: t.get(k) for k in ("name", "unit", "order", "fdc_id", "open_data_slug")}
                                              for t in self.client.list("property-type/", PAGE)})
        recipes = self._recipes(full, types)
        self._meals(recipes)
        self._pantry()
        return {"recipes": len(recipes), "left_out": self.left_out}

    def _recipes(self, full: list[dict], types: dict[int, int]) -> dict[int, int]:
        loved = {r["id"] for b in favorite_book_ids(self.client) for r in self.client.list("recipe/", {**PAGE, "books": b})}
        kinds = {t["id"]: t for t in self.store.book_rows("property-type")}
        had, rows = self._copied("recipe"), {}
        for r in full:
            if any(s.get("step_recipe") or s.get("file") for s in r["steps"]):
                self.left_out.append(f"{r['name']}: a step holds a file or another recipe, and that part isn't copied")
            old = had.get(r["id"]) or {}
            rows[r["id"]] = {**self.book._recipe({
                **{k: r.get(k) for k in RECIPE}, "keywords": [{"id": k["id"], "name": k["name"]} for k in r.get("keywords") or []],
                "steps": [{**{k: s.get(k) for k in STEP}, "ingredients": [
                    {**{k: i.get(k) for k in ITEM}, "food": _named(i.get("food")), "unit": _named(i.get("unit"))} for i in s["ingredients"]]} for s in r["steps"]],
                "properties": [{"id": p["id"], "property_amount": p["property_amount"], "property_type": kinds[types[p["property_type"]["id"]]]}
                               for p in r.get("properties") or []]}),
                FAVORITES: r["id"] in loved, "image": old.get("image"), "picture_was": old.get("picture_was")}
        ids = self._renew("recipe", rows)
        for n, r in enumerate(full, 1):
            self._picture(ids[r["id"]], r.get("image"), r["name"])
            if n % 10 == 0:
                self.say(f"{n} of {len(full)} recipes")
        return ids

    def _picture(self, ours: int, address: Optional[str], name: str) -> None:
        """Fetched again only when it's another one. The part after ? is a signature that changes."""
        was, row = (address or "").split("?")[0] or None, self.store.book_row("recipe", ours)
        if was == row.get("picture_was") and bool(was) == bool(row.get("image")):
            return
        got = self.client.image(address) if address else None
        if got:
            row = self.book._set_image(ours, {"image": (name, got[0])})
        else:
            row["image"] = None
        self.store.book_put("recipe", ours, {**row, "picture_was": was if got else None})

    def _meals(self, recipes: dict[int, int]) -> None:
        kinds = {t["name"]: t["id"] for t in self.book.meal_types()}
        self._renew("meal", {m["id"]: {
            "from_date": m["from_date"][:19], "to_date": (m.get("to_date") or m["from_date"])[:19], "meal_type": kinds[m["meal_type"]["name"]],
            "recipe": recipes.get((m.get("recipe") or {}).get("id")), "title": m.get("title") or "", "servings": m["servings"], "note": m.get("note") or ""}
            for m in self.client.list("meal-plan/", {**PAGE, "from_date": EVER[0].isoformat(), "to_date": EVER[1].isoformat()})})

    def _pantry(self) -> None:
        there = self.client.list("inventory-location/", PAGE)
        own = {p["name"].casefold(): p["id"] for p in PLACES}
        made = self._renew("place", {p["id"]: {"name": p["name"], "is_freezer": bool(p.get("is_freezer"))} for p in there if p["name"].casefold() not in own})
        places = {p["id"]: own.get(p["name"].casefold()) or made[p["id"]] for p in there}
        self._renew("stock", {e["id"]: {
            "food": _named(e["food"]), "unit": _named(e.get("unit")), "amount": float(e["amount"]), "inventory_location": places[e["inventory_location"]["id"]],
            "expires": e.get("expires"), "note": e.get("note") or ""} for e in plan._stock(self.client, there, used_up=True)})

    # comparing ----------------------------------------------------------------
    def compare(self) -> list[str]:
        """What is different, read the way the app reads both. Empty when they're the same."""
        out: list[str] = []
        copied = {theirs: r["id"] for theirs, r in self._copied("recipe").items()}
        listed = {r["id"]: r["name"] for r in self.client.list("recipe/", PAGE)}
        out += [f"{name}: isn't copied" for i, name in listed.items() if i not in copied]
        out += [f"recipe {i}: isn't in Tandoor anymore" for i in copied.keys() - listed.keys()]
        for theirs in listed.keys() & copied.keys():
            for read in (page, get):
                a, b = read(self.client, theirs), read(self.book, copied[theirs])
                out += [f"{listed[theirs]}: {k.replace('_', ' ')}" for k in a if k != "id" and _plain(a[k]) != _plain(b[k])]
        out += _against("the plan", [{**m, "tandoor_id": copied.get(m["tandoor_id"], m["tandoor_id"])} for m in plan.list_meals(self.client, *EVER)],
                        plan.list_meals(self.book, *EVER), "plan_id", lambda m: f"{m['name']} on {m['date']}")
        a, b = (plan.list_pantry(c, date.today(), include_used_up=True) for c in (self.client, self.book))
        out += _against("the pantry", a["items"], b["items"], "entry_id", lambda i: f"{i['food']} in {i['location']}")
        types = [[t["name"] for t in c.list("meal-type/", PAGE)] for c in (self.client, self.book)]
        if sorted(types[0]) != sorted(types[1]):
            out.append("the meals of the day")
        loved = [sum(len(c.list("recipe/", {**PAGE, "books": b})) for b in favorite_book_ids(c)[:1]) for c in (self.client, self.book)]
        if bool(loved[0]) != bool(loved[1]):
            out.append("the favorites")
        return list(dict.fromkeys(out))

    # switching ------------------------------------------------------------------
    def switch(self) -> dict:
        told = self.copy()
        if wrong := self.compare():
            raise Wrong("Nothing was switched, because the copy isn't the same yet: " + "; ".join(wrong[:10]))
        self._repoint({theirs: r["id"] for theirs, r in self._copied("recipe").items()},
                      {theirs: r["id"] for theirs, r in self._copied("meal").items()})
        self.store.set_food_setting(SOURCE, "own")
        return told

    def back(self) -> None:
        """Tandoor again, as it was left. What was changed here since stays here."""
        if not using_own(self.store):
            raise Wrong("Tandoor is being used already")
        self._repoint({r["id"]: theirs for theirs, r in self._copied("recipe").items()},
                      {r["id"]: theirs for theirs, r in self._copied("meal").items()})
        self.store.set_food_setting(SOURCE, None)

    def _repoint(self, ids: dict[int, int], meals: dict[int, int]) -> None:
        """Their worked-out nutrients and their choices follow each recipe to its new number, and what's known about
        a planned meal (eaten, or which plain food it is) follows that meal."""
        for name in ("plan_eaten", "plan_foods"):
            if kept := self.store.food_settings().get(name):
                self.store.set_food_setting(name, {str(meals.get(int(k), k)): v for k, v in kept.items()})
        for old, linked in self.store.recipes_for_tandoor(list(ids)).items():
            for recipe_id in linked:
                self.store.set_recipe_tandoor(recipe_id, ids[old])
        for p in self.store.suggestion_prefs():
            old = p["key"].removeprefix("recipe:t")
            if old != p["key"] and old.isdigit() and int(old) in ids:
                self.store.set_suggestion_pref(f"recipe:t{ids[int(old)]}", p["name"], p["pref"])
                self.store.set_suggestion_pref(p["key"], p["name"], None)


def _plain(x: Any) -> Any:
    """Without row numbers, and with nothing and an empty text the same."""
    if isinstance(x, dict):
        return {k: _plain(v) for k, v in x.items() if k not in ("id", "ingredient_id")}
    if isinstance(x, list):
        return [None if isinstance(v, int) and v >= 0 and not isinstance(v, bool) else _plain(v) for v in x]
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else x or None


def _against(what: str, a: list[dict], b: list[dict], row_id: str, name: Callable[[dict], str]) -> list[str]:
    def key(x: dict) -> str:
        return repr(sorted((k, _plain(v)) for k, v in x.items() if k != row_id))
    left, right = {key(x): x for x in a}, {key(x): x for x in b}
    out = [f"{what}: {name(left[k])} isn't the same" for k in left.keys() - right.keys()]
    out += [f"{what}: {name(right[k])} is only in the copy" for k in right.keys() - left.keys() if not out]
    return out + ([f"{what}: {len(a)} there and {len(b)} here"] if len(a) != len(b) else [])


def command(args: list[str]) -> int:
    import food_api

    do = args[0] if args else ""
    if do not in ("copy", "compare", "switch", "back"):
        print(__doc__)
        return 2
    try:
        token = food_api._keys.get("tandoor")["token"]
        move = Move(food_api.TandoorClient(token) if token else None, food_api._store, print)
        if do == "back":
            move.back()
            print("Tandoor is used again. Restart Stat Check now.")
            return 0
        if not token:
            raise Wrong("Tandoor isn't connected")
        if do == "switch":
            print(f"{move.switch()['recipes']} recipes are kept here now, and Tandoor isn't used anymore. Restart Stat Check now.")
            return 0
        if do == "copy":
            print(f"Copied {move.copy()['recipes']} recipes, the meal plan and the pantry. Tandoor is still the one in use.")
        different = move.compare()
        print("\n".join(["Different:", *different]) if different else "The copy is the same as Tandoor.")
        for x in move.left_out:
            print("Note:", x)
        return 1 if different else 0
    except (ValueError, food_api.TandoorError) as e:
        print(getattr(e, "said", None) or str(e))
        return 1
