"""What a phone sends from its health store: what counts, and who may send it."""
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

import kept
import phone_health as p
import wearables as w
from test_login import api, app, ask, ready, sign_in  # noqa: F401  (fixtures)

TZ, NOW, DAY = ZoneInfo("America/Chicago"), datetime(2026, 3, 10, 18, tzinfo=timezone.utc), date(2026, 3, 10)


def at(hour, minute=0, day=10):
    return int(datetime(2026, 3, day, hour, minute, tzinfo=timezone.utc).timestamp())


def sent(**more):
    return p.SentIn.model_validate({"first": "2026-03-08", "last": "2026-03-10", **more})


NIGHT = {"start": at(4), "end": at(12), "stages": [[at(4), at(4, 10), "awake"], [at(4, 10), at(9), "light"], [at(9), at(12), "deep"]]}
ALL = {"days": [{"day": "2026-03-10", "steps": 4000, "meters": 3000.4, "active_kcal": 200, "total_kcal": 1100, "resting": 57.6, "low": 48, "high": 130}],
       "nights": [NIGHT, {"start": at(17), "end": at(17, 40), "stages": []}], "steps": [[at(15), 300]], "hrv": [[at(5), 40], [at(6), 50], [at(16), 90]],
       "oxygen": [[at(6), 96]], "breaths": [[at(6), 14.5]], "glucose": [[at(13), 95]], "weight": [[at(13), 70.5]], "fat": [[at(13), 21]], "vo2": [[at(15), 41.5]],
       "pressure": [{"at": at(13), "systolic": 118, "diastolic": 76, "pulse": 60}, {"at": at(14), "systolic": 120, "diastolic": 70}, {"at": at(15), "systolic": 110, "diastolic": 70, "pulse": 60, "posture": "lying"}]}


def one(points, name):
    assert len(points[name]) == 1
    return points[name][0][0] // 10**9, points[name][0][2]


def test_a_day_and_its_night():
    got = p.collect(sent(**ALL), TZ, now=NOW)
    assert one(got, "DailyStats") == (at(5), {"totalSteps": 4000, "totalDistanceMeters": 3000, "activeKilocalories": 200.0, "bmrKilocalories": 900.0,
                                              "restingHeartRate": 58, "minHeartRate": 48, "maxHeartRate": 130})
    assert one(got, "SleepSummary") == (at(12), {"sleepTimeSeconds": 28200, "deepSleepSeconds": 10800, "lightSleepSeconds": 17400, "remSleepSeconds": 0, "awakeSleepSeconds": 600,
                                                 "avgOvernightHrv": 45.0, "averageSpO2Value": 96.0, "averageRespirationValue": 14.5, "restingHeartRate": 58})
    assert [f["SleepStageLevel"] for _, _, f in got["SleepIntraday"]] == [3.0, 1.0, 0.0, 0.0] and "SleepWindow" not in got
    assert one(got, "BodyComposition")[1] == {"weight": 70500.0, "bodyFat": 21.0} and one(got, "Glucose")[1] == {"mg_dl": 95.0}
    assert one(got, "HeartVitalsManual")[1] == {"systolic": 118.0, "diastolic": 76.0, "pulse": 60.0} and one(got, "VO2_Max")[1] == {"VO2_max_value": 41.5}


def test_the_first_night_keeps_its_evening():
    late = {"start": at(3), "end": at(12), "stages": [[at(3), at(6), "light"], [at(6), at(12), "deep"]]}  # 10 PM in Chicago, the day before
    got = p.collect(p.SentIn.model_validate({"first": "2026-03-10", "last": "2026-03-10", "nights": [late]}), TZ, now=NOW)
    assert [f["SleepStageLevel"] for _, _, f in got["SleepIntraday"]] == [1.0, 0.0, 0.0]


