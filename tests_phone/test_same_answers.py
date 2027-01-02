"""A phone's answers are a server's answers.

The phone version swaps compiled libraries for small stand-ins and PostgreSQL for SQLite. Both are asked the same
things on the same made-up data. Needs PostgreSQL: POSTGRES_HOST, POSTGRES_PORT, POSTGRES_USER, POSTGRES_PASSWORD."""

import json
import math
import os
import subprocess
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest

HERE = Path(__file__).parent
PG = {"host": os.environ.get("POSTGRES_HOST", "127.0.0.1"), "port": os.environ.get("POSTGRES_PORT", "5432"),
      "user": os.environ.get("POSTGRES_USER", "postgres"), "password": os.environ.get("POSTGRES_PASSWORD", "test")}
WHEN = {"generated_at", "loaded_at", "last", "sent", "created_at", "updated_at", "fired_at", "at", "logged_at", "saved_at", "time"}


def run(which, to, *more, script="asking.py", **env):
    clean = {k: v for k, v in os.environ.items() if not k.startswith(("NUTRITION_", "HEALTH_", "INFLUX", "POSTGRES_", "DATABASE_"))}
    done = subprocess.run([sys.executable, str(HERE / script), which, str(to), *more], env={**clean, **env}, capture_output=True, text=True, timeout=600)
    assert to.exists(), done.stderr[-3000:]
    return json.loads(to.read_text())


@pytest.fixture(scope="module")
def both(tmp_path_factory):
    import psycopg

    now = {"DEMO_NOW": datetime.now(timezone.utc).isoformat()}  # or the made-up watch moves on between the two
    at, name = tmp_path_factory.mktemp("both"), f"phone_test_{uuid.uuid4().hex[:8]}"
    with psycopg.connect(**PG, dbname="postgres", autocommit=True) as conn:
        for end in ("", "_food"):
            conn.execute(f"CREATE DATABASE {name}{end}")
        try:
            server = run("server", at / "server.json", **now, POSTGRES_DATABASE=name, NUTRITION_DB_NAME=name + "_food",
                         **{f"POSTGRES_{k.upper()}": v for k, v in PG.items()}, **{f"NUTRITION_DB_{k.upper()}": v for k, v in PG.items()})
        finally:
            for end in ("", "_food"):
                conn.execute(f"DROP DATABASE IF EXISTS {name}{end} WITH (FORCE)")
    return server, run("phone", at / "phone.json", str(at / "phone"), **now)


def differences(a, b, where=""):
    if where.endswith(".connections.connections"):  # a phone offers only what it can use a key for
        ours, all_of_them = sorted(([x["id"] for x in side] for side in (a, b)), key=len)
        return [] if set(ours) <= set(all_of_them) else [f"{where}: {ours} not in {all_of_them}"]
    if isinstance(a, dict) and isinstance(b, dict) and a.keys() == b.keys():
        return [d for k in a if k not in WHEN for d in differences(a[k], b[k], f"{where}.{k}")]
    if where.endswith((".week.points", ".stress.points", ".pulse.points")):  # the last seven days, so the oldest can leave between the two
        when = lambda x: x.get("at") or x["date"]  # a moment, or one value for each day
        both = {when(x) for x in a} & {when(x) for x in b}
        assert len(both) >= max(len(a), len(b)) - 1
        a, b = ([x for x in side if when(x) in both] for side in (a, b))
    if isinstance(a, list) and isinstance(b, list) and len(a) == len(b):
        return [d for i, (x, y) in enumerate(zip(a, b)) for d in differences(x, y, f"{where}[{i}]")]
    if type(a) in (int, float) and type(b) in (int, float):
        # A day's calories go on by the clock.
        return [] if math.isclose(a, b, rel_tol=1e-6, abs_tol=5 if ".days[" in where and where.endswith("kcal") else 2e-3) else [f"{where}: {a} != {b}"]
    return [] if a == b else [f"{where}: {str(a)[:200]!r} != {str(b)[:200]!r}"]


def test_every_answer_is_the_same(both):
    server, phone = both
    assert [a["asked"] for a in server] == [a["asked"] for a in phone]
    found = {a["asked"]: d for a, b in zip(server, phone) if (d := differences(a, b))}
    assert not found, json.dumps(found, indent=1)[:6000]


def test_they_were_really_answered(both):
    """Two versions that both fail would agree as well."""
    refused = [a["asked"] for a in both[1] if a["status"] >= 400 and a["status"] != 409]
    needs_words = {"GET restaurant", "GET foods", "GET shopping/prices"}
    assert all(asked in needs_words or any(x in asked for x in ("metric=no", "period=5", "q=o", '"ml": 0', '"key": "x"', '"code": "x"', '"tired": 7', "nope", '["x"]', "2000", "nothing-here", "devices", "recipe/12345", "9000", '"name": " "', "An old page", "nobody has this", "from-link", "DELETE recipe/", '"fridge": 40', '"fridge": -1', '"fridge": 1,', "-99999", '"amount": 0', '"amount": 5,'))
               for asked in refused), refused
    assert [a["status"] for a in both[1]].count(500) == 0
    recipes = [a["status"] for a in both[1] if a["asked"].startswith(("POST recipe", "PUT recipe", "DELETE recipe"))]
    assert recipes == [200, 200, 422, 200, 400, 200, 200, 404, 422, 200, 404, 400]
    turned_away = [a["status"] for a in both[1] if a["asked"].startswith("POST phone-health")]
    assert turned_away == [409, 200, 200, 422]
    assert "Not Found" not in json.dumps([a["got"] for a in both[1] if a["status"] < 400]), "a page asked for a part that isn't there"
    assert [a["won"] for a in both[1]] == [a["won"] for a in both[0]]
