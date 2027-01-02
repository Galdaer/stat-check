"""Drinks, targets, the plan with what it needs, shopping, and saved keys.
Every food, amount and target here is made up."""

import json
import re
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

import test_nutrition_api as base
from test_nutrition_api import svc  # noqa: F401 - the service fixture

import nutrition_home as home
import nutrition_keys
import nutrition_kroger as kroger
import nutrition_places as places
import nutrition_service
import nutrition_suggest as suggest

TODAY = date(2026, 12, 22)


@pytest.fixture(autouse=True)
def fixed_today(monkeypatch):
    monkeypatch.setattr(nutrition_service, "today", lambda: TODAY)


def _step(*foods):
    return [{"instruction": "Cook.", "ingredients": [
        {"amount": a, "unit": {"name": u} if u else None, "food": {"name": f}, "note": ""} for a, u, f in foods]}]


class Tandoor(base.TandoorServer):
    """TandoorServer whose recipes have ingredients and can be listed."""

    def __init__(self):
        super().__init__()
        self.recipes[14]["steps"] = _step((1, "cup", "lentils"), (2, None, "carrots"), (1, "tsp", "salt"))
        self.recipes[15]["steps"] = _step((1, "lb", "cod"), (2, "tbsp", "soy sauce"), (1, None, "lime"))

    def request(self, method, path, **kwargs):
        if method == "GET" and path == "recipe/":
            return [{"id": r["id"], "name": r["name"], "servings": r["servings"]} for r in self.recipes.values()]
        return super().request(method, path, **kwargs)


@pytest.fixture
def full(svc):  # noqa: F811
    server = Tandoor()
    svc.tandoor = lambda: server
    svc.stock_pantry([{"food": "carrots", "amount": 5, "location": "Fridge"},
                      {"food": "cod", "amount": 1, "unit": "lb", "location": "Freezer"}])
    svc.plan_meals([{"date": "2026-12-23", "meal": "dinner", "tandoor_id": 15, "servings": 1},
                    {"date": "2026-12-24", "meal": "lunch", "tandoor_id": 15, "servings": 1},
                    {"date": "2026-12-24", "meal": "dinner", "tandoor_id": 14, "servings": 2},
                    {"date": "2026-12-25", "meal": "lunch", "title": "Whatever's left"}])
    return svc


class TestWater:
    def test_a_retry_counts_once_and_undo_takes_it_off(self, svc):  # noqa: F811
        one = svc.add_water("abcdefgh", 350)
        assert svc.add_water("abcdefgh", 350)["id"] == one["id"]
        got = svc.water()
        assert got["total_ml"] == 350 and (got["goal_ml"], got["goal_from"]) == (2600, "general") and len(got["days"]) == 7
        svc.drop_water(one["id"])
        assert svc.water()["total_ml"] == 0
        with pytest.raises(LookupError):
            svc.drop_water(one["id"])

    def test_logged_drinks_count_but_powders_and_food_do_not(self, svc):  # noqa: F811
        tea = svc.store.add_custom_food("Iced tea", {"energy_kcal": 20}, [{"description": "18.5 fl oz bottle", "grams": 547}])
        shake = svc.store.add_custom_food("Shake powder", {"energy_kcal": 400}, [{"description": "2 scoops", "grams": 60}])
        svc.log_intake("2026-12-22", "drink", food_id=tea, grams=547)
        svc.log_intake("2026-12-22", "drink", food_id=shake, grams=60)
        svc.log_intake("2026-12-22", "lunch", food_id=1002, grams=242)
        got = svc.water()
        assert (got["total_ml"], [d["kind"] for d in got["drinks"]]) == (547, ["food"])

    def test_a_drink_counts_in_any_meal(self, svc):  # noqa: F811
        oat = svc.store.add_custom_food("Oat milk, unsweetened (label)", {"energy_kcal": 29}, [{"description": "1 cup", "grams": 240}])
        dry = svc.store.add_custom_food("Matcha shake (2 scoops)", {"energy_kcal": 390}, [{"description": "2 scoops", "grams": 62}])
        bar = svc.store.add_custom_food("Milk chocolate", {"energy_kcal": 500}, [{"description": "1 bar", "grams": 40}])
        svc.log_intake("2026-12-22", "snack", food_id=oat, grams=240)
        svc.log_intake("2026-12-22", "drink", food_id=oat, grams=120)
        for food, grams in ((dry, 62), (bar, 40)):
            svc.log_intake("2026-12-22", "snack", food_id=food, grams=grams)
        assert svc.water()["total_ml"] == 360

    def test_water_alone_is_not_a_logged_day(self, svc):  # noqa: F811
        svc.add_water("abcdefgh", 350)
        assert svc.get_period("2026-12-22", "2026-12-22")["days_logged"] == 0

    @pytest.mark.parametrize("ml,day", [(0, None), (3001, None), (200, "2026-12-23")])
    def test_refuses(self, svc, ml, day):  # noqa: F811
        with pytest.raises(ValueError):
            svc.add_water("abcdefgh", ml, day=day)


class TestWaterGoal:
    """Worked out for whoever uses it; nothing here is anyone's by default."""
    me = {"sex": "female", "birth_year": 1990, "height_in": 65}

    def test_the_papers_own_example(self):
        # Yamada 2022: a man of 20 and 70 kg, PAL 1.75, at 10 C and 50%, uses
        # 3.2 L. At 20 C the equation adds 1.865*300 - 19.66*10 = 363 mL.
        assert home.water_need_ml("male", 20, 70, 1.75) == pytest.approx((3200 + 363) * .68, abs=40)
        assert home.water_need_ml("female", 20, 60, 1.75) == pytest.approx((2700 + 363) * .68, abs=40)

    def test_details_and_weight_replace_the_general_figure(self, svc):  # noqa: F811
        assert svc.water()["missing"] == ["sex", "birth_year", "height", "weight"]
        svc.set_food_settings(self.me)
        got = svc.water()
        assert (got["goal_ml"], got["goal_from"], got["missing"]) == (2200, "general", ["weight"])
        svc.log_weight(140)
        got = svc.water()
        assert got["goal_from"] == "worked_out" and got["goal_ml"] == got["worked_out_ml"] != 2200 and got["activity_from"] == "assumed"
        svc.set_food_settings({"sex": "male"})
        assert svc.water()["goal_ml"] - got["goal_ml"] == pytest.approx(374.9 * .68, abs=1)

    def test_a_typed_goal_wins_until_it_is_taken_back(self, svc):  # noqa: F811
        svc.set_food_settings({**self.me, "water_goal_ml": 2500})
        svc.log_weight(140)
        got = svc.water()
        assert (got["goal_ml"], got["goal_from"]) == (2500, "own") and got["worked_out_ml"]
        svc.set_food_settings({"water_goal_ml": None})
        assert svc.water()["goal_ml"] == got["worked_out_ml"]

    def test_the_goal_and_settings_share_one_set_of_details(self, svc):  # noqa: F811
        svc.log_weight(140)
        svc.set_goal({"kind": "maintain", "rate": 0.0, "target_lb": None, "activity": "low", "trains": False, **self.me})
        assert svc.food_settings()["height_in"] == 65
        svc.set_food_settings({"height_in": 66.5})
        assert svc.get_goal()["goal"]["height_in"] == 66.5
        with pytest.raises(ValueError):
            svc.set_food_settings({"sex": None})
        svc.set_goal(None)
        assert svc.food_settings()["height_in"] == 66.5 and svc.get_goal()["sex"] == "female"

    def test_children_get_no_worked_out_goal(self, svc):  # noqa: F811
        svc.set_food_settings({**self.me, "birth_year": 2012})
        svc.log_weight(110)
        assert svc.water()["worked_out_ml"] is None and svc.water()["adult"] is False


class TestSettings:
    def test_nothing_personal_is_assumed(self, svc):  # noqa: F811
        his = svc.food_settings()
        assert his["resting_kcal"] is None and his["never_eat"] == [] and his["traces_ok"] is False

    def test_change_and_put_back(self, svc):  # noqa: F811
        svc.set_food_settings({"never_eat": [" Olives ", "olives", ""], "resting_kcal": 1500.4})
        assert svc.food_settings()["never_eat"] == ["olives"] and svc.food_settings()["resting_kcal"] == 1500
        assert svc.set_food_settings({"resting_kcal": None})["resting_kcal"] is None

    @pytest.mark.parametrize("bad", [{"colour": 1}, {"water_goal_ml": 10}, {"gain_kcal": "lots"},
                                     {"protein_low_g": 90, "protein_high_g": 80}])
    def test_a_bad_value_changes_nothing(self, svc, bad):  # noqa: F811
        with pytest.raises(ValueError):
            svc.set_food_settings({"traces_ok": True, **bad})
        assert svc.food_settings()["traces_ok"] is False

    def test_own_protein_target_replaces_the_reference(self, svc):  # noqa: F811
        svc.set_food_settings({"protein_low_g": 80, "protein_high_g": 95})
        protein = base._nutrient(svc.get_day("2026-12-22")["nutrients"], "protein_g")
        assert (protein["target"], protein["target_high"], protein["target_kind"]) == (80, 95, "own")


