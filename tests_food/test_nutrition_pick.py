"""Picking Kroger products for the shopping list. The products are made up."""
import pytest

import nutrition_pick as pick
from test_nutrition_api import svc  # noqa: F401

STRICT = {"gluten": "strict", "dairy": "strict"}
RULES = {"bulk_percent": 20, "bulk_extra": 5, "store_brand": False}
WEIGHS = {"cup rice": 185.0, "tbsp chia": 10.0}


def thing(upc, name, size, price, shelf="Produce", listed=None, gf=False, promo=0, brand=None, stock="HIGH", allergens=(), cold="Ambient", **item):
    return {"productId": f"{upc:013d}", "description": name, "brand": brand, "categories": [shelf], "temperature": {"indicator": cold},
            "manufacturerDeclarations": ["Gluten Free"] if gf else [], "nutritionInformation": [{"ingredientStatement": listed or ""}],
            "allergens": [{"name": n, "levelOfContainmentName": how} for n, how in allergens],
            "items": [{"size": size, "soldBy": "UNIT", "price": {"regular": price, "promo": promo}, "inventory": {"stockLevel": stock}, **item}]}


def choose(name, amount, products, diet=STRICT, weigh=lambda _t: None, usual=None, bought=0, ok_for=None, never=lambda _n: False, **rules):
    return pick.choose({"name": name, "amount": amount, "usual": f"{usual:013d}" if usual else None, "ok_for": ok_for, "bought": bought},
                       products, diet, never, weigh, {**RULES, **rules})


def got(c):
    return c["product"] and c["product"]["name"], c["packages"]


@pytest.mark.parametrize("size,holds", [
    ("16 oz", {"g": 453.6}), ("14 onz", {"g": 396.9}), ("5 lbr", {"g": 2268}), ("52 fl oz", {"ml": 1537.6}), ("18 ct", {"ct": 18}), ("1 each", {"ct": 1}),
    ("4 ct / 8 fl oz", {"ml": 946.2}), ("12 ct / 24 oz", {"ct": 12, "g": 680.4}), ("10 pk / 7.5 fl oz", {"ml": 2217.8}), ("assorted", {}), ("0 oz", {})])
def test_what_a_package_holds(size, holds):
    assert pick.package(thing(1, "x", size, 1)) == {k: pytest.approx(v, abs=.1) for k, v in holds.items()}


@pytest.mark.parametrize("amount,name,want", [
    ("1 cup + 2 tbsp", "milk", {"ml": 266.2}), ("8 oz + 1 lb", "noodles", {"g": 680.4}), ("3", "limes", {"ct": 3}), ("2 cans", "coconut milk", {"packs": 2}),
    ("1 dozen", "eggs", {"ct": 12}), ("5 cloves", "garlic", {}), ("", "tea", {}), ("to taste", "salt", {}), ("1 cup + 3", "limes", {})])
def test_what_the_list_asks_for(amount, name, want):
    assert pick.need(amount, name, lambda _t: None) == {k: pytest.approx(v, abs=.1) for k, v in want.items()}


@pytest.mark.parametrize("want,holds,cut,n", [
    ({"g": 460}, {"g": 453.6}, False, 1), ({"g": 600}, {"g": 453.6}, False, 2), ({"g": 1361}, {"g": 1293}, True, 1), ({"ct": 14}, {"ct": 12}, False, 2),
    ({"ct": 12}, {"ct": 12}, False, 1), ({"ml": 946}, {"g": 907}, False, 1), ({"g": 15}, {"ct": 1}, False, 1), ({"g": 900}, {"ct": 1}, False, None),
    ({"packs": 2}, {"g": 400}, False, 2), ({}, {"g": 400}, False, None)])
def test_how_many_cover_it(want, holds, cut, n):
    assert pick.packages(want, holds, cut) == n


def test_baby_food_is_not_baby_spinach():
    pouch = thing(2, "Pear Baby Spinach Puree", "4 oz", 1, "Baby", "Pears, spinach", gf=True)
    assert got(choose("baby spinach", "5 oz", [thing(1, "Baby Spinach", "10 oz", 1.99, listed="Baby spinach"), pouch])) == ("Baby Spinach", 1)


