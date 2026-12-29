"""Weight goal in the nutrition service. The rules themselves are tested in
tests/test_weight_goal.py."""
import os
import random
import sys
from datetime import date, datetime, timedelta

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "../food"))
import nutrition_body  # noqa: E402
import nutrition_totals  # noqa: E402
import nutrition_service  # noqa: E402
import nutrition_suggest as suggest  # noqa: E402
from nutrition_core import Totals  # noqa: E402
from nutrition_dri import reference  # noqa: E402
import weight_goal as g  # noqa: E402
from test_nutrition_api import FakeFdc, MemoryStore  # noqa: E402

TODAY = date(2026, 12, 22)
GOAL = {"kind": "gain", "rate": 0.25, "target_lb": None, "sex": "male", "birth_year": 1990, "height_in": 70.0,
        "activity": "low", "trains": True}


def ago(n):
    return TODAY - timedelta(days=n)


def history(burned, eaten, days=42, start=160.0, noise=0.0, seed=1):
    rng, lb, scale, food = random.Random(seed), start, [], {}
    for n in range(days, 0, -1):
        food[ago(n)] = eaten
        lb += (eaten - burned) / g.KCAL_PER_KG / g.KG
        scale.append((ago(n), lb + rng.gauss(0, noise)))
    return scale, food


def worn(total, active, n=28):
    return [{"day": ago(i), "kcal": total + (i % 3 - 1) * 90, "active": active} for i in range(1, n + 1)]


def stored(monkeypatch, *rows):
    monkeypatch.setenv("INFLUXDB_URL", "http://influx")
    monkeypatch.setattr(nutrition_totals.db, "select_rows", lambda _m, columns, **_k: [
        {"time_ns": int(datetime.fromisoformat(t).timestamp()) * 10**9, **dict.fromkeys(columns), **row} for t, row in rows])


def test_burn_rows_use_the_local_day(monkeypatch):
    stored(monkeypatch, ("2026-12-21T05:00:00+00:00", {"activeKilocalories": 97, "bmrKilocalories": 2050}),
           ("2026-12-20T05:00:00+00:00", {"bmrKilocalories": 2050}))
    assert nutrition_totals.burn_rows(ago(29), "America/New_York") == [{"day": date(2026, 12, 21), "kcal": 2147.0, "active": 97.0}]


