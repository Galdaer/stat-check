"""The diet setting: every rule, off, preferred or strict, everywhere it counts."""
import os
import sys
from datetime import date
from zoneinfo import ZoneInfo

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "../food"))
import nutrition_barcode as barcode  # noqa: E402
import nutrition_diet as diet  # noqa: E402
import nutrition_home as home  # noqa: E402
import nutrition_kroger as kroger  # noqa: E402
import nutrition_places as places  # noqa: E402
import nutrition_suggest as suggest  # noqa: E402
from nutrition_core import Totals  # noqa: E402
from nutrition_dri import reference  # noqa: E402

TZ = ZoneInfo("America/New_York")


@pytest.mark.parametrize("rule,no,check,ok", [
    ("gluten", ["wheat flour", "beer"], ["gluten-free bread and crackers", "tamari"], ["eggs", "white rice"]),
    ("dairy", ["butter", "lactose-free milk"], ["vegan butter"], ["coconut milk", "butternut squash"]),
    ("egg", ["2 eggs", "mayonnaise", "egg noodles", "meringue"], ["vegan mayo", "fresh pasta", "ranch dressing"], ["eggplant", "chicken thigh"]),
    ("fish", ["salmon filets", "fish sauce", "Worcestershire sauce", "anchovies", "Caesar dressing"], ["vegan fish sauce"], ["chicken", "shrimp"]),
    ("shellfish", ["shrimp", "clams", "oyster sauce", "calamari"], ["seafood seasoning"], ["oyster mushrooms", "salmon"]),
    ("tree_nuts", ["almonds", "almond milk", "pesto", "mixed nuts", "cashew butter"], ["nut-free granola", "granola"],
     ["water chestnuts", "nutmeg", "coconut", "butternut squash", "peanut"]),
    ("peanut", ["peanut butter", "roasted peanuts", "satay sauce"], ["granola", "chocolate"], ["almonds", "peas"]),
    ("wheat", ["all-purpose flour", "soy sauce", "couscous"], ["wheat-free bread"], ["rice flour", "corn"]),
    ("soy", ["soy sauce", "tofu", "edamame", "miso", "tamari"], ["vegetable broth", "soy-free mayo"], ["black beans", "olive oil"]),
    ("sesame", ["sesame oil", "tahini", "hummus"], ["bagel"], ["pumpkin seeds"]),
    ("vegetarian", ["bacon", "chicken broth", "fish sauce", "gelatin", "shrimp", "lard"], ["broth", "veggie burger"],
     ["vegetable broth", "eggs", "black beans", "goat cheese", "celery ribs"]),
    ("vegan", ["honey", "eggs", "whole milk", "beef"], ["vegan cheese", "bread"], ["coconut milk", "lentils"]),
    ("pescatarian", ["chicken", "pork chop"], ["broth"], ["salmon", "shrimp", "cheddar"]),
    ("pork", ["bacon", "lard", "ham", "chorizo"], ["vegetarian sausage", "beef broth", "marshmallows"], ["turkey bacon", "beef", "vegetable broth"]),
    ("alcohol", ["red wine", "mirin", "vodka sauce"], ["non-alcoholic beer", "vanilla extract"], ["red wine vinegar", "ginger ale", "apple cider"]),
])
def test_each_rule(rule, no, check, ok):
    got = {n: diet.ingredient(n, "", [rule])["verdict"] for n in no + check + ok}
    # "unknown" counts as a no for a strict rule, so it's never a wrong clearance
    assert {n for n in no if got[n] != "no"} == set()
    assert {n: got[n] for n in check if got[n] not in ("check",)} == {}
    assert {n: got[n] for n in ok if got[n] in ("no", "check")} == {}


def test_every_rule_is_complete():
    for key, r in diet.RULES.items():
        assert r.name and r.noun and r.tests, key
        assert not r.allergen or r.tags and r.listed.pattern != diet.NOTHING.pattern, key


def test_nothing_avoided_leaves_nothing_out():
    got = diet.recipe([("wheat flour", ""), ("zorblax", "")], {})
    assert got["verdict"] == "ok" and not any(got[k] for k in ("contains", "check", "unknown", "avoid"))


def test_a_preference_notes_and_never_hides():
    got = diet.recipe([("butter", ""), ("zorblax", "")], {"dairy": "prefer"})
    assert got["verdict"] == "ok" and got["avoid"] == ["dairy"]
    both = diet.recipe([("butter", ""), ("eggs", "")], {"dairy": "prefer", "egg": "strict"})
    assert both["contains"] == ["eggs"] and both["avoid"] == ["dairy"]