@pytest.mark.parametrize("name,other", [("cilantro", "Cilantro Paste"), ("cilantro", "Chopped Cilantro & Onions"), ("bananas", "Freeze-Dried Bananas"), ("garlic", "Organic Onions")])
def test_another_form_of_it_is_not_it(name, other):
    assert choose(name, "", [thing(1, other, "4 oz", 1)])["status"] == "none"


def test_oatmilk_is_oat_milk():
    assert got(choose("oat milk", "", [thing(1, "Original Oatmilk", "52 fl oz", 3.69, "Dairy", "Water, oats", gf=True)]))[0] == "Original Oatmilk"


class TestDiet:
    def test_what_breaks_a_strict_rule_is_never_offered(self):
        bad = [thing(1, "Rice Noodles", "8 oz", 1, "Pasta", "Rice, wheat flour", gf=True),
               thing(2, "Rice Noodles", "8 oz", 1, "Pasta", "Rice", gf=True, allergens=[("Milk and its derivatives", "May contain")])]
        assert choose("rice noodles", "8 oz", bad) == {"status": "none", "product": None, "packages": 1, "why": [], "check": [], "number": None, "others": []}

    def test_not_even_when_it_was_the_usual(self):
        assert choose("rice noodles", "8 oz", [thing(1, "Rice Noodles", "8 oz", 1, "Pasta", "Rice, wheat")], usual=1, ok_for=["gluten", "dairy"])["status"] == "none"

    @pytest.mark.parametrize("p", [
        thing(1, "Paprika", "2 oz", 2, "Baking Goods"), thing(1, "Paprika", "2 oz", 2, "Meat & Seafood"),  # a jar filed under meat
        thing(1, "Paprika", "2 oz", 2, "Baking Goods", "Paprika, silicon dioxide")])
    def test_what_isnt_clear_is_asked_about(self, p):
        c = choose("paprika", "2 tsp", [p])
        assert c["status"] == "ask" and "gluten or dairy" in c["check"][0] and "safe" not in str(c).casefold()

    def test_a_clear_one_wins_over_a_cheaper_unclear_one(self):
        c = choose("rice noodles", "8 oz", [thing(1, "Rice Noodles A", "8 oz", 1, "Pasta"), thing(2, "Rice Noodles B", "8 oz", 4, "Pasta", "Rice flour, water", gf=True)])
        assert c["status"] == "picked" and c["product"]["name"] == "Rice Noodles B"
        assert c["others"][0]["check"], "the unclear one is offered with its warning"

    def test_one_plain_food_needs_no_claim(self):
        assert choose("chia seeds", "", [thing(1, "Black Chia Seeds", "12 oz", 4, "Snacks", "Organic black chia seeds.")])["status"] == "picked"
        assert choose("beef chuck roast", "", [thing(1, "Beef Chuck Roast", "2 lb", 20, "Meat & Seafood", "Beef and natural flavoring")])["status"] == "ask"

    def test_no_rules_no_questions(self):
        assert choose("paprika", "", [thing(1, "Paprika", "2 oz", 2, "Baking Goods")], diet={})["status"] == "picked"

    def test_what_they_agreed_to_before_isnt_asked_again_until_the_rules_change(self):
        p = [thing(1, "Paprika", "2 oz", 2, "Baking Goods")]
        assert choose("paprika", "", p, usual=1, ok_for=["gluten", "dairy"])["status"] == "picked"
        assert choose("paprika", "", p, usual=1, ok_for=["gluten"])["status"] == "ask"
        assert choose("paprika", "", p, usual=1)["status"] == "ask"

    def test_never_eat(self):
        assert choose("limes", "", [thing(1, "Limes", "1 ct", 1)], never=lambda n: "Lime" in n)["status"] == "none"


