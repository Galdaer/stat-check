"""Leaving Tandoor: the copy, the comparison, and switching there and back."""
import io
from datetime import timedelta

import pytest
import test_nutrition_api as base
from PIL import Image

import nutrition_service
import tandoor_copy
from recipe_book import FIRST_ID, Book


def _jpeg(color):
    out = io.BytesIO()
    Image.new("RGB", (40, 30), color).save(out, "JPEG")
    return out.getvalue()


def _item(n, amount, unit, food, note="", order=0):
    return {"id": n, "amount": amount, "unit": {"id": 1, "name": unit, "plural_name": unit + "s"} if unit else None, "food": {"id": 9, "name": food}, "note": note, "order": order,
            "is_header": False, "no_amount": amount is None, "original_text": f"{amount} {food}", "conversions": [1], "used_in_recipes": []}


class Tandoor(base.TandoorServer):
    pictures = {"/media/a.jpg": "red", "/media/b.jpg": "blue"}

    def __init__(self):
        super().__init__()
        self.meal_types.append({"id": 3, "name": "Second breakfast", "order": 3, "time": "10:00:00"})
        self.fetched = []
        kcal = {"id": 70, "property_amount": "210.5", "property_type": self.types[1]}
        self.recipes = {
            14: {"id": 14, "name": "Lentil soup", "servings": 4, "description": "Warm", "servings_text": "bowls", "source_url": "https://example.test/soup", "working_time": 10,
                 "waiting_time": 30, "keywords": [{"id": 5, "name": "winter", "label": "winter"}], "image": "http://tandoor/media/a.jpg?sig=1", "properties": [kcal],
                 "steps": [{"id": 31, "instruction": "Chop.", "order": 0, "name": "", "time": 0, "ingredients": [_item(41, 2, "", "carrots"), _item(42, 1.5, "cup", "lentils", "rinsed", 1)]},
                           {"id": 32, "instruction": "Simmer.", "order": 1, "name": "The pot", "time": 25, "ingredients": [_item(43, None, "", "salt")]}]},
            15: {"id": 15, "name": "Fish tacos", "servings": 2, "description": None, "keywords": [], "image": None, "properties": [],
                 "steps": [{"id": 33, "instruction": "Fry.", "ingredients": [_item(44, 1, "lb", "cod")]}]}}

    def request(self, method, path, **kwargs):
        params = kwargs.get("params") or {}
        if method == "GET" and path == "recipe/":
            return [{"id": r["id"], "name": r["name"], "servings": r["servings"], "image": r["image"]} for r in self.recipes.values() if not params.get("books") or r["id"] == 15]
        if path == "recipe-book/":
            return [{"id": 2, "name": "My favorites"}]
        return super().request(method, path, **kwargs)

    def image(self, address):
        self.fetched.append(address)
        return _jpeg(self.pictures[address.split("//tandoor")[1].split("?")[0]]), "image/jpeg"


@pytest.fixture
def home():
    store, server = base.MemoryStore(), Tandoor()
    svc = nutrition_service.NutritionService(store, base.FakeFdc(), tandoor=lambda: Book(store) if tandoor_copy.using_own(store) else server)
    day = (nutrition_service.today() + timedelta(days=1)).isoformat()
    svc.plan_meals([{"date": day, "meal": "Dinner", "tandoor_id": 14, "servings": 2, "note": "double it"}, {"date": day, "meal": "Second breakfast", "title": "Toast"}])
    svc.stock_pantry([{"food": "rice", "amount": 2, "unit": "lb", "location": "Pantry"}, {"food": "peas", "amount": 1, "unit": "bag", "location": "Garage freezer", "use_by": day}])
    store.add_food_row = None
    svc.server, server.writes = server, []
    return svc


def _move(home):
    return tandoor_copy.Move(home.server, home.store)