class TestNeverEat:
    @pytest.mark.parametrize("food,hit", [
        ("Turkey, whole, breast, meat only", True), ("boneless turkey breasts or thighs", False),
        ("turkey thighs", False), ("Olive tapenade", True), ("olives", True), ("Cherry tomatoes", False),
        ("sour cherries", True), ("", False)])
    def test_words(self, food, hit):
        assert suggest.never_match(["turkey breast", "olives", "sour cherry"])(food) is hit

    def test_an_empty_list_stops_nothing(self):
        assert suggest.never_match([])("anything") is False

    @pytest.mark.parametrize("never,food,hit", [
        ("nuts", "Peanut butter", True), ("Nuts", "chopped walnuts", True), ("nuts", "Cashews, raw", True),
        ("tree nuts", "almond flour", True), ("tree nuts", "peanuts", False), ("nuts", "coconut milk", False),
        ("nuts", "nutmeg", False), ("nuts", "butternut squash", False), ("nuts", "doughnut", False),
        ("pork", "bacon", True), ("pork", "Ham, sliced", True), ("pork", "Italian sausage", True),
        ("pork", "turkey bacon", False), ("pork", "hamburger", False), ("beef", "ribeye steak", True),
        ("beef", "Little hamburger", True), ("beef", "turkey burger", False), ("beef", "tuna steak", False),
        ("fish", "salmon filets", True), ("fish", "shrimp", False), ("shellfish", "garlic shrimp", True),
        ("seafood", "cod", True), ("seafood", "crab", True), ("red meat", "lamb chops", True),
        ("eggs", "mayonnaise", True), ("eggs", "vegan mayo", False), ("eggs", "Eggplant", False),
        ("mushrooms", "baby bella", True), ("soy", "firm tofu", True), ("berries", "Strawberries, raw", True),
        ("beans", "hummus", True), ("pork", "bacon or turkey bacon", False), ("pork chops", "bacon", False),
        ("pork", "Egg Fried Rice (GF, no bacon)", False), ("nuts", "nut-free granola", False),
        ("bacon", "Salad without bacon", False), ("pork", "Pork buns, no onion", True)])
    def test_a_group_covers_the_foods_in_it(self, never, food, hit):
        assert suggest.never_match([never])(food) is hit

    def test_places_name_what_their_orders_hide(self):
        hit = suggest.never_match(["chicken"])
        assert {p["place"] for p in places.PLACES if hit(p.get("made_of") or "")} == \
            {"Chick-fil-A", "Chili's", "Moe's Southwest Grill", "Subway"}

    def test_suggestions_leave_them_out_and_say_so(self, full):
        full.set_food_settings({"never_eat": ["potato", "lentils"]})
        got = full.suggestions()
        assert "LongHorn Steakhouse" not in [c["title"] for c in got["eat_out"]]
        assert "LongHorn Steakhouse" in got["left_out"]["never"] and "Lentil soup" in got["left_out"]["never"]

    def test_cross_contact_notes_go_only_when_traces_are_fine(self, full):
        def notes():
            return " ".join(n for c in full.suggestions()["eat_out"] for n in c["notes"])
        assert "cross-contact" in notes()
        full.set_food_settings({"traces_ok": True})
        after = notes()
        assert "cross-contact" not in after and "glove" not in after and "traces" not in after
        assert "Its flour tortillas have gluten" in after


class TestLeftovers:
    """What they cooked shows under Eat now, whatever they changed while cooking."""
    TAMARI = "Soy sauce made from soy (tamari)"  # USDA's name for it

    def cook(self, full, adjustments):
        full.ensure_foods([1005])
        full.store.upsert_fdc_food({**full.store.get_foods([1005])[1005], "fdc_id": 1005, "description": self.TAMARI})
        full.ensure_foods([1001, 1002, 1004])
        rid = full.store.add_recipe("Stir fry bowl", 3, None, None, [
            {"food_id": 1002, "grams": 400, "original_text": "1 can tomatoes"},
            {"food_id": 1004, "grams": 100, "original_text": "1/2 cup yogurt"},
            {"food_id": 1005, "grams": 70, "original_text": "1/4 cup tamari (GF)"}], 14)
        full.record_batch(rid, 4, "2026-12-22", adjustments=adjustments)
        got = full.suggestions()
        return [c["title"] for c in got["eat_now"]], got["left_out"]["contains"]

    def test_less_tamari_is_still_tamari(self, full):
        shown, out = self.cook(full, [{"food_id": 1004, "grams": 0}, {"food_id": 1005, "grams": 36},
                                      {"food_id": 1001, "grams": 200}])
        assert "Stir fry bowl" in shown and "Stir fry bowl" not in out

    def test_what_they_left_in_still_counts(self, full):
        shown, out = self.cook(full, [{"food_id": 1005, "grams": 36}])
        assert "Stir fry bowl" not in shown and "Stir fry bowl" in out

    def test_a_batch_on_todays_plan_is_not_too_salty_to_show(self, full):
        full.plan_meals([{"date": "2026-12-22", "meal": "dinner", "tandoor_id": 14, "servings": 3}])
        shown, _ = self.cook(full, [{"food_id": 1004, "grams": 0}, {"food_id": 1005, "grams": 160}])
        assert "Stir fry bowl" in shown


