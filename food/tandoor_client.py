"""Tandoor API client: find, read and add recipes.

Shared by scripts/tandoor-recipes.py (Claude Code, from the repo) and
nutrition-api (Claude in chat, over MCP), so both talk to Tandoor the same
way. This file is recipes only; nutrition-api adds edits (tandoor_edit.py),
the meal plan and pantry (tandoor_plan.py) and recipe nutrients
(tandoor_nutrients.py) on top.

Written against Tandoor 2.7.9's REST API (/api/recipe/, /api/recipe-from-source/).
"""

from __future__ import annotations

import logging
import os
from typing import Optional
from urllib.parse import urlsplit

import requests

from recipe_page import distinct
from tandoor_steps import spread
from said import Said, Wrong

log = logging.getLogger("nutrition-api")

TIMEOUT_SECONDS = 30
PICTURES = {"image/jpeg", "image/png", "image/webp"}
PICTURE_NAME = "recipe.jpg"  # Tandoor goes by the ending, then names the file itself
CREATED_KEYWORD = "added by claude"

CREATE_EXAMPLE = {
    "name": "Sheet-pan chicken thighs with chickpeas",
    "servings": 4,
    "description": "From a chat about quick weeknight dinners.",
    "source_url": "",
    "keywords": ["dinner"],
    "working_time_min": 10,
    "waiting_time_min": 25,
    "ingredients": [
        {"amount": 680, "unit": "g", "food": "chicken thighs", "note": "boneless, skinless"},
        {"amount": 1, "unit": "can", "food": "chickpeas", "note": "drained"},
        "salt and pepper to taste",
    ],
    "steps": ["Heat the oven to 220 C.", "Toss everything with oil and spices; roast 25 minutes."],
}


class TandoorError(Said):
    def __init__(self, message: str, status_code: Optional[int] = None):
        super().__init__(message)
        self.status_code = status_code  # Tandoor's answer; None if it never answered


class Client:
    def __init__(self, token: str, url: Optional[str] = None):
        if not token:
            raise TandoorError("TANDOOR_API_TOKEN is not set")
        self.url = (url or os.environ.get("TANDOOR_URL", "")).rstrip("/")
        if not self.url:
            raise TandoorError("TANDOOR_URL is not set")
        self.session = requests.Session()
        self.session.headers["Authorization"] = f"Bearer {token}"

    def request(self, method, path, **kwargs):
        url = path if path.startswith("http") else f"{self.url}/api/{path}"
        try:
            resp = self.session.request(method, url, timeout=TIMEOUT_SECONDS, **kwargs)
        except requests.RequestException as e:
            log.warning("Tandoor %s %s failed: %s", method, path, e)
            raise TandoorError("Tandoor didn't answer. Try again in a minute") from None
        if resp.status_code >= 400:
            raise TandoorError(f"Tandoor {method} {path} returned {resp.status_code}: {resp.text[:300]}",
                               resp.status_code)
        return resp.json() if resp.content else None

    def image(self, address):
        """A recipe's picture as (bytes, type), or None. Always fetched from
        this Tandoor, whatever host the address names."""
        path = urlsplit(address).path
        if not path.startswith("/media/") or ".." in path:
            return None
        try:
            resp = self.session.get(self.url + path, timeout=TIMEOUT_SECONDS, allow_redirects=False)
        except requests.RequestException as e:
            log.warning("Tandoor picture failed: %s", e)
            raise TandoorError("Tandoor didn't answer. Try again in a minute") from None
        kind = resp.headers.get("Content-Type", "").split(";")[0]
        return (resp.content, kind) if resp.status_code == 200 and kind in PICTURES else None

    def list(self, path, params=None):
        data = self.request("GET", path, params=params)
        if isinstance(data, list):
            return data
        results = list(data.get("results", []))
        while data.get("next"):
            data = self.request("GET", data["next"])
            results += data.get("results", [])
        return results


def favorite_book_ids(client):
    """Ids of the recipe books that hold favorites: any whose name contains
    "favorite" (kitshn makes "Favorites from kitshn"). Tandoor has no
    per-recipe favorite flag; a book is how its apps record one."""
    return [b["id"] for b in client.list("recipe-book/", {"page_size": 100})
            if "favorite" in (b.get("name") or "").lower()]


def find(client, query, favorites=False):
    # The list endpoint has no source_url; `get` shows it. `query` matches
    # recipe names only, not keywords.
    params = {"query": query, "page_size": 50}
    if not favorites:
        rows = client.list("recipe/", params)
    else:
        books = favorite_book_ids(client)
        if not books:
            raise TandoorError('There is no recipe book with "favorite" in its name.')
        rows, seen = [], set()
        for book in books:
            for r in client.list("recipe/", {**params, "books": book}):
                if r["id"] not in seen:
                    seen.add(r["id"])
                    rows.append(r)
    return [{"id": r["id"], "name": r["name"], "servings": r.get("servings")} for r in rows]


