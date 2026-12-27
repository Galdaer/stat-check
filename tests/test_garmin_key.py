"""Garmin's Personal API: how its form becomes ours, and what happens to the key."""
import base64
import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parents[1] / "api")]
import garmin_key as g  # noqa: E402
import kept  # noqa: E402

NOW, TAG = datetime(2026, 3, 11, 18, tzinfo=timezone.utc), {"Device": "Watch", "Database_Name": "GarminStats"}
DAY = date(2026, 3, 10)


class Answer:
    def __init__(self, body, code=200):
        self.body, self.status_code, self.content = body, code, b"" if body is None else b"x"
        self.text = body if isinstance(body, str) else ""

    def json(self):
        if isinstance(self.body, str):
            raise ValueError
        return self.body

    def iter_content(self, _):
        yield self.body if isinstance(self.body, bytes) else b""


def token(ends):
    return "h." + base64.urlsafe_b64encode(json.dumps({"exp": ends}).encode()).decode().rstrip("=") + ".s"


class Theirs:
    """Garmin, with one day in it."""

    def __init__(self, code=200, key_code=200, **more):
        self.gives = token(NOW.timestamp() * 9)  # plain text, as Garmin sends it
        self.code, self.key_code, self.asked, self.tokens, self.ended = code, key_code, [], 0, False
        self.has = {
            "/usersummary-service/usersummary/daily": {"wellnessStartTimeGmt": "2026-03-10T05:00:00.0", "totalSteps": 8000, "activeKilocalories": 400,
                                                       "restingHeartRate": 58, "stressPercentage": 41, "bodyBatteryAtWakeTime": 77, "averageSpo2": None, "displayName": "me"},
            "/hrv-service/hrv/daily/2026-03-10/2026-03-10": {"hrvSummaries": [{"calendarDate": "2026-03-10", "lastNightAvg": 44}]},
            "/sleep-service/sleep/dailySleepSummariesByDate": [{"calendarDate": "2026-03-10", "sleepStartTimestampGMT": "2026-03-10T04:00:00.0",
                                                                "sleepEndTimestampGMT": "2026-03-10T11:30:00.0", "sleepTimeSeconds": 26000, "deepSleepSeconds": 5000,
                                                                "averageRespirationValue": 14, "sleepScores": {"overall": {"value": 81, "qualifierKey": "GOOD"}}}],
            "/wellness-service/wellness/bodyBattery/reports/daily": [{"date": "2026-03-10", "bodyBatteryValuesArray": [[1773118800000, 30], [1773142200000, 77], [1773144000000, None]],
                                                                      "bodyBatteryValueDescriptorDTOList": [{"bodyBatteryValueDescriptorIndex": 0, "bodyBatteryValueDescriptorKey": "timestamp"},
                                                                                                            {"bodyBatteryValueDescriptorIndex": 1, "bodyBatteryValueDescriptorKey": "bodyBatteryLevel"}]}],
            "/metrics-service/metrics/maxmet/daily/2026-03-10/2026-03-10": [{"generic": {"calendarDate": "2026-03-10", "vo2MaxPreciseValue": 41}, "cycling": None}],
            "/fitnessage-service/fitnessage/v2/2026-03-10": [{"chronologicalAge": 40, "fitnessAge": 35.5}],
            "/weight-service/weight/all/2026-03-10/2026-03-10": [{"timestampGMT": 1773144000000, "weight": 70000, "bmi": 22.5}],
            "/activitylist-service/activities/search/activities": [{"activityId": 123, "startTimeGMT": "2026-03-10 12:00:00", "activityName": "Walk",
                                                                    "activityType": [{"typeKey": "walking"}], "distance": 1500, "averageHR": 95}],
            **more}

    def post(self, url, headers=None, timeout=None, allow_redirects=True):
        assert url == g.AT + g.TOKEN and headers == {"Authorization": "ApiKey my-key"} and timeout and not allow_redirects
        self.tokens += 1
        return Answer(self.gives, self.key_code)

    def get(self, url, params=None, headers=None, timeout=None, allow_redirects=True, stream=False):
        assert url.startswith(g.AT) and headers["Authorization"].startswith("Bearer h.") and timeout and not allow_redirects
        self.asked.append((url[len(g.AT):], params))
        if self.ended:
            self.ended = False
            return Answer("", 401)
        if self.code != 200:
            return Answer("no", self.code)
        found = self.has.get(url[len(g.AT):])
        return Answer(found, 200 if found is not None else 404)


