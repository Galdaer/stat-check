"""Extra metrics with a tag filter or a ratio, the built-in blood-pressure
metrics, and readiness choosing between wrist and chest-strap HRV."""

import math
import statistics
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from conftest import load_api_module

api = load_api_module()


def test_tagged_field_metric(monkeypatch):
    calls = []

    def fake_daily_mean(measurement, field, days, offset_days, bucket_tz, tags=None):
        calls.append((measurement, field, tags))
        return [("2026-12-01", 121.456)]

    monkeypatch.setattr(api.db, "daily_mean", fake_daily_mean)
    monkeypatch.setitem(api.METRIC_QUERIES, "bp_sys", {"measurement": "BP", "field": "systolic", "tags": {"posture": "sitting"}})
    points = api.query_daily("bp_sys", "BP", 7)
    assert calls == [("BP", "systolic", {"posture": "sitting"})]
    assert [(p.date, p.value) for p in points] == [("2026-12-01", 121.46)]


def test_ratio_metric_skips_missing_and_zero_days(monkeypatch):
    series = {
        "fat": [("2026-12-01", 10.0), ("2026-12-02", 12.0), ("2026-12-03", 9.0)],
        "muscle": [("2026-12-01", 40.0), ("2026-12-03", 0.0), ("2026-12-04", 41.0)],
    }
    monkeypatch.setattr(api.db, "daily_mean", lambda m, field, *a, **k: series[field])
    monkeypatch.setitem(api.METRIC_QUERIES, "ratio", {"measurement": "Scale", "ratio": ("fat", "muscle")})
    points = api.query_daily("ratio", "Scale", 7)
    assert [(p.date, p.value) for p in points] == [("2026-12-01", 0.25)]


def _patch_readiness_inputs(monkeypatch):
    values = {
        "restingHeartRate": [55, 56, 54, 55, 57, 55],
        "avgOvernightHrv": [40, 42, 41, 39, 43, 44],
        "sleepScore": [80, 78, 82, 79, 81, 80],
        "sleepTimeSeconds": [25000, 26000, 24000, 25500, 26500, 25000],
    }

    def fake_query(metric, measurement, days, offset_days=0):
        return [api.DailyPoint(date=f"2026-12-0{i + 1}", value=v) for i, v in enumerate(values[metric])]

    monkeypatch.setattr(api.data, "query_daily", fake_query)


def _morning(date, ln_rmssd):
    return api.MorningHrvReading(
        date=date, activity_id="1", start_local=f"{date} 07:00", duration_seconds=240, analysed_seconds=180,
        mean_hr=60, pct_beats_corrected=0.0, rmssd_ms=round(2.718281828 ** ln_rmssd, 2), ln_rmssd=ln_rmssd,
    )


def test_readiness_without_chest_strap_reports_wrist(monkeypatch):
    _patch_readiness_inputs(monkeypatch)
    monkeypatch.setattr(api.beats, "collect_morning_hrv", lambda days: [])
    r = api.get_health_readiness()
    assert r.hrv_source == "wrist_overnight"
    assert r.hrv_value == 44 and r.wrist_hrv_value == 44
    assert r.hrv_z_score == r.wrist_hrv_z_score
    assert r.hrv_weight == api.READINESS_WEIGHT_HRV_WRIST


def test_readiness_uses_chest_strap_with_enough_baseline(monkeypatch):
    _patch_readiness_inputs(monkeypatch)
    baseline = [_morning(f"2026-11-2{i}", 4.0 + i * 0.01) for i in range(5)]
    monkeypatch.setattr(api.beats, "collect_morning_hrv", lambda days: baseline + [_morning("2026-12-06", 4.2)])
    r = api.get_health_readiness()
    assert (r.hrv_source, r.hrv_weight) == ("chest_strap_morning", api.READINESS_WEIGHT_HRV_CHEST)
    assert r.hrv_z_score > 2 and r.wrist_hrv_value == 44
    assert r.baseline_point_count == 5