def get(client, recipe_id):
    r = client.request("GET", f"recipe/{recipe_id}/")
    ingredients = []
    for step in r.get("steps") or []:
        for i in step.get("ingredients") or []:
            if i.get("is_header"):
                ingredients.append({"ingredient_id": i.get("id"),
                                    "header": i.get("note") or (i.get("food") or {}).get("name")})
                continue
            ingredients.append({
                "ingredient_id": i.get("id"),
                "amount": None if i.get("no_amount") else i.get("amount"),
                "unit": (i.get("unit") or {}).get("name"),
                "food": (i.get("food") or {}).get("name"),
                "note": i.get("note") or None,
            })
    return {
        "id": r["id"], "name": r["name"], "servings": r.get("servings"),
        "servings_text": r.get("servings_text") or None, "source_url": r.get("source_url") or None,
        "description": r.get("description") or None,
        "keywords": [k["name"] for k in r.get("keywords") or []],
        "working_time_min": r.get("working_time"), "waiting_time_min": r.get("waiting_time"),
        "ingredients": ingredients,
        "steps": [s.get("instruction") for s in r.get("steps") or [] if s.get("instruction")],
        # The steps' ids, in the same order.
        "step_ids": [s.get("id") for s in r.get("steps") or [] if s.get("instruction")],
        "has_picture": bool(r.get("image")),
        "nutrients_per_serving": _properties(r),
    }


def _properties(r):
    return [{"name": p["property_type"]["name"], "amount": float(p["property_amount"]), "unit": p["property_type"].get("unit")}
            for p in r.get("properties") or [] if p.get("property_amount") is not None]


def page(client, recipe_id):
    """A recipe to cook from: every step with the ingredients it uses."""
    r = client.request("GET", f"recipe/{recipe_id}/")

    def item(i):
        food, unit = i.get("food") or {}, i.get("unit") or {}
        if i.get("is_header"):
            return {"id": i.get("id"), "header": i.get("note") or food.get("name") or ""}
        amount = None if i.get("no_amount") else float(i.get("amount") or 0) or None
        return {"id": i.get("id"), "amount": amount, "unit": unit.get("name") if amount else None,
                "units": (unit.get("plural_name") or unit.get("name")) if amount else None,
                "food": food.get("name") or i.get("original_text") or "", "note": i.get("note") or None}

    steps = [{"id": s.get("id"), "text": (s.get("instruction") or "").strip(), "name": s.get("name") or None, "minutes": s.get("time") or None,
              "ingredients": [item(i) for i in sorted(s.get("ingredients") or [], key=lambda i: i.get("order") or 0)]}
             for s in sorted(r.get("steps") or [], key=lambda s: s.get("order") or 0)]
    return {"id": r["id"], "name": r["name"], "servings": float(r.get("servings") or 1),
            "servings_text": r.get("servings_text") or None, "description": r.get("description") or None,
            "source_url": r.get("source_url") or None, "working_minutes": r.get("working_time") or None,
            "waiting_minutes": r.get("waiting_time") or None, "has_picture": bool(r.get("image")),
            "tags": [k["name"] for k in r.get("keywords") or []], "properties": _properties(r), "steps": [s for s in steps if s["text"] or s["ingredients"]]}


UNIT_KINDS = {"count": ("piece", "clove", "can", "slice", "bunch", "pinch"), "weight": ("g", "kg", "oz", "lb"),
              "volume": ("tsp", "tbsp", "cup", "fl oz", "ml", "l")}
UNIT_WORDS = {"piece": ("pieces", "pcs", "pc"), "clove": ("cloves",), "can": ("cans",), "slice": ("slices",), "bunch": ("bunches",),
              "pinch": ("pinches",), "g": ("gram", "grams"), "kg": ("kilogram", "kilograms"), "oz": ("ounce", "ounces"),
              "lb": ("lbs", "pound", "pounds"), "tsp": ("teaspoon", "teaspoons"), "tbsp": ("tablespoon", "tablespoons"), "cup": ("cups",),
              "fl oz": ("fluid ounce", "fluid ounces"), "ml": ("milliliter", "milliliters"), "l": ("liter", "liters", "litre")}


def unit_names(client):
    """The everyday units by kind. One the recipes already have goes by their
    name for it, so choosing "tsp" doesn't add a second teaspoon."""
    have = {str(u["name"]).strip().casefold(): u["name"] for u in client.list("unit/")}
    return {kind: [next((have[w] for w in (n, *UNIT_WORDS[n]) if w in have), n) for n in names] for kind, names in UNIT_KINDS.items()}


