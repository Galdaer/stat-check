"""USDA's generic foods and cooking losses, from a food service that has them, as one small file for a
phone app. Packaged foods stay out: which ones are saved says what somebody ate.

    docker compose exec -T stat-check python - < phone/pack_foods.py > foods.json.gz
"""

import gzip
import json
import os
import sys

GENERIC = ("Foundation", "SR Legacy", "Survey (FNDDS)")


def pack(store) -> bytes:
    foods = store._all("""SELECT id AS fdc_id, description, data_type, nutrients, portions FROM foods
                          WHERE source = 'fdc' AND data_type = ANY(%s) ORDER BY id""", (list(GENERIC),))
    losses = store._all("SELECT code, food_group, description, factors FROM retention_codes ORDER BY code")
    return gzip.compress(json.dumps({"foods": foods, "retention": losses}, ensure_ascii=False, separators=(",", ":")).encode(), 9, mtime=0)


if __name__ == "__main__":
    sys.path[:0] = ["/app"]
    import main

    main.settings(os.environ)
    from nutrition_db import PostgresStore

    sys.stdout.buffer.write(pack(PostgresStore()))
