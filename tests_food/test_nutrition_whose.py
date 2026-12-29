"""Whose diet a line of the shopping list has to fit, and what an ingredient list can settle. All made up."""
import pytest
from test_nutrition_api import svc  # noqa: F401
from test_nutrition_pick import STRICT, Shop, thing

import nutrition_home as home
import nutrition_pick as pick

RICE = "Long Grain Rice, Ferric Phosphate, Niacin, Thiamine Mononitrate, Folic Acid."


@pytest.mark.parametrize("listed, fits", [
    (RICE, True), ("Enriched Rice (Rice, Niacin, Ferric Orthophosphate (Iron), Thiamin Mononitrate, Folic Acid)", True),
    ("INGREDIENTS: BLACK BEANS, WATER, SALT, CALCIUM CHLORIDE (TO HELP MAINTAIN FIRMNESS).", True),
    ("Potatoes, Vegetable Oil (Contains One or More of the Following: Canola Oil, Palm Oil), Contains 2% or Less of: Salt, Dextrose.", True),
    ("Cured with: Water, Salt, Sugar, Sodium Phosphates, Sodium Nitrite.", True), ("Potatoes, Corn Starch, Salt", True),
    ("Rice, Spices", False), ("Rice, Natural Flavors", False), ("Chicken, Yeast Extract", False), ("Potatoes, Modified Food Starch", False), ("Rice, Dextrin", False),
    ("Oats", False), ("Rice, Quuxine", False), ("Ingredient information not available", False), ("", False)])
def test_what_a_list_of_ingredients_settles(listed, fits):
    got = pick.check(thing(1, "Rice", "32 oz", 2, "Pasta", listed), "rice", STRICT)
    assert got == [] if fits else "Check the label" in got[0]


@pytest.mark.parametrize("listed", ["Rice, Barley Malt", "Wheat Flour", "Rice, Whey"])
def test_what_breaks_it_stays_out(listed):
    assert pick.check(thing(1, "Rice", "32 oz", 2, "Pasta", listed), "rice", STRICT) is None
    assert pick.check(thing(1, "Rice", "32 oz", 2, "Pasta", RICE, allergens=[("Wheat and Their Derivatives", "May contain")]), "rice", STRICT) is None


def test_fine_by_its_list_says_so():
    plain, marked = (pick.card(thing(1, "Rice", "32 oz", 2, "Pasta", RICE, gf=g), STRICT, []) for g in (False, True))
    assert "isn't labeled" in plain["note"] and not plain["labeled"] and marked["labeled"] and marked["note"] is None
    assert pick.card(thing(1, "Rice", "32 oz", 2, "Pasta", RICE), {"dairy": "strict"}, [])["note"] is None
    assert pick.card(thing(1, "Limes", "1 ct", 1), STRICT, [])["note"] is None


PETS = [{"id": "aaaaaaaa", "name": "Rex", "kind": "dog", "avoid": ["chicken"]}, {"id": "bbbbbbbb", "name": "Tom", "kind": "cat", "avoid": ["fish"]}]


@pytest.mark.parametrize("name, whom, who, names, avoid", [
    ("Dog food", "", "pet", ["Rex"], ["chicken"]), ("cat treats", "", "pet", ["Tom"], ["fish"]), ("pet food", "", "pet", ["Rex", "Tom"], ["chicken", "fish"]),
    ("hot dogs", "", "you", [], None), ("corn dog bites", "", "you", [], None), ("fish sticks", "", "you", [], None), ("catfish", "", "you", [], None), ("Pet evaporated milk", "", "you", [], None),
    ("bird seed", "", "pet", [], []), ("sweet potato", "pet:aaaaaaaa", "pet", ["Rex"], ["chicken"]), ("crackers", "guest", "guest", [], None), ("rice", "pet:cccccccc", "you", [], None)])
def test_whose_it_is(name, whom, who, names, avoid):
    assert home.whose(name, whom, {"pets": PETS}) == {"who": who, "names": names, "avoid": avoid}


