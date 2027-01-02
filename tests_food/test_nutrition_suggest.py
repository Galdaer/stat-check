"""Gluten/dairy check and food suggestions in nutrition-api."""
import os
import re
import sys
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "../food"))
import nutrition_diet as diet  # noqa: E402
import nutrition_ideas as ideas  # noqa: E402
import nutrition_kroger as kroger  # noqa: E402
import nutrition_places as places  # noqa: E402
import nutrition_suggest as suggest  # noqa: E402
import tandoor_client  # noqa: E402
from nutrition_core import Totals  # noqa: E402
from nutrition_dri import reference  # noqa: E402


STRICT = {"gluten": "strict", "dairy": "strict"}


@pytest.mark.parametrize("name,verdict", [
    # contains it, or usually does
    ("All-Purpose Flour", "no"), ("rustic bread", "no"), ("Soy sauce", "no"), ("light soy sauce (or all purpose)", "no"),
    ("Oyster Sauce", "no"), ("Shaoxing wine", "no"), ("small flour tortillas", "no"), ("spelt flour", "no"),
    ("Panko breadcrumbs", "no"), ("Jiffy Corn Muffin Mix", "no"), ("Homemade Pie Crust Recipe", "no"),
    ("cubed bread", "no"), ("malt vinegar", "no"), ("Naan", "no"), ("whole milk", "no"), ("lactose-free milk", "no"),
    ("Heavy Cream", "no"), ("(30 g) ghee or butter, ", "no"), ("olive oil or butter for frying", "no"),
    ("Greek yogurt", "no"), ("plain yoghurt", "no"), ("crumbled feta cheese", "no"), ("shredded parmesan", "no"),
    ("aged blue cheese", "no"), ("mozzarella", "no"), ("Buttermilk", "no"), ("gluten-free bread with butter", "no"),
    # the label decides
    ("Soy sauce made from soy (tamari)", "check"), ("Soy sauce made from soy and wheat (shoyu)", "no"),
    ("tamari", "check"), ("chicken broth", "check"), ("2/3 cup chicken broth (GF)", "check"), ("Sriracha", "check"),
    ("1 tbsp GF oyster sauce", "check"), ("Curry powder", "check"), ("dijon or spicy mustard", "check"),
    ("vegan mayo", "check"), ("bacon", "check"), ("Worcestershire Sauce", "check"), ("Dr. Pepper", "check"),
    ("gluten-free bread", "check"), ("vegan butter", "check"), ("corn tortillas", "check"), ("rolled oats", "check"),
    # plain
    ("can coconut milk", "ok"), ("unsweetened plain almond milk", "ok"), ("eggs", "ok"), ("Eggplant", "ok"),
    ("Cornstarch", "ok"), ("salmon filets", "ok"), ("red potatoes", "ok"), ("Sesame Oil", "ok"), ("Rice", "ok"),
    ("1 lb Kroger beef for stir fry", "ok"), ("1 tbsp dry sherry (for Chinese cooking wine)", "ok"),
    ("butternut squash", "ok"), ("cloves", "ok"), ("chopped peanuts", "ok"),
    # never guessed
    ("xanthan blend 7", "unknown"), ("Mystery mix", "unknown"), ("", "unknown")])
def test_ingredient(name, verdict):
    assert diet.ingredient(name, "", STRICT)["verdict"] == verdict


def test_a_note_can_only_add_doubt():
    assert diet.ingredient("Cornstarch", "or flour", STRICT)["verdict"] == "check"
    assert diet.ingredient("tamari", "replaces soy sauce", STRICT)["verdict"] == "check"
    assert diet.ingredient("dry sherry", "replaces Shaoxing wine; more if needed", STRICT)["verdict"] == "ok"
    assert diet.ingredient("butter", "or use oil to keep it dairy-free", STRICT)["verdict"] == "no"


@pytest.mark.parametrize("name", ["dairy-free plant butter", "dairy-free cheddar shreds", "dairy-free cream cheese", "dairy-free Greek yogurt", "Dairy free feta crumbles", "certified gluten-free rolled oats",
                                  "gluten free oats", "GF tamari", "tamari (GF)", "gluten-free soy sauce", "nutritional yeast"])
