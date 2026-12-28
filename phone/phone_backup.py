"""A phone's two SQLite files as the same zip backup.py makes on a server, and back again.

So what someone logged moves from a phone to a server, or the other way, as it is. USDA's own
foods stay out unless something points to one, because the app brings them itself."""

from __future__ import annotations

import io
import json
import logging
import os
import re
import sqlite3
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, BinaryIO, Iterable, Iterator, Optional, Union
from zoneinfo import ZoneInfo

import backup
from nutrition_db import SCHEMA
from pack_foods import GENERIC
from psycopg import schema  # the stand-in's own reading of the tables

log = logging.getLogger("stat-check")
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
POINTS = [(table, column) for table, body in re.findall(r"CREATE TABLE IF NOT EXISTS (\w+) \((.*?)\n\);", SCHEMA, re.S)
          for column in re.findall(r"^\s*(\w+)\s+integer.*REFERENCES foods\(id\)", body, re.M)]


def _q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


# PostgreSQL's CSV: an empty cell is nothing, and a quoted empty one is an empty text --------
def _cell(value: Any, kind: str = "") -> str:
    if value is None:
        return ""
    if kind == "boolean":
        return "t" if value else "f"
    if isinstance(value, bytes):
        return "\\x" + value.hex()
    if isinstance(value, (int, float)):
        return repr(value)
    text = str(value)
    return '"' + text.replace('"', '""') + '"' if text == "" or re.search(r'[",\r\n\\]', text) or text != text.strip() else text


CELL = re.compile(r'(?:"((?:[^"]|"")*)"|([^",]*))(,|$)', re.S)


def _rows(lines: Iterable[str]) -> Iterator[list[Optional[str]]]:
    record = ""
    for line in lines:
        record += line
        if record.count('"') % 2:
            continue  # a line break inside a quoted cell
        text, at, row = record.rstrip("\r\n"), 0, []
        record = ""
        while True:
            m = CELL.match(text, at)
            if not m:
                raise ValueError("not CSV")
            row.append(m[1].replace('""', '"') if m[1] is not None else m[2] or None)
            at = m.end()
            if not m[3]:
                break
        yield row
    if record:
        raise ValueError("not CSV")


# out ---------------------------------------------------------------------------------------
def _kinds(health: sqlite3.Connection, table: str, tags: list[str]) -> list[tuple[str, str]]:
    """SQLite's columns take anything, so what is in them says what PostgreSQL should call them."""
    out = []
    for column in [r[1] for r in health.execute(f"PRAGMA table_info({_q(table)})")]:
        found = {k for (k,) in health.execute(f"SELECT DISTINCT typeof({_q(column)}) FROM {_q(table)}")} - {"null"}
        out.append((column, "timestamp with time zone" if column == "time" else
                    "text" if column in tags or "text" in found or not found and table == backup.NOTES else
                    "double precision" if "real" in found or not found else "bigint"))
    return out


