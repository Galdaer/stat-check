"""Ultrahuman: both ways it lays out a night, and that nothing is guessed."""
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parents[1] / "api")]
import kept  # noqa: E402
import ultrahuman as u  # noqa: E402
import wearables as w  # noqa: E402

TZ, DAY, NOW = ZoneInfo("America/New_York"), date(2026, 3, 10), datetime(2026, 3, 11, 18, tzinfo=timezone.utc)


def at(hour, minute=0, day=10):
    return int(datetime(2026, 3, day, hour, minute, tzinfo=timezone.utc).timestamp())


GRAPH = {"data": [{"start": at(3), "end": at(3, 10), "type": "awake"}, {"start": at(3, 10), "end": at(8), "type": "light_sleep"}, {"start": at(8), "end": at(10), "type": "deep_sleep"}]}
SHARED = [{"type": "hr", "object": {"values": [{"value": 52, "timestamp": at(5)}, {"value": 0, "timestamp": at(6)}, {"value": 121, "timestamp": at(17)}]}},
          {"type": "steps", "object": {"values": [{"value": 60, "timestamp": at(15)}, {"value": 120, "timestamp": at(16)}], "total": 180, "avg": 90}},
          {"type": "avg_sleep_hrv", "object": {"value": 55}}, {"type": "sleep_rhr", "object": {"value": 50}}, {"type": "vo2_max", "object": {"value": 42.5}},
          {"type": "spo2", "object": {"avg": 97.5, "values": []}}, {"type": "glucose", "object": {"title": "Glucose (mg/dL)", "values": [{"value": 82, "timestamp": at(12)}]}}]
# As its published sample has it: the night under "details", its parts apart.
PUBLISHED = [*SHARED, {"type": "sleep", "object": {"score": 70, "is_processing_new_data": False, "details": {"bedtime_start": at(3), "bedtime_end": at(10), "sleep_graph": GRAPH}}},
             {"type": "sleep_score", "object": {"value": 85}}, {"type": "total_sleep", "object": {"value": 24600}}, {"type": "deep_sleep", "object": {"value": 7200}},
             {"type": "light_sleep", "object": {"value": 17400}}, {"type": "rem_sleep", "object": {"value": 0}}, {"type": "temperature_deviation", "object": {"value": -0.2}}]
# As people with a ring describe it: all in one.
SEEN = [*SHARED, {"type": "sleep", "object": {"bedtime_start": at(3), "bedtime_end": at(10), "sleep_graph": GRAPH, "sleep_score": {"score": 85}, "total_sleep": {"minutes": 410, "seconds": 24600},
                                              "deep_sleep": {"minutes": 120}, "light_sleep": {"minutes": 290, "seconds": 17400}, "temperature_deviation": {"celsius": -0.2}}}]


class Answer:
    def __init__(self, body, code):
        self.body, self.status_code = body, code

    def json(self):
        if isinstance(self.body, str):
            raise ValueError
        return self.body


def ring(metrics=(), code=200, body=None):
    def get(url, params, headers, timeout, allow_redirects):
        assert url == u.AT and headers == {"Authorization": "my-key"} and timeout and not allow_redirects
        return Answer({"data": {"metrics": {params["date"]: list(metrics) if params["date"] == "2026-03-10" else []}}, "status": 200} if body is None else body, code)
    return u.Ring("my-key", get, 0)


def one(points, name):
    assert len(points[name]) == 1 and points[name][0][1]["Device"] == "ultrahuman"
    return points[name][0][0] // 10**9, points[name][0][2]