def test_a_claim_in_the_name_is_enough(name):
    assert diet.ingredient(name, "", STRICT) == {"verdict": "ok", "has": {}}


@pytest.mark.parametrize("name", ["vegan sour cream", "non-dairy vanilla ice cream", "plant-based butter", "unsweetened oat milk",  # not claims that settle it
                                  "gluten-free bread", "gluten-free flour tortillas",  # settled for one, not the other
                                  "GF tamari and soy sauce", "gluten-free crepe", "soy sauce (gluten-free if needed), gluten-free", "nutritional yeast seasoning"])
def test_what_a_claim_leaves_open_is_still_asked(name):
    assert diet.ingredient(name, "", STRICT) == {"verdict": "check", "has": {}}


def test_a_claim_settles_only_its_own_rule():
    assert diet.ingredient("gluten-free bread", "", ["gluten"])["verdict"] == "ok" and diet.ingredient("gluten-free bread", "", ["dairy"])["verdict"] == "check"
    assert diet.ingredient("not gluten-free bread", "", ["gluten"])["verdict"] != "ok" and "gluten" in diet.ingredient("brewer's yeast", "", ["gluten"])["has"]
    assert diet.recipe([("dairy-free cheddar shreds", "")], STRICT, lambda n: {"dairy"})["verdict"] == "no", "its ingredient list goes first"


def test_a_scanned_food_is_judged_by_its_list():
    def verdict(name, broken, food="plant butter"):
        got = diet.recipe([(name, "")], STRICT, lambda n: broken if n == food else None)
        return got["verdict"]
    assert diet.recipe([("plant butter", "")], STRICT)["verdict"] == "check", "not dairy, but read the label"
    assert verdict("plant butter", set()) == "check"  # clean, but never called fine
    assert verdict("plant butter", {"dairy"}) == "no" and verdict("oat milk", {"gluten"}, "oat milk") == "no"
    assert verdict("butter", set()) == "no"  # another food keeps its own verdict
    assert verdict("olive oil", {"dairy"}, "olive oil") == "no" and verdict("plant butter", {"sesame"}) == "check"


@pytest.mark.parametrize("name", ["Everything But The Bagel seasoning", "everything bagel seasoning", "bagel seasoning"])
def test_bagel_seasoning_has_no_bagel(name):
    assert diet.ingredient(name, "", STRICT) == {"verdict": "check", "has": {}}
    assert diet.ingredient("everything bagel", "", STRICT)["verdict"] == "no"


@pytest.mark.parametrize("name", ["plant butter and milk", "egg plant with butter", "lactose-free milk", "lactose-free cheddar", "dairy-free lactose-free cheese", "dairy-free cookies and butter",
                                  "dairy-free cookies with cream", "dairy-free cookies, cheddar", "vegan or regular butter", "dairy-free butter, milk", "butter (dairy-free if needed)",
                                  "vegan sausage & cheese", "dairy-free cookies / butter", "oat milk and cream"])
def test_the_claim_covers_nothing_else(name):
    assert "dairy" in diet.ingredient(name, "", STRICT)["has"]


@pytest.mark.parametrize("name", ["1/4 tsp salt in crust, 1/2 tsp in filling", "2 eggs in crust, 1 for egg wash", "3 eggs for the pie crust", "2 bay leaves", "1 tbsp gochugaru",
                                  "1/2 cup ground flaxseed", "21 g Dutch-processed cocoa", "50 g dried cherries", "pumpkin pie spice", "2 apples for pie",
                                  "2/3 cup creamy peanut butter", "white truffle oil", "pistachio paste", "dried tart cherries", "1 lb ground beef for meatballs"])
def test_a_plain_food_is_fine_wherever_it_goes(name):
    assert diet.ingredient(name, "", STRICT) == {"verdict": "ok", "has": {}}


