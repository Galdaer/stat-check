"""Which days count, odd amounts, logging again, and barcodes."""

from datetime import date, timedelta

import pytest

import test_nutrition_api as base
from test_nutrition_api import svc  # noqa: F401 - the service fixture

import nutrition_barcode as barcode
import nutrition_log as food_log
import nutrition_service

DAY = "2026-12-20"
STRICT = {"gluten": "strict", "dairy": "strict"}
CODE = "0049000028911"


@pytest.fixture(autouse=True)
def fixed_today(monkeypatch):
    monkeypatch.setattr(nutrition_service, "today", lambda: date(2026, 12, 22))


def _chicken(svc, grams=100, day=DAY, meal="lunch", **kw):  # noqa: F811
    return svc.log_intake(day, meal, food_id=1001, grams=grams, **kw)


class TestDays:
    @pytest.mark.parametrize("meals,marked,counts", [
        (["breakfast", "Lunch ", "dinner"], None, True), (["breakfast", "snack"], None, False),
        (["breakfast"], True, True), (["breakfast", "lunch", "dinner"], False, False), ([None], None, False)])
    def test_rule(self, meals, marked, counts):
        assert food_log.day_counts(meals, marked) is counts

    def test_partial_day_stays_out_of_averages_and_influx(self, svc):  # noqa: F811
        _chicken(svc, meal="breakfast")
        assert svc.get_period(DAY, DAY)["days_logged"] == 0 and svc.written == []
        got = svc.mark_day(DAY, True)
        assert got["counts"] and len(svc.written) == 1
        assert svc.get_period(DAY, DAY)["days_logged"] == 1 and svc.get_day(DAY)["finished"] is True
        svc.mark_day(DAY, False)
        assert svc.get_period(DAY, DAY)["days_left_out"] == [DAY] and svc.deleted[-1] == date(2026, 12, 20)
        svc.mark_day(DAY, None)
        assert svc.get_day(DAY)["finished"] is None

    def test_three_meals_count_unasked(self, svc):  # noqa: F811
        for meal in ("breakfast", "lunch", "dinner"):
            _chicken(svc, meal=meal)
        assert svc.get_period(DAY, DAY)["days_logged"] == 1

    def test_not_a_future_day(self, svc):  # noqa: F811
        with pytest.raises(ValueError):
            svc.mark_day("2026-12-23", True)


class TestOddAmounts:
    def test_asks_then_saves_what_they_said(self, svc):  # noqa: F811
        for _ in range(3):
            _chicken(svc, 120)
        got = _chicken(svc, 1200)
        assert got["logged"] is False and "120 g" in got["question"]
        assert len(svc.get_day(DAY)["entries"]) == 3
        assert _chicken(svc, 1200, confirmed=True)["grams"] == 1200

    @pytest.mark.parametrize("kw,asks", [
        ({"amount": 200, "before": [120, 90, 100]}, False), ({"amount": 241, "before": [120, 90, 100]}, True),
        ({"amount": 1538, "kcal": 256, "before": []}, False), ({"amount": 500, "kcal": 1300, "before": []}, True),
        ({"amount": 500, "kcal": 1300, "before": [], "most_kcal": 1400}, False),
        ({"amount": 500, "kcal": 1300, "before": [500]}, False), ({"amount": 3001, "before": []}, True),
        ({"amount": 3, "unit": "portions", "before": [], "left": 2}, True),
        ({"amount": 2, "unit": "portions", "before": [], "left": 2}, False)])
    def test_rule(self, kw, asks):
        args = {"name": "Tea", "unit": "g", "kcal": 100, "most_kcal": 0, **kw}
        assert bool(food_log.odd_amount(**args)) is asks

    def test_voice_says_why_it_did_not_log(self, svc):  # noqa: F811
        base.TestServiceFlow()._butter_chicken(svc)
        got = svc.voice_log("butter chicken", 12)
        assert got["ok"] is False and "Only 6 left" in got["speech"]
        assert svc.store.log == {}


