"""Save, change and take out food totals in one database, then read them back
both ways: as the food service does, and as Stat Check metrics. Prints the
answers as JSON. test_food_totals.py runs this once per database.

A process of its own per database, as in snapshot.py."""

import json
import os
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "api"), str(ROOT / "food")]

import requests  # noqa: E402

import db  # noqa: E402
import nutrition_totals as totals  # noqa: E402
from nutrition_core import Totals  # noqa: E402

TZ = os.environ["HEALTH_METRICS_TZ"]
TODAY = datetime.now(ZoneInfo(TZ)).date()


def day(n: int) -> date:
    return TODAY - timedelta(days=n)


def food(n: int, sodium: float) -> tuple:
    t = Totals(amounts={"energy_kcal": 2000.0 + n, "sodium_mg": sodium})
    return totals.build_point(day(n), t, 3, TZ, {"caffeine_mg": 95.0, "alcohol_g": 0.0})


if db.DATABASE_BACKEND == "influxdb":
    requests.post(f"{db.INFLUXDB_URL}/query", data={"q": f'CREATE DATABASE "{db.INFLUXDB_DB}"'}, timeout=30).raise_for_status()

out: dict = {}
totals.delete_days([day(3)], TZ)  # nothing has ever been saved
out["before anything"] = [totals.scale_rows(day(30)), totals.burn_rows(day(30), TZ)]
totals.write([food(n, 1500.0 + 37 * n) for n in range(1, 41)])
totals.write([food(5, 900.0)])  # a day logged again
totals.delete_days([day(6), day(7)], TZ)
midnight = [totals.day_timestamp_ns(day(n), TZ) for n in range(41)]
db.write_points("DailyStats", [(midnight[n], {"Device": "w"}, {
    "activeKilocalories": 300 + n, "bmrKilocalories": 1900, "restingHeartRate": 50 + n % 5}) for n in range(41)])
totals.write([(midnight[1], {}, {"tired": 2.0, "sore": 4.0})], "MorningCheckin")
totals.delete_days([day(1)], TZ, "MorningCheckin")
totals.write([(midnight[1], {}, {"tired": 3.0})], "MorningCheckin")
out["check-in"] = [[r["tired"], r["sore"]] for r in db.select_rows("MorningCheckin", ["tired", "sore"])]
out["burned"] = [[r["day"].isoformat(), r["kcal"], r["active"]] for r in totals.burn_rows(day(30), TZ)]
stamp = int(datetime(2026, 7, 17, 9, 15, tzinfo=timezone.utc).timestamp()) * 10**9
db.write_points("FitDaysStats", [(stamp, {}, {"weight_lb": 170.5, **{k: 20.5 for k in totals.BODY_FIELDS}})])
out["scale"] = [[r["day"].isoformat(), r["time"], r["weight_lb"], r["body"]] for r in totals.scale_rows(date(2026, 7, 1))]

totals.share_weights({day(9): 171.0, day(4): 169.0}, day(60), TZ)
totals.share_weights({day(9): 171.0, day(3): 168.0}, day(60), TZ)
db.write_points("BodyComposition", [(midnight[n] + 7 * 3600 * 10**9, {"Device": who}, {"weight": lb * totals.GRAMS_PER_LB})
                                    for n, who, lb in ((2, "health-connect", 167.0), (1, "Garmin", 190.0))])

from fastapi.testclient import TestClient  # noqa: E402

import api  # noqa: E402

client = TestClient(api.app)
for path in ("/health-metric?metric=nutrition_sodium_mg&days=30", "/health-metric?metric=nutrition_caffeine_mg&days=30",
             "/health-metric?metric=weight_lb&days=30",
             "/health-correlation?metric_a=nutrition_sodium_mg&metric_b=restingHeartRate&days=40"):
    r = client.get(path)
    out[path] = [r.status_code, r.json()]
out["sodium by day"] = {datetime.fromtimestamp(r["time_ns"] // 10**9, ZoneInfo(TZ)).date().isoformat(): r["sodium_mg"]
                        for r in db.select_rows("NutritionDaily", ["sodium_mg"])}
out["days"] = {"again": day(5).isoformat(), "taken out": [day(6).isoformat(), day(7).isoformat()]}
print(json.dumps(out))
