"""Caffeine and alcohol from the food log. The figures are USDA's."""
import os
import sys
from datetime import date, datetime, timezone

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "../food"))
import nutrition_stimulants as st  # noqa: E402
from test_nutrition_api import svc  # noqa: E402, F401


def kcal(k, p=0.0, f=0.0, c=0.0):
    return {"energy_kcal": k, "protein_g": p, "fat_g": f, "carbs_g": c}


@pytest.mark.parametrize("name,nutrients,mg", [
    ("Beverages, coffee, brewed, prepared with tap water", kcal(1), 40),
    ("Coffee, Latte, nonfat", kcal(30, 2.9, .1, 4.4), 36),
    ("Beverages, coffee, brewed, espresso, restaurant-prepared", kcal(9), 212),
    ("Coffee, brewed, decaffeinated", kcal(0), 0),
    ("Beverages, coffee, instant, regular, powder", kcal(353), 3140),
    ("Beverages, tea, black, brewed, prepared with tap water", kcal(1), 20),
    ("Tea, iced, brewed, black, unsweetened", kcal(1), 20),
    ("Tea, iced, bottled, black", kcal(45), 9),
    ("Brand Slightly Sweet Iced Tea", kcal(17), 9),
    ("Beverages, tea, green, brewed, regular", kcal(1), 12),
    ("Tea, hot, herbal", kcal(1), 0), ("Tea, ginger", kcal(1), 0),
    ("Beverages, carbonated, cola, without caffeine", kcal(41), 0),
    ("Energy drink, sugar-free (Red Bull)", kcal(5), 30),
    ("Chocolate, dark, 70-85% cacao solids", kcal(598), 80),
    ("Candies, milk chocolate", kcal(535), 20),
    ("Cookies, milk chocolate chip", kcal(480), 0), ("Coffee ice cream", kcal(210), 0),
    ("Beverages, The COCA-COLA company, DASANI, water", kcal(0), 0), ("Coca-Cola", kcal(42), 10),
    ("Chicken, broiler, breast", kcal(165), 0), ("Steak, grilled", kcal(250), 0),
])
def test_caffeine_by_kind(name, nutrients, mg):
    assert st.caffeine(name, nutrients) == (mg, False)


def test_some_caffeine_but_unknown_is_not_guessed():
    for name, k in (("Matcha shake (2 scoops)", 390), ("Tea, matcha latte", 60), ("Celsius sparkling orange", 3),
                    ("Coffee, instant, pre-sweetened with sugar", 400)):
        assert st.caffeine(name, kcal(k)) == (None, True)


@pytest.mark.parametrize("name,nutrients,usda", [
    ("Alcoholic beverage, beer, regular, all", kcal(43, .46, 0, 3.55), 3.9),
    ("Alcoholic beverage, wine, table, red", kcal(85, .07, 0, 2.61), 10.6),
    ("Alcoholic beverage, distilled, vodka, 80 proof", kcal(231), 33.4),
    ("Alcoholic beverage, liqueur, coffee, 53 proof", kcal(336, .1, .3, 46.8), 21.7),
    ("Hard seltzer", kcal(24, .07, 0, .55), 3.2), ("Margarita", kcal(122, .08, .08, 16.06), 8.2),
])
def test_alcohol_matches_usda(name, nutrients, usda):
    g, unsure = st.alcohol(name, nutrients)
    assert abs(g - usda) <= 0.7 and not unsure


@pytest.mark.parametrize("name", ["Vinegar, red wine", "Beverages, carbonated, root beer", "Ginger ale", "Beer, non-alcoholic",
                                  "Fish, beer battered", "Margarita mix, nonalcoholic", "Beer bratwurst", "Original recipe chicken"])
def test_not_alcohol(name):
    assert st.alcohol(name, kcal(100, 0, 0, 1)) == (0.0, False)


def test_a_day_counts_drinks_recipes_and_the_last_caffeine(svc, monkeypatch):  # noqa: F811
    import nutrition_service
    d = date(2026, 12, 22)
    monkeypatch.setattr(nutrition_service, "today", lambda: d)
    coffee = svc.add_custom_food("Coffee, brewed", "100 g", 100, {"energy_kcal": 1})["food_id"]
    wine = svc.add_custom_food("Wine, red", "100 g", 100, {"energy_kcal": 85, "carbs_g": 2.6})["food_id"]
    for fid, grams, at in ((coffee, 240, 13), (coffee, 240, 20), (wine, 147, 23)):
        svc.log_intake(meal="drink", food_id=fid, grams=grams, eaten_on=d.isoformat())
        max(svc.store.log.values(), key=lambda r: r["id"])["created_at"] = datetime(2026, 12, 22, at, tzinfo=timezone.utc)
    got = svc.stimulants(7)
    now = got["days"][-1]
    assert now == {"date": "2026-12-22", "caffeine_mg": 192, "alcohol_g": 15.9, "drinks": 1.1, "last_caffeine": "15:00"}
    assert got["most_caffeine_mg"] == 400 and got["any"] and got["unsure"] == []
    assert svc.water()["stimulants"]["days"][-1]["caffeine_mg"] == 192
    svc.set_food_settings({"sex": "female", "status": "pregnant"})
    assert svc.stimulants(7)["most_caffeine_mg"] == 200


def test_logged_a_day_late_has_no_time(svc, monkeypatch):  # noqa: F811
    import nutrition_service
    monkeypatch.setattr(nutrition_service, "today", lambda: date(2026, 12, 22))
    coffee = svc.add_custom_food("Coffee, brewed", "100 g", 100, {"energy_kcal": 1})["food_id"]
    svc.log_intake(meal="drink", food_id=coffee, grams=240, eaten_on="2026-12-21")
    max(svc.store.log.values(), key=lambda r: r["id"])["created_at"] = datetime(2026, 12, 22, 15, tzinfo=timezone.utc)
    assert svc.stimulants(7)["days"][-2]["caffeine_mg"] == 96 and svc.stimulants(7)["days"][-2]["last_caffeine"] is None
