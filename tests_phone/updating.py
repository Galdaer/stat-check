"""Today's code on a phone's folder as an older version left it. In a process of its own, like asking.py.

    python updating.py phone <answers.json> <folder>
    DIE_AT=<n>   stop dead at the nth change to the tables, as when a phone's battery runs out
"""

import json
import os
import re
import sqlite3
import sys
from pathlib import Path

if at := int(os.environ.get("DIE_AT", 0)):
    class Dies(sqlite3.Connection):
        left = at

        def execute(self, sql, *more):
            if re.match(r"\s*(CREATE|ALTER|DROP)", sql):
                Dies.left -= 1
                if Dies.left < 0:
                    Path(sys.argv[2]).write_text('"stopped"')
                    os._exit(1)
            return super().execute(sql, *more)

    real = sqlite3.connect
    sqlite3.connect = lambda *a, **k: real(*a, **{**k, "factory": Dies})

from rows import rows  # noqa: E402
from version import OUT, ROOT, go  # noqa: E402

folder = Path(sys.argv[3]) / "stat-check"
kept = rows(folder)  # before anything is asked
pages = re.findall(r'@app\.get\("/api/([^"{]*)"\)', (ROOT / "server/app_api.py").read_text())
answers = {p: go("GET", p)[0] for p in pages}
new = {"water": go("POST", "water", {"key": "key-after-01", "ml": 250})[0], "shopping": go("POST", "shopping", {"name": "Milk", "amount": "1"})[0],
       "recipe": go("POST", "recipe", {"name": "Toast", "servings": 1, "ingredients": "1 slice bread", "steps": "Toast it."})[0]}
Path(OUT).write_text(json.dumps({"rows": kept, "pages": answers, "new": new}))
os._exit(0)
