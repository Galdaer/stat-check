"""PostgreSQL's driver, answered by SQLite, for the food code when it runs on a phone.

Only what food/nutrition_db.py uses. The schema and the queries stay as they are; the few things
SQLite says differently are changed on the way through, once for each query."""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import threading
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Any, Optional

from .types.json import Jsonb

class Error(Exception): pass
class OperationalError(Error): pass
class IntegrityError(Error): pass
class UniqueViolation(IntegrityError): pass

NOW = "strftime('%Y-%m-%dT%H:%M:%f000+00:00', 'now')"

# ---- values in and out

def _stamp(t: datetime) -> str:
    t = t.astimezone(timezone.utc); return t.strftime("%Y-%m-%dT%H:%M:%S.") + f"{t.microsecond:06d}+00:00"
def _put(v: Any) -> Any:
    if isinstance(v, Jsonb): return json.dumps(v.obj, ensure_ascii=False)
    if isinstance(v, bool): return int(v)
    if isinstance(v, datetime): return _stamp(v)
    if isinstance(v, date): return v.isoformat()
    if isinstance(v, Decimal): return float(v)
    if isinstance(v, (list, tuple, set)): return json.dumps(list(v))
    if isinstance(v, str) and "\x00" in v: raise Error("PostgreSQL text fields cannot contain NUL (0x00) bytes")
    return v
for kind, read in {"jsonb": json.loads, "date": lambda b: date.fromisoformat(b.decode()), "timestamptz": lambda b: datetime.fromisoformat(b.decode()),
                   "numeric": float, "double": float, "boolean": lambda b: b == b"1", "bytea": bytes}.items(): sqlite3.register_converter(kind, read)

# ---- SQLite's way of saying it

def _ago(seconds: float) -> str: return _stamp(datetime.now(timezone.utc) - timedelta(seconds=seconds))
def _greatest(*a: Any) -> Any: return max((x for x in a if x is not None), default=None)
@lru_cache(256)
def _pattern(p: str) -> re.Pattern: return re.compile(p.replace(r"\m", r"\b(?=\w)").replace(r"\M", r"\b(?<=\w)"), re.I)

def _common(sql: str) -> str:
    sql = re.sub(r"::\w+", "", sql)
    sql = re.sub(r"now\(\)\s*-\s*make_interval\(secs => %s\)", "ago(%s)", sql)
    sql = re.sub(r"now\(\)\s*-\s*make_interval\(days => %s\)", "ago(86400 * %s)", sql)
    sql = re.sub(r"now\(\)\s*-\s*interval '1 day'", "ago(86400)", sql)
    return sql.replace("((true))", "((claimed_at IS NULL))")

@lru_cache(512)
def _query(sql: str) -> str:
    sql = _common(sql)
    sql = re.sub(r"= ANY\(%s\)", "IN (SELECT value FROM json_each(%s))", sql)
    sql = sql.replace("ILIKE", "LIKE").replace(" ~* ", " REGEXP ").replace("GREATEST(", "greatest_of(").replace("left(md5(", "md5_start((")
    sql = re.sub(r"\bnow\(\)", NOW.replace("%", "%%"), sql)
    m = re.match(r"\s*SELECT DISTINCT ON \((\w+)\) (.*?) FROM (\w+)\s+WHERE (.*?) ORDER BY \1, id DESC\s*$", sql, re.S)
    if m: k, cols, t, where = m.groups(); sql = f"SELECT {cols} FROM {t} WHERE {where} AND id IN (SELECT max(id) FROM {t} WHERE {where} GROUP BY {k}) ORDER BY {k}"
    if re.match(r"\s*WITH note AS \(UPDATE", sql): raise Error("Notes to Claude need a server.")
    return sql.replace("%s", "?").replace("%%", "%")

def schema(text: str) -> tuple[list[str], dict[str, int], dict[str, dict[str, str]]]:
    """The tables with every later column already in them, the sequences, and each table's added columns."""
    text = _common(re.sub(r"--[^\n]*", "", text)); added: dict[str, dict[str, str]] = {}; seqs: dict[str, int] = {}; out = []
    text = re.sub(r"\b(big)?serial PRIMARY KEY", "integer PRIMARY KEY AUTOINCREMENT", text)
    text = text.replace("DEFAULT now()", f"DEFAULT ({NOW})").replace("DEFAULT current_date", "DEFAULT (date('now', 'localtime'))").replace(" DEFAULT nextval('book_seq')", "")
    parts, depth, quoted, start = [], 0, False, 0
    for i, c in enumerate(text):
        if c == "'": quoted = not quoted
        elif not quoted: depth += (c == "(") - (c == ")")
        if c == ";" and not quoted and depth == 0: parts.append(text[start:i].strip()); start = i + 1
    for p in parts:
        if m := re.match(r"ALTER TABLE (\w+) ADD COLUMN IF NOT EXISTS (\w+) (.*)", p, re.S): added.setdefault(m[1], {})[m[2]] = m[3]
        elif m := re.match(r"CREATE SEQUENCE IF NOT EXISTS (\w+)(?: START (\d+))?", p): seqs[m[1]] = int(m[2] or 1)
        elif p.startswith("INSERT INTO food_settings"): out.append(p.replace("ON CONFLICT", "WHERE true ON CONFLICT"))
        elif p: out.append(p)
    done = []
    for p in out:
        m = re.match(r"CREATE TABLE IF NOT EXISTS (\w+) \(", p)
        if m and m[1] in added:
            new = [f"{c} {k}" for c, k in added[m[1]].items() if not re.search(rf"^\s*{c}\s", p, re.M)]
            # SQLite wants table rules last, so the new columns go in front.
            p = p[:m.end()] + "\n    " + "".join(n + ",\n    " for n in new) + p[m.end():].lstrip()
        done.append(p)
    return done, seqs, added