class TestPrice:
    rice = [thing(1, "White Rice", "16 oz", 2, "Pasta", "Rice"), thing(2, "White Rice", "32 oz", 3, "Pasta", "Rice")]

    def test_the_lowest_total_for_enough_of_it(self):
        assert choose("white rice", "1 lb", self.rice)["product"]["size"] == "16 oz"
        assert (c := choose("white rice", "2 lb", self.rice))["product"]["size"] == "32 oz" and c["packages"] == 1

    def test_a_sale_counts_and_is_said(self):
        c = choose("white rice", "1 lb", [*self.rice, thing(3, "White Rice", "20 oz", 4, "Pasta", "Rice", promo=1.5)])
        assert c["product"]["size"] == "20 oz" and "On sale" in c["why"]

    def test_out_of_stock_is_left_out(self):
        assert choose("limes", "2", [thing(1, "Limes", "1 ct", 1, stock=pick.GONE)])["status"] == "none"

    def test_bulk_only_for_what_keeps_and_is_bought_often(self):
        assert choose("white rice", "1 lb", self.rice, bought=3)["product"]["size"] == "32 oz"
        assert choose("white rice", "1 lb", self.rice, bought=1)["product"]["size"] == "16 oz"
        assert choose("white rice", "1 lb", self.rice, bought=3, bulk_percent=40)["product"]["size"] == "16 oz"
        assert choose("white rice", "1 lb", self.rice, bought=3, bulk_extra=0)["product"]["size"] == "16 oz"
        fresh = [thing(1, "Baby Spinach", "5 oz", 2, listed="Spinach"), thing(2, "Baby Spinach", "16 oz", 3, listed="Spinach")]
        assert choose("baby spinach", "5 oz", fresh, bought=9)["product"]["size"] == "5 oz"

    def test_the_usual_stays_the_usual(self):
        dear = thing(3, "Fancy White Rice", "16 oz", 6, "Pasta", "Rice", brand="Fancy")
        c = choose("white rice", "1 lb", [*self.rice, dear], usual=3, ok_for=["gluten", "dairy"], bought=5)
        assert c["product"]["name"] == "Fancy White Rice" and c["why"][0] == "Your usual"

    def test_store_brand(self):
        own = thing(3, "White Rice Own", "16 oz", 2.5, "Pasta", "Rice", brand="Simple Truth Organic")
        assert choose("white rice", "1 lb", [*self.rice, own], store_brand=True)["product"]["name"] == "Simple Truth Organic White Rice Own"

    def test_says_when_the_number_is_a_guess(self):
        assert "No amount" in choose("white rice", "", self.rice)["number"]
        assert "check the number" in choose("white rice", "some", self.rice)["number"] and choose("white rice", "1 lb", self.rice)["number"] is None


class Shop:
    ready, store = True, "00000001"

    def __init__(self, sells):
        self.sells, self.asked = sells, {}

    def found(self, wanted):
        self.asked = dict(wanted)
        return {n: self.sells[n] for n in wanted if n in self.sells}


def test_settings_for_it(svc):  # noqa: F811
    assert svc.set_food_settings({"bulk_percent": 30, "store_brand": True, "strap_name": "  Heart   check "})["strap_name"] == "Heart check"
    assert svc.set_food_settings({"strap_name": ""})["strap_name"] == "", "hide nothing"
    assert svc.set_food_settings({"strap_name": None, "bulk_percent": None})["bulk_percent"] == 20
    with pytest.raises(ValueError):
        svc.set_food_settings({"bulk_extra": 500})


