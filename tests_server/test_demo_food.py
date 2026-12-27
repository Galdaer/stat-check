"""The demo's made-up meals, through the real food service and a real PostgreSQL."""
import os
import statistics
import time

import pytest

if not os.environ.get("APP_DB_HOST"):
    pytest.skip("no PostgreSQL given", allow_module_level=True)

import psycopg

import demo_food

DB = "stat_check_demo_food_test"


@pytest.fixture(scope="module")
def service():
    where = {"host": os.environ["APP_DB_HOST"], "port": os.environ.get("APP_DB_PORT", "5432"), "user": os.environ["APP_DB_USER"],
             "password": os.environ["APP_DB_PASSWORD"], "dbname": "postgres", "autocommit": True}
    with psycopg.connect(**where) as conn:
        conn.execute(f"DROP DATABASE IF EXISTS {DB} WITH (FORCE)")
        conn.execute(f"CREATE DATABASE {DB}")
    from nutrition_db import PostgresStore
    from nutrition_service import NutritionService, today
    from recipe_book import Book
    store = PostgresStore(f"host={where['host']} port={where['port']} user={where['user']} password={where['password']} dbname={DB}")
    s = NutritionService(store, None, tandoor=lambda: Book(store))
    began = time.monotonic()
    demo_food.fill(s, today())
    assert time.monotonic() - began < 60  # the first start waits for it
    yield s
    with psycopg.connect(**where) as conn:
        conn.execute(f"DROP DATABASE IF EXISTS {DB} WITH (FORCE)")


def test_each_food_has_every_number():
    assert all(len(f) == 2 + len(demo_food.KEYS) for f in demo_food.FOODS.values())
    for name, (_, _, *n) in demo_food.FOODS.items():
        v = dict(zip(demo_food.KEYS, n))
        made_of = 4 * v["protein_g"] + 9 * v["fat_g"] + 4 * v["carbs_g"]
        assert abs(made_of - v["energy_kcal"]) < max(15, .2 * v["energy_kcal"]), name  # they add up


def test_the_days_look_like_a_persons(service):
    from nutrition_service import today
    from datetime import timedelta
    totals, _ = service._day_totals(today() - timedelta(days=90), today() - timedelta(days=1))
    kcal = [t.amounts["energy_kcal"] for t in totals.values() if t.grams]
    assert len(kcal) > 70 and 1600 < statistics.mean(kcal) < 2600 and min(kcal) > 900 and max(kcal) < 3800


def test_the_other_pages_have_something_too(service):
    assert len(service.meal_plan(None, 7)["meals"]) == 5
    assert len(service.pantry()["items"]) == len(demo_food.PANTRY)
    assert len(service.unmatched()) == 0
    ideas = service.suggestions()
    assert ideas["cook"]
    assert service.quests()["today"]