# ---- the driver

_lock = threading.RLock(); _ready: set[str] = set()

class Cursor:
    def __init__(self, conn: "Connection"): self.conn = conn; self.cur = conn.db.cursor(); self.rowcount = -1
    def __enter__(self): return self
    def __exit__(self, *_): self.cur.close()
    def _run(self, call, sql: str, params: Any):
        try: r = call(sql, params) if params is not None else call(sql)
        except sqlite3.IntegrityError as e: raise (UniqueViolation if "UNIQUE" in str(e) else IntegrityError)(str(e)) from None
        except sqlite3.OperationalError as e: raise (OperationalError if "lock" in str(e) else Error)(f"{e} in: {sql[:300]}") from None
        self.rowcount = self.cur.rowcount; return r
    def execute(self, sql: str, params: Any = None) -> "Cursor":
        if "pg_advisory_xact_lock" in sql: return self  # one program on a phone
        if "CREATE SEQUENCE" in sql: self.conn.make(sql); return self
        for name in re.findall(r"nextval\('(\w+)'\)", sql): sql = sql.replace(f"nextval('{name}')", str(self.conn.next(name)), 1)
        if re.match(r"\s*INSERT INTO book \(kind, data\)", sql): sql = sql.replace("(kind, data) VALUES (", f"(id, kind, data) VALUES ({self.conn.next('book_seq')}, ", 1)
        self._run(self.cur.execute, _query(sql), [_put(p) for p in params or ()])
        self.rows = self.cur.fetchall() if self.cur.description else []  # a RETURNING isn't finished until it's read
        self.names = [d[0] for d in self.cur.description or ()]
        if self.cur.description: self.rowcount = len(self.rows)
        return self
    def executemany(self, sql: str, many: Any) -> None: self._run(self.cur.executemany, _query(sql), [[_put(p) for p in ps] for ps in many])
    def _row(self, r: tuple) -> Any: return dict(zip(self.names, r)) if self.conn.dicts else r
    def fetchall(self) -> list: rows, self.rows = self.rows, []; return [self._row(r) for r in rows]
    def fetchone(self) -> Any: return self._row(self.rows.pop(0)) if self.rows else None
    def __iter__(self): return iter(self.fetchall())

class Connection:
    def __init__(self, path: Path, dicts: bool):
        self.dicts, self.path = dicts, path
        self.db = sqlite3.connect(path, timeout=10, detect_types=sqlite3.PARSE_DECLTYPES, check_same_thread=False)
        self.db.execute("PRAGMA foreign_keys = ON"); self.db.execute("PRAGMA journal_mode = WAL"); self.db.execute("PRAGMA synchronous = NORMAL")
        self.db.create_function("ago", 1, _ago); self.db.create_function("greatest_of", -1, _greatest)
        self.db.create_function("regexp", 2, lambda p, s: s is not None and _pattern(p).search(s) is not None, deterministic=True)
        self.db.create_function("md5_start", 2, lambda b, n: hashlib.md5(b).hexdigest()[:n], deterministic=True)
    def make(self, text: str) -> None:
        with _lock:
            if str(self.path) in _ready: return
            tables, seqs, added = schema(text)
            self.db.execute("CREATE TABLE IF NOT EXISTS seqs (name text PRIMARY KEY, n integer NOT NULL)")
            for t in tables:
                if m := re.match(r"CREATE TABLE IF NOT EXISTS (\w+)", t):  # an older copy gets the columns it lacks
                    have = {r[1] for r in self.db.execute(f"PRAGMA table_info({m[1]})")}
                    for c, k in added.get(m[1], {}).items():
                        if have and c not in have: self.db.execute(f"ALTER TABLE {m[1]} ADD COLUMN {c} {re.sub(r'DEFAULT [(]date.*[)]', chr(68) + 'EFAULT ' + repr(date.today().isoformat()), k)}")
                try: self.db.execute(t)
                except sqlite3.Error as e: raise Error(f"{e} in: {t[:400]}") from None
            for n, s in seqs.items(): self.db.execute("INSERT INTO seqs VALUES (?, ?) ON CONFLICT DO NOTHING", (n, s))
            self.db.commit(); _ready.add(str(self.path))
    def next(self, name: str) -> int: return self.db.execute("UPDATE seqs SET n = n + 1 WHERE name = ? RETURNING n - 1", (name,)).fetchall()[0][0]
    def cursor(self, **_: Any) -> Cursor: return Cursor(self)
    def execute(self, sql: str, params: Any = None) -> Cursor: return Cursor(self).execute(sql, params)
    def commit(self) -> None: self.db.commit()
    def rollback(self) -> None: self.db.rollback()
    def close(self) -> None: self.db.close()
    def __enter__(self): return self
    def __exit__(self, kind, *_):
        self.db.rollback() if kind else self.db.commit(); self.db.close()

def _path(name: str) -> Path: return Path(os.environ["FOOD_SQLITE_DIR"]) / f"{name}.db"
def connect(conninfo: str = "", row_factory: Any = None, autocommit: bool = False, dbname: Optional[str] = None, **_: Any) -> Connection:
    name = dbname or (re.search(r"dbname='?(\w+)", conninfo) or [None, "nutrition"])[1]
    return Connection(_path(name), row_factory is not None)