def test_readiness_keeps_wrist_when_chest_baseline_is_short(monkeypatch):
    _patch_readiness_inputs(monkeypatch)
    short = [_morning(f"2026-11-2{i}", 4.0) for i in range(4)] + [_morning("2026-12-06", 4.2)]
    monkeypatch.setattr(api.beats, "collect_morning_hrv", lambda days: short)
    assert api.get_health_readiness().hrv_source == "wrist_overnight"


def _patch_dated_readiness(monkeypatch, last_day_ago):
    """20 days of each metric, ending last_day_ago[metric] days before today."""
    today = datetime.now(ZoneInfo(api.data.LOCAL_TZ)).date()

    def fake_query(metric, measurement, days, offset_days=0):
        end = today - timedelta(days=last_day_ago.get(metric, 0))
        return [api.DailyPoint(date=str(end - timedelta(days=19 - i)), value=50.0 + i % 4) for i in range(20)]

    monkeypatch.setattr(api.data, "query_daily", fake_query)
    monkeypatch.setattr(api.beats, "collect_morning_hrv", lambda days: [])
    return today


def test_readiness_today_is_not_stale(monkeypatch):
    today = _patch_dated_readiness(monkeypatch, {})
    r = api.get_health_readiness()
    assert r.date == str(today)
    assert r.is_stale is False and r.data_quality_note is None


def test_readiness_uses_one_shared_day_and_says_it_is_old(monkeypatch):
    today = _patch_dated_readiness(monkeypatch, {"sleepScore": 10, "sleepTimeSeconds": 10})
    r = api.get_health_readiness()
    assert r.date == str(today - timedelta(days=10))
    assert r.is_stale is True
    assert "sleepScore" in r.data_quality_note and "10 day" in r.data_quality_note
    # Days after the scored day must not leak into its baseline.
    assert r.baseline_point_count == 9


def test_readiness_without_a_shared_day_404s(monkeypatch):
    _patch_dated_readiness(monkeypatch, {"sleepScore": 25, "sleepTimeSeconds": 25})
    with pytest.raises(Exception) as exc_info:
        api.get_health_readiness()
    assert getattr(exc_info.value, "status_code", None) == 404


def _sleep_series(monkeypatch, score, asleep):
    """31 days of each, ending today. score and asleep give a day's value from how long ago it was, or None."""
    today = datetime.now(ZoneInfo(api.data.LOCAL_TZ)).date()
    of = {"restingHeartRate": lambda ago: 55 + ago % 3, "avgOvernightHrv": lambda ago: 40 + ago % 4, "sleepScore": score, "sleepTimeSeconds": asleep}
    monkeypatch.setattr(api.data, "query_daily", lambda m, *a, **k: [
        api.DailyPoint(date=str(today - timedelta(days=ago)), value=float(of[m](ago))) for ago in range(30, -1, -1) if m in of and of[m](ago) is not None])
    monkeypatch.setattr(api.beats, "collect_morning_hrv", lambda days: [])


def test_readiness_without_a_sleep_score_uses_time_asleep(monkeypatch):
    _sleep_series(monkeypatch, lambda ago: None, lambda ago: 18000 if ago == 0 else 25000 + 600 * (ago % 4))
    r = api.get_health_readiness()
    assert (r.sleep_source, r.time_asleep_seconds, r.sleep_score_value, r.sleep_score_z_score) == ("time_asleep", 18000, None, None)
    assert r.sleep_z_score < -5 and r.interpretation == "possible_incomplete_recovery"  # a short night counts in full
    assert r.readiness_z_score == pytest.approx((r.resting_hr_z_score + r.sleep_z_score + 0.5 * r.hrv_z_score) / 2.5, abs=0.002)
    assert api.get_health_readiness_history(days=7).readings[-1].sleep_source == "time_asleep"


