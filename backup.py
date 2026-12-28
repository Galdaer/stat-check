"""Everything someone has here, as one zip of spreadsheet files, and back again.

It is a backup and an export at once. It leaves out the account, its signed-in
devices, saved keys and the Garmin sign-in: they would let whoever finds the
file in, so they are typed again after moving to another computer.

Putting a file back only ever copies rows into tables this program makes
itself, all of them or none. Nothing in the file is run. That, and deleting
everything, happens at the start, before anything else uses the database.
PostgreSQL only, and only when it holds the food records too (install/compose.yml).
"""

from __future__ import annotations

import json
import logging
import os
import re
import secrets
import shutil
import time
import zipfile
import zlib
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, BinaryIO, Iterator, Mapping, MutableMapping, Optional
from zoneinfo import ZoneInfo

import kept
import locked

log = logging.getLogger("stat-check")
FORMAT = 1
LEFT_OUT = {"accounts", "sign_ins", "saved_keys"}
NOTES = "HealthAnnotations"  # db.py's own table, the one without a tags comment
# What the watch data's tables are made of (db.py, garmin-grafana).
TYPES = {"timestamp with time zone", "text", "bigint", "double precision", "boolean"}
MOST = 20 * 2**30  # unpacked
CHUNK = 2**20
WAITING = "restore.zip"
READ_ME = """Your Stat Check data, saved {when}.

food-diary.csv   what you logged, one line for each thing
tables/          everything, one file for each kind of data. Times are UTC.

Every file opens in a spreadsheet program. To put the data back, give Stat
Check this zip as it is, unopened and unchanged, under Settings, Your data.

It holds health information and isn't locked, so keep it somewhere private.
Your password, saved keys and Garmin sign-in are not in it.
"""


class Bad(Exception):
    """This file can't be used. said is written for them."""

    def __init__(self, said: str):
        super().__init__(said)
        self.said = said


NOT_OURS = "That isn't a Stat Check backup, or it is damaged."
LOCKED = "That file is locked. Type its password too."
SHUT = "That password doesn't open the file, or the file is damaged."
NEWER = "That backup was made by a newer Stat Check. Update this one first."


def possible(env: Mapping[str, str]) -> bool:
    ours = (env.get("POSTGRES_HOST") or "postgres", env.get("POSTGRES_PORT") or "5432", env.get("POSTGRES_DATABASE"))
    food = (env.get("NUTRITION_DB_HOST"), env.get("NUTRITION_DB_PORT") or "5432", env.get("NUTRITION_DB_NAME"))
    return (env.get("DATABASE_BACKEND") or "").strip().lower() == "postgres" and ours == food


def _connect(env: Mapping[str, str]) -> Any:
    import psycopg

    return psycopg.connect(host=env.get("POSTGRES_HOST") or "postgres", port=env.get("POSTGRES_PORT") or "5432",
                           user=env.get("POSTGRES_USER") or "garmin", password=env.get("POSTGRES_PASSWORD", ""),
                           dbname=env["POSTGRES_DATABASE"], connect_timeout=10, options="-c timezone=UTC -c datestyle=ISO -c lock_timeout=60s")


def _food_tables() -> list[str]:
    """In the order they are made, so what a row points to is always there first."""
    from nutrition_db import SCHEMA

    return [t for t in re.findall(r"CREATE TABLE IF NOT EXISTS (\w+)", SCHEMA) if t not in LEFT_OUT]


def _tables(conn: Any) -> list[tuple[str, Optional[list[str]]]]:
    """(name, its tags or None for one of the food service's)."""
    there = dict(conn.execute("""SELECT c.relname, coalesce(obj_description(c.oid, 'pg_class'), '') FROM pg_class c
                                 WHERE c.relkind IN ('r', 'p') AND c.relnamespace = current_schema()::regnamespace ORDER BY 1""").fetchall())
    food = _food_tables()
    out: list[tuple[str, Optional[list[str]]]] = [(t, None) for t in food if t in there]
    for name, said in there.items():
        if name not in food and name not in LEFT_OUT and (said.startswith("tags:") or name == NOTES):
            out.append((name, [t for t in said.removeprefix("tags:").split(",") if t]))
    return out


