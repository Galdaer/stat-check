"""Weight and what else a scale measures, from whichever source has it."""

import pytest

from conftest import load_api_module

api = load_api_module()
data = api.data
LB = 453.59237


@pytest.fixture
def kept(monkeypatch):
    """What each source has: {(measurement, field, device or None): {day: value}}."""
    has: dict = {}

    def daily_mean(m, field, days, offset, tz, tags=None):
        assert tz == ("UTC" if m == "FitDaysStats" else data.LOCAL_TZ)
        out: dict = {}
        for (measurement, name, device), rows in has.items():
            if (measurement, name) == (m, field) and (not tags or tags["Device"] == device):
                out.update(rows)
        return sorted(out.items())

    monkeypatch.setattr(data.db, "daily_mean", daily_mean)
    monkeypatch.setattr(data.db, "series", lambda m, field, limit=None, **_: [1] if has.get((m, field, None)) else [])
    return has


def test_the_scale_comes_first_and_a_connected_device_fills_in(kept):
    kept["FitDaysStats", "weight_lb", None] = {"2026-12-01": 150.0}
    kept["BodyComposition", "weight", "health-connect"] = {"2026-12-01": 155 * LB, "2026-12-02": 151 * LB}
    kept["BodyComposition", "weight", "Garmin"] = {"2026-12-03": 190 * LB}
    assert [(p.date, p.value) for p in api.query_daily("weight_lb", "WeighIns", 7)] == [("2026-12-01", 150), ("2026-12-02", 151)]


def test_a_scale_with_nothing_this_week_still_keeps_the_watch_out(kept, monkeypatch):
    kept["BodyComposition", "weight", "Garmin"] = {"2026-12-03": 190 * LB}
    assert data.body_daily("weight_lb", 7) == [("2026-12-03", pytest.approx(190))]
    monkeypatch.setattr(data.db, "series", lambda *a, **k: [1])
    assert data.body_daily("weight_lb", 7) == []


def test_typed_weights_count_and_are_averaged_with_the_same_day(kept):
    kept["WeighIns", "weight_lb", None] = {"2026-12-01": 152.0, "2026-12-04": 149.0}
    kept["FitDaysStats", "weight_lb", None] = {"2026-12-01": 150.0}
    assert data.body_daily("weight_lb", 7) == [("2026-12-01", 151), ("2026-12-04", 149)]


def test_the_rest_of_the_body(kept):
    kept["BodyComposition", "muscleMass", "Garmin"] = {"2026-12-01": 100 * LB}
    kept["FitDaysStats", "skeletal_muscle_pct", None] = {"2026-12-01": 44.0}
    assert data.body_daily("muscle_mass_lb", 7) == [("2026-12-01", pytest.approx(100))]
    assert data.body_daily("skeletal_muscle_pct", 7) == [("2026-12-01", 44)] and data.body_daily("bmi", 7) == []


def test_gaps_are_normal_and_someone_elses_metric_of_that_name_wins(kept, monkeypatch):
    assert data.MEASUREMENT_BY_METRIC["weight_lb"] == "WeighIns" and data.EXPECTED_CADENCE_DAYS["WeighIns"] is None
    monkeypatch.setitem(data.METRIC_QUERIES, "weight_lb", {"measurement": "Mine", "field": "kilos"})
    kept["Mine", "kilos", None] = {"2026-12-01": 70.0}
    monkeypatch.setattr(data.db, "daily_mean", lambda m, f, *a: [("2026-12-01", 70.0)] if (m, f) == ("Mine", "kilos") else [])
    assert [p.value for p in api.query_daily("weight_lb", "Mine", 7)] == [70]