@pytest.mark.parametrize("name", ["crust", "pie crust", "salmon in crust", "flour for the crust", "pizza crust, for the crust"])
def test_a_crust_has_gluten(name):
    assert "gluten" in diet.ingredient(name, "", STRICT)["has"]


@pytest.mark.parametrize("name", ["apple pie", "cherry pie", "blueberry muffin", "banana cake", "almond cookies", "fish sticks", "corn flakes", "rice cereal",
                                  "chicken nuggets", "breaded shrimp", "cocoa puffs", "date bar", "gochujang",
                                  "turkey gravy mix", "vanilla coffee creamer", "cinnamon rolls", "salmon sushi roll", "pork meatballs", "French onion dip", "onion rings"])
def test_a_plain_food_in_the_name_does_not_clear_a_made_one(name):
    assert diet.ingredient(name, "", STRICT)["verdict"] == "unknown"


def test_recipe_is_only_as_good_as_its_worst_ingredient():
    assert diet.recipe([("For sauce", ""), ("Eggplant", ""), ("Olive Oil", "")], STRICT)["verdict"] == "ok"
    assert diet.recipe([("eggs", ""), ("tamari", "")], STRICT) == {
        "verdict": "check", "contains": [], "check": ["tamari"], "unknown": [], "avoid": []}
    assert diet.recipe([("eggs", ""), ("Mystery mix", ""), ("tamari", "")], STRICT)["verdict"] == "unknown"
    assert diet.recipe([("Mystery mix", ""), ("feta", "")], STRICT)["verdict"] == "no"
    assert diet.recipe([], STRICT)["verdict"] == "unknown"


# ---- ranking ---------------------------------------------------------------
TODAY = date(2026, 12, 22)


def _day(**amounts):
    t = Totals(amounts=dict(amounts), grams=100.0)
    t.covered_grams = {k: 100.0 for k in amounts}
    return t


def _build(**over):
    args = dict(today=TODAY, day=Totals(), eaten=False, planned=[], batches=[], recipes=[], pantry=[],
                snacks={}, places=[], offers=None, prefs=None, diet=STRICT, ref=reference("male", 40))
    args.update(over)
    return suggest.build(**args)


def _recipe(name, *ingredients, key=None, **amounts):
    return {"key": key or f"recipe:{name}", "name": name, "ingredients": [(i, "") for i in ingredients],
            "amounts": amounts or None}


def _pantry(food, days_left=None):
    return {"food": food, "days_left": days_left, "use_by": "2026-12-23"}


def test_baking_soda_needs_no_label():
    assert diet.ingredient("1/4 tsp baking soda", "", STRICT)["verdict"] == "ok"


def test_asking_about_wheat_is_not_having_wheat():
    assert diet.ingredient("sambal oelek", "check label for wheat", STRICT)["verdict"] == "check"


def test_gluten_dairy_and_unknown_never_shown():
    got = _build(recipes=[_recipe("Mac", "macaroni"), _recipe("Odd", "zorblax"), _recipe("Rice", "white rice")])
    assert [c["title"] for c in got["cook"]] == ["Rice"]
    assert got["left_out"]["contains"] == ["Mac"] and got["left_out"]["unsure"] == ["Odd"]


def test_everything_can_be_seen_apart_with_why():
    recipes = [_recipe("Mac", "macaroni"), _recipe("Odd", "zorblax"), _recipe("Rice", "white rice"), _recipe("Ham", "ham", sodium_mg=2400)]
    plain, got = _build(recipes=recipes, never=["ham"]), _build(recipes=recipes, never=["ham"], others=True)
    assert "others" not in plain and {k: v for k, v in got.items() if k != "others"} == plain
    assert {c["title"]: c["not_for"] for c in got["others"]["cook"]} == {
        "Mac": ["Has macaroni"], "Odd": ["Couldn't check zorblax"], "Ham": ["On your never-eat list", "Would go over today's 2,300 mg of sodium"]}
    assert {c["title"] for c in _build(recipes=recipes, others=True, prefs=[{"key": "recipe:Mac", "name": "Mac", "pref": "hidden"}])["others"]["cook"]} == {"Ham", "Odd"}


