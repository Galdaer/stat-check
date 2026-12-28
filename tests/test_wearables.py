"""Open Wearables: how its form becomes ours, and that a watch here already is never averaged with another."""
import json
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parents[1] / "api")]
import kept  # noqa: E402
import wearables as w  # noqa: E402

TZ, NOW = ZoneInfo("America/Chicago"), datetime(2026, 3, 11, 18, tzinfo=timezone.utc)
FIRST, LAST = date(2026, 3, 8), date(2026, 3, 12)
ME = "11111111-2222-3333-4444-555555555555"
WHO = {"to": "http://192.0.2.4:8000", "key": "sk-test", "person": ME}


def point(kind, at, value, provider="oura", offset="-05:00", **more):
    return {"type": kind, "timestamp": at, "zone_offset": offset, "value": value, "source": {"provider": provider}, **more}


def night(start, end, hours, **more):
    return {"id": "n", "start_time": start, "end_time": end, "sleep_duration_seconds": int(hours * 3600), "is_nap": False,
            "stages": {"deep_minutes": 60, "light_minutes": 240, "rem_minutes": None, "awake_minutes": 0},
            "sleep_stage_intervals": [{"stage": "light", "start_time": start, "end_time": "2026-03-10T07:00:00Z"},
                                      {"stage": "in_bed", "start_time": start, "end_time": end},
                                      {"stage": "deep", "start_time": "2026-03-10T07:00:00Z", "end_time": end}], **more}


class Answer:
    def __init__(self, body, code=200):
        self.body, self.status_code = body, code

    def json(self):
        if isinstance(self.body, str):
            raise ValueError
        return self.body


class Theirs:
    """Open Wearables, holding points, nights and scores."""

    def __init__(self, points=(), nights=(), scores=(), code=200):
        self.points, self.nights, self.scores, self.code, self.asked = list(points), list(nights), list(scores), code, []

    def __call__(self, url, params=None, headers=None, timeout=None, allow_redirects=True):
        assert headers == {w.HEADER: "sk-test"} and not allow_redirects and timeout
        self.asked.append((url, params))
        if self.code != 200:
            return Answer("no", self.code)
        if url.endswith("/users"):
            return Answer({"items": [{"id": ME, "first_name": "Sam", "last_name": None}, {"id": "../../x", "first_name": "Bad"}]})
        if url.endswith("/events/sleep"):
            found = self.nights
        elif url.endswith("/health-scores"):
            found = self.scores
        else:
            daily = params["resolution"] == "1day"
            found = [p for p in self.points if p["type"] in params["types"] and bool(p.get("day")) == daily and p.get("res", "raw") == ("raw" if daily else params["resolution"])]
            if params["types"] == ["heart_rate"]:
                found = [p for p in found if params["start_time"] <= p["timestamp"].replace("Z", "+00:00") <= params["end_time"]]
        at = int(params.get("cursor") or params.get("offset") or 0)
        return Answer({"data": found[at:at + 2], "pagination": {"has_more": at + 2 < len(found), "next_cursor": str(at + 2)}})


def collect(theirs, **more):
    return w.collect(w.Source(WHO["to"], WHO["key"], ME, theirs), FIRST, LAST, TZ, now=NOW, **more)


DAY = [point(k, "2026-03-10T05:00:00Z", v, day=True) for k, v in
       (("steps", 8000.0), ("resting_heart_rate", 56.6), ("heart_rate_variability_rmssd", 41.5), ("skin_temperature_deviation", 0.3), ("vo2_max", 44.0))]
NIGHT = night("2026-03-10T04:00:00.123456Z", "2026-03-10T12:00:00Z", 7.5)
SCORE = {"value": 81.4, "recorded_at": "2026-03-10T12:00:00Z", "provider": "oura"}


def at(points, name):
    return {datetime.fromtimestamp(ns / 1e9, timezone.utc).isoformat()[:16]: f for ns, _, f in points.get(name, [])}


