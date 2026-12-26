"""Supplements count toward nutrients, and toward nothing else."""

from datetime import date

import pytest

import test_nutrition_api as base
from test_nutrition_api import svc  # noqa: F401 - the service fixture

import nutrition_service
import nutrition_supplements as pills

DAY = "2026-12-22"


@pytest.fixture(autouse=True)
def fixed_today(monkeypatch):
    monkeypatch.setattr(nutrition_service, "today", lambda: date(2026, 12, 22))


def of(svc, key):  # noqa: F811
    return base._nutrient(svc.get_day(DAY)["nutrients"], key)


def add(svc, **nutrients):  # noqa: F811
    return svc.save_supplement("Pill", "1 tablet", nutrients)["id"]


def test_taking_one_adds_its_nutrients_once_and_undo_removes_them(svc):  # noqa: F811
    svc.log_intake(DAY, "lunch", food_id=1002, grams=100)
    before, kcal = of(svc, "vit_d_ug"), of(svc, "energy_kcal")
    one = add(svc, vit_d_ug=25)
    assert of(svc, "vit_d_ug") == before
    svc.take_supplements([one])
    got = svc.take_supplements([one])
    after = of(svc, "vit_d_ug")
    assert len(got["taken"]) == 1 and after["amount"] == pytest.approx(before["amount"] + 25)
    assert after["from_supplements"] == 25 and after["coverage"] == before["coverage"]
    assert of(svc, "energy_kcal") == kcal
    assert svc.untake_supplement(got["taken"][0]["entry_id"])["taken"] == []
    assert of(svc, "vit_d_ug") == before


def test_fiber_capsules_count_as_fiber(svc):  # noqa: F811
    svc.take_supplements([add(svc, fiber_g=2, iron_mg=0.2)])
    assert of(svc, "fiber_g")["from_supplements"] == 2 and "fiber_g" in [c["key"] for c in svc.supplements()["choices"]]


def test_a_vitamin_is_not_a_logged_day(svc):  # noqa: F811
    svc.take_supplements([add(svc, b12_ug=500)])
    got = svc.get_period(DAY, DAY)
    assert got["days_logged"] == 0 and got["days_left_out"] == [] and svc.get_day(DAY)["counts"] is False


def test_the_average_shares_them_over_the_counted_days(svc):  # noqa: F811
    for d in ("2026-12-20", "2026-12-21"):
        svc.log_intake(d, "lunch", food_id=1002, grams=100)
        svc.store.mark_day(date.fromisoformat(d), True)
    one = add(svc, b12_ug=500)
    svc.take_supplements([one], "2026-12-21")
    svc.take_supplements([one], "2026-12-19")  # no food that day, so not in the average
    b12 = base._nutrient(svc.get_period("2026-12-15", "2026-12-21")["daily_average"], "b12_ug")
    assert b12["from_supplements"] == 250


def test_limits_that_only_count_supplements(svc):  # noqa: F811
    one = add(svc, magnesium_mg=120, folate_dfe_ug=1600, niacin_mg=40)
    svc.take_supplements([one])
    # 1600 ug DFE is 941 ug of folic acid, under its limit of 1000.
    assert [of(svc, k)["flag"] for k in ("magnesium_mg", "folate_dfe_ug", "niacin_mg")] == [None, None, "over_upper_limit"]


def test_correcting_a_label_or_stopping_leaves_past_days_alone(svc, monkeypatch):  # noqa: F811
    one = add(svc, zinc_mg=11)
    svc.take_supplements([one])
    today = date(2026, 12, 23)
    monkeypatch.setattr(nutrition_service, "today", lambda: today)
    svc.save_supplement("Pill", "1 tablet", {"zinc_mg": 15}, supplement_id=one)
    svc.stop_supplement(one)
    assert of(svc, "zinc_mg")["from_supplements"] == 11 and svc.supplements()["supplements"] == []
    with pytest.raises(LookupError):
        svc.take_supplements([one])


def test_the_daily_total_has_them(svc):  # noqa: F811
    lines = []
    svc.totals_write = lines.extend
    svc.log_intake(DAY, "lunch", food_id=1002, grams=100)
    svc.store.mark_day(date(2026, 12, 22), True)
    lines.clear()
    svc.take_supplements([add(svc, b12_ug=500)])
    assert lines[-1][2]["b12_ug"] == 500