def test_a_swap_with_gluten_hides_the_leftovers():
    batch = {"key": "recipe:1", "batch_id": 7, "name": "Shrimp", "left": 2, "cooked_on": TODAY, "amounts": {"protein_g": 20},
             "ingredients": [("shrimp", ""), ("soy sauce", "")]}
    assert _build(batches=[batch])["eat_now"] == []


def test_ranked_by_what_the_day_is_short_of():
    got = _build(day=_day(protein_g=56, fiber_g=5), eaten=True, recipes=[
        _recipe("Meat", "beef", protein_g=50, fiber_g=0), _recipe("Beans", "black beans", protein_g=5, fiber_g=15)])
    assert [c["title"] for c in got["cook"]] == ["Beans", "Meat"]
    assert "fiber" in got["cook"][0]["why"][0]


def test_planned_meals_count_before_sodium():
    salty = _recipe("Salty", "beef", sodium_mg=900)
    assert _build(recipes=[salty])["cook"]
    got = _build(recipes=[salty], planned=[{"meal": "Dinner", "name": "Ham", "amounts": {"sodium_mg": 1600}}])
    assert got["cook"] == [] and got["left_out"]["sodium"] == ["Salty"]


def test_old_leftovers_say_so():
    batch = {"key": "recipe:1", "batch_id": 7, "name": "Rice", "left": 1, "cooked_on": TODAY - timedelta(days=6), "amounts": {},
             "ingredients": [("rice", "")]}
    got = _build(batches=[batch])["eat_now"][0]
    assert got["detail"] == "1 portion left" and "6 days ago" in got["notes"][0]


@pytest.mark.parametrize("have,need,same", [
    ("Potatoes", "2 lb red potatoes", True), ("rice", "rice vinegar", False), ("butter", "peanut butter", False),
    ("milk", "coconut milk", False),
    ("Garlic", "6 cloves garlic, sliced thin", True), ("eggs", "6 egg yolks", True), ("Yellow Onion", "1 red onion, diced", True),
    ("Yellow Onion", "3 green onions", False), ("green onions", "scallions", True), ("Yellow Onion", "onion powder", False),
    ("Chicken Thigh", "chicken thighs, bone-in, skin-on", True), ("avocado oil", "vegetable oil", True),
    ("Sesame Oil", "vegetable oil", False), ("Basmati Rice", "4 cups cooked day-old rice", True), ("Basmati Rice", "rice noodles", False),
    ("rice vinegar", "rice", False), ("granulated garlic", "1 tsp garlic powder", True), ("Garlic", "garlic powder", False),
    ("crushed red pepper flakes", "1 tsp crushed red pepper", True), ("red pepper", "red pepper flakes", False),
    ("Cayenne Pepper", "cayenne", True), ("russet potatoes", "sweet potatoes", False), ("chicken broth", "chicken", False),
    ("chicken broth", "1 quart low-sodium chicken broth", True), ("nutritional yeast seasoning", "nutritional yeast", True),
    ("Quinoa", "quinoa, rinsed", True), ("Broccoli", "broccoli florets, blanched", True),
    ("coconut milk", "1 can coconut milk", True), ("eggs", "2 large eggs", True),
])
def test_pantry_match(have, need, same):
    assert suggest.same_food(have, need) is same


def test_pantry_says_what_is_missing():
    got = _build(recipes=[_recipe("Stew", "beef", "carrots", "water")], pantry=[_pantry("Beef", 1)])["cook"][0]
    assert got["detail"] == "You have 1 of 2 ingredients" and got["missing"] == ["carrots"]
    assert any("use by" in n for n in got["notes"])


def test_what_they_can_make_now_comes_first():
    rs = [_recipe("Far", "beef", "carrots", fiber_g=30, key="recipe:far"), _recipe("Ready", "rice", key="recipe:ready")]
    got = _build(recipes=rs, pantry=[_pantry("Basmati Rice"), _pantry("Beef")],
                 prefs=[{"key": "recipe:far", "name": "Far", "pref": "favorite"}])["cook"]
    assert [(c["title"], c["ready"]) for c in got] == [("Ready", True), ("Far", False)]


