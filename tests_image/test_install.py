"""install/compose.yml, with nothing filled in: it makes its own passwords, keeps
them, and the made-up data comes and goes without touching what is real. Needs Docker."""
import json
import os
import subprocess
import time
import uuid
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parents[1] / "install"
NAME = "stat-check-test-" + uuid.uuid4().hex[:8]


def compose(*args, ok=True):
    # No port of this computer's is used: everything is asked from inside.
    run = subprocess.run(["docker", "compose", "-p", NAME, "-f", str(HERE / "compose.yml"), "-f", str(HERE / "build.yml"), "-f", "-", *args], input="""
services:
  first-start: {image: %s}
  stat-check: {image: %s, ports: !reset [], environment: {RESTAURANT_CHARTS: "off"}}
""" % (NAME, NAME), capture_output=True, text=True, env=os.environ)
    assert run.returncode == 0 or not ok, run.stderr[-2000:]
    return run.stdout.strip()


def inside(code):
    return compose("exec", "-T", "stat-check", "python", "-c", code)


def wait():
    until = time.monotonic() + 90
    while subprocess.run(["docker", "exec", f"{NAME}-stat-check-1", "python", "main.py", "check"], capture_output=True).returncode:
        assert time.monotonic() < until, compose("logs", "--tail", "60", ok=False)
        time.sleep(1)


def garmin(code):
    return compose("exec", "-T", "garmin", "python", "-c", code)


def garmin_says(state):
    until = time.monotonic() + 90
    while state not in garmin("import pathlib; p = pathlib.Path('/garmin/status.json'); print(p.read_text() if p.exists() else '')"):
        assert time.monotonic() < until, compose("logs", "--tail", "30", "garmin", ok=False)
        time.sleep(1)


def databases():
    return compose("exec", "-T", "database", "psql", "-U", "stat_check", "-d", "stat_check", "-Atc", "SELECT datname FROM pg_database").split()


def nights():
    """How many nights of sleep the analysis can see. With none, it answers 404."""
    return int(inside("""
import json, urllib.error, urllib.request
try:
    print(json.load(urllib.request.urlopen('http://127.0.0.1:8011/health-metric?metric=sleepScore&days=30'))['point_count'])
except urllib.error.HTTPError as e:
    assert e.code == 404, (e.code, e.read())
    print(0)"""))


@pytest.fixture(scope="module", autouse=True)
def installed():
    try:
        compose("up", "-d", "--build")
        wait()
        yield
    finally:
        compose("down", "-v", ok=False)
        subprocess.run(["docker", "rmi", NAME], capture_output=True)


def test_the_file_alone_downloads_the_published_version(tmp_path):
    (tmp_path / "compose.yml").write_bytes((HERE / "compose.yml").read_bytes())
    for version, wanted in ({}, "latest"), ({"STAT_CHECK_VERSION": "0.6.0"}, "0.6.0"):
        run = subprocess.run(["docker", "compose", "config", "--format", "json"], cwd=tmp_path, capture_output=True, text=True,
                             env={**{k: v for k, v in os.environ.items() if k != "STAT_CHECK_VERSION"}, **version})
        services = json.loads(run.stdout)["services"]
        assert not any("build" in s for s in services.values())
        assert {services[s]["image"] for s in ("first-start", "stat-check")} == {f"ghcr.io/galdaer/stat-check-api:{wanted}"}


def test_nobody_else_can_read_the_key(installed):
    assert inside("import os; print(oct(os.stat('/data/secret_key').st_mode & 0o777))") == "0o600"


def test_the_passwords_stay_the_same_when_it_is_made_again(installed):
    read = "print(open('/data/secret_key').read(), open('/db/password').read())"
    before = inside(read)
    compose("up", "-d", "--force-recreate")
    wait()
    assert inside(read) == before and len(set(before.split())) == 2


def test_made_up_data_is_apart_and_goes_away(installed):
    assert "stat_check_demo" not in databases()
    for on in (True, False):
        inside(f"import kept; kept.change(demo={on})")
        compose("restart", "stat-check")
        wait()
        assert ("stat_check_demo" in databases()) is on
        assert (nights() > 20) is on
        if on:
            eaten = compose("exec", "-T", "database", "psql", "-U", "stat_check", "-d", "stat_check_demo", "-Atc",
                            'SELECT (SELECT count(*) FROM intake_log), (SELECT count(*) FROM "NutritionDaily")').split("|")
            assert int(eaten[0]) > 300 and int(eaten[1]) > 70


def test_the_collector_waits_for_a_sign_in_and_notices_one_that_is_no_good(installed):
    garmin_says("waiting")
    # As the settings page leaves it, but with nothing in it that Garmin could be asked with.
    inside("import pathlib; g = pathlib.Path('/garmin'); (g / 'garmin_tokens.json').write_text('{}'); (g / 'signed-in').write_text('x')")
    garmin_says("refused")
    inside("import pathlib; (pathlib.Path('/garmin') / 'signed-in').unlink()")
    garmin_says("waiting")


def test_what_the_collector_writes_is_what_the_analysis_reads(installed):
    """Through garmin-grafana's own database code, in its own container."""
    garmin("""
import datetime, os, sys
sys.path.insert(0, "/app/garmin_grafana")
import postgres_backend as p
made = next(v for v in vars(p).values() if isinstance(v, type) and hasattr(v, "write_points"))
to = made(os.environ["POSTGRES_HOST"], 5432, os.environ["POSTGRES_USER"], open(os.environ["POSTGRES_PASSWORD_FILE"]).read().strip(), os.environ["POSTGRES_DATABASE"])
now = datetime.datetime.now(datetime.timezone.utc).replace(hour=5, minute=0, second=0, microsecond=0)
to.write_points([{"measurement": "SleepSummary", "time": (now - datetime.timedelta(days=n)).isoformat(), "tags": {"Device": "Test"},
                  "fields": {"sleepScore": 70 + n, "sleepTimeSeconds": 25000}} for n in range(1, 26)])
""")
    assert nights() > 20


def rows(table):
    there = compose("exec", "-T", "database", "psql", "-U", "stat_check", "-d", "stat_check", "-Atc", f"SELECT to_regclass('\"{table}\"') IS NOT NULL")
    return int(compose("exec", "-T", "database", "psql", "-U", "stat_check", "-d", "stat_check", "-Atc", f'SELECT count(*) FROM "{table}"')) if there == "t" else 0


def asked_and_restarted(change):
    inside(f"import kept; kept.change({change})")
    compose("restart", "stat-check")
    wait()
    return inside("import kept; print(kept.read()['data_said'])")


def test_a_copy_brings_everything_back_after_it_is_deleted(installed):
    compose("exec", "-T", "database", "psql", "-U", "stat_check", "-d", "stat_check", "-c",
            "INSERT INTO foods (id, description, source) VALUES (1, 'Rice', 'custom'); INSERT INTO intake_log (eaten_on, food_id, grams) VALUES (current_date, 1, 100)")
    inside("""
import os, main, backup
main.settings(os.environ)
with open('/data/mine.zip', 'wb') as f:
    backup.save(os.environ, f)""")
    slept = nights()
    assert slept > 20 and "deleted" in asked_and_restarted("delete=True")
    assert (nights(), rows("intake_log"), rows("SleepSummary")) == (0, 0, 0)
    inside("import os; os.replace('/data/mine.zip', '/data/restore.zip')")
    assert "is back" in asked_and_restarted("restore=True")
    assert (nights(), rows("intake_log")) == (slept, 1)
    assert "restore.zip" not in inside("import os; print(os.listdir('/data'))")
