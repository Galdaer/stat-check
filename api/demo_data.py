"""Made-up data to look around with, in a database of its own.

While it is on, the analysis and food both use that database, so nothing made up
mixes with what is real, and nothing tried out is kept. Only the login stays in
the real one. PostgreSQL only. The watch data is demo/generate_demo_data.py's and
the meals are food/demo_food.py's.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
from typing import Any, MutableMapping
from zoneinfo import ZoneInfo


def name(database: str) -> str:
    return f"{database}_demo"


def possible(env: MutableMapping[str, str]) -> bool:
    return (env.get("DATABASE_BACKEND") or "").strip().lower() == "postgres"


def _connect(env: MutableMapping[str, str]) -> Any:
    import psycopg

    return psycopg.connect(host=env.get("POSTGRES_HOST") or "postgres", port=env.get("POSTGRES_PORT") or "5432",
                           user=env.get("POSTGRES_USER") or "garmin", password=env.get("POSTGRES_PASSWORD", ""),
                           dbname=env["POSTGRES_DATABASE"], connect_timeout=10, autocommit=True)


def drop(env: MutableMapping[str, str]) -> None:
    from psycopg import sql

    with _connect(env) as conn:
        conn.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name(env["POSTGRES_DATABASE"]))))


def make(env: MutableMapping[str, str]) -> None:
    from psycopg import sql

    drop(env)
    with _connect(env) as conn:
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name(env["POSTGRES_DATABASE"]))))


def use(env: MutableMapping[str, str]) -> None:
    """Points the analysis and food at it. The login's own settings are left."""
    env["POSTGRES_DATABASE"] = env["NUTRITION_DB_NAME"] = name(env["POSTGRES_DATABASE"])
    for ours, theirs in (("HOST", "HOST"), ("PORT", "PORT"), ("USER", "USER"), ("PASSWORD", "PASSWORD")):
        env[f"NUTRITION_DB_{ours}"] = env.get(f"POSTGRES_{theirs}", "")


def points(tz: str) -> dict[str, list[tuple[int, dict, dict]]]:
    import generate_demo_data as demo

    device, out = {"Device": "demo-watch"}, defaultdict(list)

    def line(measurement, fields, when, tags=()):
        out[measurement].append((int(when.timestamp()) * 10**9, {**device, **dict(tags)}, fields))

    def journal_line(behavior, category, status, value, day):
        at = int(datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp()) * 10**9
        out["LifestyleJournal"].append((at, {**device, "behavior": behavior, "category": category}, {"status": status, "value": float(value)}))

    kept = demo.line, demo.journal_line
    demo.line, demo.journal_line = line, journal_line
    try:
        demo.build(tz)
    finally:
        demo.line, demo.journal_line = kept
    return dict(out)


def fill(tz: str) -> None:
    import db

    for measurement, rows in points(tz).items():
        for i in range(0, len(rows), 5000):
            db.write_points(measurement, rows[i:i + 5000])


def fill_food() -> None:
    """Made-up meals beside it, through the food service's own code."""
    import demo_food
    import nutrition_service
    import nutrition_totals
    from nutrition_db import PostgresStore
    from recipe_book import Book

    store = PostgresStore()
    service = nutrition_service.NutritionService(store, None, totals_write=nutrition_totals.write, tandoor=lambda: Book(store),
                                                 totals_delete=lambda days: nutrition_totals.delete_days(days, nutrition_service.LOCAL_TZ))
    service.set_food_settings({"birth_year": 1988, "sex": "female", "height_in": 67})
    demo_food.fill(service, nutrition_service.today())


def today(tz: str) -> str:
    return datetime.now(ZoneInfo(tz)).date().isoformat()