@pytest.mark.parametrize("given", [{}, {"protein_g": 20}, {"nope": 1}, {"zinc_mg": -1}, {"vit_d_ug": 1e9}, {"zinc_mg": float("nan")}])
def test_refuses(given):
    with pytest.raises(ValueError):
        pills.clean("Pill", "", given, "")


def test_same_name_twice_and_future_days_are_refused(svc):  # noqa: F811
    one = add(svc, zinc_mg=11)
    with pytest.raises(ValueError):
        svc.save_supplement("pill ", "", {"zinc_mg": 1})
    with pytest.raises(ValueError):
        svc.take_supplements([one], "2026-12-23")


@pytest.mark.parametrize("serving,take,times,share,words", [
    ("5 capsules", 4, 2, 1.6, "4 capsules, twice a day"), ("1 tablet", None, None, 1, "1 tablet a day"),
    ("1 tablet", 2, 1, 2, "2 tablets a day"), ("2 capsules", 1, 3, 1.5, "1 capsule, 3 times a day"),
    ("10 mL", None, 1, 1, "10 mL a day"), ("1 serving", None, 1, 1, "1 serving a day")])
def test_the_dose_is_worked_out_from_the_label_serving(serving, take, times, share, words):
    assert pills.dose({"serving": serving, "take": take, "times": times}) == (share, words)


class TestDaily:
    def on(self, svc, monkeypatch, day):  # noqa: F811
        monkeypatch.setattr(nutrition_service, "today", lambda: date(2026, 12, day))

    def took(self, svc, day):  # noqa: F811
        return [t["supplement_id"] for t in svc.supplements(f"2026-12-{day}")["taken"]]

    def test_off_unless_turned_on(self, svc, monkeypatch):  # noqa: F811
        add(svc, zinc_mg=11)
        assert svc.food_settings()["supplements_daily"] is False and self.took(svc, 22) == []

    def test_counts_each_day_from_then_and_an_untick_sticks(self, svc, monkeypatch):  # noqa: F811
        one = add(svc, zinc_mg=11)
        self.on(svc, monkeypatch, 24)
        svc.set_food_settings({"supplements_daily": True})
        assert svc.food_settings()["supplements_daily"] is True
        self.on(svc, monkeypatch, 26)
        assert [self.took(svc, d) for d in (23, 24, 25, 26)] == [[], [one], [one], [one]]
        svc.untake_supplement(svc.supplements("2026-12-25")["taken"][0]["entry_id"])
        svc._filled = None  # as after a restart
        assert self.took(svc, 25) == [] and self.took(svc, 26) == [one]
        svc.take_supplements([one], "2026-12-25")
        assert self.took(svc, 25) == [one]

    def test_turning_it_off_and_on_leaves_the_gap_empty(self, svc, monkeypatch):  # noqa: F811
        one = add(svc, zinc_mg=11)
        svc.set_food_settings({"supplements_daily": True})
        self.on(svc, monkeypatch, 23)
        svc.set_food_settings({"supplements_daily": False})
        self.on(svc, monkeypatch, 25)
        svc.set_food_settings({"supplements_daily": True})
        assert [self.took(svc, d) for d in (23, 24, 25)] == [[one], [], [one]]

    def test_a_new_dose_changes_today_but_not_yesterday(self, svc, monkeypatch):  # noqa: F811
        svc.set_food_settings({"supplements_daily": True})
        one = svc.save_supplement("Fiber", "5 capsules", {"fiber_g": 2})["id"]
        self.on(svc, monkeypatch, 23)
        svc.save_supplement("Fiber", "5 capsules", {"fiber_g": 2}, supplement_id=one, take=4, times=2)
        assert [svc.supplements(f"2026-12-{d}")["taken"][0]["amounts"]["fiber_g"] for d in (22, 23)] == [2, 3.2]
        # An older app that doesn't send the dose keeps it.
        assert svc.save_supplement("Fiber", "5 capsules", {"fiber_g": 2}, supplement_id=one)["dose"] == "4 capsules, twice a day"
