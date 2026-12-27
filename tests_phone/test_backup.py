"""What someone logged moves between phones and servers, whole, and only the password opens a locked file."""

import base64
import io
import json
import os
import sys
import uuid
import zipfile
from pathlib import Path

import pytest

from test_same_answers import PG, differences, run

ROOT = Path(__file__).resolve().parents[1]


def move(which, at, name, came=None, to=None):
    env = {**({"MOVE_FROM": str(came)} if came else {}), **({"MOVE_TO": str(to)} if to else {})}
    out = at / f"{name}.json"
    if which == "phone":
        return run("phone", out, str(at / name), script="moving.py", **env)
    import psycopg

    db = f"phone_move_{uuid.uuid4().hex[:8]}"
    with psycopg.connect(**PG, dbname="postgres", autocommit=True) as conn:
        conn.execute(f"CREATE DATABASE {db}")
        try:
            return run("server", out, script="moving.py", POSTGRES_DATABASE=db, NUTRITION_DB_NAME=db, **env,
                       **{f"{p}_{k.upper()}": v for k, v in PG.items() for p in ("POSTGRES", "NUTRITION_DB")})
        finally:
            conn.execute(f"DROP DATABASE IF EXISTS {db} WITH (FORCE)")


@pytest.fixture(scope="module")
def moved(tmp_path_factory):
    at = tmp_path_factory.mktemp("moved")
    first = move("phone", at, "first", to=at / "a.zip")
    return at, {"first": first, "a new phone": move("phone", at, "second", came=at / "a.zip"),
                "a server": move("server", at, "server", came=at / "a.zip", to=at / "b.zip"),
                "back on a phone": move("phone", at, "third", came=at / "b.zip")}


@pytest.mark.parametrize("where", ["a new phone", "a server", "back on a phone"])
def test_every_page_is_the_same_after_moving(moved, where):
    first, now = moved[1]["first"], moved[1][where]
    found = {page: d for page in first if (d := differences(first[page], now[page], "." + page))}
    # The install's own state, not what someone logged.
    found = {k: v for k, v in found.items() if k not in ("devices", "phone-health")}
    assert not found, json.dumps(found, indent=1)[:5000]


def test_there_was_something_to_move(moved):
    first = moved[1]["first"]
    assert first["another"] == [200, 200] and "Headache" in json.dumps(first["records"]) and any(first[f"recipe/{n}"][0] == 200 for n in range(1000000000, 1000000012))
    assert not [p for p, a in first.items() if a[0] == 500]


def test_the_apps_own_foods_are_not_in_it(moved):
    names = zipfile.ZipFile(moved[0] / "a.zip").namelist()
    assert "stat-check.json" in names and not any("saved_keys" in n for n in names)


# the lock ----------------------------------------------------------------------------------
@pytest.fixture(scope="module")
def lock():
    pytest.importorskip("cryptography")
    sys.path.insert(0, str(ROOT))
    import locked

    return locked


def shut(lock, data, password="påss word"):
    with pytest.raises(lock.Shut):
        lock.unlock(io.BytesIO(data), io.BytesIO(), password)
    return True


def test_only_the_password_opens_it_and_every_change_shows(lock):
    full, seal = lock.PART, lock.PART + lock.SEAL
    for size in (0, 1, full - 1, full, full + 1, 3 * full):
        plain, box, out = os.urandom(size), io.BytesIO(), io.BytesIO()
        lock.lock(io.BytesIO(plain), box, "påss word", rounds=100_000)
        lock.unlock(io.BytesIO(box.getvalue()), out, "påss word")
        assert out.getvalue() == plain
    data, head = box.getvalue(), lock.HEAD
    assert shut(lock, data, "pass word") and shut(lock, data, "") and shut(lock, b"") and shut(lock, data[:head])
    for at in (10, 12, 20, head + 5, len(data) - 1):  # the rounds, the salt, a part and its seal
        assert shut(lock, data[:at] + bytes([data[at] ^ 1]) + data[at + 1:])
    assert shut(lock, data[:head + 2 * seal]) and shut(lock, data + b"x")
    assert shut(lock, data[:head] + data[head + seal:head + 2 * seal] + data[head:head + seal] + data[head + 2 * seal:])
    assert shut(lock, data[:9] + (2**31).to_bytes(4, "big") + data[13:]), "it must not be kept busy for hours"


def test_the_apps_own_lock_is_the_same_one(lock):
    """Made by the phone app's code. The app's tests open one made by this code."""
    out = io.BytesIO()
    made = base64.b64decode((Path(__file__).parent / "locked-by-the-app.txt").read_text())
    lock.unlock(io.BytesIO(made), out, "påss wörd 1")
    assert out.getvalue().decode() == "Made in the app."


def test_a_server_takes_a_locked_file_with_its_password(lock, moved, tmp_path, monkeypatch):
    monkeypatch.setenv("STAT_CHECK_DATA", str(tmp_path))
    for part in ("food", "api"):
        monkeypatch.syspath_prepend(str(ROOT / part))
    import backup

    box = io.BytesIO()
    with open(moved[0] / "a.zip", "rb") as f:
        lock.lock(f, box, "a good password")
    for given, says in (("", "is locked"), ("a bad password", "doesn't open")):
        with pytest.raises(backup.Bad) as e:
            backup.keep(io.BytesIO(box.getvalue()), given)
        assert says in e.value.said and not list(tmp_path.iterdir())
    assert backup.keep(io.BytesIO(box.getvalue()), "a good password")["tables"]
    assert zipfile.is_zipfile(tmp_path / backup.WAITING)
