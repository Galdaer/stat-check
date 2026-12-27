"""install/compose.yml, with nothing filled in: it makes its own passwords, keeps
them, and the made-up data comes and goes without touching what is real. Needs Docker."""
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
    run = subprocess.run(["docker", "compose", "-p", NAME, "-f", str(HERE / "compose.yml"), "-f", "-", *args], input="""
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