def test_words_for_the_apps():
    w = diet.wording({"gluten": "strict", "dairy": "strict"})
    assert w["rule"] == "No gluten or dairy." and w["contains"] == "has gluten or dairy"
    assert w["on_sale"] == ("At Kroger. Labeled gluten free, with no gluten or dairy in Kroger's ingredient and "
                            "allergen lists. Read the package too, since recipes change.")
    assert w["label"] == "Read the package for gluten and dairy. This lookup can't rule them out."
    assert diet.wording({"egg": "strict"})["on_sale"].startswith("At Kroger. With no egg in Kroger's")
    assert diet.wording({}) == {"rule": "", "contains": "", "label": "",
                                "on_sale": "At Kroger. Read the package too, since recipes change."}


class Store:
    def __init__(self, **saved):
        self.saved = saved

    def food_settings(self):
        return dict(self.saved)

    def set_food_setting(self, key, value):
        self.saved.pop(key, None)
        if value is not None:
            self.saved[key] = value


def test_the_setting():
    s = Store()
    assert home.settings(s)["diet"] == {"gluten": "strict", "dairy": "strict"}  # a missing row is never "off"
    assert home.set_settings(s, {"diet": {"egg": "prefer", "gluten": "off", "fish": "strict"}})["diet"] == {
        "egg": "prefer", "fish": "strict"}
    home.set_settings(s, {"traces_ok": True})
    assert home.settings(s)["diet"] == {"egg": "prefer", "fish": "strict"}
    home.set_settings(s, {"diet": None})
    assert s.saved["diet"] == {} and home.settings(s)["diet"] == {}  # kept, so it can't turn strict again
    for bad in ({"keto": "strict"}, {"egg": "sometimes"}):
        with pytest.raises(ValueError):
            home.set_settings(s, {"diet": bad})


def _product(listed="Dates, Almonds", gf=False, allergens=(), upc="1", price=4.0, promo=3.0, size="5 oz"):
    return {"productId": upc, "brand": "B" + upc, "description": "Bar", "categories": ["Snacks"],
            "manufacturerDeclarations": ["Gluten Free"] if gf else [],
            "allergens": [{"name": a, "levelOfContainmentName": lv} for a, lv in allergens],
            "nutritionInformation": [{"ingredientStatement": listed, "nutrients": []}],
            "items": [{"size": size, "price": {"regular": price, "promo": promo}}]}


@pytest.mark.parametrize("rule,ok,product", [
    ("tree_nuts", False, _product()), ("peanut", True, _product()),
    ("peanut", False, _product("Corn", allergens=[("Peanuts and Their Derivatives", "May contain")])),
    ("peanut", True, _product("Corn", allergens=[("Tree Nuts and Their Derivatives", "Contains")])),
    ("egg", True, _product("Corn", allergens=[("Eggs and Their Derivatives", "Undeclared")])),
    ("egg", False, _product("Corn, Egg Whites", allergens=[("Eggs and Their Derivatives", "Undeclared")])),
    ("egg", True, _product("Corn", allergens=[("Eggs and Their Derivatives", "Free from")])),
    ("soy", False, _product("Corn, Soybean Oil")), ("sesame", False, _product("Rice, Sesame Seeds")),
    ("vegetarian", False, _product("Sugar, Gelatin")), ("vegan", False, _product("Corn, Whey")),
    ("vegan", False, _product("Oats, Honey")), ("vegan", True, _product("Dates, Cocoa Butter")),
    ("pork", False, _product("Beef, Pork, Salt")), ("alcohol", True, _product("Dates, Sugar Alcohol")),
    ("egg", False, _product("")), ("gluten", False, _product("Corn")), ("wheat", True, _product("Corn"))])
def test_kroger(rule, ok, product):
    assert kroger.clears(product, {rule: "strict"}) is ok
    assert kroger.clears(product, {rule: "prefer"}) and kroger.clears(product, {})


def test_kroger_preference_is_noted():
    [o] = kroger.pick([_product()], TZ, {"tree_nuts": "prefer"})
    assert o["avoid"] == ["tree_nuts"] and "facts" not in o
    [c] = _build({"tree_nuts": "prefer"}, offers=[o])["on_sale"]
    assert c["notes"] == ["Has tree nuts, which you'd rather avoid"]


def test_a_trace_is_not_said_to_be_in_it():
    nuts = _product("Almonds. Contains: almonds. Processed on equipment that also processes milk, wheat.")
    nuts["allergens"] = [{"name": "Milk and its derivates", "levelOfContainmentName": "May contain"}]
    assert kroger.breaks(nuts, "dairy") and not kroger.holds(nuts, "dairy") and not kroger.holds(nuts, "gluten")
    [o] = kroger.unsuited(kroger.on_shelf([nuts], TZ), {"dairy": "strict"})
    assert (o["breaks"], o["traces"], o["unsure"]) == ([], ["dairy"], None)
    assert kroger.holds(_product("Corn, Whey"), "dairy")