def test_their_own_recipe_comes_before_a_pantry_dish():
    idea = {**_recipe("Bowl", "rice", energy_kcal=900), "steps": ["Cook."], "measures": ["rice"]}
    got = _build(recipes=[idea, _recipe("His", "rice", energy_kcal=90)], pantry=[_pantry("Rice")])["cook"]
    assert [c["title"] for c in got] == ["His", "Bowl"]


def test_pantry_dishes_only_show_when_nothing_is_missing():
    idea = {**_recipe("Bowl", "rice", "eggs", energy_kcal=600), "steps": ["Cook."], "measures": ["rice: 1/2 cup", "eggs: 2"]}
    assert _build(recipes=[idea], pantry=[_pantry("Rice")])["cook"] == []
    assert _build(recipes=[idea], pantry=None)["cook"] == []
    [c] = _build(recipes=[idea], pantry=[_pantry("Rice"), _pantry("eggs")])["cook"]
    assert c["steps"] == ["Cook."] and c["uses"] == ["rice: 1/2 cup", "eggs: 2"] and "not one of your recipes" in c["notes"][0]


def test_every_pantry_dish_passes_the_diet():
    ids = [i["id"] for i in ideas.IDEAS]
    assert len(ids) == len(set(ids))
    for idea in ideas.IDEAS:
        assert diet.recipe([(i[0], "") for i in idea["ingredients"]], STRICT)["verdict"] in ("ok", "check"), idea["name"]


def test_calories_break_a_tie_between_snacks_and_meals():
    got = _build(places=[{**places.PLACES[0], "amounts": {"energy_kcal": k}, "id": str(k)} for k in (100, 900)])["eat_out"]
    assert [c["kcal"] for c in got] == [900, 100]


def test_empty_pantry_claims_nothing():
    assert _build(recipes=[_recipe("Stew", "beef")])["cook"][0]["detail"] == ""


def test_only_the_plain_snack_matches():
    snacks = {"almond": {"protein_g": 6}, "apple": {"fiber_g": 4}}
    got = _build(snacks=snacks, pantry=[_pantry("Chocolate almonds"), _pantry("Honeycrisp apples"),
                                        _pantry("Apple", -2)])["eat_now"]
    assert [c["key"] for c in got] == ["snack:apple"]


def test_hidden_never_shows_and_favorites_lead():
    rs = [_recipe("A", "rice", key="recipe:a", fiber_g=20), _recipe("B", "rice", key="recipe:b"),
          _recipe("C", "rice", key="recipe:c", fiber_g=30)]
    got = _build(recipes=rs, prefs=[{"key": "recipe:c", "name": "C", "pref": "hidden"},
                                    {"key": "recipe:b", "name": "B", "pref": "favorite"}])
    assert [(c["key"], c["favorite"]) for c in got["cook"]] == [("recipe:b", True), ("recipe:a", False)]
    assert got["hidden"] == [{"key": "recipe:c", "name": "C"}]


def test_a_favorite_still_has_to_pass_the_diet():
    got = _build(recipes=[_recipe("Bread", "wheat flour", key="recipe:b")],
                 prefs=[{"key": "recipe:b", "name": "Bread", "pref": "favorite"}])
    assert got["cook"] == []


def test_tandoor_and_kroger_down_are_not_empty_lists():
    got = _build(recipes=None, pantry=None, offers=None)
    assert got["recipes_read"] is False and got["pantry_items"] is None and got["on_sale"] is None


def test_kroger_pictures_only_come_from_kroger():
    def product(url):
        return {"images": [{"perspective": "back", "sizes": [{"size": "medium", "url": "https://www.kroger.com/product/images/b"}]},
                           {"perspective": "front", "sizes": [{"size": "medium", "url": url}]}]}
    good = "https://www.kroger.com/product/images/medium/front/1"
    assert kroger.picture(product(good)) == good and kroger.picture({}) is None
    assert kroger.picture({"images": product("http://172.16.0.1/x")["images"][1:]}) is None