def save(food: str, health: str, to: Union[str, BinaryIO], tz: str) -> None:
    now = datetime.now(ZoneInfo(tz))
    for path in (food, health):
        if not os.path.exists(path):  # nothing has been kept in it yet
            sqlite3.connect(path).close()
    f, h = (sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=15) for path in (food, health))
    tables: list[dict] = []
    try:
        for db in (f, h):
            db.execute("BEGIN")
        with zipfile.ZipFile(to, "w", zipfile.ZIP_DEFLATED) as z:
            def put(name: str, columns: list[tuple[str, str]], got: Iterable, tags: Optional[list[str]]) -> None:
                file = f"tables/{name if re.fullmatch(r'[A-Za-z0-9_]+', name) else f'table-{len(tables)}'}.csv"
                with z.open(file, "w") as out:
                    out.write((",".join(_cell(c) for c, _ in columns) + "\n").encode())
                    for r in got:
                        out.write((",".join(_cell(v, k) for v, (_, k) in zip(r, columns)) + "\n").encode())
                tables.append({"name": name, "file": file, "columns": [list(c) for c in columns], "tags": tags})

            for t in backup._food_tables():
                columns = [(r[1], r[2].lower()) for r in f.execute(f"PRAGMA table_info({_q(t)})")]
                if not columns:
                    continue
                which = ""
                if t == "foods":
                    used = " UNION ".join(f"SELECT {c} FROM {o} WHERE {c} IS NOT NULL" for o, c in POINTS)
                    which = f" WHERE source <> 'fdc' OR data_type NOT IN {GENERIC} OR id IN ({used})"
                put(t, columns, f.execute(f"SELECT {', '.join(_q(c) for c, _ in columns)} FROM {_q(t)}{which} ORDER BY rowid"), None)
            there = [r[0] for r in h.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY 1")]
            tagged = dict(h.execute("SELECT m, tags FROM _tags")) if "_tags" in there else {}
            for t in there:
                if t == "_tags":
                    continue
                tags = [x for x in tagged.get(t, "").split(",") if x]
                columns = _kinds(h, t, tags)
                put(t, columns, (((EPOCH + timedelta(microseconds=r[0])).isoformat(), *r[1:]) for r in
                                 h.execute(f"SELECT {', '.join(_q(c) for c, _ in columns)} FROM {_q(t)} ORDER BY time")), tags)
            first = {n: int(at or 1) for n, at in re.findall(r"CREATE SEQUENCE IF NOT EXISTS (\w+)(?: START (\d+))?", SCHEMA)}
            last = {n: v - 1 for n, v in f.execute("SELECT name, n FROM seqs") if v > first.get(n, 1)}
            last |= {f"{t}_id_seq": v for t, v in f.execute("SELECT name, seq FROM sqlite_sequence") if t not in backup.LEFT_OUT}
            z.writestr("read-me.txt", backup.READ_ME.format(when=f"{now:%Y-%m-%d %H:%M}").replace("food-diary.csv   what you logged, one line for each thing\n", ""))
            z.writestr("stat-check.json", json.dumps({"format": backup.FORMAT, "saved": now.isoformat(), "timezone": tz, "tables": tables, "sequences": last}))
    finally:
        f.close()
        h.close()


# and back ----------------------------------------------------------------------------------
def _food_value(v: Optional[str], kind: str) -> Any:
    if v is None:
        return None
    if kind == "boolean":
        return int(v == "t")
    if kind == "bytea":
        return bytes.fromhex(v[2:])
    if kind == "timestamptz":
        return datetime.fromisoformat(v).astimezone(timezone.utc).isoformat(timespec="microseconds")
    if kind in ("numeric", "double", "double precision"):
        return float(v)
    if kind == "jsonb":
        return json.dumps(json.loads(v), ensure_ascii=False)
    return int(v) if kind in ("integer", "bigint", "smallint") else v


def _health_value(v: Optional[str], kind: str) -> Any:
    if v is None:
        return None
    if kind.startswith("timestamp"):
        return (datetime.fromisoformat(v) - EPOCH) // timedelta(microseconds=1)
    return int(v) if kind == "bigint" else float(v) if kind == "double precision" else int(v == "t") if kind == "boolean" else v


def _fill(f: sqlite3.Connection, h: sqlite3.Connection, file: Any, told: dict) -> None:
    made, sequences, _ = schema(SCHEMA)
    order = backup._food_tables()
    f.execute("CREATE TABLE seqs (name text PRIMARY KEY, n integer NOT NULL)")
    for statement in made:
        f.execute(statement)
    f.executemany("INSERT INTO seqs VALUES (?, ?)", [(n, told["sequences"].get(n, at - 1) + 1) for n, at in sequences.items()])
    h.execute("CREATE TABLE _tags (m TEXT PRIMARY KEY, tags TEXT)")
    with zipfile.ZipFile(file) as z:
        for t in sorted(told["tables"], key=lambda t: order.index(t["name"]) if t["name"] in order else len(order)):
            name, columns = t["name"], [c for c, _ in t["columns"]]
            with z.open(t["file"]) as raw, io.TextIOWrapper(raw, "utf-8", newline="") as lines:
                got = _rows(lines)
                if next(got) != columns:
                    raise backup.Bad(backup.NOT_OURS)
                into = f"INSERT INTO {_q(name)} ({', '.join(map(_q, columns))}) VALUES ({', '.join('?' * len(columns))})"
                if name in order:
                    kinds = {r[1]: r[2].lower() for r in f.execute(f"PRAGMA table_info({_q(name)})")}
                    if not set(columns) <= set(kinds):
                        raise backup.Bad(backup.NEWER)
                    f.execute(f"DELETE FROM {_q(name)}")
                    f.executemany(into, ([_food_value(v, kinds[c]) for v, c in zip(r, columns, strict=True)] for r in got))
                    continue
                kinds, tags = dict(t["columns"]), t["tags"]
                h.execute(f"CREATE TABLE {_q(name)} (" + ", ".join(
                    _q(c) + (" INTEGER NOT NULL" if c == "time" else " TEXT NOT NULL DEFAULT ''" if c in tags else "") for c in columns) + ")")
                h.executemany(into, ([_health_value(v, kinds[c]) for v, c in zip(r, columns, strict=True)] for r in got))
                if name != backup.NOTES:
                    h.execute(f"CREATE UNIQUE INDEX {_q(name + '_key')} ON {_q(name)} ({', '.join(map(_q, ['time', *tags]))})")
                    h.execute("INSERT INTO _tags VALUES (?, ?)", (name, ",".join(tags)))
    for n, v in told["sequences"].items():
        if (t := n.removesuffix("_id_seq")) != n and t in order:
            f.execute("DELETE FROM sqlite_sequence WHERE name = ?", (t,))
            f.execute("INSERT INTO sqlite_sequence VALUES (?, ?)", (t, v))
    if f.execute("PRAGMA foreign_key_check").fetchall():
        raise backup.Bad(backup.NOT_OURS)


def load(file: Any, food: str, health: str) -> dict:
    """In place of what is there, once all of it is in. Before anything has them open. Doing it again is harmless,
    so the caller keeps the file until this returns."""
    told, new = backup.check(file), (food + ".new", health + ".new")
    try:
        for path in new:
            Path(path).unlink(missing_ok=True)
        f, h = (sqlite3.connect(path, isolation_level=None) for path in new)
        try:
            for db in (f, h):
                db.execute("BEGIN")
            _fill(f, h, file, told)
            for db in (f, h):
                db.execute("COMMIT")
        finally:
            f.close()
            h.close()
        for made, old in zip(new, (food, health)):
            for end in ("-wal", "-shm"):
                Path(old + end).unlink(missing_ok=True)
            os.replace(made, old)
        return told
    except backup.Bad:
        raise
    except (sqlite3.Error, ValueError, KeyError, TypeError, StopIteration, zipfile.BadZipFile) as e:
        log.warning("a backup didn't load: %s", type(e).__name__)
        raise backup.Bad(backup.NOT_OURS) from None
    finally:
        for path in new:
            Path(path).unlink(missing_ok=True)
