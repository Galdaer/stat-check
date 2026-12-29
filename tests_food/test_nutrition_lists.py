"""Low FODMAP and low histamine: every food finds what it should, and nothing it shouldn't."""

import pytest

import nutrition_barcode as barcode
import nutrition_diet as diet
import nutrition_kroger as kroger
import nutrition_lists as lists

FODMAP, HISTAMINE = lists.FODMAP, lists.HISTAMINE


def on(x, level=None):
    return {f"{x.key}.{f.key}": level or x.start(f) for f in x.foods if x.start(f) != "off"}


def test_the_lists_are_whole():
    for x in lists.LISTS.values():
        keys = [f.key for f in x.foods]
        assert len(keys) == len(set(keys))
        assert all(f.words or f.like for f in x.foods) and all(f.named is None or 1 <= f.named <= x.of for f in x.foods)
        assert all(len(t) <= 330 for t in x.about) and all(doi.startswith("10.") for _, doi in x.sources)
    assert not any(k.startswith(("fodmap", "histamine")) for k in diet.MAIN)


def test_where_each_starts():
    assert on(FODMAP)["fodmap.garlic"] == "strict" and on(FODMAP)["fodmap.okra"] == "prefer" and "fodmap.almond" not in on(FODMAP)
    assert on(FODMAP)["fodmap.polyol"] == "strict" and on(FODMAP)["fodmap.broccoli"] == "strict"
    assert on(HISTAMINE)["histamine.wine"] == "strict" and on(HISTAMINE)["histamine.egg"] == "prefer" and "histamine.meat" not in on(HISTAMINE)


@pytest.mark.parametrize("key,no,fine", [
    ("fodmap.garlic", ["garlic powder", "garlic cloves, minced", "garlic aioli"], ["garlic-infused oil", "garlic infused olive oil", "ginger"]),
    ("fodmap.onion", ["yellow onion", "onion powder", "shallots"], ["green onions", "spring onion"]),
    ("fodmap.scallion", ["green onions", "scallions"], ["onion"]),
    ("fodmap.wheat", ["all-purpose flour", "spaghetti", "rye bread", "pearl barley"], ["rice flour", "buckwheat", "rice noodles", "corn tortillas", "soy sauce", "everything but the bagel seasoning"]),
    ("fodmap.beans", ["black beans", "chickpeas", "red lentils", "black-eyed peas"], ["green beans", "vanilla bean", "bean sprouts", "peas"]),
    ("fodmap.peas", ["frozen peas", "sugar snap peas"], ["chickpeas", "split peas", "peanuts", "pear"]),
    ("fodmap.soy", ["edamame", "soy milk"], ["soy sauce", "firm tofu", "soybean oil"]),
    ("fodmap.milk", ["whole milk", "Greek yogurt", "heavy cream", "vanilla ice cream"], ["lactose-free milk", "almond milk", "coconut milk", "dairy-free Greek yogurt", "butter", "cream of tartar", "parmesan"]),
    ("fodmap.soft_cheese", ["ricotta", "cream cheese"], ["cheddar", "vegan cream cheese"]),
    ("fodmap.apple", ["apples", "unsweetened applesauce", "apple cider"], ["apple cider vinegar", "pineapple"]),
    ("fodmap.pear", ["pears"], ["prickly pear", "pearl couscous"]),
    ("fodmap.plum", ["prunes"], ["plum tomatoes"]),
    ("fodmap.cherry", ["cherries"], ["cherry tomatoes"]),
    ("fodmap.dried_fruit", ["pitted dates", "raisins"], ["grapes"]),
    ("fodmap.honey", ["raw honey"], ["honeydew melon"]),
    ("fodmap.polyol", ["sorbitol", "xylitol"], ["sugar"]),
    ("histamine.wine", ["dry white wine", "sherry"], ["red wine vinegar", "swine"]),
    ("histamine.beer", ["beer", "pale ale"], ["root beer", "ginger ale", "kale"]),
    ("histamine.aged_cheese", ["sharp cheddar", "grated parmesan"], ["cream cheese", "vegan cheese", "vegan cheddar shreds", "romano beans"]),
    ("histamine.fish", ["tuna", "salmon fillet"], ["chicken"]),
    ("histamine.tomato", ["cherry tomatoes", "tomato paste", "ketchup"], ["potato"]),
    ("histamine.citrus", ["lemon juice", "limes"], ["orange bell pepper", "lemongrass", "lemon thyme"]),
    ("histamine.tea", ["green tea"], ["steak", "teaspoon"]),
    ("histamine.yogurt", ["plain yogurt"], ["dairy-free yogurt", "dairy-free vanilla yogurt"]),
    ("histamine.olives", ["kalamata olives"], ["olive oil"]),
    ("histamine.nuts", ["walnuts"], ["water chestnuts", "nutmeg"]),
])
def test_what_each_finds(key, no, fine):
    assert {n: diet.find(key, n.casefold()) for n in no if not diet.find(key, n.casefold())} == {}
    assert {n: diet.find(key, n.casefold()) for n in fine if diet.find(key, n.casefold())} == {}


def test_a_recipe_goes_by_the_level_of_each_food():
    d = {"fodmap.garlic": "strict", "fodmap.okra": "prefer"}
    assert diet.recipe([("garlic", ""), ("rice", "")], d)["contains"] == ["garlic"]
    got = diet.recipe([("okra", ""), ("rice", "")], d)
    assert got["verdict"] == "ok" and got["avoid"] == ["fodmap.okra"]
    assert diet.recipe([("garlic", "")], {"fodmap.garlic": "off"} and {})["verdict"] == "ok"


def test_what_may_have_garlic_unsaid_is_for_the_label():
    d = {"fodmap.garlic": "strict"}
    assert diet.recipe([("chicken broth", "")], d)["verdict"] == "check" and diet.recipe([("soy sauce", "")], d)["verdict"] == "ok"
    assert diet.recipe([("gluten-free bread", "")], {"fodmap.wheat": "strict"})["verdict"] == "check"


def test_a_scan_names_the_food():
    listing = "TOMATOES, WATER, ONION POWDER, SALT, INULIN (CHICORY ROOT FIBER)"
    assert set(barcode.breaks(listing, [], on(FODMAP))) == {"fodmap.onion", "fodmap.inulin"}
    assert "This listing shows onions and shallots (onion)." in barcode.warnings(listing, [], on(FODMAP))


def test_kroger_leaves_out_a_strict_one_and_marks_a_preference():
    def product(listed):
        return {"nutritionInformation": [{"ingredientStatement": listed}]}
    d = on(FODMAP)
    assert not kroger.clears(product("Almonds, honey, salt"), d) and kroger.clears(product("Peanuts, salt"), d) and not kroger.clears(product(""), d)
    assert kroger.breaks(product("okra, oil"), "fodmap.okra")


def test_a_long_list_is_said_by_its_name():
    assert diet.said(["gluten", *on(FODMAP, "strict")]) == "gluten or high-FODMAP foods"
    assert diet.said(["fodmap.garlic", "fodmap.onion"], "and") == "garlic and onions and shallots"
    assert len(diet.ask_label({**on(FODMAP), **on(HISTAMINE), "gluten": "strict"})) < 200


def test_the_setting_keeps_them_and_refuses_a_made_up_one():
    assert diet.clean_diet({"fodmap.garlic": "strict", "fodmap.okra": "off", "dairy": "prefer"}) == {"dairy": "prefer", "fodmap.garlic": "strict"}
    with pytest.raises(ValueError):
        diet.clean_diet({"fodmap.steak": "strict"})