def test_tandoor_picture_never_leaves_tandoor():
    asked = []

    class Reply:
        status_code, headers, content = 200, {"Content-Type": "image/jpeg"}, b"x"
    c = tandoor_client.Client("t", "http://tandoor")
    c.session.get = lambda url, **k: asked.append(url) or Reply()
    assert c.image("https://elsewhere.example/media/recipes/a.jpg") == (b"x", "image/jpeg")
    assert asked == ["http://tandoor/media/recipes/a.jpg"]
    assert c.image("http://tandoor/api/user/") is None and c.image("/media/../api/") is None


def test_orders_are_told_apart():
    keys = [p.get("id", p["place"].casefold()) for p in places.PLACES]
    assert len(keys) == len(set(keys)) and all("price" in p for p in places.PLACES[3:])


def test_every_place_has_its_source():
    for p in places.PLACES:
        assert p["source"].startswith("https://") and p["checked"] and p["contact"] and p["ask"]
        # what they can hide stays out of what they always sees
        assert not re.search(r"glove|knife|traces|cross|shared", f"{p['ask']} {p.get('has')}")
        assert "safe" not in " ".join(str(v) for v in p.values()).casefold()


# ---- Kroger ----------------------------------------------------------------
def _product(ingredients="Dates, Almonds, Sea Salt", gf=True, allergens=(), promo=3.0, upc="1", brand="Lara", **n):
    return {"productId": upc, "brand": brand, "description": "Bar™", "categories": ["Snacks"],
            "manufacturerDeclarations": ["Gluten Free"] if gf else [],
            "allergens": [{"name": a, "levelOfContainmentName": lv} for a, lv in allergens],
            "nutritionInformation": [{"ingredientStatement": ingredients, "nutrients": [
                {"code": "FIBTSW", "quantity": 4, "unitOfMeasure": {"code": "GRM"}},
                {"code": "CA", "unitOfMeasure": {"code": "MGM"}}]}],
            "items": [{"size": "5 ct", "price": {"regular": 4.0, "promo": promo, "expirationDate": {
                "value": "2026-12-30T04:59:59.999Z"}}}]}


@pytest.mark.parametrize("ok,product", [
    (True, _product()),
    (True, _product("Dates, Cocoa Butter, Almond Milk, Coconut Cream")),
    (True, _product(allergens=[("Milk and its derivates", "Free from")])),
    (False, _product(gf=False)),
    (False, _product("")),
    (False, _product("Corn Flour, Whey Protein Concentrate")),
    (False, _product("Corn, Natural Flavor (Milk)")),
    (False, _product("Rice, Barley Malt")),
    (False, _product(allergens=[("Milk and its derivates", "May contain")])),
    (True, _product(allergens=[("Wheat and Their Derivatives", "Undeclared")])),  # not intentionally included, in GS1's words
    (True, _product(gf=False, allergens=[("Cereals and Their Derivatives", "Free from")])),
    (False, _product(gf=False, allergens=[("Wheat and Their Derivatives", "Free from")])),  # barley isn't wheat
    (False, _product(gf=False, allergens=[("Cereals and Their Derivatives", "Undeclared")])),
    (False, _product(allergens=[("Cereals and Their Derivatives", "Contains")])),
])
def test_kroger_product_clears(ok, product):
    assert kroger.clears(product, STRICT) is ok


def test_kroger_offer():
    [o] = kroger.pick([_product(), _product(), _product(promo=0, upc="2")], ZoneInfo("America/New_York"), STRICT)
    assert o["ends"].date() == date(2026, 12, 29) and o["amounts"] == {"fiber_g": 4.0} and o["name"] == "Bar"