def test_a_night_and_its_day():
    got = collect(Theirs(DAY, [NIGHT], [{**SCORE, "value": 50, "provider": "internal"}, SCORE]))
    assert at(got, "DailyStats") == {"2026-03-10T05:00": {"totalSteps": 8000, "restingHeartRate": 57}}  # midnight in Chicago
    assert at(got, "SleepSummary") == {"2026-03-10T12:00": {
        "sleepTimeSeconds": 27000, "deepSleepSeconds": 3600, "lightSleepSeconds": 14400, "awakeSleepSeconds": 0, "sleepScore": 81,
        "restingHeartRate": 57, "avgOvernightHrv": 41.5, "avgSkinTempDeviationC": 0.3}}  # REM wasn't measured, so it isn't 0
    assert at(got, "SleepIntraday") == {"2026-03-10T04:00": {"SleepStageLevel": 1.0, "SleepStageSeconds": 10800},
                                       "2026-03-10T07:00": {"SleepStageLevel": 0.0, "SleepStageSeconds": 18000}, "2026-03-10T12:00": {"SleepStageLevel": 0.0}}
    assert at(got, "VO2_Max") == {"2026-03-10T00:00": {"VO2_max_value": 44.0}}


def test_the_two_kinds_of_hrv_stay_apart():
    got = collect(Theirs([point("heart_rate_variability_sdnn", "2026-03-10T05:00:00Z", 60.0, "apple", day=True)], [NIGHT]))
    fields = at(got, "SleepSummary")["2026-03-10T12:00"]
    assert fields["avgOvernightHrvSdnn"] == 60.0 and "avgOvernightHrv" not in fields


def test_a_night_still_under_way_waits_and_the_longest_wins():
    short, later = night("2026-03-10T14:00:00Z", "2026-03-10T17:00:00Z", 3), night("2026-03-11T04:00:00Z", "2026-03-11T19:00:00Z", 9)
    assert list(at(collect(Theirs(DAY, [short, NIGHT, later])), "SleepSummary")) == ["2026-03-10T12:00"]


def test_a_night_belongs_to_the_day_it_ended():
    edge = night("2026-03-08T04:00:00Z", "2026-03-08T11:00:00Z", 7), night("2026-03-07T04:00:00Z", "2026-03-07T11:00:00Z", 7)
    theirs = Theirs(DAY, [*edge, NIGHT])
    assert list(at(collect(theirs), "SleepSummary")) == ["2026-03-08T11:00", "2026-03-10T12:00"]
    assert next(p for u, p in theirs.asked if u.endswith("/events/sleep"))["start_date"] == "2026-03-07"


BESIDE = [point("blood_glucose", "2026-03-10T15:00:00Z", 104.0, "dexcom"), point("weight", "2026-03-10T13:00:00Z", 70.5, "withings"),
          point("weight", "2026-03-10T13:30:00Z", 70.0, "garmin"),
          point("blood_pressure_systolic", "2026-03-10T14:00:00Z", 121.0, "withings"), point("blood_pressure_diastolic", "2026-03-10T14:00:00Z", 79.0, "withings"),
          point("heart_rate", "2026-03-10T14:00:30Z", 61.0, "withings"),
          point("blood_pressure_systolic", "2026-03-10T20:00:00Z", 130.0, "withings"), point("blood_pressure_diastolic", "2026-03-10T20:00:00Z", 80.0, "withings")]


def score(kind, at_, value, provider, **more):
    return {"category": kind, "recorded_at": at_, "value": value, "provider": provider, **more}


THEIR_OWN = [score("readiness", "2026-03-10T00:00:00Z", 82, "oura"), score("activity", "2026-03-10T09:00:00Z", 91, "oura"),
             score("recovery", "2026-03-10T12:20:00Z", 66.0, "whoop"), score("strain", "2026-03-10T05:00:00Z", 12.4, "whoop", zone_offset="-05:00"),
             score("strain", "2026-03-10T22:00:00Z", 9.9, "whoop", event_record_id="a-workout"), score("recovery", "2026-03-10T12:20:00Z", 4, "polar"),
             score("stress", "2026-03-10T00:00:00Z", 30, "garmin"), score("readiness", "2026-03-09T00:00:00Z", None, "oura"), score("readiness", "2026-03-07T00:00:00Z", 70, "oura")]


