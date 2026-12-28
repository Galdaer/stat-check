"""A copy of everything, put back again, and deleting it, against a real PostgreSQL."""
import csv
import io
import json
import os
import zipfile

import pytest

if not os.environ.get("APP_DB_HOST"):
    pytest.skip("no PostgreSQL given", allow_module_level=True)

import psycopg

import backup
import kept
from test_login import NAME, PASSWORD, api, app, ready  # noqa: F401  (fixtures)
from test_settings_pages import food, mark, post  # noqa: F401

DB = "stat_check_backup_test"
WATCH = """CREATE TABLE "Sleep Summary" (time timestamptz NOT NULL, "Device" text NOT NULL DEFAULT '', "sleepScore" bigint, note text, hrv double precision, ok boolean);
CREATE UNIQUE INDEX "Sleep Summary_series_key" ON "Sleep Summary" (time, "Device");
COMMENT ON TABLE "Sleep Summary" IS 'tags:Device';
INSERT INTO "Sleep Summary" VALUES ('2026-01-02 03:04:05.678901+00', 'w', 81, E'a "b",\\nc', 41.123456789012345, true), ('2026-01-03+00', '', NULL, '', NULL, false);
CREATE TABLE "HealthAnnotations" (time timestamptz NOT NULL, text text, end_date text);
INSERT INTO "HealthAnnotations" VALUES ('2026-01-02+00', 'cold', NULL);
CREATE TABLE theirs (x integer); INSERT INTO theirs VALUES (7)"""
MEALS = """INSERT INTO foods (id, description, source, nutrients) VALUES (5, 'Rice, "white"', 'fdc', '{"1008": 130.5}'), (9, 'Beans', 'custom', '{}');
INSERT INTO recipes (name, servings) VALUES ('Rice and beans', 2);
INSERT INTO recipe_ingredients (recipe_id, food_id, grams, position) VALUES (1, 5, 100, 1);
INSERT INTO batches (recipe_id, cooked_on, portions) VALUES (1, '2026-01-02', 2);
INSERT INTO intake_log (eaten_on, meal, food_id, grams) VALUES ('2026-01-02', 'lunch', 5, 150.25);
INSERT INTO intake_log (eaten_on, meal, batch_id, portions, note) VALUES ('2026-01-02', 'dinner', 1, 1, '');
INSERT INTO butler_messages (sender, text) VALUES ('me', 'hi'); INSERT INTO butler_messages (sender, text, reply_to) VALUES ('claude', 'ok', 1);
INSERT INTO restaurant_logos VALUES ('x', '\\x0001ff', 'y', now());
INSERT INTO saved_keys (name, sealed) VALUES ('usda', 'sealed-thing');
SELECT nextval('book_seq'), nextval('custom_food_seq'), nextval('custom_food_seq')"""


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("STAT_CHECK_DATA", str(tmp_path))
    where = {"host": os.environ["APP_DB_HOST"], "port": os.environ.get("APP_DB_PORT", "5432"), "user": os.environ["APP_DB_USER"],
             "password": os.environ["APP_DB_PASSWORD"], "dbname": "postgres", "autocommit": True}
    from nutrition_db import SCHEMA
    with psycopg.connect(**where) as conn:
        conn.execute(f"DROP DATABASE IF EXISTS {DB} WITH (FORCE)")
        conn.execute(f"CREATE DATABASE {DB}")
    env = {"DATABASE_BACKEND": "postgres", "HEALTH_METRICS_TZ": "Europe/Berlin", "POSTGRES_HOST": where["host"], "POSTGRES_PORT": where["port"],
           "POSTGRES_USER": where["user"], "POSTGRES_PASSWORD": where["password"], "POSTGRES_DATABASE": DB}
    with backup._connect(env) as conn:
        for part in (SCHEMA, WATCH, MEALS):
            conn.execute(part)
    yield env
    with psycopg.connect(**where) as conn:
        conn.execute(f"DROP DATABASE IF EXISTS {DB} WITH (FORCE)")


