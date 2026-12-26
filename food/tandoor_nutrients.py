"""Write a recipe's full nutrients into Tandoor, as recipe properties.

Tandoor shows a recipe's own properties PER SERVING (it multiplies them by
the servings for the total), which is what nutrition-api works out. Each
tracked nutrient becomes a Tandoor property type, reusing the ones that are
there: Tandoor's own Calories, Proteins, Fats and Carbohydrates, and any
type with the nutrient's FDC id or name.

Written against Tandoor 2.7.9 (/api/property-type/, /api/recipe/).
"""

from __future__ import annotations

from typing import Optional

from nutrition_core import NUTRIENTS, convert_amount

# Tandoor's names and slugs for the four it ships with.
BUILT_IN = {
    "energy_kcal": ("Calories", "property-calories"),
    "protein_g": ("Proteins", "property-proteins"),
    "fat_g": ("Fats", "property-fats"),
    "carbs_g": ("Carbohydrates", "property-carbohydrates"),
}


def _find_type(types: list[dict], key: str, label: str, fdc_ids: tuple[int, ...]) -> Optional[dict]:
    name, slug = BUILT_IN.get(key, (label, None))
    names = {name.casefold(), label.casefold()}
    tests = [
        lambda t: slug is not None and t.get("open_data_slug") == slug,
        lambda t: t.get("fdc_id") in fdc_ids,
        lambda t: t["name"].strip().casefold() in names,
    ]
    return next((t for test in tests for t in types if test(t)), None)


def write_nutrients(client, tandoor_id: int, amounts: dict[str, float]) -> dict:
    """Set these per-serving amounts (keys as in NUTRIENTS) on a Tandoor
    recipe. A tracked nutrient that isn't in amounts is taken off, so no
    number from an older version stays behind; properties that aren't tracked
    nutrients stay. Repeating it changes nothing."""
    recipe = client.request("GET", f"recipe/{int(tandoor_id)}/")
    types = client.list("property-type/", {"page_size": 200})
    wanted: dict[int, tuple[dict, float]] = {}
    skipped = []
    unknown: set[int] = set()
    for order, (key, label, unit, fdc_ids, _numbers) in enumerate(NUTRIENTS):
        kind = _find_type(types, key, label, fdc_ids)
        if key not in amounts:
            if kind is not None:
                unknown.add(kind["id"])
            continue
        if kind is None:
            kind = client.request("POST", "property-type/", json={
                "name": BUILT_IN.get(key, (label,))[0], "unit": unit.replace("ug", "µg"),
                "order": 10 + order, "fdc_id": fdc_ids[0]})
            types.append(kind)
        # An existing type may use another unit (sodium in g).
        amount = convert_amount(amounts[key], unit, kind.get("unit") or unit)
        if amount is None:
            skipped.append(f"{kind['name']} (Tandoor has it in {kind['unit']})")
        else:
            wanted[kind["id"]] = (kind, round(amount, 4))

    # Tandoor takes the whole list and unlinks what's missing from it, so the
    # recipe's other properties go back in. Property types go along whole: a
    # shortened one would have its order reset.
    before = recipe.get("properties") or []
    unknown -= wanted.keys()
    cleared = [p["property_type"]["name"] for p in before if p["property_type"]["id"] in unknown]
    after = [p for p in before if p["property_type"]["id"] not in unknown | wanted.keys()]
    changed = 0
    for type_id, (kind, amount) in wanted.items():
        old = next((p for p in before if p["property_type"]["id"] == type_id), None)
        if old is None or old["property_amount"] is None or float(old["property_amount"]) != amount:
            changed += 1
        after.append({**(old or {}), "property_type": kind, "property_amount": amount})
    if changed or cleared:
        client.request("PATCH", f"recipe/{int(tandoor_id)}/", json={"properties": after})
    out: dict = {"tandoor_id": int(tandoor_id), "nutrients": len(wanted), "changed": changed}
    if cleared:
        out["cleared"] = cleared
    if skipped:
        out["skipped"] = skipped
    return out
