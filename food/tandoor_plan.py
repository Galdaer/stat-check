"""Tandoor's meal plan and pantry (its "inventory"), on top of tandoor_client.

Used by nutrition-api only: Claude writes both over MCP, and other
services read them over REST. Every write is safe to repeat: planning a meal
that is already there, or stocking an item at the amount it already has,
changes nothing.

Written against Tandoor 2.7.9 (/api/meal-plan/, /api/meal-type/,
/api/inventory-entry/, /api/inventory-location/).
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any, Optional

from tandoor_client import TandoorError
from said import Missing, Wrong

PAGE = {"page_size": 200}
DEFAULT_MEAL_TIME = "12:00:00"  # what Tandoor itself uses for a meal type without a time
DEFAULT_UNIT = "piece"  # Tandoor refuses an inventory entry without a unit


def _day(value: Any, what: str = "date") -> date:
    try:
        return date.fromisoformat(str(value))
    except ValueError:
        raise Wrong(f"{what} '{value}' is not a date; use YYYY-MM-DD") from None


def _number(value: Any, what: str) -> float:
    try:
        number = round(float(value), 4)
    except (TypeError, ValueError):
        raise Wrong(f"{what} '{value}' is not a number") from None
    if not 0 <= number < 1_000_000:
        raise Wrong(f"{what} must be 0 or more, got {value}")
    return number


def _text(value: Any, limit: int, what: str) -> str:
    text = str(value or "").strip()
    if len(text) > limit:
        raise Wrong(f"{what} is over {limit} characters: '{text[:40]}...'")
    return text


def _same(a: Any, b: Any) -> bool:
    return str(a or "").strip().casefold() == str(b or "").strip().casefold()


def _named(record: Optional[dict], name: str) -> bool:
    """True if a Tandoor food or unit goes by this name, singular or plural."""
    if not record:
        return False
    return _same(record["name"], name) or _same(record.get("plural_name") or record["name"], name)


def _get(client, path: str, what: str) -> dict:
    try:
        return client.request("GET", path)
    except TandoorError as e:
        if e.status_code == 404:
            raise Missing(f"There is no {what}") from e
        raise


# ---------------------------------------------------------------- meal plan

def _meal_type(types: list[dict], name: Any) -> dict:
    for t in types:
        if _same(t["name"], name):
            return t
    known = ", ".join(t["name"] for t in types) or "none"
    raise Wrong(f"'{name}' is not one of the meals ({known})")


def meal_types(client) -> list[str]:
    return [t["name"] for t in sorted(client.list("meal-type/", PAGE), key=lambda t: (t.get("order") or 0, t["id"]))]


def _at(day: date, meal_type: dict) -> str:
    # No offset: Tandoor reads it in its own time zone. The time is always
    # sent because Tandoor fills it in when creating but not when moving.
    return f"{day.isoformat()}T{meal_type.get('time') or DEFAULT_MEAL_TIME}"


def _show_meal(entry: dict) -> dict:
    recipe = entry.get("recipe") or {}
    out = {
        "plan_id": entry["id"],
        "date": entry["from_date"][:10],
        "time": entry["from_date"][11:16],
        "meal": entry["meal_type"]["name"],
        "name": entry.get("title") or recipe.get("name") or "",
        "tandoor_id": recipe.get("id"),
        "servings": float(entry["servings"]),
        "note": entry.get("note") or None,
    }
    until = (entry.get("to_date") or entry["from_date"])[:10]
    if until != out["date"]:
        out["until"] = until
    return out


def _entries(client, start: date, end: date) -> list[dict]:
    return client.list("meal-plan/", {**PAGE, "from_date": start.isoformat(),
                                      "to_date": end.isoformat()})


def list_meals(client, start: date, end: date) -> list[dict]:
    """Planned meals from start to end (both included), in eating order."""
    rows = sorted(_entries(client, start, end),
                  key=lambda e: (e["from_date"], e["meal_type"].get("order") or 0, e["id"]))
    return [_show_meal(e) for e in rows]


def _meal_request(meal: dict, types: list[dict]) -> dict:
    title = _text(meal.get("title"), 64, "title")
    tandoor_id = int(meal["tandoor_id"]) if meal.get("tandoor_id") else None
    if not title and tandoor_id is None:
        raise Wrong(f"a planned meal needs a tandoor_id or a title: {meal}")
    return {
        "date": _day(meal.get("date")),
        "meal_type": _meal_type(types, meal.get("meal")),
        "tandoor_id": tandoor_id,
        "title": title,
        "servings": None if meal.get("servings") is None else _number(meal["servings"], "servings"),
        "note": None if meal.get("note") is None else str(meal["note"]).strip(),
    }


def _is_planned(entry: dict, wanted: dict) -> bool:
    if (entry["from_date"][:10] != wanted["date"].isoformat()
            or entry["meal_type"]["id"] != wanted["meal_type"]["id"]):
        return False
    if wanted["tandoor_id"] is not None:
        return (entry.get("recipe") or {}).get("id") == wanted["tandoor_id"]
    return _same(_show_meal(entry)["name"], wanted["title"])


def _check_recipes(client, ids) -> None:
    # Tandoor drops a recipe id it doesn't know and saves the meal without
    # it, so an unknown id has to be caught here.
    for recipe_id in sorted(ids):
        _get(client, f"recipe/{recipe_id}/", f"recipe with id {recipe_id}")


def plan_meals(client, meals: list[dict]) -> list[dict]:
    """Put meals on the plan. A meal is the same one as a planned meal when
    the day, the meal and the recipe (or the title) match; it then only gets
    the new servings, note or title. Everything is checked before the first
    write."""
    if not meals:
        raise Wrong("no meals given")
    types = client.list("meal-type/", PAGE)
    wanted = [_meal_request(m, types) for m in meals]
    _check_recipes(client, {w["tandoor_id"] for w in wanted if w["tandoor_id"] is not None})
    planned = _entries(client, min(w["date"] for w in wanted), max(w["date"] for w in wanted))
    out = []
    for w in wanted:
        entry = next((e for e in planned if _is_planned(e, w)), None)
        if entry is None:
            start = _at(w["date"], w["meal_type"])
            entry = client.request("POST", "meal-plan/", json={
                "recipe": w["tandoor_id"], "title": w["title"], "meal_type": w["meal_type"]["id"],
                "from_date": start, "to_date": start, "note": w["note"] or "",
                "servings": 1 if w["servings"] is None else w["servings"]})
            planned.append(entry)
            result = "added"
        else:
            changes: dict[str, Any] = {}
            if w["servings"] is not None and w["servings"] != float(entry["servings"]):
                changes["servings"] = w["servings"]
            if w["note"] is not None and w["note"] != (entry.get("note") or ""):
                changes["note"] = w["note"]
            if w["tandoor_id"] is not None and w["title"] and w["title"] != entry.get("title"):
                changes["title"] = w["title"]
            result = "updated" if changes else "unchanged"
            if changes:
                saved = _save_meal(client, entry, changes)
                planned[planned.index(entry)] = saved
                entry = saved
        out.append({**_show_meal(entry), "result": result})
    return out


def _save_meal(client, entry: dict, changes: dict) -> dict:
    # Tandoor's update fails without servings when the meal is on the
    # shopping list, so they always go along.
    return client.request("PATCH", f"meal-plan/{entry['id']}/",
                          json={"servings": float(entry["servings"]), **changes})


def change_meal(client, plan_id: int, day: Optional[str] = None, meal: Optional[str] = None,
                tandoor_id: Optional[int] = None, title: Optional[str] = None,
                servings: Optional[float] = None, note: Optional[str] = None) -> dict:
    """Move a planned meal, swap its dish, or change its servings or note."""
    entry = _get(client, f"meal-plan/{int(plan_id)}/", f"planned meal with id {plan_id}")
    changes: dict[str, Any] = {}
    if day or meal:
        old_start = _day(entry["from_date"][:10])
        old_end = _day((entry.get("to_date") or entry["from_date"])[:10])
        new_start = _day(day) if day else old_start
        # A new meal gets that meal's time; a new day keeps the time it had.
        meal_type = (_meal_type(client.list("meal-type/", PAGE), meal) if meal
                     else {"time": entry["from_date"][11:19]})
        if meal:
            changes["meal_type"] = meal_type["id"]
        changes["from_date"] = _at(new_start, meal_type)
        changes["to_date"] = _at(new_start + (old_end - old_start), meal_type)
    if tandoor_id:
        _check_recipes(client, {int(tandoor_id)})
        # The old title would hide the new recipe's name.
        changes.update(recipe=int(tandoor_id), title=_text(title, 64, "title"))
    elif title:
        changes.update(recipe=None, title=_text(title, 64, "title"))
    if servings is not None:
        changes["servings"] = _number(servings, "servings")
    if note is not None:
        changes["note"] = note.strip()
    if not changes:
        raise Wrong("nothing to change: give a date, meal, tandoor_id, title, servings or note")
    return _show_meal(_save_meal(client, entry, changes))


def one_meal(client, plan_id: int) -> dict:
    return _show_meal(_get(client, f"meal-plan/{int(plan_id)}/", f"planned meal with id {plan_id}"))


def remove_meal(client, plan_id: int) -> dict:
    path = f"meal-plan/{int(plan_id)}/"
    try:
        entry = _get(client, path, "such planned meal")
    except LookupError:
        return {"removed": False, "note": f"No planned meal has id {plan_id}; it may be gone already."}
    client.request("DELETE", path)
    return {"removed": True, **_show_meal(entry)}


# ------------------------------------------------------------------- pantry

def _locations(client) -> list[dict]:
    return client.list("inventory-location/", PAGE)


def _stock(client, locations: list[dict], used_up: bool = False) -> list[dict]:
    # One query per location: Tandoor sorts by use-by date alone, so with more
    # than a page of entries, undated ones could be missed between pages.
    # It leaves entries at 0 out unless the `empty` parameter is there.
    params: dict[str, Any] = {**PAGE, "empty": "true"} if used_up else PAGE
    return [e for loc in locations
            for e in client.list("inventory-entry/", {**params, "inventory_location_id": loc["id"]})
            if e.get("food")]


def _show_item(entry: dict, today: date) -> dict:
    use_by = entry.get("expires")
    return {
        "entry_id": entry["id"],
        "food": entry["food"]["name"],
        "amount": round(float(entry["amount"]), 4),
        "unit": (entry.get("unit") or {}).get("name"),
        "location": entry["inventory_location"]["name"],
        "use_by": use_by,
        "days_left": (date.fromisoformat(use_by) - today).days if use_by else None,
        "note": entry.get("note") or None,
    }


def list_pantry(client, today: date, query: str = "", location: str = "",
                use_by_days: Optional[int] = None, include_used_up: bool = False) -> dict:
    """What's in stock, soonest use-by date first and undated items last."""
    locations = _locations(client)
    items = []
    for entry in _stock(client, locations, include_used_up):
        food = entry["food"]
        names = f"{food['name']} {food.get('plural_name') or ''}".casefold()
        if (query or "").strip().casefold() not in names:
            continue
        if location and not _same(entry["inventory_location"]["name"], location):
            continue
        if use_by_days is not None and not (
                entry.get("expires")
                and _day(entry["expires"]) <= today + timedelta(days=int(use_by_days))):
            continue
        items.append(_show_item(entry, today))
    items.sort(key=lambda i: (i["use_by"] or "9999", i["food"].casefold(), i["entry_id"]))
    return {"as_of": today.isoformat(), "items": items,
            "locations": [loc["name"] for loc in locations]}