def test_the_tables_can_be_made_by_several_at_once(env):
    """A first request can come in while a backup is loaded."""
    import threading
    from nutrition_db import ONE_AT_A_TIME, SCHEMA

    where, gate, wrong = {**env, "POSTGRES_DATABASE": DB + "_new"}, threading.Barrier(4), []
    with backup._connect(env) as conn:
        conn.autocommit = True
        conn.execute(f"DROP DATABASE IF EXISTS {DB}_new WITH (FORCE)")
        conn.execute(f"CREATE DATABASE {DB}_new")

    def make():
        try:
            with backup._connect(where) as conn:
                gate.wait(30)
                conn.execute(ONE_AT_A_TIME)
                conn.execute(SCHEMA)
        except Exception as e:  # noqa: BLE001
            wrong.append(e)
    threads = [threading.Thread(target=make) for _ in range(4)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    with backup._connect(env) as conn:
        conn.autocommit = True
        conn.execute(f"DROP DATABASE {DB}_new WITH (FORCE)")
    assert wrong == []


def everything(env):
    with backup._connect(env) as conn:
        out = {n: conn.execute(f'SELECT * FROM "{n}" ORDER BY 1').fetchall() for n, _ in backup._tables(conn)}
        return out, backup._sequences(conn), {n: (backup._columns(conn, n), t) for n, t in backup._tables(conn)}


def saved(env):
    f = io.BytesIO()
    backup.save(env, f)
    return f


def one(env, query):
    with backup._connect(env) as conn:
        return conn.execute(query).fetchone()[0]


def ask(env, file=None, **what):
    if file is not None:
        (kept.folder() / backup.WAITING).write_bytes(file.getvalue())
    kept.change(**what)
    backup.finish(env)
    return kept.read()["data_said"]


def test_everything_comes_back_the_same_on_another_computer(env):
    before, file = everything(env), saved(env)
    with backup._connect(env) as conn:  # a new install, already used a little
        conn.execute("""DROP TABLE "Sleep Summary", "HealthAnnotations"; TRUNCATE foods, recipes, recipe_ingredients, batches, intake_log, barcodes,
                        butler_messages, restaurant_logos RESTART IDENTITY; INSERT INTO foods (id, description, source) VALUES (77, 'Other', 'custom');
                        CREATE TABLE "Newer" (time timestamptz NOT NULL); COMMENT ON TABLE "Newer" IS 'tags:'""")
    env["HEALTH_METRICS_TZ"] = "UTC"
    assert ask(env, file, restore=True) == {"done": f"Your data from {json.loads(zipfile.ZipFile(file).read('stat-check.json'))['saved'][:10]} is back."}
    assert everything(env) == before
    assert env["HEALTH_METRICS_TZ"] == kept.read()["timezone"] == "Europe/Berlin"
    assert not kept.read()["restore"] and not (kept.folder() / backup.WAITING).exists()
    # and both kinds of table can be written to as before
    with backup._connect(env) as conn:
        assert conn.execute("INSERT INTO intake_log (eaten_on, food_id, grams) VALUES ('2026-01-04', 9, 1) RETURNING id").fetchone()[0] == 3
        conn.execute("""INSERT INTO "Sleep Summary" (time, "Device", "sleepScore") VALUES ('2026-01-02 03:04:05.678901+00', 'w', 1)
                        ON CONFLICT (time, "Device") DO UPDATE SET "sleepScore" = EXCLUDED."sleepScore" """)
    assert one(env, "SELECT x FROM theirs") == 7  # not this program's, so left alone


def test_no_way_in_is_in_the_file_and_it_opens_in_a_spreadsheet(env):
    z = zipfile.ZipFile(saved(env))
    everything_in_it = b"".join(z.read(n) for n in z.namelist())
    assert b"sealed-thing" not in everything_in_it and b"saved_keys" not in everything_in_it and b"theirs" not in everything_in_it
    rows = list(csv.DictReader(io.StringIO(z.read("food-diary.csv").decode())))
    assert [(r["day"], r["meal"], r["what"], r["grams"]) for r in rows] == [("2026-01-02", "lunch", 'Rice, "white"', "150.25"), ("2026-01-02", "dinner", "Rice and beans", "")]


def altered(file, change=None, files=None):
    old, new = zipfile.ZipFile(file), io.BytesIO()
    told = json.loads(old.read("stat-check.json"))
    if change:
        change(told)
    with zipfile.ZipFile(new, "w") as z:
        for n in old.namelist():
            z.writestr(n, json.dumps(told) if n == "stat-check.json" else (files or {}).get(n, old.read(n)))
    return new


def table(told, name):
    return next(t for t in told["tables"] if t["name"] == name)


BAD = {
    "the account": lambda t: table(t, "foods").update(name="accounts"),
    "the keys": lambda t: table(t, "Sleep Summary").update(name="saved_keys"),
    "a type that runs something": lambda t: table(t, "Sleep Summary")["columns"][2].__setitem__(1, "bigint DEFAULT pg_sleep(9)"),
    "a system table": lambda t: table(t, "Sleep Summary").update(name="pg_authid"),
    "a missing file": lambda t: table(t, "foods").update(file="../../etc/passwd"),
    "a newer one": lambda t: t.update(format=2),
    "a table this one hasn't got": lambda t: table(t, "Sleep Summary").update(name="later", tags=None),
    "no tables": lambda t: t.pop("tables"),
    "tags that aren't there": lambda t: table(t, "Sleep Summary").update(tags=["x"]),
}


@pytest.mark.parametrize("what", BAD)
def test_a_file_that_was_meddled_with_is_refused(env, what):
    with pytest.raises(backup.Bad):
        backup.check(altered(saved(env), BAD[what]))


def test_anything_else_is_refused_too(env):
    whole = saved(env).getvalue()
    for data in (b"", b"PK", b"hello", whole[:len(whole) // 2], whole[:300] + b"\0\0\0\0" + whole[304:]):
        with pytest.raises(backup.Bad):
            backup.check(io.BytesIO(data))


def test_if_it_fails_half_way_what_was_here_is_still_here(env):
    before, file = everything(env), saved(env)
    rows = "id,description,data_type,brand,nutrients,portions,source,fetched_at\n1,x,,,not json,[],fdc,2026-01-01\n"
    said = ask(env, altered(file, files={"tables/foods.csv": rows}), restore=True)
    assert "nothing was changed" in said["problem"] and everything(env) == before
    # a column this version doesn't know
    newer = altered(file, lambda t: table(t, "foods")["columns"].append(["later", "text"]))
    assert "newer" in ask(env, newer, restore=True)["problem"] and everything(env) == before


def test_deleting_everything_leaves_only_what_isnt_theirs(env):
    assert ask(env, delete=True) == {"done": "Everything was deleted."}
    left, _, _ = everything(env)
    assert not any(rows for name, rows in left.items() if name != "food_settings") and one(env, "SELECT count(*) FROM saved_keys") == 0
    assert one(env, "SELECT x FROM theirs") == 7
    backup.finish(env)  # once


def test_the_collector_is_stopped_first_and_starts_over_afterwards(env, tmp_path, monkeypatch):
    garmin = tmp_path / "garmin"
    garmin.mkdir()
    (garmin / "signed-in").write_text("before")
    (garmin / "status.json").write_text(json.dumps({"state": "collecting", "at": __import__("time").time()}))
    env["GARMIN_FOLDER"], order, load = str(garmin), [], backup.load

    def pause(_):
        order.append(("waited", (garmin / "signed-in").exists()))
        (garmin / "status.json").write_text('{"state": "waiting"}')
    monkeypatch.setattr(backup.time, "sleep", pause)
    monkeypatch.setattr(backup, "load", lambda *a: order.append(("loaded", None)) or load(*a))
    ask(env, saved(env), restore=True)
    assert order == [("waited", False), ("loaded", None)]
    assert (garmin / "signed-in").read_text() not in ("", "before")


def test_a_database_that_isnt_up_yet_is_tried_again(env):
    kept.change(restore=True)
    with pytest.raises(SystemExit):
        backup.finish({**env, "POSTGRES_PORT": "1"})
    assert kept.read()["restore"]


# the pages -----------------------------------------------------------------------
@pytest.fixture
def browser(ready, api, food, env, monkeypatch):  # noqa: F811
    import accounts
    monkeypatch.setattr(api.login, "throttle", accounts.Throttle())
    for k, v in {**env, "NUTRITION_DB_HOST": env["POSTGRES_HOST"], "NUTRITION_DB_PORT": env["POSTGRES_PORT"], "NUTRITION_DB_NAME": DB}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(kept, "restart", lambda: None)
    assert ready.post("/settings/sign-in", data={"name": NAME, "password": PASSWORD}).status_code == 303
    return ready


def upload(browser, data, password=PASSWORD, **more):
    return browser.post("/settings/data/restore", data={"mark": mark(browser), "password": password, **more}, files={"file": ("x.zip", data)})


def test_saving_and_putting_back_from_the_page(browser, env):
    r = post(browser, "/settings/data")
    assert r.headers["content-disposition"].endswith('.zip"') and "no-store" in r.headers["cache-control"] and backup.check(io.BytesIO(r.content))
    assert "Last saved" in browser.get("/settings/data").text and len(list(kept.folder().iterdir())) == 1
    assert "isn&#x27;t your password" in upload(browser, r.content, password="wrong").text and not kept.read().get("restore")
    assert "isn&#x27;t a Stat Check backup" in upload(browser, b"hello").text and not kept.read().get("restore")
    done = upload(browser, r.content)
    assert "Starting again" in done.text and kept.read()["restore"]
    backup.finish(env)
    assert "is back." in browser.get("/settings/data").text


def test_a_locked_backup_from_a_phone_needs_its_password(browser, env):
    pytest.importorskip("cryptography")
    import locked

    box = io.BytesIO()
    locked.lock(io.BytesIO(saved(env).getvalue()), box, "the file's own", rounds=100_000)
    assert "Type its password too" in upload(browser, box.getvalue()).text and not kept.read().get("restore")
    assert "doesn&#x27;t open the file" in upload(browser, box.getvalue(), file_password="another").text and not kept.read().get("restore")
    assert not [f for f in kept.folder().iterdir() if "restore" in f.name]
    assert "Starting again" in upload(browser, box.getvalue(), file_password="the file's own").text and kept.read()["restore"]
    backup.finish(env)
    assert "is back." in browser.get("/settings/data").text


def test_deleting_needs_the_word_and_the_password(browser):
    for form in ({"word": "DELETE", "password": "no"}, {"word": "yes", "password": PASSWORD}, {}):
        assert post(browser, "/settings/delete", **form).status_code == 422 and not kept.read().get("delete")
    assert "Starting again" in post(browser, "/settings/delete", word="delete", password=PASSWORD).text and kept.read()["delete"]


def test_a_stranger_can_neither_save_nor_send_a_file(browser):
    good = mark(browser)
    assert browser.post("/settings/data/restore", data={"mark": "x", "password": PASSWORD}, files={"file": ("x.zip", b"")}).status_code == 403
    browser.cookies.clear()
    for r in (browser.post("/settings/data", data={"mark": good}), browser.post("/settings/data/restore", files={"file": ("x.zip", b"x" * 99)}),
              browser.post("/settings/delete", data={"mark": good, "word": "DELETE", "password": PASSWORD})):
        assert r.status_code == 401
    assert kept.read() == {}


def test_too_big_or_somewhere_it_doesnt_work(browser, monkeypatch):
    assert browser.post("/settings/data/restore", content=b"x", headers={"content-length": str(3 * 2**30)}).status_code == 413
    monkeypatch.setenv("NUTRITION_DB_NAME", "another")
    assert "databases of your own" in browser.get("/settings/data").text
    assert post(browser, "/settings/data").status_code == 422 and post(browser, "/settings/delete", word="DELETE", password=PASSWORD).status_code == 422
