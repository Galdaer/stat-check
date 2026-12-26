"""Ingredient lines to foods and grams, without an AI."""
import importlib
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "food"))
nm = importlib.import_module("nutrition_match")

FOODS = {1: ("Garlic, raw", []), 2: ("Onions, raw", [{"description": "1.0 cup, chopped", "grams": 160.0}]),
         3: ("Oil, olive, salad or cooking", [{"description": "1.0 tablespoon", "grams": 13.5}]),
         4: ("Tomatoes, red, ripe, canned, packed in tomato juice", []), 5: ("Tomatoes, red, ripe, raw, year round average", []),
         6: ("Wheat flour, white, all-purpose, enriched, unbleached", [{"description": "1.0 cup", "grams": 125.0}]),
         7: ("Cream, fluid, heavy whipping", [{"description": "1.0 cup, whipped", "grams": 120.0}, {"description": "1.0 cup, fluid", "grams": 238.0}]),
         8: ("Butter, salted", [{"description": "1.0 tbsp", "grams": 14.2}])}
GET = {i: {"id": i, "description": d, "portions": p} for i, (d, p) in FOODS.items()}
MATCHER = nm.Matcher(GET.values())


def _one(text, known=None):
    return nm.match([text], MATCHER, known or {}, lambda ids: {i: GET[i] for i in ids})[0]


@pytest.mark.parametrize("text,food,grams", [
    ("2 cloves garlic, minced", 1, 6), ("1/2 medium yellow onion", 2, 55), ("1 cup onion, chopped", 2, 160), ("2 tbsp olive oil", 3, 27),
    ("1 1/2 lb onions", 2, 680.4), ("15 oz can diced tomatoes", 4, 425.2), ("2 14-oz cans diced tomatoes", 4, 793.8), ("1 cup heavy cream", 7, 238)])
def test_sure_lines(text, food, grams):
    got = _one(text)
    assert (got["food_id"], got["sure"]) == (food, True) and got["grams"] == pytest.approx(grams, abs=0.5)


def test_it_says_when_it_is_not_sure():
    for text in ("2 cups gluten-free all purpose flour", "2 tbsp dairy-free butter", "2 tbsp olive oil (half absorbed)", "6-8 cloves garlic", "1 bunch zorblax"):
        assert not _one(text)["sure"], text
    salt = _one("Garlic, to taste")
    assert salt["skip"] and salt["grams"] is None and _one("3 tbsp water")["skip"]


def test_tandoors_split_lines():
    assert nm.written({"amount": 1.25, "unit": "lb/", "food": "570 g gold potatoes", "note": "sliced"}) == "1.25 lb gold potatoes, sliced"
    assert nm.read("1.5 lb / 750 g chicken thigh fillets").grams == pytest.approx(680.4)
    assert nm.read("1 tsp + 1 tbsp oil").ml == pytest.approx(19.72) and nm.read("½ cup oil").ml == pytest.approx(118.3)
    assert nm.written({"amount": 0, "unit": None, "food": "Salt", "note": None}) == "Salt"


def test_what_they_confirmed_comes_first():
    known = nm.learn([{"original_text": "2 tbsp yellow zorblax", "food_id": 8, "grams": 20}, {"original_text": "1 cup diced onions, about", "food_id": 5, "grams": 1}])
    got = _one("1 tbsp yellow zorblax", known)
    assert (got["food_id"], got["grams"], got["sure"], got["yours"]) == (8, 10, True, True)
    assert len(known) == 1  # an "about" line teaches nothing
