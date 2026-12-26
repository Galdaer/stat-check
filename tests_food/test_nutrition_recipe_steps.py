"""New Tandoor recipes: each ingredient on the step that uses it."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "food"))

import tandoor_client as tc  # noqa: E402
from tandoor_steps import allocate, spread  # noqa: E402


@pytest.mark.parametrize("food, steps, at", [
    ("Garlic", ["Heat the pan.", "Add the garlic."], 1),
    ("granulated sugar", ["Boil water.", "Stir in the sugar."], 1),
    ("broccoli florets", ["Boil water.", "Blanch your broccoli."], 1),
    ("red potatoes", ["Heat the oven.", "Dice the potato."], 1),
    ("minced garlic", ["Heat.", "Fry the garlic."], 1),
    ("salt to taste", ["Heat.", "Add salt."], 1),
    ("cloves", ["Heat.", "Fry the garlic."], 1),
    ("amaretto or other spirit", ["Heat.", "Pour in the amaretto."], 1),
    ("olive oil", ["Whisk the oil.", "Drizzle with olive oil."], 1),  # the whole name wins over an earlier part
    ("salt", ["Use salted butter.", "Bake."], None),
    ("soy sauce", ["Make the dressing.", "Pour the sauce over."], None),  # which sauce?
    ("half and half", ["Cut in half.", "Add the half and half."], 1),
    ("saffron", ["Heat.", "Stir."], None),
    ("paprika", ["Dice the potatoes.", "Toss with the remaining ingredients."], 1),
    ("", ["Heat.", "Stir."], None),
])
def test_finds_the_step(food, steps, at):
    assert allocate([food], steps) == [at]


def test_a_food_listed_twice_goes_to_both_steps():
    steps = ["Coat in cornstarch.", "Fry.", "Thicken with the cornstarch."]
    assert allocate(["cornstarch", "cornstarch"], steps) == [0, 2]
    assert allocate(["cornstarch"] * 3, steps) == [0, 2, 2]


def test_another_ingredients_name_is_not_this_one():
    assert allocate(["bell pepper", "black pepper"], ["Dice the bell pepper.", "Season with pepper."]) == [0, 1]
    assert allocate(["sesame oil", "vegetable oil"], ["Mix in sesame oil.", "Heat the oil."]) == [0, 1]


def test_the_description_tandoor_puts_first_does_not_count():
    assert allocate(["garlic"], ["*A garlic lover's dream.*  \n\nBoil water.", "Fry the garlic."]) == [1]


def _food(name):
    return {"food": {"name": name}, "amount": 1}


def test_spread_numbers_each_step_and_loses_nothing():
    steps = [{"instruction": "Boil the rice.", "ingredients": [_food("egg"), _food("rice"), _food("saffron"),
                                                               _food("scallions")]},
             {"instruction": "Fry the egg and scallions.", "ingredients": []}]
    assert spread(steps) == ["saffron"]
    assert [[(i["food"]["name"], i["order"]) for i in s["ingredients"]] for s in steps] == \
        [[("rice", 0)], [("egg", 0), ("saffron", 1), ("scallions", 2)]]


def test_mostly_unnamed_ingredients_stay_first():
    steps = [{"instruction": "Mix the sauce.", "ingredients": [_food("soy sauce"), _food("honey"), _food("egg")]},
             {"instruction": "Fry the egg.", "ingredients": []}]
    assert spread(steps) == ["soy sauce", "honey"]
    assert [[i["food"]["name"] for i in s["ingredients"]] for s in steps] == [["soy sauce", "honey"], ["egg"]]


def test_spread_leaves_a_shared_out_or_one_step_recipe_alone():
    shared = [{"instruction": "Fry the egg.", "ingredients": [_food("rice")]},
              {"instruction": "Add rice.", "ingredients": [_food("egg")]}]
    one = [{"instruction": "Fry the egg.", "ingredients": [_food("egg")]}]
    for steps in (shared, one, []):
        before = [dict(s, ingredients=list(s["ingredients"])) for s in steps]
        assert spread(steps) == [] and steps == before


class Fake:
    def __init__(self, draft=None):
        self.draft, self.saved = draft, None

    def request(self, method, path, json=None, **kwargs):
        if path == "recipe-from-source/":
            return {"recipe": self.draft, "images": []}
        self.saved = json
        return {"id": 7, "name": json["name"]}

    def list(self, path, params=None):
        return []

    def placed(self):
        return [[i["food"]["name"] for i in s["ingredients"]] for s in self.saved["steps"]]


def test_import_from_a_page():
    t = Fake({"name": "Eggs", "keywords": [], "steps": [
        {"instruction": "Heat the oil.", "ingredients": [_food("olive oil"), _food("eggs"), _food("love")]},
        {"instruction": "Fry the eggs.", "ingredients": []}]})
    out = tc.import_url(t, "https://example.test/eggs")
    assert out == {"id": 7, "name": "Eggs", "created": True, "unplaced": ["love"]}
    assert t.placed() == [["olive oil"], ["eggs", "love"]]


def test_a_recipe_from_chat_can_say_the_step():
    t = Fake()
    out = tc.create(t, {"name": "Eggs", "steps": ["Heat the oil.", "Fry the eggs."], "ingredients": [
        {"food": "oil", "amount": 1}, {"food": "love", "step": 2}, "eggs"]})
    assert out == {"id": 7, "name": "Eggs", "created": True}
    assert t.placed() == [["oil"], ["love", "eggs"]]
    for bad in (0, 3, "2", True):
        with pytest.raises(ValueError, match="step must be"):
            tc.create(Fake(), {"name": "Eggs", "steps": ["a", "b"], "ingredients": [{"food": "x", "step": bad}]})