def import_url(client, url):
    found = client.request("POST", "recipe-from-source/", json={"url": url})
    if found.get("error"):
        raise TandoorError(f"Tandoor could not import {url}: {found.get('msg')}")
    recipe = found.get("recipe") or {}
    image_url = recipe.get("image_url") or next(iter(found.get("images") or []), None)
    if found.get("duplicates"):
        dup = found["duplicates"][0]
        out = {"id": dup["id"], "name": dup["name"], "created": False}
        # Imports made before images were set have none; add it now.
        if image_url and not client.request("GET", f"recipe/{dup['id']}/").get("image"):
            out["image"] = set_image(client, dup["id"], image_url)
        return out
    if found.get("recipe_id"):
        return {"id": found["recipe_id"], "name": url, "created": True}
    # Make the importer's draft savable, as Tandoor's own import page does:
    # share the ingredients out over the steps (its Auto Sort), number them
    # and drop the empty ids of new keywords.
    unplaced = spread(recipe.get("steps") or [])
    for step in recipe.get("steps", []):
        for order, ingredient in enumerate(step.get("ingredients", [])):
            if ingredient.get("order") is None:
                ingredient["order"] = order
    for keyword in recipe.get("keywords", []):
        if keyword.get("id") is None:
            keyword.pop("id", None)
    created = client.request("POST", "recipe/", json=recipe)
    out = {"id": created["id"], "name": created["name"], "created": True}
    if unplaced:
        out["unplaced"] = unplaced
    if image_url:
        out["image"] = set_image(client, created["id"], image_url)
    if more := distinct([u for u in found.get("images") or [] if isinstance(u, str)]):
        out["pictures"] = len(more)
    return out


def set_image(client, recipe_id, image_url):
    """Have Tandoor download a picture for a recipe, as its import page does
    after saving: POST recipe/ ignores the draft's image_url. The endpoint
    takes multipart only, and a failed download quietly leaves no image, so
    the result is read back instead of trusted."""
    try:
        client.request("PUT", f"recipe/{recipe_id}/image/", files={"image_url": (None, image_url)})
    except TandoorError:
        return False
    return bool(client.request("GET", f"recipe/{recipe_id}/").get("image"))


def upload_picture(client, recipe_id, jpeg):
    """Put a JPEG on a recipe, in place of any picture it had. Bytes, not an
    address: given an address it can't download, Tandoor clears the picture
    that was there."""
    old = client.request("GET", f"recipe/{recipe_id}/").get("image")
    client.request("PUT", f"recipe/{recipe_id}/image/", files={"image": (PICTURE_NAME, jpeg, "image/jpeg")})
    new = client.request("GET", f"recipe/{recipe_id}/").get("image")
    if not new or new == old:
        raise TandoorError("Tandoor didn't keep the picture; check the recipe there")


def remove_picture(client, recipe_id):
    """Tandoor takes a recipe's picture off when it's sent none. The field is only there to make it a form."""
    client.request("PUT", f"recipe/{recipe_id}/image/", files={"none": (None, "1")})
    if client.request("GET", f"recipe/{recipe_id}/").get("image"):
        raise TandoorError("Tandoor kept the picture; check the recipe there")


def _ingredient(item, order):
    if isinstance(item, str):
        return {"food": {"name": item[:128]}, "unit": None, "amount": 0, "no_amount": True,
                "order": order, "note": ""}
    amount = item.get("amount")
    unit = item.get("unit")
    return {
        "food": {"name": str(item["food"])[:128]},
        "unit": {"name": str(unit)[:128]} if unit else None,
        "amount": amount if amount is not None else 0,
        "no_amount": amount is None,
        "note": (item.get("note") or "")[:256],
        "order": order,
    }


def _chosen_steps(items, count):
    """{ingredient's place: step's index} for those that say their "step"."""
    out = {}
    for i, item in enumerate(items):
        step = item.get("step") if isinstance(item, dict) else None
        if step is None:
            continue
        if isinstance(step, bool) or not isinstance(step, int) or not 1 <= step <= count:
            raise Wrong(f"{item.get('food')}: step must be a number from 1 to {count}")
        out[i] = step - 1
    return out


def create(client, spec, allow_duplicate=False):
    name = spec["name"].strip()
    if not allow_duplicate:
        same = [r for r in find(client, name) if r["name"].strip().lower() == name.lower()]
        if same:
            return {"id": same[0]["id"], "name": same[0]["name"], "created": False,
                    "note": ("A recipe with this name exists; allow a duplicate"
                             " (--allow-duplicate in the script) to add another.")}
    steps = spec.get("steps") or [""]
    items = spec.get("ingredients") or []
    body_steps = [{"instruction": text, "ingredients": [], "order": i} for i, text in enumerate(steps)]
    body_steps[0]["ingredients"] = [_ingredient(item, i) for i, item in enumerate(items)]
    unplaced = spread(body_steps, _chosen_steps(items, len(steps)))
    body = {
        "name": name[:128],
        "description": (spec.get("description") or "")[:512],
        "servings": spec.get("servings") or 1,
        "source_url": spec.get("source_url") or "",
        "working_time": spec.get("working_time_min") or 0,
        "waiting_time": spec.get("waiting_time_min") or 0,
        "keywords": [{"name": k} for k in [*(spec.get("keywords") or []), *([] if spec.get("by_hand") else [CREATED_KEYWORD])]],
        "steps": body_steps,
    }
    created = client.request("POST", "recipe/", json=body)
    out = {"id": created["id"], "name": created["name"], "created": True}
    return {**out, "unplaced": unplaced} if unplaced else out
