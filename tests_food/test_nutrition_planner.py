"""The week planner: only empty meals, leftovers in time, and what it aims for."""
import importlib
import sys
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "food"))
plan = importlib.import_module("nutrition_planner")
MON = date(2026, 12, 28)


def _dish(i, kcal=600, makes=4, kinds=("main",), sodium=500, **more):
    return plan.Dish(i, f"Dish {i}", {"energy_kcal": kcal, "protein_g": 30, "sodium_mg": sodium, "fiber_g": more.pop("fiber", 5)}, makes, set(kinds), ["a", "b"], **more)


def _slots(days=4, meals=("Lunch", "Dinner")):
    return [(MON + timedelta(days=i), m) for i in range(days) for m in meals]


def _week(dishes, slots=None, fixed=None, **more):
    p = plan.Planner(dishes, slots or _slots(), fixed or {}, {"protein_g": 80, "fiber_g": 30}, more.pop("kcal", 2000), 2300, **more)
    return plan.propose(p, str)


def test_what_a_recipe_can_be():
    big = {"energy_kcal": 555, "protein_g": 19}
    assert plan.kinds(["side", "chinese"], big) == {"main"} and plan.kinds(["side dish"], {"energy_kcal": 254, "protein_g": 10}) == {"side"}
    assert plan.kinds(["dessert"], big) == {"snack"} and plan.kinds(["Breakfast"], big) == {"breakfast"}
    assert plan.kinds(["dip"], big) == set() and plan.kinds([], big, sauce=True) == set() and plan.kinds([], {"energy_kcal": 90}) == {"side"}


def test_the_same_seed_gives_the_same_week():
    dishes = [_dish(i) for i in range(1, 7)]
    assert _week(dishes, seed=3) == _week(dishes, seed=3) != _week(dishes, seed=4)


def test_every_empty_meal_is_filled_and_no_other():
    got = _week([_dish(i) for i in range(1, 7)], [(MON, "Dinner")], {MON: ({"energy_kcal": 500}, ["Lunch"])})
    assert [(m["date"], m["meal"]) for m in got["meals"] if not m["side"]] == [("2026-12-28", "Dinner")]
    assert got["days"][0]["kcal"] > 500 and got["days"][0]["aim_kcal"] == 1300
    assert _week([_dish(1, kinds=("snack",))])["empty"] == ["Dinner", "Lunch"]


def test_leftovers_are_never_eaten_late():
    p = plan.Planner([], _slots(7, ("Dinner",)), {}, {}, None, 2300)
    d = _dish(1, makes=7)
    when, times, _ = p.cooking([plan.Meal(d)] * 7)
    assert times == 2 and all((day - when[(i, 1)]).days <= plan.KEEP_DAYS for i, (day, _) in enumerate(p.slots))


def test_a_pot_in_the_fridge_comes_first():
    d = _dish(1, left=2, until=MON + timedelta(days=1))
    p = plan.Planner([d], _slots(3, ("Dinner",)), {}, {}, None, 2300)
    when, times, _ = p.cooking([plan.Meal(d)] * 3)
    assert times == 1 and when[(0, 1)] < MON and when[(2, 1)] == MON + timedelta(days=2)


def test_it_leans_to_what_was_asked_and_away_from_salt():
    dishes = [_dish(1), _dish(2), _dish(3, asked={"salmon"}), _dish(4, sodium=2600)]
    got = _week(dishes, asked=["salmon", "quinoa"])
    names = {m["name"] for m in got["meals"]}
    assert "Dish 3" in names and "Dish 4" not in names and got["not_found"] == ["quinoa"]


def test_it_reaches_the_calories_when_it_can():
    got = _week([_dish(i) for i in range(1, 6)] + [_dish(9, 130, 1, ("side",), 1)])
    assert all(abs(d["kcal"] / d["aim_kcal"] - 1) < 0.2 for d in got["days"])


def test_only_what_is_missing_is_bought():
    got = _week([_dish(1, missing={"leek": "leeks"}), _dish(2, missing={"leek": "leeks"})])
    assert got["buy"] == ["leeks"]


def test_the_freezer_waits_its_turn():
    d = _dish(1, left=1, until=MON, frozen=2, missing={"leek": "leeks"})
    p = plan.Planner([d], _slots(4, ("Dinner",)), {}, {}, None, 2300)
    week = [plan.Meal(d)] * 4
    when, times, _ = p.cooking(week)
    assert times == 1 and [when[(i, 1)] == plan.FREEZER for i in range(4)] == [False, True, True, False]
    assert p.cooked(week[:3], when) == {} and list(p.cooked(week, when)) == [1]
    # One portion at a time, so nothing is bought or cooked for these.
    got = _week([d], _slots(3, ("Dinner",)), kcal=1714)
    assert got["buy"] == [] and [m["note"][:18] for m in got["meals"]][1:] == ["From your freezer."] * 2


def test_a_glass_of_what_they_have_fills_what_is_short():
    dishes = [_dish(i, 700) for i in range(6)]
    oat = plan.Drink(-11, "oat milk", {"energy_kcal": 120, "calcium_mg": 350, "sodium_mg": 100}, 3, date(2026, 12, 30), ["oat milk"])
    def week(drinks, **targets):
        p = plan.Planner(dishes, _slots(4), {}, {"protein_g": 80, **targets}, 2000, 2300)
        return plan.propose(p, str, drinks)
    got = week([oat], calcium_mg=1000)
    poured = [m for m in got["meals"] if m.get("food_id") == -11]
    assert poured and sum(m["servings"] for m in poured) <= 3 and all(m["date"] <= "2026-12-30" and m["grams"] == 240 and m["servings"] <= 2 for m in poured)
    assert all(m["tandoor_id"] is None and m["side"] for m in poured) and [m["date"] for m in got["meals"]] == sorted(m["date"] for m in got["meals"])
    assert not [m for m in week([oat])["meals"] if m.get("food_id")], "nothing it fills is short"