class TestWeek:
    def test_missing_thaw_and_leftovers(self, full):
        rid = full.store.add_recipe("Lentil soup, my way", 4, None, None,
                                    [{"food_id": 1002, "grams": 400, "original_text": "1 cup lentils"}], 14)
        full.ensure_foods([1002])
        got = full.week()
        fish, again, soup, title = got["meals"]
        assert again["again"] and again["missing"] is None and not fish["again"]
        assert fish["missing"] == ["soy sauce", "lime"] and fish["kcal"] is None
        assert soup["missing"] == ["lentils"] and soup["recipe_id"] == rid and soup["kcal"] > 0
        assert title["missing"] is None and title["recipe_id"] is None
        assert [(t["food"], t["for"]) for t in got["thaw"]] == [("cod", "Fish tacos")]
        assert got["meal_types"] == ["Lunch", "Dinner"]
        full.cooked("cook-key-1", rid, 3)
        assert full.cooked("cook-key-1", rid, 3)["batch_id"] == 1  # a retry
        soup = full.week()["meals"][2]
        assert soup["left"] == 3 and soup["missing"] is None

    def planned(self, full, *meals):
        full.ensure_foods([1002])
        rid = full.store.add_recipe("Lentil soup, my way", 4, None, None, [{"food_id": 1002, "grams": 400}], 14)
        ids = [m["plan_id"] for m in full.plan_meals([{"date": "2026-12-22", **m} for m in meals])]
        return rid, ids, lambda: {m["plan_id"]: m for m in full.week()["meals"]}

    def slots(self, full):
        return [(e["meal"], round(e["kcal"])) for e in full.get_day("2026-12-22")["entries"]]

    def test_eating_a_planned_recipe_logs_it_at_its_own_meal(self, full):
        _, (plan, _), row = self.planned(full, {"meal": "dinner", "tandoor_id": 14}, {"meal": "lunch", "title": "Dinner out"})
        want = row()[plan]["meal_kcal"]
        got = full.eat_planned("ate-000001", plan)
        assert got["logged"] and got["meal"] == "dinner" and got["left"] == 0 and self.slots(full) == [("dinner", want)]
        assert full.eat_planned("ate-000001", plan)["entry_ids"] == got["entry_ids"] and len(self.slots(full)) == 1, "a retry"
        with pytest.raises(ValueError, match="already"):
            full.eat_planned("ate-000002", plan)
        eaten = row()[plan]
        assert eaten["eaten"] and eaten["tied"] and eaten["logged_kcal"] == want and not eaten["left"]
        full.not_eaten_planned(plan)
        assert self.slots(full) == [] and not row()[plan]["eaten"] and full.list_batches() == []
        assert full.eat_planned("ate-000003", plan)["logged"] and row()[plan]["eaten"]

    def test_portions_the_plan_makes_beyond_the_meal_are_left(self, full):
        _, (plan,), row = self.planned(full, {"meal": "dinner", "tandoor_id": 14, "servings": 3, "note": "3 portions"})
        eat = row()[plan]["eat"]
        assert row()[plan]["cooks"] == 3
        got = full.eat_planned("ate-000001", plan)
        assert got["left"] == 3 - eat > 0
        assert row()[plan]["eaten"]
        full.not_eaten_planned(plan)
        assert self.slots(full) == [] and full.list_batches() == []

    def test_leftovers_are_eaten_first_when_there_are_enough(self, full):
        rid, (plan, more), row = self.planned(full, {"meal": "lunch", "tandoor_id": 14}, {"meal": "dinner", "tandoor_id": 14, "servings": 3})
        full.cooked("cook-key-1", rid, 4, cooked_on="2026-12-21")
        assert full.eat_planned("ate-000001", plan)["left"] == 3
        full.log_intake("2026-12-21", "snack", batch_id=1, portions=2)
        assert full.eat_planned("ate-000002", more) == {"logged": False}, "one portion is left of the three"
        assert [m for m, _ in self.slots(full)] == ["lunch"]
        full.not_eaten_planned(plan)
        assert [b["batch_id"] if "batch_id" in b else b["id"] for b in full.list_batches()] == [1], "they cooked that themselves"

    def plain(self, full, meal, food_id, grams, **more):
        return full.plan_meals([{"date": "2026-12-22", "meal": meal, "food_id": food_id, "grams": grams, **more}])[0]

    def test_a_plain_food_counts_as_logging_it_would(self, full):
        got = self.plain(full, "lunch", 1002, 135, title="Lentils")
        assert (got["name"], got["food_id"], got["grams"], got["tandoor_id"], got["result"]) == ("Lentils", 1002, 135, None, "added")
        row = next(m for m in full.week()["meals"] if m["plan_id"] == got["plan_id"])
        assert row["meal_kcal"] > 0 and row["recipe_id"] is None and row["missing"] == ["Lentils"]
        coming = full.get_day("2026-12-22")
        assert full._planned_today([])["meals"][0]["kcal"] == row["meal_kcal"] and coming["entries"] == []
        ate = full.eat_planned("ate-000001", got["plan_id"])
        assert ate["logged"] and ate["left"] is None and self.slots(full) == [("lunch", row["meal_kcal"])]
        full.not_eaten_planned(got["plan_id"])
        assert self.slots(full) == []

    def test_planning_the_same_food_again_only_changes_its_grams(self, full):
        one = self.plain(full, "lunch", 1002, 135)
        assert self.plain(full, "lunch", 1002, 135)["result"] == "unchanged"
        two = self.plain(full, "lunch", 1002, 200)
        assert (two["plan_id"], two["result"], two["grams"]) == (one["plan_id"], "updated", 200)
        assert one["name"] == full.store.get_foods([1002])[1002]["description"][:64]

    def test_a_part_can_be_changed_moved_and_swapped(self, full):
        plan = self.plain(full, "lunch", 1002, 135, title="Lentils")["plan_id"]
        assert full.change_planned_meal(plan, grams=90)["grams"] == 90
        moved = full.change_planned_meal(plan, day="2026-12-23", meal="dinner")
        assert (moved["date"], moved["meal"], moved["grams"]) == ("2026-12-23", "Dinner", 90)
        other = full.change_planned_meal(plan, food_id=1001, grams=50, title="Something else")
        assert (other["name"], other["food_id"], other["grams"]) == ("Something else", 1001, 50)
        assert "food_id" not in full.change_planned_meal(plan, title="Dinner out") and full._plan_foods() == {}
        with pytest.raises(ValueError, match="only a plain food has grams"):
            full.change_planned_meal(plan, grams=10)
        assert full.change_planned_meal(plan, food_id=1002, grams=20)["food_id"] == 1002
        assert "food_id" not in full.change_planned_meal(plan, tandoor_id=14) and full._plan_foods() == {}

    def test_a_removed_food_is_forgotten_but_can_be_put_back(self, full):
        plan = self.plain(full, "lunch", 1002, 135, title="Lentils")["plan_id"]
        gone = full.remove_planned_meal(plan)
        assert (gone["food_id"], gone["grams"]) == (1002, 135) and full._plan_foods() == {}

    @pytest.mark.parametrize("bad", [{"grams": None}, {"grams": 0}, {"grams": 6000}, {"grams": 10, "tandoor_id": 14},
                                     {"grams": 10, "retention_code": "9999"}])
    def test_a_plain_food_is_checked_before_anything_is_planned(self, full, bad):
        before = len(full.meal_plan()["meals"])
        with pytest.raises(ValueError):
            full.plan_meals([{"date": "2026-12-22", "meal": "lunch", "title": "Toast"}, {"date": "2026-12-22", "meal": "lunch", "food_id": 1002, **bad}])
        with pytest.raises(ValueError):
            full.plan_meals([{"date": "2026-12-22", "meal": "lunch", "title": "Toast", "grams": 5}])
        assert len(full.meal_plan()["meals"]) == before

    def test_the_whole_meal_is_logged_with_one_tap(self, full):
        _, (dish, out, other), row = self.planned(full, {"meal": "lunch", "tandoor_id": 14}, {"meal": "lunch", "title": "Dinner out"},
                                                  {"meal": "dinner", "tandoor_id": 14})
        food = self.plain(full, "lunch", 1002, 135, title="Lentils")["plan_id"]
        got = full.eat_meal("ate-000001", "Lunch")
        assert [x["plan_id"] for x in got["logged"]] == [dish, food] and [x["plan_id"] for x in got["not_logged"]] == [out]
        rows = row()
        assert rows[dish]["eaten"] and rows[food]["eaten"] and not rows[out]["eaten"] and not rows[other]["eaten"]
        assert sum(k for _, k in self.slots(full)) == pytest.approx(rows[dish]["meal_kcal"] + rows[food]["meal_kcal"], abs=2)
        again = full.eat_meal("ate-000001", "lunch")
        assert [x["plan_id"] for x in again["logged"]] == [dish, food] and len(self.slots(full)) == 2, "a retry"
        assert full.eat_meal("ate-000002", "lunch")["logged"] == [] and len(self.slots(full)) == 2, "eaten already"
        full.not_eaten_planned(food)
        assert [x["plan_id"] for x in full.eat_meal("ate-000003", "lunch")["logged"]] == [food]
        with pytest.raises(LookupError, match="isn't on the plan"):
            full.eat_meal("ate-000004", "Breakfast")
        with pytest.raises(ValueError, match="hasn't happened"):
            full.eat_meal("ate-000004", "lunch", "2026-12-23")

    def test_the_same_food_at_another_meal_is_not_the_planned_one(self, full):
        plan = self.plain(full, "dinner", 1002, 135, title="Lentils")["plan_id"]
        eaten = lambda: next(m for m in full.week()["meals"] if m["plan_id"] == plan)["eaten"]  # noqa: E731
        full.log_intake("2026-12-22", "lunch", food_id=1002, grams=100)
        assert not eaten()
        full.log_intake("2026-12-22", "dinner", food_id=1002, grams=100)
        assert eaten()

    def test_missing_plain_foods_go_on_the_shopping_list(self, full):
        for meal in ("lunch", "dinner"):
            self.plain(full, meal, 1002, 135, title="Lentils")
        self.plain(full, "lunch", 1001, 80, title="Carrots")
        got = full.shop_for_plan(1)
        assert got["added"] == ["Lentils"] and [(i["name"], i["amount"]) for i in got["items"]] == [("Lentils", "135 g + 135 g")]
        assert next(m for m in full.week()["meals"] if m["name"] == "Lentils")["listed"] == 1

    def test_what_only_the_person_can_say_is_asked(self, full):
        _, (out,), row = self.planned(full, {"meal": "dinner", "title": "Dinner out"})
        assert full.eat_planned("ate-000001", out) == {"logged": False} and self.slots(full) == []
        with pytest.raises(LookupError, match="isn't on the plan"):
            full.eat_planned("ate-000002", 9999)
        with pytest.raises(ValueError, match="hasn't happened"):
            full.eat_planned("ate-000002", out, "2026-12-23")

    def test_thaw_reminder_until_it_is_done(self, full, monkeypatch):
        item, = full.thaw()["items"]
        assert item["text"] == "For Fish tacos, dinner tomorrow. The freezer has 1 lb."
        # Done covers that meal, not the next one with the same fish.
        assert full.thaw_done(item["entry_id"])["items"] == [], "fish for the day after waits a day"
        monkeypatch.setattr(sys.modules[type(full).__module__], "today", lambda: TODAY + timedelta(days=1))
        full.stock_pantry([{"food": "cod", "amount": 2, "unit": "lb", "location": "Freezer", "use_by": "2027-06-01"}])
        assert full.thaw()["items"] == [], "that lunch is leftovers from the first cooking"
        monkeypatch.setattr(home, "LEFTOVER_DAYS", 0)  # as if it had to be cooked again
        item, = full.thaw()["items"]
        assert item["on"] == "2026-12-24" and item["location"] == "Freezer"
        assert full.thaw_done(item["entry_id"])["items"] == [] == full.week()["thaw"]
        assert "thaw_done" not in full.food_settings()

    def test_done_moves_what_the_meal_takes_and_new_bags_dont_ask_again(self, full, monkeypatch):
        full.stock_pantry([{"food": "cod", "amount": 4, "unit": "lb", "location": "Freezer"}])
        item, = full.thaw()["items"]
        monkeypatch.setattr(home, "grams_taken", lambda need: 453.592)
        item, = full.thaw()["items"]
        assert full.thaw_done(item["entry_id"])["items"] == []
        held = {i["location"]: (i["amount"], i["use_by"]) for i in full.pantry("cod")["items"]}
        assert held["Freezer"][0] == 3 and held["Fridge"] == (1, "2026-12-23")
        full.stock_pantry([{"food": "cod", "amount": 2, "unit": "lb", "location": "Freezer", "use_by": "2027-06-01"}])
        assert full.thaw()["items"] == []

    def test_an_amount_they_give_is_what_moves(self, full):
        full.stock_pantry([{"food": "cod", "amount": 4, "unit": "lb", "location": "Freezer"}])
        item, = full.thaw()["items"]
        assert full.thaw_done(item["entry_id"], amount=1.5)["items"] == []
        assert {i["location"]: i["amount"] for i in full.pantry("cod")["items"]} == {"Freezer": 2.5, "Fridge": 1.5}
        with pytest.raises(LookupError):
            full.thaw_done(item["entry_id"], amount=1)

    def test_all_of_it_moves_it_in_the_pantry(self, full):
        item, = full.thaw()["items"]
        assert full.thaw_done(item["entry_id"], True)["items"] == []
        assert [i["location"] for i in full.pantry("cod")["items"]] == ["Fridge"]

    def test_cooking_names_the_pantry_items_it_may_have_used(self, full):
        rid = full.store.add_recipe("Soup", 4, None, None, [{"food_id": 1002, "grams": 400}], 14)
        full.ensure_foods([1002])
        assert [u["food"] for u in full.cooked("cook-key-2", rid, 4)["used"]] == ["carrots"]
        with pytest.raises(ValueError):
            full.cooked("cook-key-3", rid, 4, cooked_on="2026-12-23")

    def test_the_same_dish_twice_is_two_meals(self, full):
        rid = full.store.add_recipe("Lentil soup", 4, None, None, [{"food_id": 1002, "grams": 400}], 14)
        full.ensure_foods([1002])
        full.plan_meals([{"date": "2026-12-22", "meal": m, "tandoor_id": 14} for m in ("lunch", "dinner")])
        batch = full.cooked("cook-key-5", rid, 4)["batch_id"]
        full.log_intake("2026-12-22", "lunch", batch_id=batch, portions=1)
        assert [(m["meal"], m["eaten"]) for m in full.week()["meals"][:2]] == [("Lunch", True), ("Dinner", False)]
        assert full.week()["meals"][1]["batch_id"] == batch
        assert [p["meal"] for p in full.suggestions()["planned"]] == ["Dinner"]

    def test_an_eaten_meal_shows_what_was_logged(self, full):
        rid = full.store.add_recipe("Lentil soup", 4, None, None, [{"food_id": 1002, "grams": 400}], 14)
        full.ensure_foods([1001, 1002])
        full.plan_meals([{"date": "2026-12-22", "meal": "lunch", "tandoor_id": 14},
                         {"date": "2026-12-22", "meal": "dinner", "title": "Leftover stew", "note": "Eaten Dec 22."}])
        batch = full.cooked("cook-key-7", rid, 4)["batch_id"]
        full.log_intake("2026-12-22", "lunch", batch_id=batch, portions=2)
        full.log_intake("2026-12-22", "lunch", food_id=1001, grams=100)
        full.log_intake("2026-12-22", "snack", food_id=1001, grams=50)
        week, day = full.week(), full.get_day("2026-12-22")
        lunch, stew = [m for m in week["meals"] if m["date"] == "2026-12-22"]
        assert lunch["meal_kcal"] == lunch["logged_kcal"] == sum(e["kcal"] for e in day["entries"] if e["meal"] == "lunch")
        assert week["eaten_kcal"] == pytest.approx(sum(e["kcal"] for e in day["entries"]), abs=2)
        assert stew["eaten"] and stew["logged_kcal"] is None and "entries" not in lunch  # only the note says so

    def test_two_dishes_at_one_meal_are_not_counted_twice(self):
        entry = lambda kcal: {"meal": "dinner", "kcal": kcal, "amounts": {"protein_g": 1}}  # noqa: E731
        meals = [{"meal": "Dinner", "eaten": True, "entries": [entry(300)], "kcal": 9}, {"meal": "Dinner", "eaten": True, "entries": [entry(200)], "kcal": None},
                 {"meal": "Lunch", "eaten": False, "entries": None, "kcal": 7}]
        home.count_what_was_eaten(meals, [entry(50)])
        assert [m.get("logged_kcal") for m in meals] == [350, 200, None] and meals[1]["kcal"] == 200

    def test_what_they_cooked_can_go_in_three_places(self, full):
        rid = full.store.add_recipe("Lentil bread", 4, None, None, [{"food_id": 1002, "grams": 400}])
        full.ensure_foods([1002])
        for _ in range(2):  # a retry changes nothing
            batch = full.cooked("cook-key-8", rid, 4, frozen=1, room_temp=2)["batch_id"]
        [row] = [b for b in full.list_batches() if b["batch_id"] == batch]
        assert (row["portions_left"], row["frozen"], row["room_temp"]) == (4, 1, 2)
        full.log_intake(batch_id=batch, portions=2, confirmed=True)  # the fridge's, then one that was out
        [row] = [b for b in full.list_batches() if b["batch_id"] == batch]
        assert (row["portions_left"], row["frozen"], row["room_temp"]) == (2, 1, 1)
        with pytest.raises(nutrition_service.Wrong, match="only 4 portions"):
            full.cooked("cook-key-9", rid, 4, frozen=3, room_temp=2)

    def test_what_is_left_can_be_changed_in_each_place(self, full):
        rid = full.store.add_recipe("Lentil bread", 4, None, None, [{"food_id": 1002, "grams": 400}])
        full.ensure_foods([1002])
        batch = full.cooked("cook-key-7", rid, 4, frozen=1)["batch_id"]
        full.log_intake(batch_id=batch, portions=1, confirmed=True)
        row = lambda: next((b for b in full.list_batches() if b["batch_id"] == batch), None)  # noqa: E731
        kcal = lambda: [e["kcal"] for e in full.get_day()["entries"]]  # noqa: E731
        ate = kcal()
        assert full.batch_left(batch, 1, 0.5, 0)["portions_left"] == 1.5  # some went without being logged
        assert (row()["portions"], row()["portions_left"], row()["frozen"], row()["room_temp"]) == (4, 1.5, 0.5, 0)
        assert full.batch_left(batch, 2, 3, 1)["portions_left"] == 6  # more than was thought
        assert (row()["portions_left"], row()["frozen"], row()["room_temp"]) == (6, 3, 1)
        full.log_intake(batch_id=batch, portions=1, confirmed=True)
        assert (row()["portions_left"], row()["frozen"]) == (5, 3) and kcal() == ate * 2  # a portion is still the same size
        with pytest.raises(nutrition_service.Wrong):
            full.batch_left(batch, 30, 30, 0)
        assert full.batch_left(batch, 0, 0, 0)["finished"] and row() is None and kcal() == ate * 2
        with pytest.raises(nutrition_service.Missing):
            full.batch_left(batch, 1, 0, 0)

    def test_a_saved_food_can_be_put_right(self, full):
        milk = full.add_custom_food("Oat milk", "1 cup", 240, {"energy_kcal": 70, "copper_mg": 0.0696})["food_id"]
        full.log_intake(food_id=milk, grams=240, confirmed=True)
        says = lambda x: {f["key"]: f["value"] for f in x["fields"]}  # noqa: E731
        was = full.food_label(milk)
        assert (was["status"], says(was)["energy_kcal"], says(was)["carbs_g"], says(was)["copper_mg"]) == ("saved", 70, None, 0.0696)
        got = full.correct_food(milk, "Oat milk", "1 cup", 240, {"energy_kcal": 70, "carbs_g": 3, "sugars_g": 0})
        assert got["food"]["food_id"] == milk and says(got)["carbs_g"] == 3 and says(got)["sugars_g"] == 0
        [entry] = full.get_day(by_food=True)["entries"]
        assert entry["amounts"]["carbs_g"] == 3, "what was logged with it is right too"
        full.ensure_foods([1002])
        with pytest.raises(nutrition_service.Wrong, match="USDA"):
            full.correct_food(1002, "Lentils", "1 cup", 200, {"energy_kcal": 1})
        with pytest.raises(nutrition_service.Missing):
            full.food_label(-999)
        with pytest.raises(nutrition_service.Wrong):
            full.correct_food(milk, " ", "1 cup", 240, {"energy_kcal": 1})

    def test_a_title_can_be_something_they_cooked(self, full):
        rid = full.store.add_recipe("Whatever's left", 2, None, None, [{"food_id": 1002, "grams": 400}])
        full.ensure_foods([1002])
        full.cooked("cook-key-6", rid, 2)
        last = full.week()["meals"][-1]
        assert last["left"] == 2 and last["kcal"] > 0

    def test_dishes_flag_what_they_will_not_eat(self, full):
        full.set_food_settings({"never_eat": ["cod"]})
        assert {d["name"]: d["never"] for d in full.dishes()} == {"Fish tacos": True, "Lentil soup": False}