class TestService:
    @pytest.fixture
    def svc(self, monkeypatch):
        monkeypatch.setattr(nutrition_service, "today", lambda: TODAY)
        rows = [{"day": ago(2), "weight_lb": 158.0, "bmi": 22.7}]
        return nutrition_service.NutritionService(MemoryStore(), FakeFdc(), scale=lambda since: rows)

    def test_without_a_goal_nothing_changes(self, svc):
        got = svc.get_goal()
        assert got["goal"] is None and got["plan"] is None and got["height_in"] == 70
        assert next(n for n in svc.get_day()["nutrients"] if n["key"] == "protein_g")["target"] == 56

    def test_goal_sets_the_protein_target_everywhere(self, svc):
        got = svc.set_goal(GOAL)
        assert got["plan"]["protein_g"] == 115
        for list_ in (svc.get_day()["nutrients"], svc.get_period()["daily_average"]):
            n = next(n for n in list_ if n["key"] == "protein_g")
            assert n["target"] == 115 and n["target_kind"] == "own"
        assert svc.set_goal(None)["goal"] is None
        svc.set_goal({**GOAL, "trains": False})  # never under the reference intake
        assert svc.get_goal()["plan"]["protein_g"] == pytest.approx(57)

    def test_protein_past_65_needs_no_goal(self, svc):
        def target():
            return next(n for n in svc.get_day()["nutrients"] if n["key"] == "protein_g")["target"]
        svc.set_food_settings({"sex": "male", "birth_year": TODAY.year - 70, "height_in": 70})
        assert target() == 72  # 158 lb, 1 g/kg
        svc.set_food_settings({"birth_year": TODAY.year - 50})
        assert target() == 56
        svc.set_food_settings({"birth_year": TODAY.year - 70, "protein_low_g": 50, "protein_high_g": 60})
        assert target() == 50  # what they typed wins, as with kidney disease

    def test_typed_and_scale_weights_on_one_day_count_once(self, svc):
        a = svc.log_weight(160, ago(2).isoformat(), client_key="abcdefgh")
        assert svc.log_weight(160, ago(2).isoformat(), client_key="abcdefgh")["id"] == a["id"]
        assert svc.get_goal()["days"] == [{"date": ago(2).isoformat(), "lb": 159.0}]
        svc.undo_weight(a["id"])
        assert svc.get_goal()["days"][0]["lb"] == 158.0
        with pytest.raises(LookupError):
            svc.undo_weight(a["id"])

    def test_typed_weights_go_to_the_analyses_and_never_stop_a_save(self, svc):
        told = []
        svc.weights_write = lambda typed, since: told.append(typed)
        a = svc.log_weight(160, ago(2).isoformat())
        svc.undo_weight(a["id"])
        assert told == [{ago(2): 160.0}, {}]

        def broken(*_):
            raise OSError
        svc.weights_write = broken
        assert svc.log_weight(160)["saved"]

    def test_odd_weights_are_asked_about(self, svc):
        got = svc.log_weight(185)
        assert not got["saved"] and got["question"] == "185 lb? You were 158 lb on Dec 20."
        assert svc.log_weight(185, confirmed=True)["saved"]
        for bad in ({"weight_lb": 20}, {"weight_lb": 160, "day": "2026-12-23"}):
            with pytest.raises(ValueError):
                svc.log_weight(**bad)

    def test_an_old_weight_still_catches_a_typo_and_blocks_losing(self, monkeypatch):
        monkeypatch.setattr(nutrition_service, "today", lambda: TODAY)
        rows = [{"day": ago(158), "weight_lb": 125.0, "bmi": 17.9}]
        svc = nutrition_service.NutritionService(MemoryStore(), FakeFdc(), scale=lambda since: rows)
        assert svc.log_weight(343)["question"].startswith("343 lb? You were 125 lb")
        assert svc.log_weight(140)["saved"]  # 12% in five months is believable
        svc.undo_weight(1)
        with pytest.raises(ValueError, match="won't set a goal to lose"):
            svc.set_goal({**GOAL, "kind": "lose"})
        assert svc.set_goal(GOAL)["plan"]["status"] == "needs_weight"

    def test_watch_down_falls_back(self, monkeypatch):
        monkeypatch.setattr(nutrition_service, "today", lambda: TODAY)

        def down(since):
            raise OSError
        rows = [{"day": ago(2), "weight_lb": 158.0, "bmi": 22.7}]
        svc = nutrition_service.NutritionService(MemoryStore(), FakeFdc(), scale=lambda s: rows, burned=down)
        assert svc.set_goal(GOAL)["plan"]["burn_from"] == "an equation"
        svc = nutrition_service.NutritionService(MemoryStore(), FakeFdc(), scale=lambda s: rows, burned=lambda s: worn(2370, 320))
        assert svc.set_goal(GOAL)["plan"]["burn_from"] == "your watch"

    def test_scale_down_still_uses_typed_weights(self, monkeypatch):
        monkeypatch.setattr(nutrition_service, "today", lambda: TODAY)
        calls = []

        def broken(since):
            calls.append(since)
            raise RuntimeError("down")
        svc = nutrition_service.NutritionService(MemoryStore(), FakeFdc(), scale=broken)
        svc.log_weight(160)
        svc.set_goal(GOAL)
        got = svc.get_goal()
        assert got["scale_read"] is False and got["plan"]["weight_lb"] == 160
        assert len(calls) == 1  # not asked again on every request


def test_a_log_with_food_missing_never_sets_the_target():
    # He holds his weight on 2,600 but logs only 1,000 of it.
    scale, _ = history(2600, 2600, noise=0.5)
    p = g.plan(GOAL, scale, {ago(n): 1000.0 for n in range(1, 43)}, TODAY)
    assert p["log_short"] and p["burn_from"] == "an equation"
    assert p["calories"] > g.resting(160, 70, 36, "male")
    ok = g.plan(GOAL, scale, {ago(n): 2600.0 for n in range(1, 43)}, TODAY)
    assert not ok["log_short"] and ok["burn_from"] == "your food and weight"


def test_scale_rows_keep_the_scales_own_clock(monkeypatch):
    stored(monkeypatch, ("2026-07-17T09:15:00+00:00", {"weight_lb": 170.2, "body_fat_pct": 22.4}), ("2026-07-18T01:00:00+00:00", {}))
    [got] = nutrition_totals.scale_rows(date(2026, 7, 1))
    assert (got["day"], got["time"], got["weight_lb"], got["bmi"]) == (date(2026, 7, 17), "09:15", 170.2, None)
    assert got["body"]["body_fat_pct"] == 22.4