def _household_id(client) -> int:
    """The household new storage locations belong to. Tandoor requires one,
    but an account from before 2.6 has none until its setup page is used, so
    do what that page does: make one and put the user in it."""
    spaces = client.request("GET", "user-space/all_personal/") or []
    mine = next((s for s in spaces if s.get("active")), None)
    if mine is None:
        raise TandoorError("the API token's user has no active space")
    if mine.get("household"):
        return mine["household"]["id"]
    households = client.list("household/", PAGE)
    if len(households) > 1:
        raise TandoorError("your user is in no household; pick one for it in Tandoor's space settings")
    household = households[0] if households else client.request(
        "POST", "household/", json={"name": "Home"})
    client.request("PUT", "user-space/batch_update/",
                   json={"user_spaces": [mine["id"]], "household": household["id"]})
    return household["id"]


def _location(client, locations: list[dict], name: str) -> dict:
    """The storage location by name, made (and added to locations) if new."""
    for loc in locations:
        if _same(loc["name"], name):
            return loc
    created = client.request("POST", "inventory-location/", json={
        "name": name, "is_freezer": "freezer" in name.casefold(),
        "household_id": _household_id(client)})
    locations.append(created)
    return created


def _use_by(value: Any) -> Optional[str]:
    return _day(value, "use_by").isoformat() if value else None