def test_a_very_long_night_adds_only_so_much(monkeypatch):
    _sleep_series(monkeypatch, lambda ago: None, lambda ago: 43000 if ago == 0 else 25000 + 600 * (ago % 4))
    assert api.get_health_readiness().sleep_z_score == 1.0


def test_readiness_keeps_the_sleep_score_when_there_is_one(monkeypatch):
    _sleep_series(monkeypatch, lambda ago: 70 + ago % 5, lambda ago: 10 if ago == 0 else 25000)
    r = api.get_health_readiness()
    assert (r.sleep_source, r.sleep_score_value, r.time_asleep_seconds) == ("sleep_score", 70, None) and r.sleep_z_score == r.sleep_score_z_score


def test_a_missing_sleep_score_waits_a_week_before_time_asleep_takes_over(monkeypatch):
    _sleep_series(monkeypatch, lambda ago: 70 + ago % 5 if ago >= 3 else None, lambda ago: 25000 + 600 * (ago % 4))
    r = api.get_health_readiness()
    assert r.sleep_source == "sleep_score" and r.is_stale and "sleepScore" in r.data_quality_note
    _sleep_series(monkeypatch, lambda ago: 70 + ago % 5 if ago >= 7 else None, lambda ago: 25000 + 600 * (ago % 4))
    r = api.get_health_readiness()
    assert r.sleep_source == "time_asleep" and not r.is_stale and r.data_quality_note is None
    assert {d.sleep_source for d in api.get_health_readiness_history(days=20).readings} == {"sleep_score", "time_asleep"}


def test_readiness_with_no_sleep_at_all_404s(monkeypatch):
    _sleep_series(monkeypatch, lambda ago: None, lambda ago: None)
    with pytest.raises(Exception) as e:
        api.get_health_readiness()
    assert getattr(e.value, "status_code", None) == 404


def test_blood_pressure_metrics_are_built_in():
    assert api.METRIC_QUERIES["bp_systolic_standing"] == {
        "measurement": "HeartVitalsManual", "field": "systolic", "tags": {"posture": "standing"}
    }
    assert api.MEASUREMENT_BY_METRIC["bp_pulse_sitting"] == "HeartVitalsManual"


@pytest.mark.parametrize("shift_sd, label", [
    (0.9, "typical"), (-0.9, "typical"), (1.1, "well_recovered"), (-1.1, "possible_incomplete_recovery"),
])
def test_readiness_labels_start_at_one_sd(monkeypatch, shift_sd, label):
    """Every signal shifted by the same number of its own SDs, so the
    composite is that number too."""
    today = datetime.now(ZoneInfo(api.data.LOCAL_TZ)).date()

    def fake_query(metric, measurement, days, offset_days=0):
        history = [50.0 + (1 if i % 2 else -1) for i in range(30)]
        better = -1 if metric == "restingHeartRate" else 1
        if metric == "avgOvernightHrv":  # compared on a log scale
            logs = [math.log(v) for v in history]
            latest = math.exp(statistics.mean(logs) + shift_sd * statistics.stdev(logs))
        else:
            latest = statistics.mean(history) + better * shift_sd * statistics.stdev(history)
        return [api.DailyPoint(date=str(today - timedelta(days=30 - i)), value=v) for i, v in enumerate([*history, latest])]

    monkeypatch.setattr(api.data, "query_daily", fake_query)
    monkeypatch.setattr(api.beats, "collect_morning_hrv", lambda days: [])
    r = api.get_health_readiness()
    assert r.readiness_z_score == pytest.approx(shift_sd, abs=0.002)
    assert r.interpretation == label