def test_what_a_sale_breaks_is_said():
    found = kroger.on_shelf([_product("Corn, Whey", upc="whey"), _product("Corn", upc="fine"), _product("", upc="blank")], TZ)
    off = kroger.unsuited(found, {"dairy": "strict"})
    got = _build({"dairy": "strict"}, offers=kroger.suited(found, {"dairy": "strict"}), off_diet=off, others=True)
    assert [c["key"] for c in got["on_sale"]] == ["kroger:fine"]
    assert {c["key"]: c["not_for"] for c in got["others"]["on_sale"]} == {"kroger:whey": ["Has dairy"], "kroger:blank": ["Kroger doesn't list its ingredients"]}


def test_kroger_searches_and_applies_a_change_at_once(monkeypatch):
    k, asked = kroger.Kroger("i", "s", "l", "America/New_York"), []
    monkeypatch.setattr(k, "_fetch", lambda wanted: asked.append(wanted) or kroger.on_shelf([_product()], TZ))
    assert len(k.on_sale({})) == 1 and k.on_sale({"tree_nuts": "strict"}) == [] and len(asked) == 1
    k.on_sale({"gluten": "strict"})
    assert len(asked) == 2 and "gluten free crackers" in asked[1] and "crackers" in asked[0]


def test_everyday_prices():
    found = [_product(upc="cheap", price=2.0, promo=None), _product(upc="mid", price=4.0, promo=None),
             _product(upc="dear", price=9.0, promo=None), _product(upc="sale", price=9.0, promo=5.0),
             _product(upc="each", price=1.0, promo=None, size="5 ct")]
    low = kroger.low_prices(found)
    assert low == {"cheap", "mid"} and kroger.low_prices(found[:2]) == set()
    offers = kroger.suited(kroger.on_shelf(found, TZ, low), {})
    got = _build({}, offers=offers)
    assert [c["key"] for c in got["on_sale"]] == ["kroger:sale"]
    assert {c["key"] for c in got["everyday"]} == {"kroger:cheap", "kroger:mid"}
    assert "$2.00, regular price" in [c["detail"] for c in got["everyday"]]


def test_barcode():
    assert barcode.warnings("Oats, honey, whey", [], {"vegan": "strict"}) == [
        "This listing shows animal products (whey)."]
    assert barcode.warnings("egg whites, soy lecithin", [], {"soy": "prefer", "egg": "strict"}) == [
        "This listing shows egg (egg).", "This listing shows soy (soy)."]
    assert barcode.warnings("", ["en:nuts", "en:gluten"], {"tree_nuts": "strict", "wheat": "strict"}) == [
        "This listing shows tree nuts.", "This listing shows a grain with gluten, which may be wheat."]
    assert barcode.warnings("wheat, milk", ["en:milk"], {}) == []


def _build(rules, **over):
    args = dict(today=date(2026, 12, 22), day=Totals(), eaten=False, planned=[], batches=[], recipes=[], pantry=[],
                snacks={}, places=[], ref=reference("male", 40))
    return suggest.build(**{**args, **over}, diet=rules)


def test_eating_out():
    everywhere = _build({}, places=places.PLACES)
    assert everywhere["eat_out"] and everywhere["wording"]["eat_out"] == ""
    egg = _build({"egg": "strict"}, places=places.PLACES)
    assert egg["eat_out"] == [] and "not for egg" in egg["wording"]["eat_out"]
    veg = _build({"vegetarian": "strict"}, places=places.PLACES)
    assert "Five Guys" not in [c["title"] for c in veg["eat_out"]] and "Ask about meat or fish" in veg["wording"]["eat_out"]
    assert _build({"egg": "prefer"}, places=places.PLACES)["eat_out"]


def test_pantry_snacks():
    over = dict(snacks={"almond": {"protein_g": 6}, "apple": {"fiber_g": 4}},
                pantry=[{"food": f, "days_left": None, "use_by": None} for f in ("almonds", "apples")])
    assert {c["title"] for c in _build({}, **over)["eat_now"]} == {"A handful of almonds", "1 apple"}
    got = _build({"tree_nuts": "strict"}, **over)
    assert [c["title"] for c in got["eat_now"]] == ["1 apple"] and got["left_out"]["contains"] == ["A handful of almonds"]