@pytest.mark.parametrize("more", [{}, {"garmin": True}, {"taken": frozenset({date(2026, 3, 10)})}])
def test_a_brands_own_scores_keep_its_name(more):
    kept = collect(Theirs(DAY, [NIGHT], THEIR_OWN), **more)["DeviceScores"]
    assert {(t["Brand"], t["Score"]): f["value"] for _, t, f in kept} == {("oura", "readiness"): 82.0, ("oura", "activity"): 91.0, ("whoop", "recovery"): 66.0, ("whoop", "strain"): 12.4}
    assert {datetime.fromtimestamp(ns / 1e9, timezone.utc).isoformat() for ns, _, _ in kept} == {"2026-03-10T00:00:00+00:00"}


def test_a_sleep_score_goes_to_its_own_night():
    def slept(*scores):
        return at(collect(Theirs(DAY, [NIGHT], scores)), "SleepSummary")["2026-03-10T12:00"].get("sleepScore")
    assert slept(score("sleep", "2026-03-10T00:00:00Z", 81, "oura")) == 81  # midnight UTC is still the 9th in Chicago
    assert slept(score("sleep", "2026-03-10T04:00:00Z", 77, "whoop")) == 77  # it began at 11 PM on the 9th
    assert slept(score("sleep", "2026-03-10T19:00:00Z", 40, "whoop")) is None  # a nap's
    assert slept(score("readiness", "2026-03-10T12:00:00Z", 60, "oura")) is None


def test_beside_a_garmin_watch_only_what_it_cant_measure():
    got = collect(Theirs(DAY + BESIDE, [NIGHT], [SCORE]), garmin=True)
    assert set(got) == {"Glucose", "BodyComposition", "HeartVitalsManual"}
    assert at(got, "BodyComposition") == {"2026-03-10T13:00": {"weight": 70500.0}}  # grams, and Garmin's own is here already
    assert at(got, "HeartVitalsManual") == {"2026-03-10T14:00": {"systolic": 121.0, "diastolic": 79.0, "pulse": 61.0}}  # the other had no pulse


def test_days_another_watch_filled_are_left_alone():
    steps = [point("steps", f"2026-03-{d}T17:00:00Z", 50.0, res="15min") for d in ("10", "11")]
    got = collect(Theirs(DAY + steps, [NIGHT], [SCORE]), taken=frozenset({date(2026, 3, 10)}))
    assert not {"DailyStats", "SleepSummary", "SleepIntraday"} & set(got) and list(at(got, "StepsIntraday")) == ["2026-03-11T17:00"]


@pytest.mark.parametrize("given", ["", "openwearables", "ftp://x", "http://a:b@host", "http://host/?a=1", "http://ho st", "http://host:99999", "http://host\\@evil"])
def test_addresses_that_arent(given):
    with pytest.raises(w.CantConnect):
        w.address(given)


def test_people_and_refusals(caplog):
    assert w.Source(WHO["to"], "sk-test", "", Theirs()).people() == [{"id": ME, "name": "Sam"}]  # an odd id could change the address asked
    for code, why in ((401, "didn't accept that key"), (302, "not the way"), (500, "not the way")):
        with pytest.raises(w.CantConnect) as e:
            w.Source(WHO["to"], "sk-test", ME, Theirs(code=code)).people()
        assert why in e.value.said
    assert "sk-test" not in caplog.text and ME not in caplog.text