@pytest.mark.parametrize("metrics", [PUBLISHED, SEEN])
def test_a_day_from_either_layout(metrics):
    got = u.collect(ring(metrics), DAY, date(2026, 3, 12), TZ, now=NOW)
    assert one(got, "DailyStats") == (at(4), {"totalSteps": 180, "restingHeartRate": 50, "minHeartRate": 52, "maxHeartRate": 121})
    end, night = one(got, "SleepSummary")
    assert end == at(10) and {k: v for k, v in night.items() if k != "remSleepSeconds"} == {
        "sleepTimeSeconds": 24600, "deepSleepSeconds": 7200, "lightSleepSeconds": 17400, "awakeSleepSeconds": 600, "sleepScore": 85, "restingHeartRate": 50,
        "avgOvernightHrv": 55.0, "averageSpO2Value": 97.5, "avgSkinTempDeviationC": -0.2}
    assert "remSleepSeconds" not in night  # not measured isn't none
    assert [(t // 10**9, f["SleepStageLevel"]) for t, _, f in got["SleepIntraday"]] == [(at(3), 3.0), (at(3, 10), 1.0), (at(8), 0.0), (at(10), 0.0)]
    assert one(got, "VO2_Max")[1] == {"VO2_max_value": 42.5} and one(got, "Glucose")[1] == {"mg_dl": 82.0}
    assert [f["StepsCount"] for _, _, f in got["StepsIntraday"]] == [60, 120]


def test_beside_another_watch_only_the_glucose_is_taken():
    for more in ({"garmin": True}, {"taken": frozenset([DAY])}):
        assert set(u.collect(ring(SEEN), DAY, DAY, TZ, now=NOW, **more)) == {"Glucose"}


def test_a_night_still_being_worked_out_waits():
    under_way = [{"type": "sleep", "object": {**SEEN[-1]["object"], "is_processing_new_data": True}}]
    assert u.collect(ring(under_way), DAY, DAY, TZ, now=NOW) == {}
    assert "SleepSummary" not in u.collect(ring(SEEN), DAY, DAY, TZ, now=datetime.fromtimestamp(at(9), timezone.utc))


def test_glucose_in_another_unit_is_left_out():
    sugar = {"type": "glucose", "object": {"unit": "mmol/L", "values": [{"value": 5, "timestamp": at(12)}]}}
    assert u.collect(ring([sugar]), DAY, DAY, TZ, now=NOW) == {}


def test_a_day_before_the_ring_is_empty():
    shells = [{"type": "hr", "object": {"values": []}}, {"type": "steps", "object": {"values": [], "total": 0}}, {"type": "sleep_rhr", "object": {"value": 0}}, {"type": "sleep", "object": {}}]
    assert u.collect(ring(shells), DAY, DAY, TZ, now=NOW) == {} == u.collect(ring(code=404), DAY, DAY, TZ, now=NOW)


@pytest.mark.parametrize("code, body, said", [(401, {}, "didn't accept that key"), (500, {}, "(500)"), (200, "<html>", "the way it should"), (200, [], "the way it should")])
def test_what_it_says_when_it_fails(code, body, said, caplog):
    with pytest.raises(w.CantConnect, match=said.replace("(", r"\(").replace(")", r"\)")):
        ring(code=code, body=body).day(DAY)
    assert "my-key" not in caplog.text


def test_it_takes_the_one_place_for_another_device(tmp_path, monkeypatch):
    monkeypatch.setattr(kept, "folder", lambda: tmp_path)
    monkeypatch.setattr(u.Ring, "day", lambda self, day: SEEN if day == DAY else [])
    monkeypatch.setattr(w, "garmin_here", lambda: False)
    monkeypatch.setattr(w, "taken", lambda tz, device: frozenset() if device == "ultrahuman" else pytest.fail("the wrong device"))
    stored = []
    monkeypatch.setattr(w, "store", lambda points, tz, device: stored.append((device, points)))
    w.connect("http://192.0.2.4", "sk", "11111111-2222-3333-4444-555555555555")
    w.connect_ring(" my-key\n")
    assert w.saved() == {"brand": "ultrahuman", "key": "my-key", "person": "me"}
    while w.step(date(2026, 3, 11), TZ):
        pass
    assert w.status()[1].startswith("Connected. New data") and {d for d, _ in stored} == {"ultrahuman"} and any("SleepSummary" in p for _, p in stored)
    for bad in ("", "k\u00e9y"):
        with pytest.raises(w.CantConnect):
            w.connect_ring(bad)
    assert w.saved()["key"] == "my-key"
