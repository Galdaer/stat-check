"""The program that looks after garmin-grafana's collector, with a stand-in for the collector."""
import json
import sys
import threading
import time
from datetime import date, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import collector as c  # noqa: E402

# Says what it was asked for, then does what the "do" file says.
FAKE = """
import os, pathlib, time
f = pathlib.Path(os.environ["TOKEN_DIR"])
with open(f / "asked", "a") as a:
    a.write(" ".join([os.environ.get("MANUAL_START_DATE", "-"), os.environ.get("MANUAL_END_DATE", "-"), os.environ.get("USER_TIMEZONE", "-")]) + "\\n")
do = (f / "do").read_text()
for day in do.split()[1:]:
    print(f"Success : Fetched all available health metrics for date {day} (skipped any if unavailable)", flush=True)
if do.startswith("refuse"):
    print("Session is expired or login information not present/incorrect.", flush=True)
    raise SystemExit(1)
if do.startswith("fail"):
    raise SystemExit(1)
if do.startswith("stay"):
    time.sleep(60)
"""


@pytest.fixture
def at(tmp_path):
    (tmp_path / "fake.py").write_text(FAKE)
    made = c.Collector(tmp_path, [sys.executable, str(tmp_path / "fake.py")], look=.05, again=.2)
    yield made
    made.stop()


def sign_in(at, who="a", do="done", zone=""):
    for name, words in (("garmin_tokens.json", "{}"), ("timezone", zone), ("do", do), ("signed-in", who)):
        (at.folder / name).write_text(words)


def asked(at):
    return [line.split() for line in (at.folder / "asked").read_text().splitlines()] if (at.folder / "asked").exists() else []


def state(at):
    return json.loads((at.folder / "status.json").read_text())["state"]


def test_it_waits_until_someone_signs_in(at):
    at.once()
    (at.folder / "garmin_tokens.json").write_text("{}")  # not marked as finished yet
    at.once()
    assert state(at) == "waiting" and asked(at) == []


def test_ninety_days_first_and_then_it_keeps_up(at):
    sign_in(at, do="done 2026-01-02 2026-01-01", zone="Europe/Berlin")
    at.once()
    assert asked(at) == [[(date.today() - timedelta(days=90)).isoformat(), date.today().isoformat(), "Europe/Berlin"]]
    assert at.progress() == (True, "2026-01-01")
    at.once()
    assert asked(at)[1] == ["-", "-", "Europe/Berlin"]


def test_history_goes_on_from_where_it_stopped(at):
    day = (date.today() - timedelta(days=30)).isoformat()
    sign_in(at, do=f"fail {day}")
    at.once()
    assert state(at) == "again" and at.progress() == (False, day)
    at.once()
    assert asked(at)[1][1] == day


def test_a_refused_sign_in_waits_for_a_new_one(at):
    sign_in(at, do="refuse")
    t = threading.Thread(target=at.once, daemon=True)
    t.start()
    time.sleep(1)
    assert state(at) == "refused" and t.is_alive() and len(asked(at)) == 1
    sign_in(at, who="b")
    t.join(5)
    assert not t.is_alive()


def test_it_starts_again_when_the_clocks_change(at, monkeypatch):
    sign_in(at, zone="America/New_York")
    at.once()  # the history
    (at.folder / "do").write_text("stay")
    now = [timedelta(hours=-4)]
    monkeypatch.setattr(c, "ahead", lambda zone: now[0])
    t = threading.Thread(target=at.once, daemon=True)
    t.start()
    time.sleep(.6)
    assert t.is_alive() and at.child.poll() is None
    now[0] = timedelta(hours=-5)
    t.join(5)
    assert not t.is_alive() and at.child.poll() is not None
    assert at.progress()[0]  # and the history isn't fetched again


def test_a_time_zone_it_doesnt_know_is_no_trouble():
    assert c.ahead("") is None and c.ahead("Nowhere/Real") is None and c.ahead("../etc/passwd") is None
    assert c.ahead("Etc/GMT+5") == timedelta(hours=-5)


def test_a_new_sign_in_or_none_stops_what_was_running(at):
    sign_in(at, do="stay 2026-01-02")
    for change in (lambda: sign_in(at, who="b", do="stay"), lambda: (at.folder / "signed-in").unlink()):
        t = threading.Thread(target=at.once, daemon=True)
        t.start()
        time.sleep(.6)
        assert at.child.poll() is None
        change()
        t.join(5)
        assert not t.is_alive() and at.child.poll() is not None
    assert at.progress() == (False, None)  # the history of the one before isn't counted