class TestShopping:
    def test_from_the_plan(self, full):
        got = full.shop_for_plan()
        assert [(i["name"], i["amount"], i["meals"]) for i in got["items"]] == [
            ("soy sauce", "2 tbsp", "Fish tacos"), ("lime", "1", "Fish tacos"), ("lentils", "1 cup", "Lentil soup")]
        assert got["in_pantry"] == ["carrots", "cod"] and got["no_recipe"] == ["Whatever's left"]
        assert "gluten" in got["items"][0]["warn"] and got["items"][1]["warn"] is None
        assert full.shop_for_plan()["added"] == []  # nothing twice

    @pytest.mark.parametrize("amount,times,want", [("1 1/2 cups", 2, "3 cups"), ("1/3 cup", 2, "0.67 cup"), ("2", .5, "1"), ("2-3 cloves", 2, "2-3 cloves"),
                                                   ("a pinch", 3, "a pinch"), ("", 2, ""), ("1 lb", 1, "1 lb")])
    def test_for_more_or_fewer(self, amount, times, want):
        assert home.times_as_much(amount, times) == want

    def test_one_recipe(self, full):
        full.add_shopping([{"name": "lime", "amount": "1"}])
        got = full.recipe_needs(15, 2)
        assert got["name"] == "Fish tacos" and {"key": "lime", "name": "lime", "amount": "2", "pantry": False, "listed": True} in got["items"]
        assert [i["name"] for i in got["items"] if i["pantry"]] == ["cod"], "said, and theirs to judge"
        assert len(full.shopping()["items"]) == 1, "looking changes nothing"
        after = full.shop_for_recipe(got["name"], [{k: i[k] for k in ("key", "name", "amount")} for i in got["items"] if not i["pantry"]])
        lime = next(i for i in after["items"] if i["name"] == "lime")
        assert after["more"] == ["lime"] and (lime["amount"], lime["meals"]) == ("1 + 2", "Fish tacos") and "soy sauce" in after["added"]
        with pytest.raises(LookupError):
            full.recipe_needs(999)

    def test_the_plan_tells_what_is_on_the_list_from_what_is_missing(self, full):
        def tacos():
            m = next(m for m in full.week("2026-12-23")["meals"] if m["tandoor_id"] == 15)
            return m["missing"], m["listed"]
        assert tacos() == (["soy sauce", "lime"], 0)
        full.add_shopping([{"name": "limes"}])
        assert tacos() == (["soy sauce"], 1)
        full.set_food_settings({"low_sodium": True})
        soy = next(i for i in full.recipe_needs(15)["items"] if "soy sauce" in i["name"])
        full.shop_for_recipe("Fish tacos", [{k: soy[k] for k in ("key", "name", "amount")}])
        assert soy["name"] == "low-sodium soy sauce" and tacos() == ([], 2)
        lime = next(i for i in full.shopping()["items"] if i["name"] == "limes")
        full.change_shopping(lime["id"], removed=True)
        assert tacos() == (["lime"], 1)

    def test_a_saved_version_brings_its_swaps(self, full):
        full.store.add_recipe("Fish tacos, my way", 2, None, None, [
            {"food_id": 1005, "grams": 30, "original_text": "2 tbsp tamari"},
            {"food_id": 1001, "grams": 450, "original_text": "1 lb cod"}], 15)
        full.ensure_foods([1001, 1005])
        assert "soy sauce" not in [i["name"] for i in full.shop_for_plan()["items"]]
        assert ("tamari", "2 tbsp") in [(i["name"], i["amount"]) for i in full.shopping()["items"]]

    def test_what_they_ticked_or_took_off_stays_off(self, full):
        soy, lime, _ = full.shop_for_plan()["items"]
        full.change_shopping(soy["id"], got=True)
        full.change_shopping(lime["id"], removed=True)
        got = full.shop_for_plan()
        assert got["added"] == [] and set(got["skipped"]) == {"soy sauce", "lime"}
        assert [i["name"] for i in full.clear_shopping()["items"]] == ["lentils"]
        with pytest.raises(LookupError):
            full.change_shopping(lime["id"], got=True)

    def test_total_counts_what_is_still_to_buy(self, full):
        a, b, _ = full.shop_for_plan()["items"]
        full.change_shopping(a["id"], product={"cost": 3.5})
        full.change_shopping(b["id"], product={"cost": 1.25})
        assert full.shopping()["total"] == 4.75
        assert full.change_shopping(b["id"], got=True)["total"] == 3.5

    def test_added_by_hand(self, svc):  # noqa: F811
        svc.add_shopping([{"name": "  Star   anise ", "amount": "1 jar"}])
        got = svc.add_shopping([{"name": "star anise"}])
        assert got["added"] == [] and got["items"][0]["name"] == "Star anise"
        with pytest.raises(ValueError):
            svc.add_shopping([{"name": " "}])


