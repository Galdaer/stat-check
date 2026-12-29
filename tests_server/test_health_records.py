"""Medicines, symptoms, blood tests and finger-stick glucose, in a real database."""
import os
import uuid
from datetime import date, datetime, timedelta, timezone

import psycopg
import pytest

import nutrition_quests
import nutrition_records as nr

WHERE = {"host": os.environ.get("APP_DB_HOST", "localhost"), "port": os.environ.get("APP_DB_PORT", "5432"),
         "user": os.environ.get("APP_DB_USER", "nutrition"), "password": os.environ.get("APP_DB_PASSWORD", "")}
TODAY = date(2026, 12, 27)


@pytest.fixture(scope="module")
def store():
    from nutrition_db import PostgresStore

    name = f"records_{uuid.uuid4().hex[:8]}"
    with psycopg.connect(**WHERE, dbname="postgres", autocommit=True) as conn:
        conn.execute(f"CREATE DATABASE {name}")
        yield PostgresStore(f"host={WHERE['host']} port={WHERE['port']} user={WHERE['user']} password={WHERE['password']} dbname={name}")
        conn.execute(f"DROP DATABASE {name} WITH (FORCE)")


@pytest.fixture
def mine(store):
    yield nr.Records(store, lambda: TODAY)
    for t in reversed(nr.TABLES):
        store._all(f"DELETE FROM {t} RETURNING owner")
    store.set_food_setting("glucose_range", None)
    store.set_food_setting("medicines_by_hand", None)


def key():
    return uuid.uuid4().hex


def test_a_medicine_counts_as_taken_unless_they_say_not(mine):
    one = mine.save_medicine("  Example  pill ", "10 mg, mornings", "2026-01-05")["id"]
    assert mine.all()["medicines"] == [{"id": one, "name": "Example pill", "how": "10 mg, mornings", "since": "2026-01-05", "as_needed": False, "taken": True}]
    needed = mine.save_medicine("Inhaler", as_needed=True)["id"]
    assert [m["taken"] for m in mine.all()["medicines"]] == [True, False]
    mine.stop_medicine(needed)
    mine.took(one, False), mine.took(one, False)
    got = mine.all()
    assert not got["medicines"][0]["taken"] and got["missed"] == [{"id": one, "name": "Example pill", "day": "2026-12-27"}]
    mine.took(one, True)
    mine.stop_medicine(one)
    assert not mine.all()["medicines"] and {m["stopped_on"] for m in mine.all()["stopped"]} == {"2026-12-27"}
    mine.stop_medicine(one, again=True)
    assert mine.all()["medicines"][0]["taken"]
    for bad in (lambda: mine.took(999, True), lambda: mine.stop_medicine(999), lambda: mine.save_medicine("x", medicine_id=999)):
        with pytest.raises(LookupError):
            bad()


def test_they_can_tick_medicines_themselves_and_old_days_stay(mine):
    a, b = mine.save_medicine("A")["id"], mine.save_medicine("B")["id"]
    mine.save_medicine("Inhaler", as_needed=True)
    now = [date(2026, 12, 20)]
    mine.today = lambda: now[0]
    says = lambda: {(m["name"], m["day"][-2:]) for m in mine.all()["missed"]}  # noqa: E731
    assert mine.daily() and not says()
    mine.took(a, False, "2026-12-18")
    mine.set_daily(False), mine.set_daily(False)
    assert not mine.all()["daily"] and says() == {("A", "18"), ("A", "20"), ("B", "20")}
    mine.took(a, True)
    assert [m["taken"] for m in mine.all()["medicines"]] == [True, False, False]
    now[0] = date(2026, 12, 22)
    mine.took(b, True)
    want = {("A", "18"), ("B", "20"), ("A", "21"), ("B", "21")}
    assert says() == want | {("A", "22")}
    mine.set_daily(True)  # today is ticked for them again, and the days before it don't change
    assert mine.all()["daily"] and says() == want
    mine.took(a, False)
    assert says() == want | {("A", "22")}
    mine.set_daily(False), mine.set_daily(True)  # and back the same day
    assert says() == want | {("A", "22")}


def test_trying_again_saves_it_once_and_a_delete_can_be_undone(mine):
    k = key()
    a, b = mine.add_symptom("Headache", 2, "2026-12-26", "after lunch", k), mine.add_symptom("Headache", 2, "2026-12-26", "after lunch", k)
    assert a == b and len(mine.all()["symptoms"]) == 1
    mine.drop("symptoms", a["id"])
    assert not mine.all()["symptoms"]
    mine.drop("symptoms", a["id"], back=True)
    assert mine.all()["symptoms"][0]["what"] == "Headache"
    for kind, n in (("symptoms", 999), ("medicines", 1), ("intake_log", 1), ("symptoms; DROP TABLE foods", 1)):
        with pytest.raises(LookupError):
            mine.drop(kind, n)