def test_sale_card_and_two_per_brand():
    tz = ZoneInfo("America/New_York")
    offers = kroger.pick([_product(upc=str(i)) for i in range(4)] + [_product(upc="9", brand="Other")], tz, STRICT)
    got = _build(offers=offers)["on_sale"]
    assert len(got) == 5 and got[0]["detail"] == "$3.00, usually $4.00, until Dec 29"
    assert {c["key"] for c in got[3:]} <= {f"kroger:{i}" for i in range(4)}  # a brand's third waits
    hid = _build(offers=offers, prefs=[{"key": got[0]["key"], "name": "x", "pref": "hidden"}])["on_sale"]
    assert len(hid) == 4 and got[0]["key"] not in [c["key"] for c in hid]


def test_kroger_failure_is_none_and_ended_sales_drop(monkeypatch):
    k = kroger.Kroger("id", "secret", "loc", "America/New_York")
    monkeypatch.setattr(k, "_fetch", lambda wanted: (_ for _ in ()).throw(kroger.requests.ConnectionError("x")))
    assert k.on_sale(STRICT) is None
    k._kept, k._next = kroger.on_shelf([_product()], k.tz), float("inf")
    assert len(k.on_sale(STRICT, datetime(2026, 12, 22, tzinfo=k.tz))) == 1
    assert k.on_sale(STRICT, datetime(2026, 12, 31, tzinfo=k.tz)) == []


def test_labels_are_short_and_said_once():
    assert suggest.labels(["1 tsp + 1 tbsp GF oyster sauce"]) == ["GF oyster sauce"]
    assert suggest.labels(["2 1/4 cups chicken broth (GF)", "3 tsp garam masala (half)", "1 tsp garam masala"]) == [
        "chicken broth", "garam masala"]


def test_leftovers_replace_cooking_it_again():
    batch = {"key": "recipe:1", "batch_id": 7, "name": "Rice", "left": 1, "cooked_on": TODAY, "amounts": {}, "ingredients": [("rice", "")]}
    got = _build(batches=[batch], recipes=[_recipe("Rice", "rice", key="recipe:1")])
    assert len(got["eat_now"]) == 1 and got["cook"] == []


def test_gluten_free_needs_a_gluten_free_one():
    noted = {"food": "Oyster Sauce", "note": "18 oz, labeled gluten free"}
    assert suggest.covers(noted, "GF oyster sauce") and suggest.covers(noted, "oyster sauce")
    assert not suggest.covers({"food": "Oyster Sauce", "note": None}, "GF oyster sauce")
    assert not suggest.covers({"food": "Oyster Sauce", "note": "not gluten free"}, "GF oyster sauce")
    assert not suggest.covers({"food": "flour"}, "gluten-free flour")
    assert suggest.covers({"food": "tamari"}, "tamari or coconut aminos")
    assert suggest.covers({"food": "chicken broth"}, "low sodium chicken stock")


def test_frozen_leftovers_are_not_called_old():
    b = {"key": "k", "batch_id": 1, "name": "Stew", "left": 2.0, "cooked_on": date(2026, 12, 1), "ingredients": [("beef", "")], "amounts": {}}
    [c] = _build(batches=[{**b, "frozen": 2.0}])["eat_now"]
    assert c["detail"] == "2 portions left, in the freezer" and not c["notes"]
    [c] = _build(batches=[{**b, "frozen": 1.0}])["eat_now"]
    assert c["detail"] == "2 portions left, 1 in the freezer" and "Cooked 21 days ago" in c["notes"][0]


def test_bread_kept_out_is_not_said_to_be_in_the_fridge():
    b = {"key": "k", "batch_id": 1, "name": "Bread", "left": 4.0, "cooked_on": date(2026, 12, 1), "ingredients": [("rice flour", "")], "amounts": {}}
    [c] = _build(batches=[{**b, "room_temp": 4.0}])["eat_now"]
    assert c["detail"] == "4 portions left, at room temperature" and "fridge" not in c["notes"][0] and "check it" in c["notes"][0]
    [c] = _build(batches=[{**b, "frozen": 3.0, "room_temp": 1.0}])["eat_now"]
    assert c["detail"] == "4 portions left, 3 in the freezer, 1 at room temperature"