def test_shopping():
    row = {"id": 1, "name": "butter", "amount": "", "meals": "", "got_at": None}
    def warn(rules, name="butter"):
        return home.show_item({**row, "name": name}, lambda n: False, rules)["warn"]
    assert warn({"dairy": "strict"}) == "Usually has dairy, so pick a version without"
    assert warn({"dairy": "prefer"}) == "Usually has dairy, which you'd rather avoid" and warn({}) is None
    assert warn({"vegetarian": "strict"}, "chicken broth") == "Usually has meat or fish, so pick a version without"
    needs = [{"food": "soy sauce", "amount": "", "note": ""}]
    assert [n["food"] for n in home.with_swaps(needs, ["2 tbsp tamari"], {"gluten": "strict"})] == ["tamari"]
    assert len(home.with_swaps(needs, ["2 tbsp tamari"], {})) == 2


def test_their_own_orders_say_nobody_checked_them():
    mine = [{"id": "a1", "place": "Diner", "order": "Cheese omelet", "amounts": {"energy_kcal": 500}},
            {"id": "b2", "place": "Taqueria", "order": "Carne asada, rice", "amounts": {"energy_kcal": 700, "sodium_mg": 900}}]
    got = {c["title"]: c for c in _build({"dairy": "strict", "egg": "strict"}, own_orders=mine)["eat_out"]}
    assert "dairy" in got["Diner"]["avoid"] and "May have dairy" in got["Diner"]["notes"][0]
    assert "Nobody has checked it against your diet." in " ".join(got["Taqueria"]["notes"])
    assert got["Diner"]["notes"][-1] == "You didn't give its sodium." and got["Diner"]["key"] == "place:own-a1"
    full = _build({}, own_orders=mine, day=Totals(amounts={"sodium_mg": 2000}))
    assert [c["title"] for c in full["eat_out"]] == ["Diner"] and "Taqueria" in full["left_out"]["sodium"]


def _named(name, listed="Cabbage, Salt", **more):
    return {**_product(listed, **more), "description": name}


def test_a_name_nobody_knows_goes_by_what_the_store_sells():
    kraut = [_named(f"{b} Sauerkraut") for b in ("Acme", "Best", "Corner")]
    both = ["gluten", "dairy"]
    assert kroger.all_without(("sauerkraut",), kraut, both)
    assert kroger.all_without(("packet", "sauerkraut"), kraut, both) and not kroger.all_without(("packet",), kraut, both)
    assert not kroger.all_without(("sauerkraut",), kraut[:2], both), "two products aren't enough"
    assert not kroger.all_without(("sauerkraut",), [*kraut[:2], _named("Corner Sauerkraut", "")], both), "one without a list says nothing"
    assert not kroger.all_without(("sauerkraut",), [*kraut, _named("Deli Sauerkraut", "Cabbage, Wheat Flour")], both), "one with it settles it"
    assert not kroger.all_without(("gochujang",), kraut, both) and not kroger.all_without((), kraut, both)
    assert not kroger.all_without(("sauerkraut",), [{**p, "categories": ["Pet Care"]} for p in kraut], both)
    diet = {"gluten": "strict", "dairy": "strict"}
    from nutrition_diet import recipe
    assert recipe([("sauerkraut", "")], diet)["verdict"] == "unknown"
    assert recipe([("sauerkraut", "")], diet, sold=lambda n: True)["verdict"] == "check", "the label decides, never fine"
    assert recipe([("pie crust", "")], diet, sold=lambda n: True)["verdict"] == "no", "a known no stays"


def test_asking_the_store_never_waits_and_is_tried_again(monkeypatch):
    k = kroger.Kroger("id", "secret", "1", "UTC")
    asked, started = [], []
    monkeypatch.setattr(kroger.threading, "Thread", lambda target, daemon: type("T", (), {"start": lambda self: started.append(target)})())
    monkeypatch.setattr(k, "_signed_in", lambda: {})

    def down(head, term):
        raise kroger.requests.ConnectionError()
    monkeypatch.setattr(k, "_products", down)
    assert k.sold(("sauerkraut",), ["gluten"]) is False and k.sold(("sauerkraut",), ["gluten"]) is False and len(started) == 1
    started.pop()()
    assert k.sold(("sauerkraut",), ["gluten"]) is False and not started, "not again right away"
    k._sold.clear()
    monkeypatch.setattr(k, "_products", lambda head, term: asked.append(term) or [_named(f"{b} Sauerkraut") for b in "ABC"])
    k.sold(("sauerkraut",), ["gluten"])
    k.sold(("nori",), ["gluten"])
    started.pop()()
    assert sorted(asked) == ["nori", "sauerkraut"] and k.sold(("sauerkraut",), ["gluten"]) and not k.sold(("nori",), ["gluten"]) and not started
    assert not k.sold(("a", "very", "long", "kitchen", "note"), ["gluten"]) and not started