def test_from_the_list_to_the_list(svc):  # noqa: F811
    svc.kroger = shop = Shop({"Limes": [thing(1, "Limes", "1 ct", .5)], "Paprika": [thing(2, "Paprika", "2 oz", 2, "Baking Goods")]})
    svc.set_food_settings({"diet": STRICT})
    svc.add_shopping([{"name": "Limes", "amount": "3"}, {"name": "Paprika"}, {"name": "Kelp"}])
    p = svc.pick_products()
    assert [x["status"] for x in p["picks"]] == ["picked", "ask", "none"] and p["total"] == 1.5
    assert "didn't answer" in p["picks"][2]["check"][0]
    assert all(i["product"] is None for i in svc.shopping()["items"]), "nothing is saved until they agree"
    limes, paprika = ({"id": x["id"], "product": {**x["product"], "packages": x["packages"]}} for x in p["picks"][:2])
    after = svc.keep_picks([limes, paprika])
    assert after["total"] == 3.5 and after["items"][0]["product"]["packages"] == 3
    assert [x["name"] for x in svc.pick_products()["picks"]] == ["Kelp"], "what's settled isn't asked again"
    svc.change_shopping(after["items"][1]["id"], got=True)
    svc.clear_shopping()
    again = svc.add_shopping([{"name": "Paprika"}])["items"]
    assert next(i for i in again if i["name"] == "Paprika")["product"].get("packages") is None, "how many depends on the week"
    assert next(x for x in svc.pick_products()["picks"] if x["name"] == "Paprika")["status"] == "picked", "they agreed to it before"
    assert shop.asked["Paprika"] == "0000000000002"
    with pytest.raises(ValueError):
        svc.keep_picks([{"id": 999, "product": {}}])


def test_their_own_search(svc):  # noqa: F811
    svc.kroger = Shop({"wonton wraps": [
        thing(1, "Wonton Wraps", "12 oz", 3, "Bakery", "Wheat flour, water."), thing(2, "Rice Wraps", "12 oz", 4, "International", "Rice flour, water, spices."),
        thing(3, "Limes", "1 ct", .5), thing(4, "Shrimp Wraps", "12 oz", 5, "International", "Rice."), thing(5, "Gone Wraps", "12 oz", 1, "International", "Rice.", stock=pick.GONE)]})
    svc.set_food_settings({"diet": STRICT, "never_eat": ["shrimp"]})
    [item] = svc.add_shopping([{"name": "wrappers", "amount": "24 oz"}])["items"]
    got = svc.search_products(item["id"], " wonton wraps ")
    assert [f["product"]["name"] for f in got["found"]] == ["Rice Wraps", "Limes"], "any kind of food, since they asked for it"
    assert got["left_out"] == 2, "wheat, and a food they never eat"
    assert got["found"][0]["packages"] == 2 and "Check the label" in got["found"][0]["check"][0]
    assert svc.shopping()["items"][0]["product"] is None, "looking saves nothing"
    kept = svc.keep_picks([{"id": item["id"], "product": {**got["found"][0]["product"], "packages": 2}}])
    assert kept["items"][0]["product"]["name"] == "Rice Wraps"
    for ask, wrong in (((item["id"], "ab"), ValueError), ((999, "wonton wraps"), LookupError), ((item["id"], "kelp"), RuntimeError)):
        with pytest.raises(wrong):
            svc.search_products(*ask)


def test_the_lists_own_search_keeps_to_the_diet_too(svc):  # noqa: F811
    svc.kroger = Shop({"noodles": [thing(1, "Egg Noodles", "12 oz", 2, "Pasta", "Wheat flour, eggs."), thing(2, "Rice Noodles", "14 oz", 3, "Pasta", "Rice flour, water.", gf=True),
                                   thing(3, "Mystery Noodles", "8 oz", 1, "Pasta"), thing(4, "Shrimp Noodles", "8 oz", 1, "Pasta", "Rice.", gf=True),
                                   thing(5, "Noodles", "8 oz", 1, "Pasta", "Rice.", gf=True, allergens=[("Milk", "Contains")])]})
    svc.set_food_settings({"diet": STRICT, "never_eat": ["shrimp"]})
    got = svc.shopping_prices("noodles")
    assert [(p["name"], bool(p["check"])) for p in got["products"]] == [("Rice Noodles", False), ("Mystery Noodles", True)] and got["left_out"] == 3
    svc.set_food_settings({"diet": {}, "never_eat": []})
    assert len(svc.shopping_prices("noodles")["products"]) == 5
    with pytest.raises(RuntimeError):
        svc.shopping_prices("kelp")
