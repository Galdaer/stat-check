"""What the Eat tab says about food the meal plan still needs."""
import importlib
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "food"))
res = importlib.import_module("nutrition_reserve")
suggest = importlib.import_module("nutrition_suggest")
SAT = date(2026, 12, 26)


def _meal(name, day="2026-12-28", tid=None, **more):
    return {"name": name, "date": day, "meal": "Dinner", "tandoor_id": tid, "note": None, "eaten": False, "left": None, "batch_id": None, **more}


def _have(food, amount, unit, location="Fridge"):
    return {"food": food, "amount": amount, "unit": unit, "location": location, "days_left": None, "use_by": None}


def _holds(meals, needs=None, pantry=(), batches=(), recipes=()):
    return res.holds(SAT, meals, needs or {}, list(pantry), suggest.SNACKS, list(batches), list(recipes))


def test_amounts():
    assert res.read("1/3 cup")[0] == "ml" and round(res.read("1/3 cup")[1]) == 79
    assert round(res.read("1 1/2 lb")[1]) == 680 and res.read("2") == ("count", 2.0) and res.read("1 bunch") is None and res.read("") is None


def test_a_snack_the_plan_needs():
    needs = {3: [{"food": "salted cashews", "amount": "1 cup"}]}
    meals = [_meal("Cashew chicken", tid=3)]
    short = _holds(meals, needs, [_have("cashews", 8, "oz")])["snack:cashew"]
    assert short["short"] and short["note"] == "Save the cashews for Cashew chicken, dinner on Monday."
    assert not _holds(meals, needs, [_have("cashews", 21, "oz")])["snack:cashew"]["short"]
    unsure = _holds(meals, needs, [_have("cashews", 1, "container")])["snack:cashew"]
    assert unsure["short"] and unsure["note"].startswith("Leave enough cashews")
    assert _holds([{**meals[0], "eaten": True}], needs, [_have("cashews", 8, "oz")]) == {}
    # Cooked already, so nothing more comes out of the pantry.
    assert _holds([_meal("Cashew chicken", tid=3, left=2.0, batch_id=9)], needs, [_have("cashews", 8, "oz")]) == {}


def test_a_dish_planned_twice_is_cooked_once():
    needs = {3: [{"food": "cashews", "amount": "4 oz"}]}
    meals = [_meal("Stir fry", tid=3), _meal("Stir fry", "2026-12-29", 3)]
    assert len(res.coming(meals, needs, set())) == 1
    assert res.coming([_meal("Stir fry (leftovers)", tid=3)], needs, set()) == []


def test_sides_in_the_title_and_meals_without_a_recipe():
    got = res.coming([_meal("Salmon + quinoa + green beans", tid=4), _meal("2 apples")], {4: [{"food": "salmon", "amount": "1 lb"}]}, set())
    assert [(n["food"], n["amount"]) for n in got] == [("salmon", "1 lb"), ("quinoa", ""), ("green beans", ""), ("2 apples", "2")]


def test_a_recipe_that_would_take_the_salmon():
    needs = {4: [{"food": "salmon filets", "amount": "1 lb"}]}
    rs = [{"key": "recipe:t8", "name": "Tacos", "ingredients": [("1 lb salmon", "")]},
          {"key": "recipe:idea-x", "name": "Bowl", "ingredients": [("salmon filet", "")], "grams": [170]},
          {"key": "recipe:t4", "name": "Salmon", "ingredients": [("1 lb salmon", "")]}]
    meals = [_meal("Salmon", tid=4)]
    got = _holds(meals, needs, [_have("salmon filets", 1, "lb")], recipes=rs)
    assert got["recipe:t8"]["short"] and got["recipe:idea-x"]["short"]
    assert got["recipe:t4"] == {"note": "On your plan: dinner on Monday.", "short": False}
    plenty = _holds(meals, needs, [_have("salmon filets", 1, "lb"), _have("salmon filets", 1, "lb", "Freezer")], recipes=rs)
    assert set(plenty) == {"recipe:t4"}


def test_a_staple_is_not_worth_a_word_on_a_recipe():
    needs = {4: [{"food": "honey", "amount": "2 tbsp"}]}
    r = [{"key": "recipe:t8", "name": "Tea", "ingredients": [("1 tbsp honey", "")]}]
    assert _holds([_meal("Ham", tid=4)], needs, [_have("Honey", 1, "container", "Pantry")], recipes=r) == {}


def test_leftovers_the_plan_counts_on():
    b = [{"key": "recipe:t3", "batch_id": 9, "left": 2.0}]
    monday = _meal("Stew", tid=3, batch_id=9, left=2.0, log_portions=1.0)
    assert not _holds([monday], batches=b)["recipe:t3"]["short"]
    both = _holds([monday, {**monday, "date": "2026-12-29"}], batches=b)["recipe:t3"]
    assert both["short"] and "All that's left" in both["note"]
    assert _holds([{**monday, "date": "2026-12-26"}], batches=b)["recipe:t3"]["note"] == "On today's plan: dinner."


def test_saved_food_goes_last_even_a_favorite():
    cards = [{"key": "a", "title": "A", "check": [], "score": 9, "save": True}, {"key": "b", "title": "B", "check": [], "score": 0}]
    assert [c["key"] for c in suggest._ranked(cards, {"a": "favorite"})] == ["b", "a"]