def _columns(conn: Any, table: str) -> list[list[str]]:
    return [list(r) for r in conn.execute("""SELECT column_name, data_type FROM information_schema.columns
        WHERE table_schema = current_schema() AND table_name = %s ORDER BY ordinal_position""", (table,)).fetchall()]


def _sequences(conn: Any) -> dict[str, int]:
    got = conn.execute("SELECT sequencename, last_value FROM pg_sequences WHERE schemaname = current_schema()").fetchall()
    return {n: v for n, v in got if v is not None and not n.startswith(tuple(LEFT_OUT))}


DIARY = """SELECT i.eaten_on AS day, i.meal, coalesce(f.description, r.name) AS what, i.grams, i.portions, i.note
           FROM intake_log i LEFT JOIN foods f ON f.id = i.food_id LEFT JOIN batches b ON b.id = i.batch_id
           LEFT JOIN recipes r ON r.id = b.recipe_id WHERE i.deleted_at IS NULL ORDER BY i.eaten_on, i.id"""


def save(env: Mapping[str, str], to: BinaryIO) -> None:
    from psycopg import sql

    now = datetime.now(ZoneInfo(env.get("HEALTH_METRICS_TZ") or "UTC"))
    with _connect(env) as conn, zipfile.ZipFile(to, "w", zipfile.ZIP_DEFLATED) as z:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")  # all of it from one moment

        def put(name: str, query: Any) -> None:
            with z.open(name, "w", force_zip64=True) as f, conn.cursor().copy(
                    sql.SQL("COPY ({}) TO STDOUT (FORMAT csv, HEADER)").format(query)) as rows:
                for data in rows:
                    f.write(data)
        tables = []
        for i, (name, tags) in enumerate(_tables(conn)):
            file = f"tables/{name if re.fullmatch(r'[A-Za-z0-9_]+', name) else f'table-{i}'}.csv"
            columns = _columns(conn, name)
            put(file, sql.SQL("SELECT {} FROM {}").format(sql.SQL(", ").join(sql.Identifier(c) for c, _ in columns), sql.Identifier(name)))
            tables.append({"name": name, "file": file, "columns": columns, "tags": tags})
        if any(t["name"] == "intake_log" for t in tables):
            put("food-diary.csv", sql.SQL(DIARY))
        z.writestr("read-me.txt", READ_ME.format(when=f"{now:%Y-%m-%d %H:%M}"))
        z.writestr("stat-check.json", json.dumps({"format": FORMAT, "saved": now.isoformat(), "timezone": env.get("HEALTH_METRICS_TZ") or "UTC",
                                                  "tables": tables, "sequences": _sequences(conn)}))


def _name(x: Any) -> bool:
    return isinstance(x, str) and 0 < len(x.encode("utf-8", "replace")) <= 63 and x.isprintable()