class TestLogAgain:
    def test_same_tap_twice_logs_once(self, svc):  # noqa: F811
        items = [{"food_id": 1001, "grams": 100}, {"food_id": 1002, "grams": 50}]
        a = svc.log_items("tap-00001", items, DAY, "lunch")
        assert a == svc.log_items("tap-00001", items, DAY, "lunch") and len(svc.store.log) == 2

    def test_one_odd_food_saves_none(self, svc):  # noqa: F811
        items = [{"food_id": 1002, "grams": 50}, {"food_id": 1001, "grams": 5000}]
        assert svc.log_items("tap-00002", items, DAY)["logged"] is False and svc.store.log == {}
        assert len(svc.log_items("tap-00002", items, DAY, confirmed=True)["entry_ids"]) == 2

    def test_retry_after_the_last_portion_does_not_ask(self, svc):  # noqa: F811
        batch = base.TestServiceFlow()._butter_chicken(svc)["batch_id"]
        items = [{"batch_id": batch, "portions": 6}]
        first = svc.log_items("tap-00003", items, DAY, confirmed=True)
        assert svc.log_items("tap-00003", items, DAY) == first

    def test_recent_meals_and_foods(self, svc):  # noqa: F811
        for day in ("2026-12-19", DAY):
            _chicken(svc, 100, day)
            svc.log_intake(day, "lunch", food_id=1002, grams=50)
        _chicken(svc, 80, "2026-12-21", "snack")
        got = svc.recent()
        assert [(m["meal"], m["count"], m["last"], len(m["items"])) for m in got["meals"]] == [("lunch", 2, DAY, 2)]
        top = got["foods"][0]
        assert (top["count"], top["item"]["food_id"], top["item"]["grams"]) == (3, 1001, 80)

    def test_drinks_have_a_list_of_their_own(self, svc):  # noqa: F811
        _chicken(svc, 100, DAY)
        assert svc.recent()["drinks"] == []
        svc.log_intake(DAY, "drink", food_id=1002, grams=240)
        assert [d["item"]["food_id"] for d in svc.recent()["drinks"]] == [1002]

    @pytest.mark.parametrize("name,serving,liquid", [("Made Up Unsweetened Black Tea Bottle, 52 fl oz", "", True), ("Oat milk (label)", "1 cup (240 ml)", True), ("Cola", "", True), ("Chocolate shake", "2 scoops (62 g) powder", False),
                                                     ("Cocoa, dry powder, unsweetened", "", False), ("Iced tea mix", "", False), ("Beans, black", "1 cup", None)])
    def test_only_a_drink_is_poured(self, name, serving, liquid):
        from nutrition_log import is_liquid
        assert is_liquid(name, serving) is liquid

    @pytest.mark.parametrize("name,drink", [("Oat milk", True), ("Kroger Oatmilk, unsweetened", False), ("Beverages, coffee, brewed", True), ("Tea, black, brewed", True), ("Alcoholic beverage, wine", True),
                                            ("Orange juice (fresh)", True), ("Milk chocolate", False), ("Coffee cake", False), ("Water chestnuts", False), ("Fish, salmon", False), ("Lemon juice, raw", False), ("Milk, whole", True)])
    def test_a_drink_by_its_name(self, name, drink):
        from nutrition_log import is_drink
        assert is_drink(name) is drink

    def test_a_finished_batch_is_not_offered(self, svc):  # noqa: F811
        batch = base.TestServiceFlow()._butter_chicken(svc)["batch_id"]
        svc.log_intake(DAY, "dinner", batch_id=batch, portions=2)
        assert svc.recent()["foods"][0]["item"] == {"batch_id": batch, "portions": 2.0}
        svc.finish_batch(batch)
        assert svc.recent()["foods"] == []


OFF = {"product_name": "Slightly Sweet Tea", "brands": "Gold Peak,Coca-Cola", "serving_size": "12 fl oz (355 ml)",
       "serving_quantity": "355", "allergens_tags": [], "ingredients_text": "brewed tea, cane sugar",
       "nutriments": {"energy-kcal_100g": 16.9, "sugars_100g": 4.5, "added-sugars_100g": 4.5, "sodium_100g": 0.008,
                      "vitamin-d_100g": 0.0000025}}


