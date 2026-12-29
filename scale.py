"""Weigh-ins from a bathroom scale's own app, sent by a phone.

FitDays has no way to send its readings anywhere, but it shares a picture of
one weigh-in and an export of them all. A phone reads the picture itself and
sends only the numbers. The export is an old Excel file, whatever its name
ends in, and is read here.

Stored as FitDaysStats, one point a weigh-in, at the scale's own local clock
written as if it were UTC, so its date is the day it was. The same weigh-in
sent again fills in what was missing and never changes a number.
"""

from __future__ import annotations

import io
import re
from datetime import datetime, timedelta, timezone
from typing import Annotated, Any, Optional

from pydantic import BaseModel, ConfigDict, Field

NAME = "FitDaysStats"
LB_IN_KG = 2.2046226218
MOST = 5000
Percent = Annotated[Optional[float], Field(ge=0, le=100, allow_inf_nan=False)]
Pounds = Annotated[Optional[float], Field(gt=0, le=700, allow_inf_nan=False)]


class Refused(ValueError):
    """said is written for the person with the phone."""

    def __init__(self, said: str):
        super().__init__(said)
        self.said = said


class WeighInIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    date: str = Field(pattern=r"^20\d\d-\d\d-\d\dT\d\d:\d\d(:\d\d)?$")
    weight_lb: float = Field(ge=20, le=700, allow_inf_nan=False)
    bmi: Annotated[Optional[float], Field(ge=5, le=120, allow_inf_nan=False)] = None
    body_fat_pct: Percent = None
    subcutaneous_fat_pct: Percent = None
    heart_rate_bpm: Annotated[Optional[float], Field(ge=20, le=250, allow_inf_nan=False)] = None
    cardiac_index: Annotated[Optional[float], Field(ge=0, le=20, allow_inf_nan=False)] = None
    visceral_fat: Annotated[Optional[float], Field(ge=0, le=60, allow_inf_nan=False)] = None
    body_water_pct: Percent = None
    skeletal_muscle_pct: Percent = None
    muscle_mass_lb: Pounds = None
    bone_mass_lb: Pounds = None
    protein_pct: Percent = None
    bmr_kcal: Annotated[Optional[float], Field(ge=300, le=6000, allow_inf_nan=False)] = None
    body_age: Annotated[Optional[float], Field(ge=1, le=130, allow_inf_nan=False)] = None
    muscle_rate_pct: Percent = None


class WeighInsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    rows: list[WeighInIn] = Field(min_length=1, max_length=MOST)


FIELDS = [f for f in WeighInIn.__annotations__ if f not in ("date", "model_config")]


def _ns(day: str) -> int:
    try:
        return int(datetime.fromisoformat(day).replace(tzinfo=timezone.utc).timestamp()) * 10**9
    except ValueError:
        raise Refused("One of those has a date that doesn't exist.") from None


def save(sent: WeighInsIn, now: datetime) -> dict:
    """now: the local time here. {"added", "filled", "same"}: how many weigh-ins were new, had gaps filled, or were here already."""
    import db

    rows = {_ns(r.date): {k: float(getattr(r, k)) for k in FIELDS if getattr(r, k) is not None} for r in sent.rows}
    if max(rows) > _ns((now + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M")):
        raise Refused("That weigh-in is dated in the future. Check the date in the scale's app.")
    had: dict[int, set[str]] = {}
    # One by one: on PostgreSQL, naming a column that doesn't exist yet empties the whole answer.
    for field in FIELDS:
        for r in db.select_rows(NAME, [field], start_ns=min(rows), end_ns=max(rows)):
            if r[field] is not None:
                had.setdefault(r["time_ns"], set()).add(field)
    new = {t: {k: v for k, v in got.items() if k not in had.get(t, ())} for t, got in rows.items()}
    points = [(t, {}, got) for t, got in sorted(new.items()) if got]
    for i in range(0, len(points), 1000):
        db.write_points(NAME, points[i:i + 1000])
    added = sum(t not in had for t in rows)
    return {"added": added, "filled": len(points) - added, "same": len(rows) - len(points)}


# the export -------------------------------------------------------------------------

COLUMNS = {"weight": "weight_lb", "bmi": "bmi", "body fat": "body_fat_pct", "subcutaneous fat": "subcutaneous_fat_pct", "heart rate": "heart_rate_bpm",
           "cardiac index": "cardiac_index", "visceral fat": "visceral_fat", "body water": "body_water_pct", "skeletal muscle": "skeletal_muscle_pct",
           "muscle mass": "muscle_mass_lb", "bone mass": "bone_mass_lb", "protein": "protein_pct", "bmr": "bmr_kcal", "body age": "body_age"}
MONTHS = "janfebmaraprmayjunjulaugsepoctnovdec"
NOT_ONE = "That isn't an export of weigh-ins from FitDays."


def _when(raw: Any) -> Optional[str]:
    m = re.match(r"(\d{1,2}):(\d{2})\s+([A-Za-z]{3})[a-z]*\.?\s*(\d{1,2}),\s*(\d{4})", str(raw).strip())
    at = MONTHS.find(m[3].lower()) if m else -1
    if at < 0 or at % 3:
        return None
    try:
        return datetime(int(m[5]), at // 3 + 1, int(m[4]), int(m[1]), int(m[2])).strftime("%Y-%m-%dT%H:%M")
    except ValueError:
        return None


def _number(raw: Any, field: str) -> Optional[float]:
    """A weight with no unit, or in stones, isn't guessed at."""
    m = re.match(r"(\d+(?:\.\d+)?)\s*([a-z%]*)", str(raw).strip().lower())
    if not m:
        return None
    if not field.endswith("_lb"):
        return float(m[1])
    return float(m[1]) if m[2] in ("lb", "lbs") else round(float(m[1]) * LB_IN_KG, 2) if m[2] == "kg" else None


def read_export(data: bytes) -> list[dict]:
    """Every weigh-in in it that has a date and a weight, oldest first."""
    import xlrd

    try:
        sheet = xlrd.open_workbook(file_contents=data, on_demand=True, logfile=io.StringIO()).sheet_by_index(0)
        table = [[sheet.cell_value(r, c) for c in range(min(sheet.ncols, 60))] for r in range(min(sheet.nrows, MOST + 1))]
    except Exception:  # noqa: BLE001 - whatever xlrd makes of a file that isn't one
        raise Refused(NOT_ONE) from None
    heads = [str(h).strip().lower() for h in table[0]] if table else []
    if "date" not in heads or "weight" not in heads:
        raise Refused(NOT_ONE)
    out = {}
    for line in table[1:]:
        cells = dict(zip(heads, line))
        row = {f: v for name, f in COLUMNS.items() if (v := _number(cells.get(name, ""), f)) is not None}
        day = _when(cells["date"])
        if day and "weight_lb" in row:
            if "muscle_mass_lb" in row:  # shown in the app, but not in its export
                row["muscle_rate_pct"] = round(row["muscle_mass_lb"] / row["weight_lb"] * 100, 1)
            try:
                out[day] = WeighInIn(date=day, **row).model_dump(exclude_none=True)
            except ValueError:
                continue
    if not out:
        raise Refused("No weigh-ins could be read in that file. Set FitDays to pounds or kilograms, and to English.")
    return [out[d] for d in sorted(out)]