def test_readiness_history_matches_each_mornings_own_score(monkeypatch):
    today = datetime.now(ZoneInfo(api.data.LOCAL_TZ)).date()
    value = {str(today - timedelta(days=n)): 50.0 + (n * 7) % 5 for n in range(60)}
    seen = {"until": today}

    def fake_query(metric, measurement, days, offset_days=0):
        return [api.DailyPoint(date=d, value=v) for d, v in sorted(value.items()) if d <= str(seen["until"])]

    monkeypatch.setattr(api.data, "query_daily", fake_query)
    monkeypatch.setattr(api.beats, "collect_morning_hrv", lambda days: [])
    got = {r.date: r.readiness_z_score for r in api.readiness.get_health_readiness_history(days=14).readings}
    assert len(got) == 14 and max(got) == str(today)
    for n in (0, 3, 13):  # what /health-readiness said on that morning
        seen["until"] = today - timedelta(days=n)
        assert got[str(seen["until"])] == api.get_health_readiness().readiness_z_score


def test_readiness_history_skips_days_it_cannot_score(monkeypatch):
    today = _patch_dated_readiness(monkeypatch, {"sleepScore": 2})
    got = [r.date for r in api.readiness.get_health_readiness_history(days=30).readings]
    # 20 days each; sleep stops 2 days ago, and the first shared days have no baseline.
    assert got[-1] == str(today - timedelta(days=2)) and got[0] == str(today - timedelta(days=17))