class TestKeepingUp:
    @pytest.fixture
    def here(self, monkeypatch, tmp_path):
        import db

        monkeypatch.setenv("STAT_CHECK_DATA", str(tmp_path))
        monkeypatch.delenv("GARMIN_FOLDER", raising=False)
        self.rows, self.wrote, self.gone = [], [], []
        monkeypatch.setattr(db, "select_rows", lambda name, *a, **k: self.rows if name == "DailyStats" else self.old)
        monkeypatch.setattr(db, "write_points", lambda name, rows: self.wrote.append(name))
        monkeypatch.setattr(db, "delete_point", lambda name, at, tags: self.gone.append(at))
        self.old = []
        w.connect(**WHO)
        return self

    def test_ninety_days_newest_first_then_the_last_few(self, here):
        theirs, today = Theirs(), date(2026, 3, 11)
        source, rounds = w.Source(WHO["to"], "sk-test", ME, theirs), 1
        assert "fetching your last 90 days" in w.status()[1]
        while w.step(today, TZ, source):
            rounds += 1
            assert rounds < 20
        spans = [p["start_time"] for u, p in theirs.asked if (p or {}).get("resolution") == "1day"]
        assert spans == sorted(spans, reverse=True) and spans[-1] == "2025-12-11" and rounds == len(spans)
        assert w.status()[1].endswith("every 10 minutes.")
        for want in ("2026-02-25", "2026-03-09"):  # once a day further back, for what was corrected late
            theirs.asked.clear()
            w.step(today, TZ, source)
            assert next(p["start_time"] for _, p in theirs.asked) == want

    def test_a_night_sent_again_longer_replaces_itself(self, here, monkeypatch):
        end = int(datetime(2026, 3, 10, 12, tzinfo=timezone.utc).timestamp()) * 10**9
        here.old = [{"time_ns": end - 3600 * 10**9}, {"time_ns": end}]
        import db
        spans = []
        monkeypatch.setattr(db, "select_rows", lambda name, *a, start_ns, end_ns, **k: spans.append((start_ns, end_ns)) or here.old)
        w.store({"SleepSummary": [(end, {}, {"sleepScore": 80})]}, TZ)
        assert here.gone == [end - 3600 * 10**9] and here.wrote == ["SleepSummary"]
        assert spans == [(end - 7 * 3600 * 10**9, end + 17 * 3600 * 10**9 - 1)]  # that day only: midnight to midnight in Chicago

    def test_a_failure_is_said_and_history_carries_on_from_there(self, here):
        w.step(date(2026, 3, 11), TZ, w.Source(WHO["to"], "sk-test", ME, Theirs()))
        back = kept.read()["wearables_now"]["back_to"]
        assert not w.step(date(2026, 3, 11), TZ, w.Source(WHO["to"], "sk-test", ME, Theirs(code=401)))
        assert "didn't accept that key" in w.status()[1] and kept.read()["wearables_now"]["back_to"] == back
        assert not w.step(date(2026, 3, 11), TZ, w.Source(WHO["to"], "sk-test", ME, Theirs([{"type": "weight", "timestamp": "2026-03-10T13:00:00Z", "value": None}])))
        assert "can't read" in w.status()[1]

    def test_disconnecting_stops_it(self, here):
        w.forget()
        assert not w.step(date(2026, 3, 11), TZ, None) and w.status() == (False, "Not connected.") and "sk-test" not in json.dumps(kept.read())

    def test_another_watch_in_the_same_database(self, here, monkeypatch, tmp_path):
        noon = int(datetime(2026, 3, 10, 5, tzinfo=timezone.utc).timestamp()) * 10**9
        here.rows = [{"Device": w.DEVICE, "time_ns": noon}]
        assert not w.garmin_here() and not w.taken(TZ)
        here.rows = [{"Device": "Forerunner", "time_ns": noon}]
        assert w.garmin_here() and w.taken(TZ) == {date(2026, 3, 10)}
        here.rows = []
        monkeypatch.setenv("GARMIN_FOLDER", str(tmp_path))
        (tmp_path / "signed-in").write_text("x")
        assert w.garmin_here()
