"""Daily totals into InfluxDB 1.8 (GarminStats), beside the Garmin and
FitDays data, so Grafana and health-metrics-api can read nutrition too.

One point per day, measurement NutritionDaily, timestamped at local
midnight in NUTRITION_TZ. America/New_York matches health-metrics-api's
day bucketing. Writing a day again replaces
its fields, so an undo is reflected by rewriting that day. A day whose
entries were all undone is deleted, not zeroed: health-metrics-api and
Grafana would otherwise read it as a day of zero intake.
"""

from __future__ import annotations

import os
from datetime import date, datetime, time, timezone
from typing import Optional
from zoneinfo import ZoneInfo

import requests

from nutrition_body import FIELDS as BODY_FIELDS
from nutrition_core import NUTRIENT_KEYS, Totals

MEASUREMENT = "NutritionDaily"
INFLUXDB_URL = os.environ.get("INFLUXDB_URL", "")
INFLUXDB_DB = os.environ.get("INFLUXDB_DB", "GarminStats")
INFLUXDB_USER = os.environ.get("INFLUXDB_USER", "")
INFLUXDB_PASSWORD = os.environ.get("INFLUXDB_PASSWORD", "")
TIMEOUT_SECONDS = 10


def day_timestamp_ns(day: date, tz: str) -> int:
    return int(datetime.combine(day, time.min, tzinfo=ZoneInfo(tz)).timestamp()) * 10**9


def build_line(day: date, totals: Totals, entries: int, tz: str, extra: Optional[dict[str, float]] = None) -> str:
    """Line protocol for one day. Every field is written as a float on every
    write, so InfluxDB never sees a type change for a field."""
    fields = {"grams": totals.grams, "entries": float(entries)}
    for k in NUTRIENT_KEYS:
        fields[k] = totals.amounts.get(k, 0.0)
        fields[f"{k}_coverage"] = totals.coverage(k)
    fields.update(extra or {})
    body = ",".join(f"{k}={float(v):.6g}" for k, v in fields.items())
    return f"{MEASUREMENT} {body} {day_timestamp_ns(day, tz)}"


def write_lines(lines: list[str]) -> None:
    if not lines or not INFLUXDB_URL:
        return
    params = {"db": INFLUXDB_DB, "precision": "ns"}
    if INFLUXDB_USER:
        params.update({"u": INFLUXDB_USER, "p": INFLUXDB_PASSWORD})
    resp = requests.post(f"{INFLUXDB_URL}/write", params=params,
                         data="\n".join(lines).encode(), timeout=TIMEOUT_SECONDS)
    if resp.status_code != 204:
        raise RuntimeError(f"InfluxDB write failed: HTTP {resp.status_code}")


def scale_rows(since: date) -> list[dict]:
    """The FitDays scale's weigh-ins, oldest first: [{"day", "time",
    "weight_lb", "bmi", "body"}], where body is what else it measured. Its
    pipeline stores the scale's own local clock as UTC, so the UTC date is
    the local day."""
    if not INFLUXDB_URL:
        return []
    params = {"db": INFLUXDB_DB, "q": f'SELECT weight_lb, {", ".join(BODY_FIELDS)} FROM "FitDaysStats" '
              f"WHERE time >= '{since.isoformat()}T00:00:00Z'"}
    if INFLUXDB_USER:
        params.update({"u": INFLUXDB_USER, "p": INFLUXDB_PASSWORD})
    resp = requests.get(f"{INFLUXDB_URL}/query", params=params, timeout=TIMEOUT_SECONDS)
    resp.raise_for_status()
    result = resp.json()["results"][0]
    if "error" in result:
        raise RuntimeError("InfluxDB query failed")
    return [{"day": date.fromisoformat(t[:10]), "time": t[11:16], "weight_lb": float(lb), "bmi": body.get("bmi"), "body": body}
            for s in result.get("series", []) for t, lb, *rest in s["values"] if lb is not None
            for body in [dict(zip(BODY_FIELDS, rest))]]


def burn_rows(since: date, tz: str) -> list[dict]:
    """Garmin's calories by day: [{"day", "kcal", "active"}]. A day is stored
    at its local midnight, and today's keeps growing until it's over."""
    if not INFLUXDB_URL:
        return []
    params = {"db": INFLUXDB_DB, "q": 'SELECT activeKilocalories, bmrKilocalories FROM "DailyStats" '
              f"WHERE time >= '{since.isoformat()}T00:00:00Z'"}
    if INFLUXDB_USER:
        params.update({"u": INFLUXDB_USER, "p": INFLUXDB_PASSWORD})
    resp = requests.get(f"{INFLUXDB_URL}/query", params=params, timeout=TIMEOUT_SECONDS)
    resp.raise_for_status()
    result = resp.json()["results"][0]
    if "error" in result:
        raise RuntimeError("InfluxDB query failed")
    return [{"day": datetime.fromisoformat(t.replace("Z", "+00:00")).astimezone(ZoneInfo(tz)).date(),
             "kcal": float(active) + float(rest), "active": float(active)}
            for s in result.get("series", []) for t, active, rest in s["values"] if active is not None and rest]


def delete_query(days: list[date], tz: str, measurement: str = MEASUREMENT) -> str:
    """InfluxQL that removes these days' points (exact timestamps only)."""
    clauses = " OR ".join(
        "time = '{}'".format(
            datetime.fromtimestamp(day_timestamp_ns(d, tz) // 10**9, tz=timezone.utc)
            .strftime("%Y-%m-%dT%H:%M:%SZ"))
        for d in sorted(set(days))
    )
    return f'DELETE FROM "{measurement}" WHERE {clauses}'


def delete_days(days: list[date], tz: str, measurement: str = MEASUREMENT) -> None:
    if not INFLUXDB_URL:
        return
    if not days:
        return
    params = {"db": INFLUXDB_DB, "q": delete_query(days, tz, measurement)}
    if INFLUXDB_USER:
        params.update({"u": INFLUXDB_USER, "p": INFLUXDB_PASSWORD})
    resp = requests.post(f"{INFLUXDB_URL}/query", params=params, timeout=TIMEOUT_SECONDS)
    if resp.status_code != 200 or '"error"' in resp.text:
        raise RuntimeError(f"InfluxDB delete failed: HTTP {resp.status_code}")