def reach(theirs):
    return g.Garmin("my-key", theirs.get, theirs.post, pause=0)


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(kept, "folder", lambda: tmp_path)
    return tmp_path


def one(points, name):
    assert len(points[name]) == 1
    at, tags, fields = points[name][0]
    return datetime.fromtimestamp(at / 1e9, timezone.utc), tags, fields


def test_a_day_becomes_the_collectors_own_rows():
    got = g.collect(reach(Theirs()), DAY, DAY, TAG, NOW)
    at, tags, day = one(got, "DailyStats")
    assert (at, tags) == (datetime(2026, 3, 10, 5, tzinfo=timezone.utc), TAG)
    assert day == {"activeKilocalories": 400.0, "totalSteps": 8000, "restingHeartRate": 58, "stressPercentage": 41.0, "bodyBatteryAtWakeTime": 77}
    assert type(day["activeKilocalories"]) is type(day["stressPercentage"]) is float and type(day["totalSteps"]) is int
    at, _, night = one(got, "SleepSummary")
    assert at == datetime(2026, 3, 10, 11, 30, tzinfo=timezone.utc)
    assert night == {"sleepTimeSeconds": 26000, "deepSleepSeconds": 5000, "averageRespirationValue": 14.0, "sleepScore": 81, "avgOvernightHrv": 44.0, "restingHeartRate": 58}
    assert one(got, "SleepWindow")[2] == {"seconds": 27000}
    assert [f["BodyBatteryLevel"] for _, _, f in got["BodyBatteryIntraday"]] == [30, 77]
    assert one(got, "VO2_Max")[0] == datetime(2026, 3, 10, tzinfo=timezone.utc) and one(got, "VO2_Max")[2] == {"VO2_max_value": 41.0}
    assert one(got, "FitnessAge")[2] == {"chronologicalAge": 40.0, "fitnessAge": 35.5}
    assert one(got, "BodyComposition")[2] == {"weight": 70000.0, "bmi": 22.5}
    _, tags, walk = one(got, "ActivitySummary")
    assert tags["ActivityID"] == "123" and tags["ActivitySelector"] == "20260310T120000UTC-walking" and walk["averageHR"] == 95.0


def test_the_day_under_way_and_days_with_nothing():
    assert g.collect(reach(Theirs()), DAY, DAY, TAG, datetime(2026, 3, 10, 3, tzinfo=timezone.utc)).keys() <= {"VO2_Max", "FitnessAge"}
    empty = Theirs()
    empty.has = {}
    assert g.collect(reach(empty), DAY, DAY, TAG, NOW) == {}


@pytest.mark.parametrize("given", ["2026-03-10T11:30:00.0", "2026-03-10T11:30:00Z", "2026-03-10 11:30:00", 1773142200000, "1773142200000"])
def test_every_way_garmin_may_write_a_time(given):
    assert g._time(given) == datetime(2026, 3, 10, 11, 30, tzinfo=timezone.utc)


def test_one_token_is_used_until_it_ends():
    theirs = Theirs()
    garmin = reach(theirs)
    g.collect(garmin, DAY, DAY, TAG, NOW)
    assert theirs.tokens == 1
    theirs.ended = True
    assert garmin.ask("/fitnessage-service/fitnessage/v2/2026-03-10") and theirs.tokens == 2


@pytest.mark.parametrize("code", [400, 401, 403])
def test_a_key_garmin_refuses_changes_nothing(home, code):
    with pytest.raises(g.CantConnect, match="didn't accept that key"):
        g.connect("my-key", reach(Theirs(key_code=code)))
    assert not g.saved() and g.status() == (False, "Not connected.")


@pytest.mark.parametrize("gives", ["", "<html>", '{"access_token": "x"}', "a.b.c"])
def test_an_answer_that_is_not_a_token_is_not_taken_for_one(home, gives):
    theirs = Theirs()
    theirs.gives = gives
    with pytest.raises(g.CantConnect, match="the way it should"):
        g.connect("my-key", reach(theirs))
    assert not g.saved()


@pytest.mark.parametrize("key", ["", "  ", "k\u00e9y", "x" * 4001])
def test_what_cannot_be_a_key(home, key):
    with pytest.raises(g.CantConnect):
        g.connect(key, reach(Theirs()))


