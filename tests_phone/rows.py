"""Everything in a phone's two files, as plain rows."""

import sqlite3
from pathlib import Path


def rows(folder: Path) -> dict[str, list[dict]]:
    out = {}
    for file in ("food", "health"):
        db = sqlite3.connect(folder / f"{file}.db")
        db.row_factory = sqlite3.Row
        for (t,) in db.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'").fetchall():
            out[f"{file}.{t}"] = [{k: v.hex() if isinstance(v, bytes) else v for k, v in dict(r).items()} for r in db.execute(f'SELECT * FROM "{t}" ORDER BY rowid')]
        db.close()
    return out
