"""Only whole nights count: the edge of the window often falls in the middle of one."""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api"))

from statcheck import sleep  # noqa: E402


def nights(monkeypatch, days, edge_in_night):
    """Thirty-five nights of 8 hours, one of them under way `days` days ago."""
    now = datetime.now(timezone.utc)
    first = now - timedelta(days=days) - (edge_in_night if edge_in_night is not None else timedelta(hours=12))
    points = []
    for n in range(-4, days + 1):
        onset = first + timedelta(days=n)
        points += [(onset + timedelta(minutes=20 * i), 1.0) for i in range(25)]
    asked = []

    def series(measurement, field, since, min_value):
        asked.append(since)
        return [(t, v) for t, v in points if now - since < t <= now]
    monkeypatch.setattr(sleep.db, "series", series)
    return sleep._detect_sleep_sessions(days)


def test_half_a_night_at_the_edge_is_left_out(monkeypatch):
    found = nights(monkeypatch, 30, timedelta(hours=3))
    assert len(found) == 30
    assert all(wake - onset == timedelta(hours=8) for onset, wake in found[:-1])


def test_whole_nights_all_count(monkeypatch):
    found = nights(monkeypatch, 30, None)
    assert len(found) == 30
    assert all(wake - onset == timedelta(hours=8) for onset, wake in found)