def test_history_goes_back_then_it_keeps_up(home, monkeypatch):
    stored, today = [], date(2026, 3, 11)
    monkeypatch.setattr(g, "tags", lambda: TAG)
    monkeypatch.setattr(g, "collect", lambda _, a, b, t: stored.append((a, b)) or {})
    monkeypatch.setattr(g, "store", lambda *_: None)
    theirs = reach(Theirs())
    g.connect("my-key", theirs)
    waits = [g.step(today, theirs) for _ in range(10)]
    days = {a + timedelta(days=i) for a, b in stored for i in range((b - a).days + 1)}
    assert days == {today - timedelta(days=i) for i in range(91)} and waits[-1] == g.EVERY and set(waits[:-1]) == {0.0}
    g.step(today, theirs), g.step(today, theirs)
    assert [(b - a).days for a, b in stored[-2:]] == [g.REVISED, g.AGAIN] and "every 10 minutes" in g.status()[1]
    g.connect("my-key", theirs)  # a new key goes on from there
    assert kept.read()["garmin_key_now"]["finished"]


@pytest.mark.parametrize("theirs, said, wait", [(Theirs(code=429), "slow down", g.SLOWER), (Theirs(code=500), "(500)", g.EVERY),
                                                (Theirs(key_code=401), "Make a new one", g.SLOWER)])
def test_when_garmin_will_not(home, monkeypatch, theirs, said, wait):
    monkeypatch.setattr(g, "tags", lambda: TAG)
    kept.change(garmin_key="my-key", garmin_key_now={"state": "history"})
    assert g.step(date(2026, 3, 11), reach(theirs)) == wait and said in g.status()[1]


def test_disconnecting_during_a_round_stores_nothing(home, monkeypatch):
    monkeypatch.setattr(g, "tags", lambda: TAG)
    monkeypatch.setattr(g, "collect", lambda *_: g.forget() or {})
    monkeypatch.setattr(g, "store", lambda *_: pytest.fail("stored"))
    kept.change(garmin_key="my-key", garmin_key_now={"state": "history"})
    g.step(date(2026, 3, 11), reach(Theirs()))
    assert g.status() == (False, "Not connected.")


def test_a_night_that_grew_has_one_end(monkeypatch):
    import db

    monkeypatch.setenv("HEALTH_METRICS_TZ", "America/Chicago")
    early, late, before = (int(datetime(2026, 3, d, h, tzinfo=timezone.utc).timestamp()) * 10**9 for d, h in ((10, 9), (10, 16), (9, 12)))
    gone = []

    def rows(name, fields, tags, start_ns, end_ns):
        assert tags == TAG
        return [{"time_ns": t} for t in (before, early, late) if start_ns <= t <= end_ns]
    monkeypatch.setattr(db, "select_rows", rows)
    monkeypatch.setattr(db, "delete_point", lambda name, at, tags: gone.append((name, at)))
    monkeypatch.setattr(db, "write_points", lambda *_: None)
    g.store(reach(Theirs()), {"SleepSummary": [(late, TAG, {})], "SleepWindow": [(late, TAG, {})]}, TAG)
    assert gone == [("SleepSummary", early), ("SleepWindow", early)]


def test_the_key_is_never_logged(home, caplog):
    for theirs in (Theirs(code=500), Theirs(key_code=500)):
        with pytest.raises(g.CantConnect):
            reach(theirs).ask("/x")
    assert "my-key" not in caplog.text and "Bearer" not in caplog.text


def test_the_other_parts_can_use_it(monkeypatch):
    import rr_extractor
    import sleep_scores

    theirs = Theirs(**{"/sleep-service/sleep/dailySleep": {"sleepScores": {"overall": {"qualifierKey": "GOOD"}, "remPercentage": {"value": 20, "qualifierKey": "FAIR"}}}})
    monkeypatch.setattr(rr_extractor, "instead", lambda: reach(theirs))
    found = sleep_scores.tidy(sleep_scores.get_garmin_client().get_sleep_data("2026-03-10"))
    assert found["rating"] == "good" and found["parts"][0]["key"] == "rem"
    with pytest.raises(ValueError):
        reach(theirs).download_activity("../../x")


def test_a_file_that_is_not_one():
    theirs = Theirs(**{"/download-service/files/activity/123": b"not a zip"})
    assert g.heart_rates(reach(theirs), "123", {}) == []
