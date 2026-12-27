"""The Sleep Regularity Index, on nights where the answer is known."""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from conftest import load_api_module

api = load_api_module()
TZ = ZoneInfo("America/New_York")


@pytest.fixture(autouse=True)
def local(monkeypatch):
    monkeypatch.setattr(api.data, "LOCAL_TZ", "America/New_York")


def night(n, hour=23, hours=8.0, start=datetime(2026, 12, 1)):
    at = (start + timedelta(days=n, hours=hour)).replace(tzinfo=TZ)
    return at, at + timedelta(hours=hours)


def index(nights, awake=()):
    return api.sleep._regularity_index(list(nights), list(awake))


def test_the_same_every_night_is_100():
    assert index(night(n) for n in range(7)) == 100


def test_two_hours_later_every_other_night():
    # Two hours at each end differ: 4 of 24 hours, so 200 * 20/24 - 100.
    assert index(night(n, 23 + 2 * (n % 2)) for n in range(7)) == pytest.approx(66.7)


def test_waking_in_the_night_counts():
    # An hour awake on every other night: 1 of 24 hours differs.
    awake = [(night(n)[0] + timedelta(hours=3), night(n)[0] + timedelta(hours=4)) for n in range(0, 7, 2)]
    assert index((night(n) for n in range(7)), awake) == pytest.approx(91.7)


def test_a_night_not_worn_is_left_out():
    assert index(night(n) for n in range(9) if n != 4) == 100
    assert index(night(n) for n in range(0, 14, 2)) is None  # none in a row
    assert index(night(n) for n in range(5)) is None  # only four pairs


def test_a_clock_change_isnt_irregular():
    assert index(night(n, start=datetime(2026, 10, 28)) for n in range(8)) == 100


@pytest.mark.parametrize("shift, label", [(0, "more_regular"), (1.5, "typical"), (3, "less_regular")])
def test_labels_come_from_the_study(monkeypatch, shift, label):
    monkeypatch.setattr(api.sleep, "_detect_sleep_sessions", lambda days: [night(n, 23 + shift * (n % 2)) for n in range(10)])
    monkeypatch.setattr(api.db, "series", lambda *a, **k: [])
    assert api.get_health_sleep_regularity(days=30).interpretation == label
