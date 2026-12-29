"""A scan warns about the foods someone never eats, not only their diet."""

from nutrition_barcode import never_in
from nutrition_suggest import never_match


def look(ingredients, never, name=""):
    return never_in(ingredients, name, never, never_match)


def test_names_the_food_and_points_at_it():
    said, words = look("Water, dried mushrooms, sea salt (contains yeast)", ["mushroom", "olives"])
    assert said == ["This listing shows mushroom, which you never eat."] and words == ["dried mushrooms"]


def test_a_group_covers_its_foods():
    assert look("Oats, walnuts and honey", ["nuts"])[1] == ["walnuts"]


def test_the_name_is_checked_when_there_is_no_list():
    assert look("", ["mushroom"], "Cream of mushroom soup")[0] == ["This name shows mushroom, which you never eat."]


def test_two_words_must_be_in_one_ingredient():
    assert look("Turkey, chicken breast", ["turkey breast"]) == ([], [])


def test_nothing_never_eaten_says_nothing():
    assert look("Mushrooms, salt", [], "Mushrooms") == ([], [])
