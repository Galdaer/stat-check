"""Daily food totals beside the watch data, so the two can be compared.

Goes through Stat Check's own db.py, so it follows DATABASE_BACKEND: InfluxDB
or PostgreSQL, whichever holds the watch data. It also reads the scale's
weigh-ins and the watch's calories from there. With neither set up, nothing is
written and nothing is read.

One point per day, measurement NutritionDaily, at local midnight. Writing a day
again replaces its fields, so an undo is reflected by rewriting that day. A day
whose entries were all undone is deleted, not zeroed: it would otherwise be
read as a day of eating nothing.
"""

from __future__ import annotations

import os
from datetime import date, datetime, time, timezone
from typing import Optional
from zoneinfo import ZoneInfo

import db
from nutrition_body import FIELDS as BODY_FIELDS
from nutrition_core import NUTRIENT_KEYS, Totals

MEASUREMENT = "NutritionDaily"
Point = tuple[int, dict, dict]


def connected() -> bool:
    """db.py has a default address for InfluxDB; here, unset means not used."""
    return db.DATABASE_BACKEND in ("postgres", "sqlite") or bool(os.environ.get("INFLUXDB_URL"))


def day_timestamp_ns(day: date, tz: str) -> int:
    return int(datetime.combine(day, time.min, tzinfo=ZoneInfo(tz)).timestamp()) * 10**9


def build_point(day: date, totals: Totals, entries: int, tz: str, extra: Optional[dict[str, float]] = None) -> Point:
    """One day. Every field is a float on every write, so a field never
    changes type."""
    fields = {"grams": totals.grams, "entries": float(entries)}
    for k in NUTRIENT_KEYS:
        fields[k] = totals.amounts.get(k, 0.0)
        fields[f"{k}_coverage"] = totals.coverage(k)
    fields.update(extra or {})
    return day_timestamp_ns(day, tz), {}, {k: float(f"{float(v):.6g}") for k, v in fields.items()}


def write(points: list[Point], measurement: str = MEASUREMENT) -> None:
    if points and connected():
        db.write_points(measurement, points)


def delete_days(days: list[date], tz: str, measurement: str = MEASUREMENT) -> None:
    if connected():
        for d in sorted(set(days)):
            db.delete_point(measurement, day_timestamp_ns(d, tz), {})


TYPED_WEIGHTS = "WeighIns"


def share_weights(typed: dict[date, float], since: date, tz: str) -> None:
    """Weights typed into the app, a day each, for the analyses. Everything since
    then is made to match, so one missed while the database was away catches up."""
    kept = {t.astimezone(ZoneInfo(tz)).date(): float(r["weight_lb"]) for t, r in _since(TYPED_WEIGHTS, ["weight_lb"], since)}
    delete_days([d for d in kept if d >= since and d not in typed], tz, TYPED_WEIGHTS)
    write([(day_timestamp_ns(d, tz), {}, {"weight_lb": float(lb)}) for d, lb in typed.items() if kept.get(d) != float(lb)], TYPED_WEIGHTS)


def _since(measurement: str, columns: list[str], since: date) -> list[tuple[datetime, dict]]:
    if not connected():
        return []
    start = int(datetime.combine(since, time.min, tzinfo=timezone.utc).timestamp()) * 10**9
    return [(datetime.fromtimestamp(r["time_ns"] // 10**9, tz=timezone.utc), r)
            for r in db.select_rows(measurement, columns, start_ns=start)]


def has_glucose(since: date) -> bool:
    """Whether a glucose sensor sent anything since then."""
    return bool(_since("Glucose", ["mg_dl"], since))


# The weight table every other source shares, in its names and units: grams, percent, kcal.
COMPOSITION = {"body_fat_pct": "bodyFat", "body_water_pct": "bodyWater", "muscle_mass_lb": "muscleMass", "bone_mass_lb": "boneMass",
               "bmi": "bmi", "visceral_fat": "visceralFat", "bmr_kcal": "bmr"}
GRAMS_PER_LB = 453.59237
CONNECTED = {"health-connect", "open-wearables"}  # phone_health.DEVICE and wearables.DEVICE


def weigh_ins(since: date, tz: str) -> list[dict]:
    """The FitDays scale's readings, and whatever Health Connect or a connected device has for days without one.
    Garmin's are only used without that scale: people type weights there too, and two scales rarely agree."""
    scale, other = scale_rows(since), composition_rows(since, tz)
    if not scale:
        return other
    days = {r["day"] for r in scale}
    return sorted([*scale, *(r for r in other if r["day"] not in days and r.get("device") in CONNECTED)], key=lambda r: (r["day"], r["time"]))


def composition_rows(since: date, tz: str) -> list[dict]:
    """As scale_rows, from the table a watch's app, Health Connect and the rest write to."""
    rows = {t: {"weight_lb": float(r["weight"]) / GRAMS_PER_LB, "device": r.get("Device")} for t, r in _since("BodyComposition", ["weight", "Device"], since) if r["weight"]}
    if not rows:
        return []
    # One by one: on PostgreSQL, naming a column that doesn't exist yet empties the whole answer.
    for key, column in COMPOSITION.items():
        for t, r in _since("BodyComposition", [column], since):
            if t in rows and r[column] is not None:
                rows[t][key] = float(r[column]) / (GRAMS_PER_LB if key.endswith("_lb") else 1)
    return [{"day": at.date(), "time": f"{at:%H:%M}", "weight_lb": round(r["weight_lb"], 2), "bmi": r.get("bmi"), "device": r["device"],
             "body": {k: round(r[k], 1) if k in r else None for k in BODY_FIELDS}}
            for t, r in sorted(rows.items()) for at in [t.astimezone(ZoneInfo(tz))]]


def scale_rows(since: date) -> list[dict]:
    """The FitDays scale's weigh-ins, oldest first: [{"day", "time",
    "weight_lb", "bmi", "body"}], where body is what else it measured. Its
    pipeline stores the scale's own local clock as UTC, so the UTC date is
    the local day."""
    rows = {t: {"weight_lb": float(r["weight_lb"])} for t, r in _since("FitDaysStats", ["weight_lb"], since) if r["weight_lb"] is not None}
    if not rows:
        return []
    # One by one, as above: heart rate is only there when the scale took it, so that column may not exist.
    for key in BODY_FIELDS:
        for t, r in _since("FitDaysStats", [key], since):
            if t in rows:
                rows[t][key] = r[key]
    return [{"day": t.date(), "time": f"{t:%H:%M}", "weight_lb": r["weight_lb"], "bmi": r.get("bmi"), "body": {k: r.get(k) for k in BODY_FIELDS}}
            for t, r in sorted(rows.items())]


def burn_rows(since: date, tz: str) -> list[dict]:
    """The watch's calories by day: [{"day", "kcal", "active"}]. A day is
    stored at its local midnight, and today's keeps growing until it's over."""
    return [{"day": t.astimezone(ZoneInfo(tz)).date(), "kcal": float(active) + float(rest), "active": float(active)}
            for t, r in _since("DailyStats", ["activeKilocalories", "bmrKilocalories"], since)
            for active, rest in [(r["activeKilocalories"], r["bmrKilocalories"])] if active is not None and rest]