@pytest.mark.parametrize("avoid, said", [([], []), (["beef"], []), (["chicken"], None), (["wheat"], None), (["corn"], [])])
def test_a_pets_own_list(avoid, said):
    food = thing(1, "Dry Dog Food Chicken Flavor", "15 lb", 20, "Pet Care", "Chicken meal, rice", allergens=[("Wheat and Their Derivatives", "Contains")])
    assert pick.check(food, "dog food", STRICT, avoid) == said


def test_a_pet_food_with_no_list_has_to_be_read():
    food = thing(1, "Dry Dog Food", "15 lb", 20, "Pet Care")
    assert "check the package for beef" in pick.check(food, "dog food", {}, ["beef"])[0]


@pytest.fixture
def shop(svc):  # noqa: F811
    svc.kroger = Shop({"crackers": [thing(1, "Wheat Crackers", "8 oz", 2, "Snacks", "Wheat flour"), thing(2, "Rice Crackers", "8 oz", 3, "Snacks", "Rice flour, water.", gf=True)],
                       "dog food": [thing(3, "Chicken Dog Food", "15 lb", 9, "Pet Care", "Chicken, wheat"), thing(4, "Beef Dog Food", "15 lb", 12, "Pet Care", "Beef, wheat")]})
    svc.set_food_settings({"diet": STRICT, "pets": [{"name": " Rex ", "kind": "dog", "avoid": ["chicken", "Chicken", ""]}]})
    return svc


def test_for_somebody_else_nothing_is_left_out(shop):
    [item] = shop.add_shopping([{"name": "crackers"}])["items"]
    assert item["warn"] and [p["name"] for p in shop.shopping_prices("crackers")["products"]] == ["Rice Crackers"]
    [item] = shop.change_shopping(item["id"], for_whom="guest")["items"]
    assert item["warn"] is None and item["who"] == "guest"
    got = shop.shopping_prices("crackers", "guest")
    assert [p["name"] for p in got["products"]] == ["Wheat Crackers", "Rice Crackers"] and got["left_out"] == 0
    assert shop.pick_products()["picks"][0]["product"]["name"] == "Wheat Crackers"
    shop.change_shopping(item["id"], product=got["products"][0])
    [mine] = shop.change_shopping(item["id"], for_whom="")["items"]
    assert mine["product"] is None, "a guest's crackers never stay on a line that's theirs"


def test_a_guests_pick_isnt_theirs_the_next_time(shop):
    [item] = shop.add_shopping([{"name": "crackers"}])["items"]
    shop.change_shopping(item["id"], for_whom="guest")
    shop.change_shopping(item["id"], product=shop.shopping_prices("crackers", "guest")["products"][0])
    shop.change_shopping(item["id"], got=True)
    shop.add_shopping([{"name": "crackers"}])
    new = next(i for i in shop.shopping()["items"] if not i["got"])
    assert (new["who"], new["product"]) == ("you", None)


def test_the_dogs_food_goes_by_the_dogs_list(shop):
    pets = shop.food_settings()["pets"]
    assert [(p["name"], p["avoid"]) for p in pets] == [("Rex", ["Chicken"])]
    [item] = shop.add_shopping([{"name": "dog food"}])["items"]
    assert item["warn"] is None and (item["who"], item["for_names"]) == ("pet", ["Rex"])
    pick_ = shop.pick_products()["picks"][0]
    assert pick_["status"] == "picked" and pick_["product"]["name"] == "Beef Dog Food"
    with pytest.raises(ValueError):
        shop.change_shopping(item["id"], for_whom="pet:ffffffff")
    shop.set_food_settings({"pets": [{**pets[0], "avoid": ["beef"]}]})
    assert shop.food_settings()["pets"][0]["id"] == pets[0]["id"]


@pytest.mark.parametrize("pets", [[{"name": " "}], [{"name": "Rex"}, {"name": "rex"}]])
def test_pets_need_their_own_names(svc, pets):  # noqa: F811
    with pytest.raises(ValueError):
        svc.set_food_settings({"pets": pets})