def test_without_that_scale_the_shared_weight_table_is_used(monkeypatch):
    monkeypatch.setenv("INFLUXDB_URL", "http://influx")
    at = int(datetime.fromisoformat("2026-12-21T03:30:00+00:00").timestamp()) * 10**9
    row = {"Device": "health-connect", "weight": 80000.0, "bodyFat": 20.0, "muscleMass": 60800.0, "bmr": 1700.0}

    def rows(measurement, columns, **_k):  # a column nobody has written yet empties the answer, as on PostgreSQL
        return [{"time_ns": at, **{c: row[c] for c in columns}}] if measurement == "BodyComposition" and set(columns) <= set(row) else []
    monkeypatch.setattr(nutrition_totals.db, "select_rows", rows)
    [got] = nutrition_totals.weigh_ins(date(2026, 12, 1), "America/New_York")
    assert (got["day"], got["time"], got["weight_lb"], got["bmi"]) == (date(2026, 12, 20), "22:30", 176.37, None)
    assert {k: v for k, v in got["body"].items() if v is not None} == {"body_fat_pct": 20.0, "muscle_mass_lb": 134.0, "bmr_kcal": 1700.0}
    assert [p["key"] for p in nutrition_body.body([got])["parts"]] == ["body_fat_pct", "muscle_mass_lb", "bmr_kcal"]


def test_another_source_fills_the_days_the_scale_has_none(monkeypatch):
    day = date(2026, 7, 1)
    monkeypatch.setattr(nutrition_totals, "scale_rows", lambda _s: [{"day": day, "time": "08:00", "weight_lb": 150.0}])
    monkeypatch.setattr(nutrition_totals, "composition_rows", lambda _s, _tz: [{"day": day, "time": "09:00", "weight_lb": 151.0, "device": "health-connect"},
        {"day": date(2026, 6, 30), "time": "09:00", "weight_lb": 152.0, "device": "health-connect"}, {"day": date(2026, 6, 29), "time": "09:00", "weight_lb": 153.0, "device": "Some Garmin"}])
    assert [(r["day"].day, r["weight_lb"]) for r in nutrition_totals.weigh_ins(day, "UTC")] == [(30, 152.0), (1, 150.0)]


def reading(day, lb, fat, muscle):
    return {"day": day, "time": "08:00", "weight_lb": lb, "bmi": 20.0, "body": {"body_fat_pct": fat, "muscle_mass_lb": muscle}}


def test_body_compares_readings_two_weeks_apart():
    a, b, c = reading(ago(100), 150.0, 10.0, 126.0), reading(ago(5), 141.0, 8.0, 121.0), reading(ago(0), 140.0, 8.0, 120.0)
    got = nutrition_body.body([a, b, c])
    assert (got["date"], got["before"]) == (ago(0).isoformat(), ago(100).isoformat())
    assert [(p["key"], p["value"], p["before"]) for p in got["parts"]] == [("body_fat_pct", 8.0, 10.0), ("muscle_mass_lb", 120.0, 126.0)]
    assert "10 lb less than on" in got["split"] and "3.8 lb less fat and 6 lb less muscle and water" in got["split"]
    assert [h["value"] for h in got["history"]["body_fat_pct"]] == [10.0, 8.0, 8.0]
    assert set(got["history"]) == set(nutrition_body.FIELDS) and got["history"]["bmi"] == []
    assert nutrition_body.body([b, c])["split"] is None  # days apart is mostly water
    assert nutrition_body.body([{"day": ago(0), "weight_lb": 140.0}]) is None


def test_suggestions_follow_the_goal():
    day = Totals()
    big, lean = {"energy_kcal": 900.0, "protein_g": 10.0}, {"energy_kcal": 150.0, "protein_g": 35.0}
    gain, lose = (suggest.gaps(day, False, reference("male", 40), {"protein_g": 100.0}, k) for k in ("gain", "lose"))
    assert gain["protein_g"] == 100
    assert suggest.value(big, gain)[0] > suggest.value(lean, gain)[0]
    assert suggest.value(big, lose)[0] < suggest.value(lean, lose)[0]
    assert "35% of a day" in suggest.value(lean, gain)[1][0]


def test_heart_numbers_show_only_when_the_scale_gave_them():
    old, now = reading(ago(30), 150.0, 10.0, 126.0), reading(ago(0), 150.0, 10.0, 126.0)
    now["body"].update(heart_rate_bpm=70, cardiac_index=3.1, muscle_rate_pct=71.3)
    parts = {p["key"]: (p["value"], p["before"]) for p in nutrition_body.body([old, now])["parts"]}
    assert (parts["heart_rate_bpm"], parts["cardiac_index"], parts["muscle_rate_pct"]) == ((70, None), (3.1, None), (71.3, None))
    now["body"]["heart_rate_bpm"] = None
    assert "heart_rate_bpm" not in {p["key"] for p in nutrition_body.body([old, now])["parts"]}
