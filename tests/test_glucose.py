"""Time in range: whose range, and when there is enough to say."""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api"))

from statcheck import glucose as g  # noqa: E402


def ask(monkeypatch, rows, **given):
    monkeypatch.setattr(g.db, "select_rows", lambda *a, **k: [{"time_ns": int(t.timestamp()) * 10**9, "mg_dl": v} for t, v in rows])
    return g.get_health_glucose(**{"days": 1, "low": 70, "high": 180, **given})


NOW = datetime.now(timezone.utc)


def every(minutes, values):
    return [(NOW - timedelta(minutes=minutes * (i + 1)), float(v)) for i, v in enumerate(values)]


def test_their_own_range_changes_the_answer(monkeypatch):
    rows = every(15, [60, 100, 150, 200] * 24)
    got = ask(monkeypatch, rows)
    assert got.enough and (got.below_pct, got.in_range_pct, got.above_pct, got.in_tight_range_pct) == (25.0, 50.0, 25.0, 25.0)
    mine = ask(monkeypatch, rows, low=55, high=140)
    assert (mine.below_pct, mine.in_range_pct, mine.above_pct) == (0.0, 50.0, 50.0) and (mine.low, mine.high) == (55, 140)


def test_too_little_says_so_and_gives_no_share(monkeypatch):
    got = ask(monkeypatch, every(15, [100] * 40))
    assert not got.enough and got.in_range_pct is None and got.mean is None and len(got.points) and got.covered_pct < 45


def test_a_sensor_that_sends_more_often_does_not_count_more(monkeypatch):
    start = int(NOW.timestamp()) // 900 * 900 - 86400
    often = [(datetime.fromtimestamp(start + 900 * i + 60 * j, timezone.utc), 200.0) for i in range(48) for j in range(15)]
    seldom = [(datetime.fromtimestamp(start + 900 * i, timezone.utc), 100.0) for i in range(48, 96)]
    assert ask(monkeypatch, often + seldom).in_range_pct == 50.0


def test_nothing_and_nonsense(monkeypatch):
    for given in ({}, {"low": 180, "high": 70}):
        with pytest.raises(Exception):
            ask(monkeypatch, [], **given)
