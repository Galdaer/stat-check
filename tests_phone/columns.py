"""Tables from before any column was added to them, with a row in each, brought up to date by the phone's driver.

    python columns.py <answers.json> <folder>
"""

import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[1:1] = [str(ROOT / p) for p in ("phone/standins", "phone", "", "server", "food", "api")]
os.environ["FOOD_SQLITE_DIR"] = sys.argv[2]
import psycopg  # noqa: E402
from nutrition_db import SCHEMA  # noqa: E402

_, _, added = psycopg.schema(SCHEMA)
first = re.sub(r"ALTER TABLE \w+ ADD COLUMN IF NOT EXISTS [^;]*;", "", re.sub(r"--[^\n]*", "", SCHEMA))
first = re.sub(r"CREATE (UNIQUE )?INDEX [^;]*;", "", first)  # some are on the new columns
with psycopg.connect(dbname="food") as c:
    c.execute(first)
    was = {}
    c.db.execute("PRAGMA foreign_keys = OFF")
    for t in added:
        has = c.db.execute(f"PRAGMA table_info({t})").fetchall()
        numbered = sum(bool(r[5]) for r in has) == 1  # by SQLite itself
        need = [r for r in has if r[4] is None and (r[3] or r[5]) and not (r[5] and numbered and r[2].lower() == "integer")]
        value = {"jsonb": "{}", "date": "2026-01-01"}
        how = c.db.execute("SELECT sql FROM sqlite_master WHERE name = ?", (t,)).fetchone()[0]
        one_of = dict(re.findall(r"(\w+) IN \('([^']*)'", how))
        one_of |= dict(re.findall(r"(\w+) BETWEEN (\d+)", how))
        names, given = [r[1] for r in need], [one_of.get(r[1], value.get(r[2].lower(), "1")) for r in need]
        if t == "intake_log":  # each is a food or a part of a batch
            names, given = [*names, "batch_id", "portions"], [*given, 1, 1]
        c.db.execute(f"INSERT INTO {t} ({', '.join(names)}) VALUES ({', '.join('?' * len(names))})" if names else f"INSERT INTO {t} DEFAULT VALUES", given)
        was[t] = [r[1] for r in c.db.execute(f"PRAGMA table_info({t})")]
psycopg._ready.clear()
with psycopg.connect(dbname="food") as c:
    c.execute(SCHEMA)
    now = {t: [[r[1] for r in c.db.execute(f"PRAGMA table_info({t})")], c.db.execute(f"SELECT count(*) FROM {t}").fetchone()[0]] for t in added}
Path(sys.argv[1]).write_text(json.dumps({"was": was, "now": now, "added": {t: list(k) for t, k in added.items()}}))