class TestAisles:
    @pytest.mark.parametrize("at,want", [
        ([{"description": "AISLE 9", "number": "9", "bayNumber": "10"}], (9, "Aisle 9", 10)),
        ([{"description": "DAIRY", "number": "100", "bayNumber": "4"}], (None, "Dairy", 4)),
        ([{"description": "BAKERY 5", "number": "459"}], (None, "Bakery 5", None)),
        ([{"description": "DELI/BAKE", "number": "0"}], (None, "Deli/bake", None)),
        ([{"number": "7"}, {"description": "Aisle 07"}], (7, "Aisle 7", None))])
    def test_a_department_never_passes_for_an_aisle(self, at, want):
        got = kroger.spot({"aisleLocations": at})
        assert (got["aisle"], got["name"], got["bay"]) == want

    def test_no_place(self):
        assert kroger.spot({}) is None and kroger.spot({"aisleLocations": [{"number": "3"}]}) is None

    def test_the_closest_products_decide(self, monkeypatch):
        shop = kroger.Kroger("id", "secret", "00000001", "America/Chicago")
        at = lambda d: {"aisleLocations": [{"description": d}]}  # noqa: E731
        shelves = {"rice": [at("SNACK WALL"), *[at("AISLE 9")] * 3], "kelp": [{}],
                   "baby spinach": [at("PRODUCE"), at("PRODUCE"), *[at("AISLE 14")] * 3]}

        def products(_head, term, _limit):
            if term == "gum":
                raise kroger.requests.ConnectionError
            return shelves[term]
        monkeypatch.setattr(shop, "_signed_in", dict)
        monkeypatch.setattr(shop, "_products", products)
        assert shop.spots(["baby spinach"])["baby spinach"]["name"] == "Produce"
        assert shop.spots(["rice", "kelp", "gum"]) == {"rice": {"aisle": 9, "name": "Aisle 9", "bay": None, "zone": "aisle"}, "kelp": None}

    def test_the_list_knows_where_things_are(self, svc):  # noqa: F811
        class Shop:
            ready, store, asked = True, "00000001", []

            def spots(self, names):
                self.asked.append(sorted(names))
                return {n: None if n == "Kelp" else {"aisle": 9, "name": "Aisle 9", "bay": 2, "zone": "aisle"} for n in names if n != "Gum"}
        svc.kroger = shop = Shop()
        got = svc.add_shopping([{"name": n} for n in ("Rice", "Kelp", "Gum", "Milk")])
        assert got["aisles"] and got["unplaced"] == 4 and [i["spot"] for i in got["items"]] == [None] * 4
        milk = {"cost": 3.0, "spot": {"aisle": None, "name": "Dairy", "bay": 4}}
        svc.change_shopping(got["items"][3]["id"], product=milk)
        got = svc.find_aisles()
        assert shop.asked == [["Gum", "Kelp", "Rice"]] and got["unplaced"] == 1, "only the one that got no answer"
        assert [i["spot"] and (i["spot"]["name"], i["spot"]["sure"]) for i in got["items"]] == [("Aisle 9", False), None, None, ("Dairy", True)]
        svc.find_aisles()
        assert shop.asked[1:] == [["Gum"]]
        shop.store = "00000002"
        assert [i["spot"] for i in svc.shopping()["items"]] == [None] * 4 and svc.shopping()["unplaced"] == 4, "another store has other aisles"

    @pytest.mark.parametrize("place,kept,zone", [
        ("AISLE 21", "Refrigerated", "chilled"), ("AISLE 16", "Frozen", "freezer"), ("AISLE 9", "Ambient", "aisle"), ("DAIRY", "Refrigerated", "dairy"),
        ("FRUIT", "Ambient", "produce"), ("SEAFOOD", "Frozen", "meat"), ("DELI 1", "Refrigerated", "other")])
    def test_the_kind_of_place(self, place, kept, zone):
        assert kroger.spot({"aisleLocations": [{"description": place}], "temperature": {"indicator": kept}})["zone"] == zone

    def test_a_product_picked_before_says_if_it_is_a_freezer(self, svc):  # noqa: F811
        class Shop:
            ready, store = True, "00000001"

            def numbered(self, upcs):
                return [{"productId": u, "description": "Oat Crisps", "aisleLocations": [{"description": "AISLE 16"}], "temperature": {"indicator": "Frozen"},
                         "items": [{"size": "10 oz", "price": {"regular": 4.0, "promo": 3.0}}]} for u in upcs]
        svc.kroger = Shop()
        svc.store.add_shopping("waffles", "waffles", "", "")
        one = svc.shopping()["items"][0]["id"]
        svc.change_shopping(one, product={"upc": "0001111000001", "cost": 4.0, "spot": {"aisle": 16, "name": "Aisle 16", "bay": 1}})
        assert svc.shopping()["unplaced"] == 1 and svc.shopping()["items"][0]["spot"]["zone"] is None
        got = svc.find_aisles()
        assert got["unplaced"] == 0 and got["items"][0]["spot"]["zone"] == "freezer"
        got = svc.add_shopping([{"name": "Oat Crisps", "upc": "0001111000002"}])
        assert got["added"] == ["Oat Crisps"] and got["items"][1]["product"]["upc"] == "0001111000002" and got["items"][1]["product"]["cost"] == 3.0
        assert got["items"][1]["product"]["ok_for"] == [], "nothing on its listing says it fits"
        assert got["items"][1]["warn"] == "Kroger doesn't list its ingredients, so it doesn't fit you"
        assert svc.add_shopping([{"name": "Oat Crisps", "upc": "0001111000002"}])["added"] == []

    def test_without_kroger_there_is_nothing_to_sort_by(self, svc):  # noqa: F811
        got = svc.add_shopping([{"name": "Rice"}])
        assert not got["aisles"] and got["unplaced"] == 0
        with pytest.raises(RuntimeError):
            svc.find_aisles()


class TestPrices:
    def _product(self, **item):
        return {"productId": "0001111000001", "description": "Made-up Thighs®", "items": [item],
                "itemInformation": {"averageWeightPerUnit": "4.79 [lb_av]"}}

    def test_sold_by_weight_is_a_package_not_a_pound(self):
        got = kroger.for_the_list(self._product(soldBy="WEIGHT", size="1 lb", price={"regular": 1.79, "promo": 0}))
        assert got["by_weight"] and got["about_lb"] == 4.79 and got["cost"] == 8.57
        assert got["unit_price"] == "$1.79 a pound" and got["name"] == "Made-up Thighs"

    @pytest.mark.parametrize("size,say", [("16 oz", "$0.25 an ounce"), ("2 lb", "$0.12 an ounce"),
                                          ("33.8 fl oz", "$0.12 a fluid ounce"), ("8 ct", "$0.50 each"), ("each", None)])
    def test_unit_price(self, size, say):
        got = kroger.for_the_list(self._product(soldBy="UNIT", size=size, price={"regular": 5, "promo": 4}))
        assert (got["price"], got["regular"], got["unit_price"]) == (4, 5, say)

    @pytest.mark.parametrize("brand,name,want", [("Thai Kitchen", "Red Curry Paste", "Thai Kitchen Red Curry Paste"), ("Reese®", "Prepared Horseradish", "Reese Prepared Horseradish"),
                                                 ("Bob's Red Mill", "Bob’s Red Mill® Chia Seeds", "Bob’s Red Mill Chia Seeds"), ("Fresh Citrus", "Limes", "Limes"), (None, "Cilantro", "Cilantro")])
    def test_the_brand_is_said_once(self, brand, name, want):
        assert kroger.full_name({"brand": brand, "description": name}) == want

    def test_a_picture_only_comes_from_kroger(self, monkeypatch):
        asked = []

        class Got:
            status_code, content, headers = 200, b"jpg", {"Content-Type": "image/jpeg"}
        monkeypatch.setattr(kroger.requests, "get", lambda url, **k: asked.append(url) or Got)
        shop = kroger.Kroger("id", "secret", "00000001", "America/Chicago")
        assert shop.image("0001111014130") == (b"jpg", "image/jpeg") and shop.image("../x") is None and shop.image("12") is None
        assert asked == ["https://www.kroger.com/product/images/medium/front/0001111014130"]

    def test_no_price_is_not_shown(self):
        assert kroger.for_the_list(self._product(soldBy="UNIT", size="1 ct")) is None


class TestSavedKeys:
    def _keys(self, monkeypatch, refuse=False, secret="a made-up secret"):
        monkeypatch.setenv("TANDOOR_API_TOKEN", "env-token")
        monkeypatch.delenv("KROGER_CLIENT_ID", raising=False)
        tried = []

        def test(fields):
            tried.append(dict(fields))
            if refuse:
                raise ValueError("Tandoor refused that token.")
        store = base.MemoryStore()
        return nutrition_keys.Keys(store, {s: test for s in nutrition_keys.SERVICES}, secret), store, tried

    def test_saved_encrypted_and_never_shown(self, monkeypatch):
        keys, store, tried = self._keys(monkeypatch)
        assert keys.get("tandoor") == {"token": "env-token"}
        said = keys.save("tandoor", {"token": " new-token "})
        assert keys.get("tandoor") == {"token": "new-token"} and tried == [{"token": "new-token"}]
        assert b"new-token" not in store.sealed["tandoor"]
        assert "token" not in json.dumps(said).replace("API token", "")
        shown = json.dumps(keys.status())
        assert "new-token" not in shown and "env-token" not in shown
        row = keys.status()["connections"][0]
        assert row["set"] and row["from_app"]
        keys.clear("tandoor")
        assert keys.get("tandoor") == {"token": "env-token"} and not keys.status()["connections"][0]["from_app"]

    def test_a_key_the_service_refuses_changes_nothing(self, monkeypatch):
        keys, store, _ = self._keys(monkeypatch, refuse=True)
        with pytest.raises(ValueError, match="Nothing was changed"):
            keys.save("tandoor", {"token": "wrong"})
        assert store.sealed == {}

    def test_without_the_server_secret_nothing_is_saved(self, monkeypatch):
        keys, _, _ = self._keys(monkeypatch, secret="")
        assert keys.status()["can_save"] is False
        with pytest.raises(ValueError, match="NUTRITION_SECRET_KEY"):
            keys.save("tandoor", {"token": "x"})

    def test_a_changed_server_secret_falls_back(self, monkeypatch):
        keys, store, _ = self._keys(monkeypatch)
        keys.save("tandoor", {"token": "new-token"})
        other = nutrition_keys.Keys(store, {}, "another secret")
        assert other.get("tandoor") == {"token": "env-token"}

    def test_a_phone_seals_them_itself_and_offers_only_what_it_can_use(self, monkeypatch):
        keys, store, _ = self._keys(monkeypatch, secret="")
        monkeypatch.delenv("FDC_API_KEY", raising=False)

        class Box:
            def encrypt(self, plain):
                return b"sealed" + plain[::-1]

            def decrypt(self, sealed):
                if not sealed.startswith(b"sealed"):
                    raise ValueError
                return sealed[6:][::-1]
        keys.keep_with(Box(), ("usda",))
        assert [c["id"] for c in keys.status()["connections"]] == ["usda"] and keys.status()["can_save"]
        keys.save("usda", {"api_key": "made-up-key"})
        assert keys.get("usda") == {"api_key": "made-up-key"} and store.sealed["usda"].startswith(b"sealed")
        store.sealed["usda"] = b"another phone's"
        keys.keep_with(Box(), ("usda",))
        assert keys.get("usda") == {"api_key": ""}
        assert keys.clear("usda")["said"] == "Removed." and store.sealed == {}
        for ask in (lambda: keys.save("kroger", {"client_id": "x"}), lambda: keys.check("tandoor"), lambda: keys.clear("claude")):
            with pytest.raises(LookupError):
                ask()

    def test_a_down_database_falls_back_and_is_asked_again(self, monkeypatch):
        keys, store, _ = self._keys(monkeypatch)

        def down():
            raise OSError("no database")
        real, store.saved_keys = store.saved_keys, down
        assert keys.get("tandoor") == {"token": "env-token"}
        store.saved_keys = real
        keys.save("tandoor", {"token": "new-token"})
        assert keys.get("tandoor") == {"token": "new-token"}

    @pytest.mark.parametrize("service,fields", [
        ("tandoor", {}), ("tandoor", {"address": "http://elsewhere"}), ("tandoor", {"token": "two words"}),
        ("kroger", {"location_id": "12"}), ("kroger", {"client_id": "only-half"})])
    def test_refuses(self, monkeypatch, service, fields):
        keys, store, _ = self._keys(monkeypatch)
        with pytest.raises(ValueError):
            keys.save(service, fields)
        assert store.sealed == {}

    def test_kroger_keys_come_first_and_the_store_after(self, monkeypatch):
        keys, _, tried = self._keys(monkeypatch)
        monkeypatch.delenv("KROGER_LOCATION_ID", raising=False)
        said = keys.save("kroger", {"client_id": "me", "client_secret": "hush"})
        assert said["said"] == "Saved. Kroger accepted it. Now choose your store."
        row = next(c for c in keys.status()["connections"] if c["id"] == "kroger")
        assert not row["set"] and row["next"] == "Now choose your store."
        assert keys.save("kroger", {"location_id": "01400513"})["said"] == "Saved. Kroger accepted it."
        row = next(c for c in keys.status()["connections"] if c["id"] == "kroger")
        assert row["set"] and row["next"] is None and tried[-1]["client_id"] == "me"

    def test_unknown_service(self, monkeypatch):
        keys, _, _ = self._keys(monkeypatch)
        with pytest.raises(LookupError):
            keys.save("stat", {"token": "x"})