class TestBarcodes:
    @pytest.mark.parametrize("code,full", [
        ("049000028911", CODE), (CODE, CODE), ("0 49000 02891-1", CODE), ("96385074", "0000096385074")])
    def test_forms(self, code, full):
        assert barcode.normalize(code) == full

    @pytest.mark.parametrize("code", ["049000028912", "12345", "abcdefghijkl", ""])
    def test_mistyped(self, code):
        with pytest.raises(ValueError):
            barcode.normalize(code)

    def test_short_code_is_the_long_one(self):
        # UPC-E 04252614 stands for UPC-A 042100005264 (GS1's own example).
        assert barcode.normalize("04252614") == "0042100005264"

    def test_draft_is_per_serving(self):
        d = barcode.from_off(OFF, STRICT)
        assert d["name"] == "Gold Peak Slightly Sweet Tea" and d["serving_grams"] == 355
        n = d["nutrients_per_serving"]
        assert (n["added_sugars_g"], n["sodium_mg"], n["vit_d_ug"]) == (16.0, 28.4, 8.88)

    def test_gluten_and_dairy_are_named_never_cleared(self):
        assert barcode.warnings("WHEAT FLOUR, whey", [], STRICT) == [
            "This listing shows gluten (wheat).", "This listing shows dairy (whey)."]
        assert barcode.warnings("", ["en:milk"], STRICT) == ["This listing shows dairy."]
        assert barcode.warnings("coconut milk, almonds", [], STRICT) == []

    def test_one_source_down_is_not_not_found(self):
        def down(_):
            raise RuntimeError
        assert barcode.look_up(CODE, STRICT, down, lambda c: None) == (None, False, None)
        assert barcode.look_up(CODE, STRICT, lambda c: None, lambda c: None) == (None, True, None)
        assert barcode.look_up(CODE, STRICT, down, lambda c: OFF)[0]["source"] == "Open Food Facts"

    def test_a_list_is_asked_for_where_the_first_source_has_none(self):
        tea = {"fdcId": 5, "description": "TEA", "dataType": "Branded", "foodNutrients": [{"nutrient": {"id": 1008, "number": "208", "unitName": "kcal"}, "amount": 17}]}
        draft, _, listing = barcode.look_up(CODE, STRICT, lambda c: tea, lambda c: {**OFF, "ingredients_text": "tea, whey"})
        assert draft["source"] == "USDA" and listing["source"] == "Open Food Facts" and draft["warnings"] == ["This listing shows dairy (whey)."]
        asked = []
        assert barcode.look_up(CODE, STRICT, lambda c: {**tea, "ingredients": "INGREDIENTS: TEA"}, asked.append)[2]["ingredients"] == "TEA" and asked == []
        assert barcode.look_up(CODE, STRICT, lambda c: None, lambda c: {**OFF, "lang": "fr", "ingredients_text": "lait"})[2] is None

    def _scan(self, svc, monkeypatch, listing, draft=None, answered=True):
        import nutrition_service
        monkeypatch.setattr(nutrition_service, "look_up", lambda *a: (draft, answered, listing))
        return svc.barcode(CODE)

    def test_every_scan_checks_the_list_against_the_diet_of_the_day(self, svc, monkeypatch):  # noqa: F811
        svc.save_barcode(CODE, "Tea", "12 fl oz", 355, {"energy_kcal": 60})
        got = self._scan(svc, monkeypatch, {"ingredients": "Brewed tea, WHEY, almonds, milk", "allergens": [], "source": "USDA"})
        assert got["status"] == "saved" and got["listing"]["words"] == ["milk", "whey"] and got["listing"]["ingredients"].startswith("Brewed")
        svc.set_food_settings({"diet": {"tree_nuts": "strict"}})
        again = self._scan(svc, monkeypatch, None, answered=False)["listing"]
        assert again["words"] == ["almonds"]
        # An empty answer later doesn't lose the list.
        svc._keep_listing(CODE, True, None)
        assert svc._listed(CODE)["ingredients"].startswith("Brewed")

    def test_no_list_is_said_and_not_a_clearance(self, svc, monkeypatch):  # noqa: F811
        got = self._scan(svc, monkeypatch, None)
        assert got["listing"] == {"ingredients": "", "source": "", "words": [], "warnings": []} and "can't rule" in got["label"]

    def test_saved_food_comes_back_and_old_entries_keep_their_numbers(self, svc):  # noqa: F811
        a = svc.save_barcode(CODE, "Tea", "12 fl oz", 355, {"energy_kcal": 60})
        svc.log_intake(DAY, "drink", food_id=a["food"]["food_id"], servings=1)
        svc.save_barcode(CODE, "Tea", "12 fl oz", 355, {"energy_kcal": 90})
        got = svc.barcode("049000028911")
        assert got["status"] == "saved" and got["food"]["per_serving"]["energy_kcal"] == 90
        assert svc.get_day(DAY)["entries"][0]["kcal"] == 60


def test_recent_window():
    assert timedelta(days=food_log.RECENT_DAYS) == timedelta(days=30)