def _stock_request(item: dict) -> dict:
    wanted = {
        "food": _text(item.get("food"), 128, "food"),
        "amount": _number(item.get("amount"), "amount"),
        "unit": _text(item.get("unit"), 128, "unit") or DEFAULT_UNIT,
        "location": _text(item.get("location"), 64, "location"),
        "use_by": _use_by(item.get("use_by")),
        "note": None if item.get("note") is None else _text(item["note"], 256, "note"),
    }
    if not wanted["food"] or not wanted["location"]:
        raise Wrong(f"a pantry item needs a food and a location: {item}")
    if not wanted["amount"]:
        raise Wrong(f"the amount of {wanted['food']} is 0; use update_pantry for something used up")
    return wanted


def stock_pantry(client, items: list[dict], today: date) -> list[dict]:
    """Set how much of each item is in the pantry NOW. An entry is the same
    one when food, unit, location and use-by date all match, so repeating a
    call changes nothing and a new purchase with another date is a new entry.
    Everything is checked before the first write."""
    if not items:
        raise Wrong("no items given")
    wanted = [_stock_request(i) for i in items]
    seen = set()
    for w in wanted:
        key = tuple(str(w[k]).casefold() for k in ("food", "unit", "location", "use_by"))
        if key in seen:
            raise Wrong(f"{w['food']} is listed twice for the same place and date; add the amounts up")
        seen.add(key)
    locations = _locations(client)
    stock = _stock(client, locations)
    out = []
    for w in wanted:
        location = _location(client, locations, w["location"])
        entry = next((e for e in stock
                      if _named(e["food"], w["food"]) and _named(e.get("unit"), w["unit"])
                      and e["inventory_location"]["id"] == location["id"]
                      and e.get("expires") == w["use_by"]), None)
        if entry is None:
            others = [_show_item(e, today) for e in stock
                      if _named(e["food"], w["food"]) and float(e["amount"]) > 0]
            entry = client.request("POST", "inventory-entry/", json={
                "food": {"name": w["food"]}, "unit": {"name": w["unit"]}, "amount": w["amount"],
                "inventory_location": location["id"], "expires": w["use_by"],
                "note": w["note"] or ""})
            stock.append(entry)
            row = {**_show_item(entry, today), "result": "added"}
            if others:
                row["also_in_stock"] = others
        else:
            saved = _save_item(client, entry, {
                "amount": w["amount"], **({} if w["note"] is None else {"note": w["note"]})})
            row = {**_show_item(saved or entry, today), "result": "updated" if saved else "unchanged"}
        out.append(row)
    return out