@pytest.mark.parametrize("food,straight", [("broccoli florets", True), ("Frozen Peas and Carrots", True), ("sweet potato fries", True), ("mixed berries", True), ("vegetable scraps for stock", True),
                                           ("brussels sprouts", True), ("strawberries", True), ("salmon filets", False), ("Chicken Thigh", False), ("broccoli cheddar soup", False), ("corn dogs", False),
                                           ("pumpkin bread", False), ("green chile chicken", False), ("stock", False), ("mystery", False)])
def test_vegetables_go_in_frozen(food, straight):
    pantry = [{"entry_id": 1, "food": food, "amount": 1, "location": "Freezer"}]
    got = home.thaw([{"date": "2026-12-23", "meal": "Dinner", "name": "Dish", "tandoor_id": 9}], {9: [{"food": food}]}, pantry, TODAY, set())
    assert home.cooks_from_frozen(food) is straight and bool(got) is not straight


def test_two_drinks_in_the_same_moment_keep_one_order():
    class Store:
        def intake_between(self, start, end): return []
        def water_between(self, start, end): return [{"id": i, "drunk_on": end, "ml": 250, "name": None, "created_at": "2026-12-22T09:00:00"} for i in (4, 5)]
    assert [d["id"] for d in home.water(Store(), None, TODAY)["drinks"]] == [5, 4]


@pytest.mark.parametrize("food,days", [("salmon filets", 1), ("Cod", 1), ("raw shrimp", 1), ("chicken thighs", 2), ("ground beef", 2)])
def test_fish_waits_until_the_day_before(food, days):
    pantry = [{"entry_id": 1, "food": food, "amount": 1, "location": "Freezer"}]
    told = [n for n in range(5) if home.thaw([{"date": (TODAY + timedelta(days=n)).isoformat(), "meal": "Dinner", "name": food, "tandoor_id": None}], {}, pantry, TODAY, set())]
    assert told == list(range(days + 1))


def test_one_cooking_feeds_the_next_meals_and_needs_no_second_thaw():
    salmon = {"tandoor_id": 9, "meal": "Dinner", "name": "Honey Garlic Salmon", "servings": 1}
    meals = [{**salmon, "plan_id": i, "date": (TODAY + timedelta(days=i)).isoformat()} for i in range(3)]
    assert home.leftovers(meals, {9: 2.0}) == {1}, "2 servings: tonight and tomorrow, then cook again"
    assert home.leftovers(meals, {}) == set()
    bags = [{"entry_id": 1, "food": "salmon filets", "amount": 64, "unit": "oz", "location": "Freezer"}]
    need = {9: [{"food": "Salmon", "amount": "2 fillets"}, {"food": "fillets salmon, about 8 oz each", "amount": "2"}]}
    assert home.thaw(meals[1:2], need, bags, TODAY, set(), {}, {1}) == []
    assert home.thaw(meals[:1], need, bags, TODAY, set())[0]["takes_g"] == 454
    # Done for a meal covers every bag of that food, and two bags are asked about once.
    two = bags + [{**bags[0], "entry_id": 2, "amount": 16}]
    assert len(home.thaw(meals[:1], need, two, TODAY, set())) == 1
    assert home.thaw(meals[:1], need, two, TODAY, set(), {"salmon filets": TODAY.isoformat()}) == []
    # What's thawed counts until its date, not for a meal after it.
    thawed = bags + [{**bags[0], "entry_id": 3, "location": "Fridge", "use_by": (TODAY + timedelta(days=1)).isoformat()}]
    assert home.thaw(meals[:1], need, thawed, TODAY, set()) == []
    assert home.thaw([{**meals[0], "date": (TODAY + timedelta(days=1)).isoformat()}], need, thawed, TODAY + timedelta(days=1), set()) == []
    assert home.thaw([{**meals[0], "date": (TODAY + timedelta(days=2)).isoformat()}], need, thawed, TODAY + timedelta(days=1), set())


def test_thaw_leaves_out_what_is_already_in_the_fridge():
    pantry = [{"entry_id": 1, "food": "cod", "amount": 1, "location": "Freezer"},
              {"entry_id": 2, "food": "cod", "amount": 1, "location": "Fridge"},
              {"entry_id": 3, "food": "egg muffins", "amount": 4, "location": "Freezer"}]
    meals = [{"date": "2026-12-23", "meal": "Dinner", "name": "Fish", "tandoor_id": 9},
             {"date": "2026-12-24", "meal": "Breakfast", "name": "Egg muffins", "tandoor_id": None},
             {"date": "2026-12-26", "meal": "Breakfast", "name": "Egg muffins", "tandoor_id": None}]
    got = home.thaw(meals, {9: [{"food": "cod"}]}, pantry, TODAY, set())
    assert [(g["food"], g["on"]) for g in got] == [("egg muffins", "2026-12-24")]
    meals[1]["eaten"] = True
    assert home.thaw(meals, {9: [{"food": "cod"}]}, pantry, TODAY, set()) == []


class TestPortions:
    """The user's own plan, where a planned serving isn't always a portion."""
    @staticmethod
    def meal(tid, servings, note=""):
        return {"tandoor_id": tid, "servings": servings, "note": note}

    def eats(self, meals, makes, originals):
        return [(p["eat"], p["cooks"]) for p in home.portions(meals, makes, originals)]

    def test_a_pot_split_into_bigger_portions(self):
        meals = [self.meal(40, 6, "Cook the whole recipe: 3 portions. Swaps: tamari."),
                 self.meal(40, 2, "1 of Wednesday's 3 portions. No dinner at home.")]
        assert self.eats(meals, {40: 3}, {40: 6}) == [(1, 3), (1, None)]
        big = [self.meal(39, 4, "Cook the whole recipe: 3 big portions (tonight, Wednesday lunch)."),
               self.meal(39, 1.33, "1 of Tuesday's 3 portions.")]
        assert self.eats(big, {39: 3}, {39: 4}) == [(1, 3), (1, None)]

    def test_the_same_without_notes(self):
        assert self.eats([self.meal(40, 6), self.meal(40, 2)], {40: 3}, {40: 6})[0][1] == 3
        assert self.eats([self.meal(39, 1.33)], {39: 3}, {39: 4}) == [(1, None)]

    def test_a_scaled_version_keeps_its_servings(self):
        assert self.eats([self.meal(38, 1, "The portion in the fridge from Sunday.")], {38: 6}, {38: 4}) == [(1, None)]
        assert self.eats([self.meal(41, 2, "The second portion is Sunday lunch."), self.meal(41, 1)], {41: 2}, {41: 4}) == [
            (1, 2), (1, None)]

    def test_two_muffins_are_two(self):
        assert self.eats([self.meal(45, 2), self.meal(45, 2)], {45: 12}, {45: 12}) == [(2, None), (2, None)]

    def test_makes_two_and_they_eats_one(self):
        assert self.eats([self.meal(44, 2, "Makes 2 portions.")], {44: 2}, {44: 2}) == [(1, 2)]

    def test_a_meal_without_a_recipe_is_found_by_its_words(self):
        log = [{"what": "150 g Egg, whole, cooked, hard-boiled", "meal": "lunch"}]
        assert not home.take_logged(list(log), "Dinner", ["3 boiled eggs"], True)
        assert not home.take_logged(list(log), "Lunch", ["Egg salad"], True)
        assert home.take_logged(log, "Lunch", ["3 boiled eggs"], True) and log == []


def test_leftovers_are_counted_from_the_pot():
    """1.64 servings of a 4-serving original, cooked into 5.5 bowls."""
    pot = {"portions": 5.5, "scale": 1.0}
    leftover = {"servings": 1.64, "note": "Half the leftovers, about 380 g."}
    assert home.from_the_pot(leftover, {"eat": 1.64}, 3, 4, pot) == pytest.approx(2.255)
    whole = {"servings": 1, "note": "The portion in the fridge from Sunday."}
    assert home.from_the_pot(whole, {"eat": 1}, 6, 4, {"portions": 4, "scale": 0.6667}) == pytest.approx(1, abs=0.01)
    pairs = {"servings": 2, "note": ""}
    assert home.from_the_pot(pairs, {"eat": 2}, 12, 12, {"portions": 6, "scale": 1}) == 1
    noted = {"servings": 2, "note": "1 of Wednesday's 3 portions."}
    assert home.from_the_pot(noted, {"eat": 1}, 3, 6, {"portions": 3, "scale": 1}) == 1