def test_one_step_onto_the_scale_is_one_row():
    got = p.collect(sent(weight=[[at(13), 80.0], [at(20, day=9), 81.0]], fat=[[at(13, 1), 20.0]], water=[[at(13, 1), 44.0]], bone=[[at(13, 1), 3.2]], lean=[[at(13), 64.0]],
                         bmr=[[at(13), 1700]]), TZ, now=NOW)
    rows = {ns // 10**9: f for ns, _, f in got["BodyComposition"]}
    assert rows == {at(13): {"weight": 80000.0, "bodyFat": 20.0, "bodyWater": 55.0, "boneMass": 3200.0, "leanMass": 64000.0, "muscleMass": 60800.0, "bmr": 1700.0},
                    at(20, day=9): {"weight": 81000.0}}


def test_skin_temperature_is_the_nights_average_change():
    got = p.collect(sent(nights=[NIGHT], skin=[[at(5), 0.4], [at(6), 0.21], [at(16), 5.0]]), TZ, now=NOW)
    assert one(got, "SleepSummary")[1]["avgSkinTempDeviationC"] == 0.3  # the afternoon's isn't sleep


def test_workouts():
    run = {"start": at(15), "end": at(15, 45), "kind": "running", "meters": 7000, "kcal": 500, "average": 150, "high": 171}
    got = p.collect(sent(workouts=[run, {"start": at(17, 30), "end": at(18, 30)}, {"start": at(15), "end": at(15)}]), TZ, now=NOW)
    assert one(got, "Workouts") == (at(15), {"kind": "running", "seconds": 2700, "distance": 7000.0, "calories": 500.0, "averageHR": 150.0, "maxHR": 171.0})
    assert not p.collect(sent(workouts=[run]), TZ, now=NOW, garmin=True) and not p.collect(sent(workouts=[run]), TZ, now=NOW, taken=frozenset([DAY]))
    with pytest.raises(ValueError):
        sent(workouts=[{**run, "kind": "<b>Run</b>"}])


def test_beside_another_watch_only_what_it_cannot_measure():
    for more in ({"garmin": True}, {"taken": frozenset([DAY])}):
        assert set(p.collect(sent(**ALL), TZ, now=NOW, **more)) == {"Glucose", "BodyComposition", "HeartVitalsManual"}


def test_an_app_that_only_knows_asleep():
    got = p.collect(sent(nights=[{"start": at(4), "end": at(12), "stages": [[at(4), at(11), "asleep"], [at(11), at(12), "awake"]]}]), TZ, now=NOW)
    assert one(got, "SleepSummary")[1] == {"sleepTimeSeconds": 25200, "awakeSleepSeconds": 3600} and one(got, "SleepWindow")[1] == {"seconds": 28800}
    assert "SleepIntraday" not in got


def test_a_night_under_way_and_days_not_asked_for_wait():
    assert p.collect(sent(nights=[NIGHT]), TZ, now=datetime.fromtimestamp(at(11), timezone.utc)) == {}
    assert p.collect(p.SentIn(first=date(2026, 3, 8), last=date(2026, 3, 9), nights=[NIGHT], weight=[(at(13), 70)]), TZ, now=NOW) == {}


@pytest.mark.parametrize("bad", [{"glucose": [[at(13), 5]]}, {"weight": [[at(13), float("nan")]]}, {"steps": [[1, 5]]}, {"days": [{"day": "2026-03-10", "resting": 900}]},
                                 {"device": "Garmin"}, {"nights": [{"start": at(4), "end": at(5), "stages": [[at(4), at(5), "dreaming"]]}]}])
def test_what_cannot_be_right(bad):
    with pytest.raises(ValueError):
        sent(**bad)


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(kept, "folder", lambda: tmp_path)
    monkeypatch.setattr(w, "garmin_here", lambda: False)
    monkeypatch.setattr(w, "taken", lambda tz, device: frozenset())
    stored = []
    monkeypatch.setattr(w, "store", lambda points, tz, device: stored.append((device, points)) or 1)
    return stored


def test_ninety_days_then_the_last_few(home):
    p.turn(True)
    assert p.state(DAY)["from"] == "2025-12-10"
    p.take(p.SentIn(first=date(2026, 2, 20), last=date(2026, 3, 1)), TZ, NOW)
    assert p.state(DAY)["from"] == "2025-12-10"  # not all here yet
    p.take(sent(), TZ, NOW)
    assert p.state(DAY)["from"] == "2026-03-08" and p.state(DAY + timedelta(days=1))["from"] == "2026-03-04"
    assert {d for d, _ in home} == {"health-connect"} and "Last sent: 2026-03-10" in w.status()[1]
    assert w.step(DAY, TZ) is False


def test_an_empty_first_read_is_not_the_history(home, monkeypatch):
    p.turn(True)
    monkeypatch.setattr(w, "store", lambda *a: 0)
    p.take(sent(), TZ, NOW)
    assert p.state(DAY)["from"] == "2025-12-10"  # their watch's app had nothing there yet
    monkeypatch.setattr(w, "store", lambda *a: 5)
    p.take(sent(), TZ, NOW)
    assert p.state(DAY)["from"] == "2026-03-08"


def test_all_of_it_is_read_again_each_week(home):
    p.turn(True)
    p.take(sent(), TZ, NOW)
    assert p.state(DAY + timedelta(days=6))["from"] == "2026-03-09" and p.state(DAY + timedelta(days=7))["from"] == "2025-12-17"
    now = dict(kept.read()["wearables_now"])
    del now["whole"]
    kept.change(wearables_now=now)  # turned on before this was kept
    assert p.state(DAY)["from"] == "2025-12-10"


def test_only_while_it_is_on_and_only_recent_days(home):
    with pytest.raises(p.Refused, match="turned off"):
        p.take(sent(), TZ, NOW)
    p.turn(True)
    for first, last in ((date(2024, 1, 1), date(2024, 1, 2)), (date(2026, 1, 1), DAY), (DAY, date(2026, 3, 1)), (DAY, date(2026, 4, 1))):
        with pytest.raises(p.Refused):
            p.take(p.SentIn(first=first, last=last), TZ, NOW)
    p.turn(False)
    assert not w.saved() and not home


def test_another_device_is_not_pushed_out(home):
    w.connect("http://192.0.2.4", "sk", "11111111-2222-3333-4444-555555555555")
    assert "Disconnect it" in p.state(DAY)["why_not"]
    with pytest.raises(p.Refused):
        p.turn(True)
    p.turn(False)
    assert w.saved()["key"] == "sk"


class TestOverTheNetwork:
    AT = "/app/api/phone-health"

    def test_nobody_gets_in_without_signing_in(self, ready, home):  # noqa: F811
        for method in ("GET", "PUT", "POST"):
            for path in (self.AT, "/api/phone-health"):
                assert ready.request(method, path, json={}).status_code in (401, 403, 404)

    def test_turning_it_on_and_sending(self, ready, home, monkeypatch):  # noqa: F811
        access = sign_in(ready)["access_token"]
        today = datetime.now(timezone.utc).date().isoformat()
        body = {"first": today, "last": today}
        assert ask(ready, access, self.AT, "POST", json=body).status_code == 409
        assert ask(ready, access, self.AT, "PUT", json={"on": True}).json()["on"] is True
        assert ask(ready, access, self.AT, "POST", json=body).json() == {"stored": 1}
        r = ask(ready, access, self.AT, "POST", json={**body, "glucose": [[at(1), 4321]]})
        assert r.status_code == 422 and "4321" not in r.text  # health data isn't repeated back
        monkeypatch.setattr(w, "store", lambda *_: 1 / 0)
        r = ask(ready, access, self.AT, "POST", json=body)
        assert r.status_code == 503 and "division" not in r.text
        monkeypatch.setenv("STAT_CHECK_DEMO", "yes")
        assert ask(ready, access, self.AT, "POST", json=body).status_code == 409
