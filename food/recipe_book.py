"""The built-in recipes, meal plan and pantry, for people without Tandoor.

Book answers the few requests the rest of the service makes of Tandoor, in
the same shapes, from this service's own database. So planning, suggestions,
matching and the pantry are the same code either way, and connecting Tandoor
just swaps one for the other. Its ids start far above Tandoor's, so nothing
saved for one can be mistaken for the other's.
"""

from __future__ import annotations

import base64
import hashlib
import re
from typing import Any, Optional
from urllib.parse import urlsplit

import recipe_page
import tandoor_picture as pictures
from tandoor_client import TandoorError
from said import Wrong, words

FIRST_ID = 1_000_000_000
MEALS = [{"id": i, "name": n, "order": i, "time": t} for i, (n, t) in enumerate(
    (("Breakfast", "08:00:00"), ("Lunch", "12:00:00"), ("Snack", "15:00:00"), ("Dinner", "18:00:00")), 1)]
PLACES = [{"id": i, "name": n, "is_freezer": n == "Freezer"} for i, n in enumerate(("Fridge", "Freezer", "Pantry"), 1)]
PICTURE_SIDE = 1600
MEAL_TIMES = "meal_times"  # the setting that replaces MEALS, for someone who came from Tandoor
FAVORITES = "favorite"


class BookError(TandoorError):
    """Said as it is, without Tandoor's name in front."""


def _missing() -> BookError:
    return BookError("That isn't in your recipes, plan or pantry", 404)