def test_low_sodium_names():
    assert home.less_salt("chicken broth") == "low-sodium chicken broth"
    assert home.less_salt("canned black beans") == "no-salt-added canned black beans"
    for same in ("low-sodium chicken broth", "unsalted chicken stock", "less sodium tamari", "broccoli", "livestock feed"):
        assert home.less_salt(same) == same
    assert home.same_food("low-sodium chicken broth", "chicken broth")


def test_old_recipes_are_shown_while_new_ones_are_read(monkeypatch):
    import threading
    import nutrition_service as ns
    cook = ns.NutritionService(None, None, tandoor=lambda: None)
    go, reads = threading.Event(), []
    monkeypatch.setattr(ns, "tandoor_find", lambda c, q: reads.append(1) or go.wait(5) and [{"id": 2}])
    monkeypatch.setattr(ns, "tandoor_get", lambda c, i: {"id": i})
    cook._tandoor_cache = (-1e9, [{"id": 1}])
    assert cook._originals() == [{"id": 1}] and cook._originals() == [{"id": 1}]  # neither waits
    go.set()
    with cook._tandoor_lock:
        assert cook._tandoor_cache[1] == [{"id": 2}] and len(reads) == 1

    go.clear()
    cook._tandoor_cache = (-1e9, [{"id": 1}])
    cook._originals()
    cook.forget_tandoor()  # changed while it was being read
    go.set()
    with cook._tandoor_lock:
        assert cook._tandoor_cache is None

    cook._tandoor_cache = (-1e9, [{"id": 1}])
    monkeypatch.setattr(ns, "tandoor_find", lambda c, q: 1 / 0)
    assert cook._originals() == [{"id": 1}]
    with cook._tandoor_lock:
        assert cook._tandoor_cache[1] == [{"id": 1}]  # a failed reading keeps the copy


def test_targets_follow_the_person_in_settings(svc):  # noqa: F811

    def iron():
        return next(x["target"] for x in svc.get_day()["nutrients"] if x["key"] == "iron_mg")
    assert svc.food_settings()["targets_for"] == "any adult, 31 to 50" and iron() == 18
    year = date.today().year
    got = svc.set_food_settings({"sex": "male", "birth_year": year - 40, "height_in": 70})
    assert got["targets_for"] == "male, 31 to 50" and iron() == 8
    got = svc.set_food_settings({"sex": "female", "status": "pregnant"})
    assert got["targets_for"] == "pregnant, 31 to 50" and iron() == 27
    assert svc.water()["goal_ml"] == 2300 and svc.water()["goal_from"] == "general"
    goal = {"kind": "gain", "rate": 0.25, "target_lb": None, "sex": "female", "birth_year": year - 40, "height_in": 70, "activity": "low"}
    with pytest.raises(ValueError, match="pregnancy"):
        svc.set_goal(goal)
    svc.set_food_settings({"status": None})
    svc.set_goal(goal)
    with pytest.raises(ValueError, match="Remove your weight goal"):
        svc.set_food_settings({"status": "breastfeeding"})
    svc.set_goal(None)
    assert svc.set_food_settings({"birth_year": year - 15})["targets_for"].startswith("under 18") and iron() is None
    assert svc.suggestions()["still_short"] == []


def test_metric_changes_the_words_and_not_the_numbers(svc):  # noqa: F811
    assert svc.food_settings()["units"] == "us" and svc.water()["units"] == "us"
    svc.log_weight(154.3, "2026-12-20")
    assert svc.log_weight(100, "2026-12-21")["question"] == "100 lb? You were 154.3 lb on Dec 20."
    svc.set_food_settings({"units": "metric"})
    assert svc.log_weight(100, "2026-12-21")["question"] == "45.4 kg? You were 70 kg on Dec 20."
    assert svc.get_goal()["units"] == "metric" and svc.get_goal()["days"][-1]["lb"] == 154.3
    with pytest.raises(ValueError, match="27.2 kg to 317.5 kg"):
        svc.log_weight(20)
    with pytest.raises(ValueError, match="us or metric"):
        svc.set_food_settings({"units": "stone"})
    assert svc.set_food_settings({"units": None})["units"] == "us"


def test_a_drinks_quest_in_liters():
    import nutrition_quests as q
    assert q.choose(None, None, False, 71)[0]["title"] == "Drink 71 fl oz"
    metric = q.choose(None, None, False, 71, units="metric")[0]
    assert metric["title"] == "Drink 2.1 liters" and metric["goal"] == 71


def test_a_page_turned_off_is_kept_and_its_quests_stop(svc, monkeypatch):  # noqa: F811
    assert svc.food_settings()["pages_off"] == [] and svc.food_settings()["weight_note"] is True
    assert svc.set_food_settings({"pages_off": ["water", "quests", "water"]})["pages_off"] == ["quests", "water"]
    monkeypatch.setattr(svc, "_judge", lambda: 1 / 0)
    svc.check_quests()
    with pytest.raises(ValueError, match="pages_off can have"):
        svc.set_food_settings({"pages_off": ["today"]})
    assert svc.set_food_settings({"pages_off": ["weigh_in"]})["pages_off"] == ["weigh_in"]  # their scale sends it
    assert svc.set_food_settings({"pages_off": []})["pages_off"] == []


def test_a_box_hidden_on_one_tab_is_kept(svc):  # noqa: F811
    assert svc.food_settings()["boxes_off"] == []
    hid = ["water.week", "trends.day-steps", "today.rhr", "water.week"]
    assert svc.set_food_settings({"boxes_off": hid})["boxes_off"] == ["today.rhr", "trends.day-steps", "water.week"]
    assert svc.food_settings()["pages_off"] == []
    for bad in (["week"], ["water."], ["water.a b"], ["<b>.x"], [f"water.b{i}" for i in range(201)]):
        with pytest.raises(ValueError, match="boxes_off should be"):
            svc.set_food_settings({"boxes_off": bad})
    assert svc.set_food_settings({"boxes_off": []})["boxes_off"] == []


def test_kroger_stores_leave_out_the_warehouses(monkeypatch):
    shop = {"locationId": "70300022", "name": "Ralphs - 9th", "departments": [{}],
            "address": {"addressLine1": "645 W 9th St", "city": "Los Angeles", "state": "CA"}}
    listed = [{**shop, "locationId": "540FC000"}, {**shop, "departments": []}, shop]
    asked = []

    class Answer:
        def raise_for_status(self):
            pass

        def json(self):
            return {"data": listed}
    k = kroger.Kroger("i", "s", "", "America/New_York")
    monkeypatch.setattr(k, "_signed_in", lambda: {})
    monkeypatch.setattr(kroger.requests, "get", lambda url, **kw: asked.append((url, kw["params"])) or Answer())
    assert k.stores("90012") == [{"id": "70300022", "name": "Ralphs - 9th", "address": "645 W 9th St, Los Angeles, CA"}]
    assert asked[0][0].endswith("/locations") and asked[0][1]["filter.zipCode.near"] == "90012"
    k.check()  # keys alone are enough before a store is chosen
    assert len(asked) == 1


def test_restaurants_can_be_turned_off_and_their_own_added(svc):  # noqa: F811
    svc.set_food_settings({"places_off": ["Subway"]})
    order = {"place": " Diner ", "order": "Eggs and potatoes", "energy_kcal": 500, "protein_g": None, "sodium_mg": None}
    one = svc.add_own_place(order)
    again = svc.add_own_place({**order, "energy_kcal": 650})
    assert again["id"] == one["id"] and svc.food_settings()["own_places"] == [again]
    got = svc.suggestions()
    assert {"name": "Subway", "on": False, "logo": "place:subway"} in got["restaurants"]["chains"] and got["restaurants"]["own"] == [again]
    assert "Subway" not in [c["title"] for c in got["eat_out"]] and "Diner" in [c["title"] for c in got["eat_out"]]
    svc.drop_own_place(one["id"])
    with pytest.raises(LookupError):
        svc.drop_own_place(one["id"])
    with pytest.raises(ValueError, match="one order at a time"):
        svc.set_food_settings({"own_places": []})


def test_every_connection_can_be_saved_from_the_app():
    """The server lists the names it takes, and leaving one out refuses its key with a 422."""
    listed = re.findall(r"Literal\[(\"tandoor\"[^\]]*)\]", (Path(__file__).resolve().parents[1] / "food" / "food_api.py").read_text())
    assert listed and all(set(nutrition_keys.SERVICES) <= set(re.findall(r'"(\w+)"', names)) for names in listed)


def test_eaten_portions_leave_the_fridge_first():
    assert home.in_freezer({"portions": 4, "portions_logged": 1, "frozen": 2}) == 2
    assert home.in_freezer({"portions": 4, "portions_logged": 3, "frozen": 2}) == 1 and home.in_freezer({"portions": 1, "portions_logged": 1}) == 0


@pytest.mark.parametrize("said,want", [("52 fl oz", (52, "fl oz")), ("12 ct / 12 fl oz", (144, "fl oz")), ("10 ct / 12.3 oz", (12.3, "oz")), ("12 ct / 1 oz", (12, "oz")), ("4 pk / 5.3 oz", (21.2, "oz")), ("18 bars / 0.84 oz", (15.12, "oz")), ("12 oz / 340 g", (12, "oz")), ("0.5 gal", (64, "fl oz")), ("18 ct", (18, "piece")), ("6 x 330 ml", (1980, "ml")),
                                       ("16 ounces", (16, "oz")), ("2.5 lbs", (2.5, "lb")), ("52 fl oz (1.54 L)", (52, "fl oz")), ("1 each", None), ("", None), ("0 oz", None)])
def test_what_a_package_holds(said, want):
    got = home.package_size(said)
    assert (got and (got["amount"], got["unit"])) == want