def check(file: Any) -> dict:
    """What the file says it holds, once all of it has been read through."""
    try:
        with zipfile.ZipFile(file) as z:
            sizes = {i.filename: i.file_size for i in z.infolist()}
            if sum(sizes.values()) > MOST or sizes.get("stat-check.json", 0) > 5 * CHUNK:
                raise Bad(NOT_OURS)
            told = json.loads(z.read("stat-check.json"))
            if not isinstance(told.get("format"), int):
                raise Bad(NOT_OURS)
            if told["format"] > FORMAT:
                raise Bad(NEWER)
            datetime.fromisoformat(told["saved"])
            food, seen = _food_tables(), set()
            for t in told["tables"]:
                name, columns = t["name"], t["columns"]
                names = [c for c, _ in columns]
                if not _name(name) or name in LEFT_OUT or name in seen or name.startswith("pg_") or t["file"] not in sizes or not names \
                        or not all(map(_name, names)) or len(set(names)) != len(names):
                    raise Bad(NOT_OURS)
                seen.add(name)
                if name in food:
                    continue
                if t["tags"] is None:
                    raise Bad(NEWER)  # a food table this one hasn't got
                if columns[0] != ["time", "timestamp with time zone"] or not set(dict(columns).values()) <= TYPES \
                        or any(dict(columns).get(c) != "text" for c in t["tags"]):
                    raise Bad(NOT_OURS)
            if any(not _name(n) or not isinstance(v, int) for n, v in told["sequences"].items()) or z.testzip():
                raise Bad(NOT_OURS)
            return told
    except (zipfile.BadZipFile, zlib.error, zipfile.LargeZipFile, KeyError, ValueError, TypeError, AttributeError, IndexError, EOFError, RuntimeError,
            NotImplementedError, OSError):
        raise Bad(NOT_OURS) from None


def _empty(conn: Any) -> None:
    from nutrition_db import ONE_AT_A_TIME, SCHEMA
    from psycopg import sql

    conn.execute(ONE_AT_A_TIME)
    conn.execute(SCHEMA)
    for name, tags in _tables(conn):
        if tags is not None:
            conn.execute(sql.SQL("DROP TABLE {}").format(sql.Identifier(name)))
    conn.execute(sql.SQL("TRUNCATE {} RESTART IDENTITY").format(sql.SQL(", ").join(map(sql.Identifier, _food_tables()))))


def load(conn: Any, file: Any) -> dict:
    """In place of everything here. The caller commits."""
    from psycopg import sql

    told = check(file)
    _empty(conn)
    food = _food_tables()
    with zipfile.ZipFile(file) as z:
        for t in sorted(told["tables"], key=lambda t: food.index(t["name"]) if t["name"] in food else len(food)):
            name, columns = sql.Identifier(t["name"]), [c for c, _ in t["columns"]]
            if t["name"] in food:
                if not set(columns) <= {c for c, _ in _columns(conn, t["name"])}:
                    raise Bad(NEWER)
            else:
                conn.execute(sql.SQL("CREATE TABLE {} ({})").format(name, sql.SQL(", ").join(
                    sql.SQL("{} {}").format(sql.Identifier(c), sql.SQL(k + (" NOT NULL" if c == "time" else " NOT NULL DEFAULT ''" if c in t["tags"] else "")))
                    for c, k in t["columns"])))
            with z.open(t["file"]) as f, conn.cursor().copy(sql.SQL("COPY {} ({}) FROM STDIN (FORMAT csv, HEADER MATCH)").format(
                    name, sql.SQL(", ").join(map(sql.Identifier, columns)))) as into:
                while data := f.read(CHUNK):
                    into.write(data)
            if t["name"] not in food and t["name"] != NOTES:  # as db.py and garmin-grafana make them
                conn.execute(sql.SQL("CREATE UNIQUE INDEX {} ON {} ({})").format(
                    sql.Identifier(t["name"] + "_series_key"), name, sql.SQL(", ").join(map(sql.Identifier, ["time", *t["tags"]]))))
                conn.execute(sql.SQL("COMMENT ON TABLE {} IS {}").format(name, sql.Literal("tags:" + ",".join(t["tags"]))))
    for (seq,) in conn.execute("SELECT sequencename FROM pg_sequences WHERE schemaname = current_schema()").fetchall():
        if seq in told["sequences"] and not seq.startswith(tuple(LEFT_OUT)):
            conn.execute("SELECT setval(%s::regclass, %s)", (sql.Identifier(seq).as_string(conn), told["sequences"][seq]))
    return told


# the collector, which writes to the same tables --------------------------------
def _quiet(folder: Path, within: float = 45) -> None:
    """Until it has noticed that nobody is signed in and stopped, if it runs at all."""
    until = time.monotonic() + within
    while time.monotonic() < until:
        try:
            now = json.loads((folder / "status.json").read_text())
        except (OSError, ValueError):
            return
        if now.get("state") == "waiting" or time.time() - (now.get("at") or 0) > 180:
            return
        time.sleep(1)