def test_a_result_is_set_beside_the_labs_own_range_only(mine):
    for value, low, high in ((95, 70, 99), (60, 70, 99), (120, None, 100), (50, 40, None), (5, None, None)):
        mine.add_lab("Example", value, "mg/dL", low, high, "2026-12-01", key())
    assert [r["compared"] for r in reversed(mine.all()["labs"])] == ["within", "below", "above", "within", None]


def test_glucose_in_either_unit_and_the_low_line(mine):
    assert mine.add_glucose(5.5, mmol=True, key=key())["note"] is None
    low = mine.add_glucose(62, key=key())
    assert "care team" in low["note"] and "eat" not in low["note"].lower()
    assert sorted(r["mg_dl"] for r in mine.all()["glucose"]) == [62, 99.1]
    assert mine.tracks_glucose()


def test_their_care_teams_range_takes_the_published_ones_place(mine):
    assert mine.range() == {"low": 70, "high": 180, "theirs": False}
    assert mine.set_range(3.5, 7.8, mmol=True) == {"low": 63.1, "high": 140.5, "theirs": True}
    assert mine.add_glucose(65, key=key())["note"] is None  # within theirs
    assert mine.set_range(None, None)["theirs"] is False
    for low, high in ((180, 70), (70, None), (3.9, 10), (70, 900)):
        with pytest.raises(ValueError):
            mine.set_range(low, high)


def test_what_is_refused(mine):
    ahead = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
    for bad in (lambda: mine.add_symptom("", 1, key=key()), lambda: mine.add_symptom("x", 4, key=key()), lambda: mine.add_symptom("x", 1, "2027-01-01", key=key()),
                lambda: mine.add_lab("x", float("nan"), key=key()), lambda: mine.add_lab("x", 1, low=5, high=2, key=key()), lambda: mine.add_glucose(3, key=key()),
                lambda: mine.add_glucose(100, at="2026-12-27T08:00:00", key=key()), lambda: mine.add_glucose(100, at=ahead, key=key()),
                lambda: mine.add_glucose(100, moment="later", key=key()), lambda: mine.save_medicine("a\x00b"), lambda: mine.save_medicine("x" * 200)):
        with pytest.raises(ValueError):
            bad()
    got = mine.all()
    assert not any(got[k] for k in ("symptoms", "labs", "glucose", "medicines"))


def test_no_quest_asks_someone_tracking_glucose_for_less_sugar():
    day = [{"key": "energy_kcal", "amount": 2200, "coverage": 1}, {"key": "added_sugars_g", "amount": 90, "risk_reduction_level": 50, "coverage": 1}]
    assert any(q["key"] == "added_sugars_g" for q in nutrition_quests.choose(day, 2200, False, None))
    assert not any(q["key"] == "added_sugars_g" for q in nutrition_quests.choose(day, 2200, False, None, glucose=True))


def test_the_screen_asks_for_their_range_and_survives_missing_parts():
    import health_app_core as core

    asked = []

    def stat(method, path, params, body):
        asked.append((path, params))
        raise core.Upstream(404, "none")
    got = core.records_screen(stat, lambda *a: {"range": {"low": 63, "high": 140, "theirs": True}, "labs": []}, datetime.now(timezone.utc))
    assert ("/health-glucose", {"days": 14, "low": 63, "high": 140}) in asked
    assert got["records"]["labs"] == [] and got["sensor"]["error"] == got["skin"]["error"] == "no_data"


def _woke(hours_ago=1.0):
    return (datetime.now(timezone(timedelta(hours=-5))) - timedelta(hours=hours_ago)).isoformat()


def test_a_nap_is_kept_once_and_can_be_taken_back(store):
    mine, k, woke = nr.Records(store, lambda: date.today()), key(), _woke()
    try:
        one = mine.save_nap(30, woke, k)["id"]
        assert mine.save_nap(30, woke, k)["id"] == one  # the same tap twice
        got = mine.naps()["naps"]
        assert [(n["id"], n["minutes"], n["day"]) for n in got] == [(one, 30, woke[:10])]
        with pytest.raises(ValueError, match="already"):
            mine.save_nap(20, _woke(1.2), key())
        two = mine.save_nap(20, _woke(1.6), key())["id"]  # ended before the other began
        mine.drop("naps", one)
        assert [n["id"] for n in mine.naps()["naps"]] == [two]
        mine.drop("naps", one, back=True)
        assert len(mine.naps()["naps"]) == 2
        mine.save_nap(25, woke, nap_id=one)
        assert [n["minutes"] for n in mine.naps()["naps"]] == [25, 20]
        with pytest.raises(ValueError, match="already"):
            mine.save_nap(60, woke, nap_id=one)
        with pytest.raises(LookupError):
            mine.save_nap(60, _woke(20), nap_id=9999)
    finally:
        store._all("DELETE FROM naps RETURNING owner")


@pytest.mark.parametrize("minutes, woke", [(4, _woke()), (301, _woke()), (True, _woke()), (30, "noon"), (30, "2026-12-27T14:00:00"),
                                           (30, _woke(-1)), (30, _woke(24 * 61))])
def test_what_isnt_a_nap(mine, minutes, woke):
    with pytest.raises(ValueError):
        mine.save_nap(minutes, woke, key())