class Book:
    def __init__(self, store: Any):
        self.store = store

    # what the rest of the service calls ---------------------------------
    def list(self, path: str, params: Optional[dict] = None) -> list[dict]:
        return self.request("GET", path, params=params)

    def request(self, method: str, path: str, json: Any = None, params: Optional[dict] = None, files: Any = None) -> Any:
        kind, _, rest = path.strip("/").partition("/")
        first, _, last = rest.partition("/")
        do = getattr(self, f"_{method.lower()}_{kind.replace('-', '_')}", None)
        if last == "image" and method == "PUT":
            return self._set_image(int(first), files)
        if do is None:
            raise BookError(f"The built-in recipes can't do this: {method} {kind}")
        if first.isdigit():
            return do(json if method != "GET" else params or {}, int(first))
        return do(json if method != "GET" else params or {})

    def image(self, address: str) -> Optional[tuple[bytes, str]]:
        found = re.fullmatch(r"/book/(\d+)-[0-9a-f]+\.jpg", urlsplit(address).path)
        row = self.store.book_row("picture", int(found[1])) if found else None
        return (base64.b64decode(row["jpeg"]), "image/jpeg") if row else None

    def _row(self, kind: str, row_id: int) -> dict:
        row = self.store.book_row(kind, row_id)
        if row is None:
            raise _missing()
        return row

    def _ids(self, items: list[dict]) -> list[dict]:
        """Numbers whatever has no id yet."""
        return [i if i.get("id") else {**i, "id": self.store.book_id()} for i in items]

    # recipes -------------------------------------------------------------
    def _recipe(self, r: dict) -> dict:
        steps = []
        for n, s in enumerate(self._ids(r.get("steps") or [])):
            items = [{**i, "amount": float(i.get("amount") or 0), "note": i.get("note") or "", "order": i.get("order") or 0}
                     for i in self._ids(s.get("ingredients") or [])]
            steps.append({**s, "instruction": s.get("instruction") or "", "order": s.get("order", n) or 0,
                          "ingredients": sorted(items, key=lambda i: i["order"])})
        return {**r, "servings": int(r.get("servings") or 1), "steps": sorted(steps, key=lambda s: s["order"]),
                "keywords": self._ids(r.get("keywords") or []), "properties": self._ids(r.get("properties") or [])}

    def _get_recipe(self, params: dict, row_id: Optional[int] = None) -> Any:
        if row_id is not None:
            return self._row("recipe", row_id)
        rows = self.store.book_rows("recipe")
        if params.get("books"):
            rows = [r for r in rows if r.get(FAVORITES)]
        words = str(params.get("query") or "").strip().casefold()
        return sorted((r for r in rows if words in r["name"].casefold()),
                      key=lambda r: r["name"].casefold())

    def _post_recipe(self, body: dict) -> dict:
        if not str(body.get("name") or "").strip():
            raise Wrong("the recipe needs a name")
        kept = {k: body.get(k) for k in ("name", "description", "servings", "servings_text", "source_url", "working_time",
                                         "waiting_time", "keywords", "steps", "properties")}
        return self.store.book_add("recipe", self._recipe({**kept, "image": None}))

    def _patch_recipe(self, body: dict, row_id: int) -> dict:
        """Like Tandoor's: a step or ingredient sent with its id only says what
        changes about it, and one that isn't in the list is taken out."""
        old = self._row("recipe", row_id)
        if "steps" in body:
            steps = {s["id"]: s for s in old["steps"]}
            items = {i["id"]: i for s in old["steps"] for i in s["ingredients"]}
            body = {**body, "steps": [{**steps.get(s.get("id"), {}), **s, **({"ingredients": [
                {**items.get(i.get("id"), {}), **i} for i in s["ingredients"]]} if "ingredients" in s else {})} for s in body["steps"]]}
        return self.store.book_put("recipe", row_id, self._recipe({**old, **body}))

    def _delete_recipe(self, _body: Any, row_id: int) -> None:
        """Meals planned with it stay on the plan, by its name."""
        recipe = self._row("recipe", row_id)
        for meal in self.store.book_rows("meal"):
            if meal.get("recipe") == row_id:
                self.store.book_put("meal", meal["id"], {**meal, "recipe": None, "title": (meal.get("title") or recipe["name"])[:64]})
        if old := re.match(r"/book/(\d+)-", recipe.get("image") or ""):
            self.store.book_drop("picture", int(old[1]))
        self.store.book_drop("recipe", row_id)

    def _set_image(self, row_id: int, files: Any) -> dict:
        recipe = self._row("recipe", row_id)
        old = re.match(r"/book/(\d+)-", recipe.get("image") or "")
        if "image" not in files and "image_url" not in files:  # none, as Tandoor takes it
            if old:
                self.store.book_drop("picture", int(old[1]))
            return self.store.book_put("recipe", row_id, {**recipe, "image": None})
        try:
            data = files["image"][1] if "image" in files else pictures.fetch(files["image_url"][1])
            jpeg = pictures.as_jpeg(data, PICTURE_SIDE)
        except ImportError:  # inside a phone app, for now
            raise BookError("Pictures can't be kept here yet") from None
        except ValueError as e:
            raise BookError(words(e)) from None
        row = {"jpeg": base64.b64encode(jpeg).decode()}
        kept = self.store.book_put("picture", int(old[1]), row) if old else self.store.book_add("picture", row)
        # The mark changes with the picture, so a saved copy of the old one isn't shown.
        address = f"/book/{kept['id']}-{hashlib.md5(jpeg, usedforsecurity=False).hexdigest()[:10]}.jpg"
        return self.store.book_put("recipe", row_id, {**recipe, "image": address})

    def _post_recipe_from_source(self, body: dict) -> dict:
        url = body["url"].strip()
        have = next((r for r in self.store.book_rows("recipe") if (r.get("source_url") or "").rstrip("/") == url.rstrip("/")), None)
        if have:
            return {"duplicates": [{"id": have["id"], "name": have["name"]}], "recipe": {}}
        try:
            page = pictures.fetch(url, page=True).decode("utf-8", "replace")
            found = recipe_page.read(page, url)
        except ValueError as e:
            raise BookError(words(e), 422) from None
        if found is None:
            raise BookError("That page doesn't list its recipe in a way this can read. Add the recipe by hand instead", 422)
        return {"recipe": found, "images": recipe_page.pictures(page, url)}

    def _get_unit(self, _params: dict) -> list[dict]:
        names = {i["unit"]["name"] for r in self.store.book_rows("recipe") for s in r["steps"] for i in s["ingredients"] if i.get("unit")}
        return [{"name": n} for n in sorted(names)]

    def _get_recipe_book(self, _params: dict) -> list[dict]:
        return [{"id": 1, "name": "Favorites"}] if any(r.get(FAVORITES) for r in self.store.book_rows("recipe")) else []

    def _get_property_type(self, _params: dict) -> list[dict]:
        return self.store.book_rows("property-type")

    def _post_property_type(self, body: dict) -> dict:
        return self.store.book_add("property-type", body)

    # the meal plan --------------------------------------------------------
    def meal_types(self) -> list[dict]:
        return self.store.food_settings().get(MEAL_TIMES) or MEALS

    def _get_meal_type(self, _params: dict) -> list[dict]:
        return self.meal_types()

    def _meal(self, row: dict, recipes: dict[int, str], types: Optional[list[dict]] = None) -> dict:
        return {**row, "meal_type": next(m for m in types or self.meal_types() if m["id"] == row["meal_type"]),
                "recipe": {"id": row["recipe"], "name": recipes[row["recipe"]]} if row.get("recipe") in recipes else None}

    def _names(self) -> dict[int, str]:
        return {r["id"]: r["name"] for r in self.store.book_rows("recipe")}

    def _get_meal_plan(self, params: dict, row_id: Optional[int] = None) -> Any:
        if row_id is not None:
            return self._meal(self._row("meal", row_id), self._names())
        start, end, names = params.get("from_date") or "", params.get("to_date") or "9999", self._names()
        types = self.meal_types()
        return [self._meal(m, names, types) for m in self.store.book_rows("meal")
                if m["from_date"][:10] <= end and (m.get("to_date") or m["from_date"])[:10] >= start]

    def _post_meal_plan(self, body: dict) -> dict:
        return self._meal(self.store.book_add("meal", body), self._names())

    def _patch_meal_plan(self, body: dict, row_id: int) -> dict:
        return self._meal(self.store.book_put("meal", row_id, {**self._row("meal", row_id), **body}), self._names())

    def _delete_meal_plan(self, _body: Any, row_id: int) -> None:
        self.store.book_drop("meal", row_id)

    # the pantry ------------------------------------------------------------
    def _get_user_space(self, _params: dict) -> list[dict]:
        return [{"id": 1, "active": True, "household": {"id": 1}}]  # one home

    def _get_inventory_location(self, _params: dict) -> list[dict]:
        return PLACES + self.store.book_rows("place")

    def _post_inventory_location(self, body: dict) -> dict:
        return self.store.book_add("place", {k: body[k] for k in ("name", "is_freezer")})

    def _held(self, row: dict, places: dict[int, dict]) -> dict:
        return {**row, "inventory_location": places[row["inventory_location"]]}

    def _places(self) -> dict[int, dict]:
        return {p["id"]: p for p in self._get_inventory_location({})}

    def _get_inventory_entry(self, params: dict, row_id: Optional[int] = None) -> Any:
        places = self._places()
        if row_id is not None:
            return self._held(self._row("stock", row_id), places)
        rows = [r for r in self.store.book_rows("stock") if params.get("inventory_location_id") in (None, r["inventory_location"])
                and (r["amount"] > 0 or "empty" in params)]
        return [self._held(r, places) for r in sorted(rows, key=lambda r: r.get("expires") or "9999")]

    def _post_inventory_entry(self, body: dict) -> dict:
        return self._held(self.store.book_add("stock", body), self._places())

    def _patch_inventory_entry(self, body: dict, row_id: int) -> dict:
        return self._held(self.store.book_put("stock", row_id, {**self._row("stock", row_id), **body}), self._places())