@contextmanager
def _collector(env: Mapping[str, str], forget: bool) -> Iterator[None]:
    folder = Path(env["GARMIN_FOLDER"]) if env.get("GARMIN_FOLDER") else None
    if folder is None or not (folder / "signed-in").exists():
        if folder and forget:
            _quiet(folder)
        yield
        return
    (folder / "signed-in").unlink()
    _quiet(folder)
    try:
        yield
    finally:
        if not forget:  # a new mark: it fetches the last 90 days again, which fills what the backup misses
            kept.write(folder / "signed-in", secrets.token_hex(8))


# asked for on the settings page, done at the start -------------------------------
def finish(env: MutableMapping[str, str]) -> None:
    now = kept.read()
    what = "delete" if now.get("delete") else "restore" if now.get("restore") else ""
    if not what:
        return
    import psycopg

    file, said = kept.folder() / WAITING, {}
    try:
        conn = _connect(env)
    except psycopg.OperationalError:
        raise SystemExit("The database isn't answering yet. Trying again.") from None
    try:
        with _collector(env, forget=what == "delete"), conn:
            if what == "delete":
                _empty(conn)
                conn.execute("DELETE FROM saved_keys")
                said = {"done": "Everything was deleted."}
            else:
                told = load(conn, file)
                said = {"done": f"Your data from {told['saved'][:10]} is back.", "zone": told.get("timezone")}
    except Bad as e:
        said = {"problem": e.said + " Nothing was changed."}
    except Exception as e:  # noqa: BLE001 - what was here is still here, so carry on with it
        log.warning("%s didn't work: %s", what, type(e).__name__)
        said = {"problem": "That didn't work, so nothing was changed. This server's log has the details." if what == "delete" else
                "That backup couldn't be put back, so nothing was changed. This server's log has the details."}
    zone = {}
    if said.get("zone") and not env.get("STAT_CHECK_TZ_FIXED"):
        try:
            ZoneInfo(said["zone"])
            env["HEALTH_METRICS_TZ"] = said["zone"]
            zone = {"timezone": said["zone"]}
        except (KeyError, ValueError, OSError, TypeError):
            pass
    said.pop("zone", None)
    if "done" in said and what == "delete":
        zone |= {"wearables": None, "wearables_now": None, "garmin_key": None, "garmin_key_now": None, "alerts": None}
    elif "done" in said and now.get("wearables"):  # fetched again, which fills what the backup misses
        zone["wearables_now"] = {"state": "history"}
    if "done" in said and what != "delete" and now.get("garmin_key"):
        zone["garmin_key_now"] = {"state": "history"}
    kept.change(delete=None, restore=None, data_said=said, **zone)
    file.unlink(missing_ok=True)


def tidy() -> None:
    """What an upload that never finished left behind."""
    if not kept.read().get("restore"):
        for left in (kept.folder() / WAITING, kept.folder() / (WAITING + ".new")):
            try:
                left.unlink(missing_ok=True)
            except OSError:
                pass


def keep(source: BinaryIO, password: str = "") -> dict:
    """Checks an uploaded file and keeps it for the next start. One from a phone is locked."""
    new = kept.folder() / (WAITING + ".new")
    try:
        fd = os.open(new, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as f:
            if not locked.is_locked(source):
                shutil.copyfileobj(source, f, CHUNK)
            elif password:
                locked.unlock(source, f, password)
            else:
                raise Bad(LOCKED)
        told = check(new)
        os.replace(new, kept.folder() / WAITING)
        return told
    except locked.Shut:
        raise Bad(SHUT) from None
    except OSError as e:
        log.warning("a backup couldn't be kept: %s", type(e).__name__)
        raise Bad("This server has no room to keep that file, or no data volume.") from None
    finally:
        new.unlink(missing_ok=True)