def test_the_copy_is_the_same_and_tandoor_is_only_read(home):
    move = _move(home)
    assert "Lentil soup: isn't copied" in move.compare()
    assert move.copy() == {"recipes": 2, "left_out": []} and move.compare() == [] and home.server.writes == []
    book = Book(home.store)
    [soup] = [r for r in book.list("recipe/") if r["name"] == "Lentil soup"]
    assert soup["id"] >= FIRST_ID and book.image(soup["image"])[0][:2] == b"\xff\xd8" and [k["name"] for k in soup["keywords"]] == ["winter"]
    assert [t["name"] for t in book.meal_types()] == ["Lunch", "Dinner", "Second breakfast"]
    assert not tandoor_copy.using_own(home.store) and home.recipe_page(14)["name"] == "Lentil soup"  # still Tandoor's


def test_copying_again_brings_the_same_rows_up_to_date(home):
    move = _move(home)
    move.copy()
    before = {r["name"]: r["id"] for r in home.store.book_rows("recipe")}
    server, pictures = home.server, len(home.server.fetched)
    server.recipes[14]["image"] = "http://tandoor/media/a.jpg?sig=2"  # the same picture, signed again
    server.recipes[14]["steps"][0]["ingredients"][0]["amount"] = 3
    assert move.compare() == ["Lentil soup: steps", "Lentil soup: ingredients"]
    move.copy()
    assert move.compare() == [] and len(server.fetched) == pictures and {r["name"]: r["id"] for r in home.store.book_rows("recipe")} == before
    server.recipes[14]["image"] = "http://tandoor/media/b.jpg"
    del server.recipes[15]
    server.plan.clear()
    assert len(move.compare()) >= 3
    move.copy()
    assert move.compare() == [] and [r["name"] for r in home.store.book_rows("recipe")] == ["Lentil soup"] and len(server.fetched) == pictures + 1


def test_switching_takes_their_nutrients_and_choices_along_and_back(home):
    store = home.store
    rid = store.add_recipe("Lentil soup", 4, None, None, [], 14)
    store.set_suggestion_pref("recipe:t14", "Lentil soup", "favorite")
    store.set_suggestion_pref("place:x", "Somewhere", "hidden")
    move = _move(home)
    move.switch()
    ours = next(r["id"] for r in store.book_rows("recipe") if r["name"] == "Lentil soup")
    assert store.recipes_for_tandoor([ours, 14]) == {ours: [rid]} and home.recipe_page(ours)["recipe_id"] == rid
    assert {p["key"] for p in store.suggestion_prefs()} == {f"recipe:t{ours}", "place:x"}
    assert [m["name"] for m in home.meal_plan(None, 7)["meals"]] == ["Toast", "Lentil soup"] and home.server.writes == []
    with pytest.raises(ValueError, match="already"):
        move.copy()  # it would write over what they change here
    move.back()
    assert store.recipes_for_tandoor([ours, 14]) == {14: [rid]} and "recipe:t14" in {p["key"] for p in store.suggestion_prefs()} and home.recipe_page(14)["recipe_id"] == rid


def test_what_is_known_about_a_planned_meal_follows_it(home):
    plan = next(m["plan_id"] for m in home.meal_plan(None, 7)["meals"] if m["name"] == "Toast")
    food = {"food_id": 1002, "grams": 40.0, "name": "Toast", "day": "2026-12-22"}
    home.store.set_food_setting("plan_foods", {str(plan): food})
    home.mark_planned(plan)
    move = _move(home)
    move.switch()
    toast = next(m for m in home.meal_plan(None, 7)["meals"] if m["name"] == "Toast")
    assert toast["grams"] == 40 and list(home._plan_eaten()) == [str(toast["plan_id"])]
    move.back()
    assert list(home._plan_foods()) == [str(plan)] == list(home._plan_eaten())


def test_it_does_not_switch_to_a_copy_that_is_not_the_same(home, monkeypatch):
    move = _move(home)
    monkeypatch.setattr(move, "compare", lambda: ["the plan: Toast isn't the same"])
    with pytest.raises(ValueError, match="Nothing was switched"):
        move.switch()
    assert not tandoor_copy.using_own(home.store)