def test_what_is_eaten_comes_out_of_the_fridge_first():
    def bag(i, amount, unit, location="Fridge", use_by=None, food="salmon filets"):
        return {"entry_id": i, "food": food, "amount": amount, "unit": unit, "location": location, "use_by": use_by}
    def out(grams, *bags):
        took, vague = home.take_out(grams, list(bags))
        return [(p["entry_id"], n) for p, n in took], [p["entry_id"] for p in vague]
    assert out(227, bag(1, 64, "oz", "Freezer"), bag(2, 1, "lb")) == ([(2, .5)], [])
    assert out(680, bag(1, 64, "oz", "Freezer"), bag(2, 1, "lb")) == ([(2, 1), (1, 7.99)], [])
    assert out(460, bag(1, 64, "oz", "Freezer"), bag(2, 1, "lb")) == ([(2, 1)], []), "a few grams over aren't chased into the freezer"
    assert out(100, bag(1, 1, "container"), bag(2, 1, "bunch")) == ([], [1, 2])
    assert out(100, bag(1, 7, "piece", food="eggs", use_by="2026-12-30"), bag(2, 18, "piece", food="eggs", use_by="2027-01-20")) == ([(1, 2)], [])
    assert out(240, bag(1, 52, "fl oz", food="oat milk")) == ([(1, 8.11)], [])


@pytest.mark.parametrize("pantry,described,brand,want", [
    ("Banana", "Bananas, raw", False, True), ("eggs", "Egg, whole, cooked, hard-boiled", False, True), ("salmon filets", "Fish, salmon, Atlantic, farmed, cooked, dry heat", False, True),
    ("gala apples", "Apples, raw, gala, with skin", False, True), ("bone-in chicken thighs", "Chicken, broilers or fryers, dark meat, thigh, meat only, cooked", False, True),
    ("unsweetened oat milk", "Planet Oat Unsweetened Extra Creamy oat milk (label)", True, True), ("original oat milk", "Planet Oat Unsweetened Extra Creamy oat milk (label)", True, False),
    ("honey", "Honey Nut Cheerios", True, False), ("Basmati Rice", "Snacks, rice cakes, brown rice, plain", False, False), ("Banana", "Bread, banana", False, False),
    ("peanuts", "Oil, peanut", False, False), ("olive oil", "Country Crock Plant Butter with olive oil, stick", True, False), ("milk", "Kroger chocolate ice cream (lactose-free milk)", True, False)])
def test_which_food_in_the_pantry_it_was(pantry, described, brand, want):
    assert home.is_it(pantry, described, brand) is want


def test_the_list_counts_dates_amounts_and_the_other_meals():
    def meal(day, rid):
        return {"date": day, "meal": "Dinner", "name": f"Dish {rid}", "tandoor_id": rid}
    def have(amount, unit="lb", use_by=None, location="Fridge"):
        return [{"entry_id": 1, "food": "chicken thighs", "amount": amount, "unit": unit, "location": location, "use_by": use_by}]
    week, needs = [meal("2026-12-25", 2), meal("2026-12-23", 1)], {1: [{"food": "chicken thighs", "amount": "1 lb", "note": ""}], 2: [{"food": "chicken thighs", "amount": "1 lb", "note": ""}]}
    def buy(pantry):
        got, covered = home.needed(week, needs, pantry, set())
        return [(b["amount"], b["meals"]) for b in got], covered
    assert buy(have(2)) == ([], ["chicken thighs"])
    assert buy(have(1.5)) == ([("0.5 lb more", "Dish 2")], [])
    assert buy(have(1)) == ([("1 lb", "Dish 2")], []), "the first meal takes all of it"
    assert buy(have(5, use_by="2026-12-24")) == ([("1 lb", "Dish 2")], []), "past its date by the second"
    assert buy(have(5, use_by="2026-12-24", location="Freezer")) == ([], ["chicken thighs"])
    assert buy(have(1, "container")) == ([], ["chicken thighs"]), "nobody knows how much, so it's only named"


def test_a_bigger_cooking_takes_more():
    one = {"date": "2026-12-23", "meal": "Dinner", "name": "Stew", "tandoor_id": 1, "makes": 4, "eat": 1, "cooks": None}
    needs, pantry = {1: [{"food": "chicken thighs", "amount": "1 lb", "note": ""}]}, [{"entry_id": 1, "food": "chicken thighs", "amount": 1, "unit": "lb", "location": "Fridge", "use_by": None}]
    buy = lambda **m: [b["amount"] for b in home.needed([{**one, **m}], needs, pantry, set())[0]]  # noqa: E731
    assert buy() == [] and buy(cooks=4) == [] and buy(cooks=8) == ["1 lb more"] and buy(makes=None) == []
    week = lambda n, makes: [b["amount"] for b in home.needed([{**one, "date": f"2026-12-{23 + i}", "makes": makes} for i in range(n)], needs, pantry, set())[0]]  # noqa: E731
    assert week(3, 2) == ["0.5 lb more"] and week(2, 4) == [] and week(4, 4) == [], "three meals from a recipe that makes two"


def test_brown_rice_isnt_basmati():
    assert not home.is_it("Basmati Rice", "Rice, brown, long-grain, cooked") and home.is_it("brown rice", "Rice, brown, long-grain, cooked")
    assert home.is_it("Basmati Rice", "Rice, white, long-grain, regular, enriched, cooked")


def test_cooked_food_is_counted_as_what_it_was_raw():
    assert not home.is_cooked("Nuts, cashew nuts, oil roasted, with salt added") and not home.is_cooked("Simple Truth roasted pepitas", True)
    thigh = "Chicken, broilers or fryers, dark meat, thigh, meat only, cooked, braised"
    assert home.is_cooked(thigh) and home.cooks_to(thigh, "bone-in chicken thighs") == .43 and home.cooks_to(thigh, "chicken thighs") == .67
    assert home.cooks_to("Rice, brown, long-grain, cooked", "rice") == 3.35 and home.cooks_to("Lamb, leg, roasted", "lamb") is None
    rice = {"entry_id": 1, "food": "rice", "amount": 2, "unit": "lb", "location": "Pantry", "use_by": None, "cooks_to": 3.08}
    assert [(p["entry_id"], n) for p, n in home.take_out(308, [rice])[0]] == [(1, .22)], "100 g of dry rice"


def test_words_after_a_comma_dont_make_it_another_food():
    needs = [{"food": "Salmon", "amount": "2 fillets", "note": ""}, {"food": "ground beef", "amount": "2 lb", "note": ""}]
    assert home.with_swaps(needs, ["2 fillets salmon, about 8 oz each", "2 lb ground beef, browned and drained"], {"gluten": "strict"}) == needs


class TestOutOfThePantry:
    def stock(self, full, **more):
        return full.stock_pantry([{"food": "lentils", "amount": 2, "unit": "lb", "location": "Pantry", **more}])[0]["entry_id"]

    def left(self, full, food="lentils"):
        return [i["amount"] for i in full.pantry(food, include_used_up=True)["items"]]

    def test_logging_takes_it_out_once_and_undo_puts_it_back(self, full):
        full.ensure_foods([1002])
        entry = self.stock(full)
        item = [{"food_id": 1002, "grams": 226.8, "pantry_id": entry}]
        got = full.log_items("tap-00000001", item, confirmed=True)
        assert got["pantry"] == {"took": [{"entry_id": entry, "food": "lentils", "amount": .5, "unit": "lb"}], "ask": []} and self.left(full) == [1.5]
        assert full.log_items("tap-00000001", item, confirmed=True)["pantry"]["took"] == [] and self.left(full) == [1.5], "the same tap again"
        assert full.get_day()["entries"][0]["pantry_taken"] is True
        full.change_intake(got["entry_ids"][0], 453.6, confirmed=True)
        assert self.left(full) == [1.0]
        full.undo_intake(got["entry_ids"][0])
        assert self.left(full) == [2.0] and full.put_back(f"i{got['entry_ids'][0]}") == []

    def test_it_can_go_back_and_stay_logged(self, full):
        full.ensure_foods([1002])
        entry = self.stock(full)
        got = full.log_items("tap-00000001", [{"food_id": 1002, "grams": 453.6, "pantry_id": entry}], confirmed=True)
        assert full.put_back(f"i{got['entry_ids'][0]}") == [{"entry_id": entry, "amount": 2.0}] and len(full.get_day()["entries"]) == 1

    def test_what_cant_be_measured_is_asked_about(self, full):
        full.ensure_foods([1002])
        entry = self.stock(full, unit="container", amount=1)
        got = full.log_items("tap-00000001", [{"food_id": 1002, "grams": 100, "pantry_id": entry}], confirmed=True)
        assert got["pantry"] == {"took": [], "ask": [{"entry_id": entry, "food": "lentils", "amount": 1, "unit": "container"}]} and self.left(full) == [1]

    def test_the_pantry_being_away_never_stops_the_log(self, full, monkeypatch):
        full.ensure_foods([1002])
        monkeypatch.setattr(full, "pantry", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("down")))
        got = full.log_items("tap-00000001", [{"food_id": 1002, "grams": 100}], confirmed=True)
        assert got["logged"] and got["pantry"] == {"took": [], "ask": []}

    def test_what_they_have_is_found_first(self, full):
        full.ensure_foods([1002])
        entry = self.stock(full)
        full.log_items("tap-00000001", [{"food_id": 1002, "grams": 45.36, "pantry_id": entry}], confirmed=True)
        got, = full.find_on_hand("lentil")
        assert got == {"food_id": 1002, "pantry_id": entry, "name": "lentils", "amount": 1.9, "unit": "lb", "location": "Pantry"}
        assert full.find_on_hand("zzz") == [] and full.find_on_hand(" ") == []


@pytest.mark.parametrize("food,ahead,says", [("Chicken thighs", 1, [1]), ("Chicken thighs", 2, [1, 2]), ("Chicken thighs", 3, [1, 2, 3]), ("Cod", 3, [1])])
def test_thawing_starts_as_early_as_they_asked_and_fish_never_sooner(food, ahead, says):
    from datetime import timedelta
    pantry = [{"entry_id": 1, "food": food, "amount": 2, "unit": "lb", "location": "Freezer", "use_by": None}]
    def told(days):
        meal = {"date": (TODAY + timedelta(days=days)).isoformat(), "meal": "Dinner", "name": "Dish", "tandoor_id": 9}
        return home.thaw([meal], {9: [{"food": food}]}, pantry, TODAY, set(), ahead=ahead)
    assert [d for d in (1, 2, 3, 4) if told(d)] == says


def test_how_early_to_thaw_is_a_setting(svc):
    assert svc.set_food_settings({"thaw_days": 3})["thaw_days"] == 3
    assert svc.set_food_settings({"thaw_days": None})["thaw_days"] == 2
    with pytest.raises(home.Wrong):
        svc.set_food_settings({"thaw_days": 5})