def _save_item(client, entry: dict, changes: dict) -> Optional[dict]:
    """PATCH what differs; None if nothing does."""
    now = {"amount": round(float(entry["amount"]), 4), "note": entry.get("note") or "",
           "expires": entry.get("expires"), "inventory_location": entry["inventory_location"]["id"]}
    changes = {k: v for k, v in changes.items() if v != now[k]}
    if not changes:
        return None
    return client.request("PATCH", f"inventory-entry/{entry['id']}/", json=changes)


def update_pantry(client, changes: list[dict], today: date) -> list[dict]:
    """Change entries by id: the amount LEFT (0 = used up), location, use-by
    date ("" clears it) or note. Everything is checked before the first
    write."""
    if not changes:
        raise Wrong("no changes given")
    work = []
    for c in changes:
        if not c.get("entry_id"):
            raise Wrong(f"a pantry change needs an entry_id: {c}")
        fields: dict[str, Any] = {}
        if c.get("amount") is not None:
            fields["amount"] = _number(c["amount"], "amount")
        if c.get("use_by") is not None:
            fields["expires"] = _use_by(c["use_by"])
        if c.get("note") is not None:
            fields["note"] = _text(c["note"], 256, "note")
        location = _text(c.get("location"), 64, "location")
        if not fields and not location:
            raise Wrong(f"nothing to change for entry {c['entry_id']}: "
                             "give an amount, location, use_by or note")
        entry_id = int(c["entry_id"])
        entry = _get(client, f"inventory-entry/{entry_id}/", f"pantry entry with id {entry_id}")
        work.append((entry, fields, location))
    locations = _locations(client) if any(loc for _, _, loc in work) else []
    out = []
    for entry, fields, location in work:
        if location:
            fields["inventory_location"] = _location(client, locations, location)["id"]
        saved = _save_item(client, entry, fields)
        out.append({**_show_item(saved or entry, today), "result": "updated" if saved else "unchanged"})
    return out
