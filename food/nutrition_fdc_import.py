"""Load USDA's generic foods (Foundation, SR Legacy, Survey/FNDDS) into the
foods table, so searching and logging them needs no FoodData Central API.

    python nutrition_fdc_import.py [--dry-run] FoodData_Central_*_json_*.zip

Files: https://fdc.nal.usda.gov/download-datasets (JSON). Run it in a one-off
container, not the live one: the SR Legacy file needs over 512 MB (README).
Branded foods are left to the API. Saved foods are never overwritten.
"""

from __future__ import annotations

import json
import sys
import zipfile

from nutrition_core import parse_fdc_food
from nutrition_db import PostgresStore


def read_foods(path: str) -> list[dict]:
    """Parsed foods from one download zip. Foods with no tracked nutrient are
    dropped: logging one would silently count as zero."""
    with zipfile.ZipFile(path) as z, z.open(z.namelist()[0]) as f:
        data = json.load(f)
    raw = next(iter(data.values()))
    foods = [parse_fdc_food(r) for r in raw if isinstance(r, dict) and r.get("fdcId")]
    kept = [f for f in foods if f["nutrients"]]
    print(f"{path}: {len(raw)} records, {len(kept)} with nutrients", flush=True)
    return kept


def compare(saved: dict[int, dict], foods: list[dict]) -> None:
    """Report how foods already saved from the API differ from the files."""
    for food in foods:
        old = saved.get(food["fdc_id"])
        if old is None:
            continue
        new = food["nutrients"]
        diff = {k: (old["nutrients"].get(k), new.get(k))
                for k in set(old["nutrients"]) | set(new)
                if abs(old["nutrients"].get(k, -1) - new.get(k, -1)) > 1e-3}
        grams = sorted(p["grams"] for p in food["portions"])
        same_portions = grams == sorted(p["grams"] for p in old["portions"])
        print(f"  saved {food['fdc_id']} {food['description'][:40]!r}: "
              f"{len(diff)} nutrient differences {dict(list(diff.items())[:4])}"
              f"{'' if same_portions else ', portions differ'}")


def main(argv: list[str]) -> None:
    dry_run = "--dry-run" in argv
    paths = [a for a in argv if a != "--dry-run"]
    if not paths:
        sys.exit(__doc__)
    store = PostgresStore()
    for path in paths:
        foods = read_foods(path)
        if dry_run:
            compare(store.get_foods([f["fdc_id"] for f in foods]), foods)
        else:
            print(f"  added {store.add_fdc_foods(foods)}", flush=True)


if __name__ == "__main__":
    main(sys.argv[1:])