def test_stress_leaves_out_what_the_watch_could_not_read_and_short_days(monkeypatch):
    tz = ZoneInfo(api.data.LOCAL_TZ)
    now = datetime.now(tz)
    noon = datetime.combine(now.date() - timedelta(days=2), datetime.min.time(), tz)
    # A full day: a quarter of it in each range. The day after has one hour, too little for an average.
    raw = [(noon + timedelta(minutes=3 * i), (25.0, 26.0, 75.0, 76.0)[i // 120]) for i in range(480)]
    raw += [(noon + timedelta(days=1, minutes=3 * i), 40.0) for i in range(20)]
    asked = []
    monkeypatch.setattr(api.db, "series", lambda *a, **k: asked.append(k) or raw)
    got = api.sleep.get_health_stress(days=90)
    assert asked[0]["min_value"] == 0
    assert [d.date for d in got.daily] == [noon.date().isoformat()] and got.daily[0].average == 50.5
    assert got.daily[0].percent == {"rest": 25.0, "low": 25.0, "medium": 25.0, "high": 25.0}
    assert got.now.value == 40.0 and got.points[0].value == 25.0 and len(got.points) == 96 + 4
    monkeypatch.setattr(api.db, "series", lambda *a, **k: [])
    with pytest.raises(Exception) as e:
        api.sleep.get_health_stress(days=90)
    assert getattr(e.value, "status_code", None) == 404


def test_active_minutes_count_a_vigorous_minute_twice(monkeypatch):
    today = datetime.now(ZoneInfo(api.data.LOCAL_TZ)).date()

    def daily(metric, measurement, days, offset_days=0):
        each = {"moderateIntensityMinutes": 10.0, "vigorousIntensityMinutes": 5.0}[metric]
        return [api.data.DailyPoint(date=(today - timedelta(days=i)).isoformat(), value=each) for i in range(9, -1, -1) if i != 7]
    monkeypatch.setattr(api.data, "query_daily", daily)
    got = api.moving.get_health_active_minutes(days=10)
    assert (got.moderate, got.vigorous, got.week, got.advised) == (70, 35, 140, 150)
    # One day without readings still leaves a week its total. Too few days don't make one.
    assert [d.week for d in got.daily] == [None, None, None, None, None, 120, 120, 120, 140]
    monkeypatch.setattr(api.data, "query_daily", lambda *a, **k: [])
    with pytest.raises(Exception) as e:
        api.moving.get_health_active_minutes(days=10)
    assert getattr(e.value, "status_code", None) == 404


def test_heart_rate_through_the_day(monkeypatch):
    tz = ZoneInfo(api.data.LOCAL_TZ)
    start = datetime.combine(datetime.now(tz).date() - timedelta(days=2), datetime.min.time(), tz)
    monkeypatch.setattr(api.db, "series", lambda *a, **k: [(start + timedelta(minutes=5 * i), 60.0 + i) for i in range(6)])
    monkeypatch.setattr(api.data, "query_daily", lambda m, *a, **k: [api.data.DailyPoint(date="2026-12-27", value=48.0 if m.startswith("min") else 130.0)])
    got = api.moving.get_health_heart_rate_day(days=30)
    assert [p.value for p in got.points] == [61.0, 64.0] and [(d.low, d.high) for d in got.daily] == [(48.0, 130.0)]


def test_recovery_is_never_from_a_chest_strap_reading(monkeypatch):
    end = datetime(2026, 12, 27, 18, tzinfo=ZoneInfo("UTC"))
    workout = api.records.Workout(date="2026-12-27", start=end.isoformat(), kind="running", activity_id="5")
    monkeypatch.setattr(api.beats, "get_health_workouts", lambda **k: api.records.WorkoutsResponse(days=365, workouts=[workout]))
    monkeypatch.setattr(api.db, "tag_value_exists", lambda *a: True)
    monkeypatch.setattr(api.db, "latest_tag_value", lambda *a: "9")
    asked = []
    monkeypatch.setattr(api.db, "series", lambda *a, tag=None, **k: asked.append(tag[1]) or [(end, 160.0), (end + timedelta(seconds=60), 130.0)])
    assert api.get_health_heart_rate_recovery(activity_id=None).hr_drop == 30 and asked == ["5"]
    monkeypatch.setattr(api.db, "tag_value_exists", lambda *a: False)
    with pytest.raises(Exception) as e:
        api.get_health_heart_rate_recovery(activity_id=None)
    assert getattr(e.value, "status_code", None) == 404


def test_the_food_log_answers_for_alcohol_and_caffeine(monkeypatch):
    today = datetime.now(ZoneInfo(api.data.LOCAL_TZ)).date()
    day = lambda i: (today - timedelta(days=i)).isoformat()  # noqa: E731
    drank = {i: 28.0 if i % 2 else 0.0 for i in range(1, 25)}
    stored = {"alcohol_g": [(day(i), v) for i, v in drank.items()], "caffeine_mg": [],
              "status": [(day(1), 0.0), (day(2), 1.0), (day(30), 1.0)], "value": [(day(2), 1.0), (day(30), 1.0)]}
    monkeypatch.setattr(api.db, "distinct_tag_values", lambda *a, **k: ["Alcohol"])
    monkeypatch.setattr(api.db, "daily_mean", lambda measurement, field, *a: stored[field])
    monkeypatch.setattr(api.data, "query_daily", lambda *a, **k: [api.data.DailyPoint(date=day(i), value=50.0 - (15.0 if drank.get(i + 1) else 0.0) + i % 3) for i in range(24, -1, -1)])
    got = api.get_health_lifestyle_effects(days=90, lag_days=1, outcome_metric="avgOvernightHrv").behaviors
    assert [(b.behavior, b.from_food_log, b.yes_days, b.no_days) for b in got] == [("Alcohol", True, 14, 11)], "a yes in either place is a yes"
    assert got[0].outcomes[0].direction == "lower_after_yes" and round(got[0].mean_amount_on_yes_days, 1) == 1.9


def test_body_battery_history_keeps_the_last_reading_of_each_quarter_hour(monkeypatch):
    start = datetime(2026, 12, 1, 12, 0, tzinfo=ZoneInfo("UTC"))
    raw = [(start + timedelta(minutes=3 * i), 50.0 + i) for i in range(10)]  # 12:00 to 12:27
    monkeypatch.setattr(api.db, "series", lambda *a, **k: raw)
    got = api.sleep.get_health_body_battery_history(hours=24).points
    assert [p.value for p in got] == [54.0, 59.0]
    monkeypatch.setattr(api.db, "series", lambda *a, **k: [])
    with pytest.raises(Exception) as e:
        api.sleep.get_health_body_battery_history(hours=24)
    assert getattr(e.value, "status_code", None) == 404
