"""Glucose from a sensor: the newest day, and time in range.

Ranges in mg/dL. 70 to 180 is the international consensus target for people
with diabetes, over 14 days with at least 70% of them covered (Battelino et al.
2019, Diabetes Care, 10.2337/dci19-0028). 153 people without diabetes spent a
median 96% of the time at 70 to 140 (Shah et al. 2019, J Clin Endocrinol Metab,
10.1210/jc.2018-02763). It reports; it never says what to eat or take."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta, timezone
from statistics import fmean
from typing import Optional
from zoneinfo import ZoneInfo

from fastapi import HTTPException, Query
from pydantic import BaseModel

import db
from statcheck import data
from statcheck.web import app

LOW, HIGH, TIGHT = 70, 180, 140
SLOT = 900  # seconds: sensors send every 5 or every 15 minutes, so each quarter hour counts once
COVERED = 70  # percent


class GlucosePoint(BaseModel):
    at: str
    mg_dl: float


class GlucoseDay(BaseModel):
    date: str
    mean: float
    lowest: float
    highest: float
    covered_pct: float


class GlucoseResponse(BaseModel):
    days: int
    covered_pct: float
    enough: bool  # 70% covered; the figures below are null without it
    mean: Optional[float] = None
    low: float
    high: float
    in_range_pct: Optional[float] = None  # low to high
    in_tight_range_pct: Optional[float] = None  # 70 to 140
    below_pct: Optional[float] = None
    above_pct: Optional[float] = None
    daily: list[GlucoseDay]
    newest: str
    points: list[GlucosePoint]  # the newest day with readings
    note: str = "Sensor readings are estimates. Use the sensor's own app for alarms and treatment."


@app.get("/health-glucose", response_model=GlucoseResponse)
def get_health_glucose(
    days: int = Query(14, ge=1, le=90, description="How many days back to look"),
    low: float = Query(LOW, ge=40, le=400, description="The lower end of your own range, from your care team"),
    high: float = Query(HIGH, ge=40, le=400, description="The upper end of your own range"),
):
    """Glucose from a sensor, in mg/dL: the newest day's readings, each day's
    average, lowest and highest, and the share of time in range once 70% of the
    days are covered. The range starts as 70 to 180, the consensus target for
    people with diabetes (Battelino et al. 2019, 10.2337/dci19-0028); give low
    and high for your own. It doesn't diagnose anything or say what to eat or take."""
    if low >= high:
        raise HTTPException(status_code=422, detail="low must be below high")
    zone = ZoneInfo(data.LOCAL_TZ)
    now = datetime.now(timezone.utc)
    rows = [(r["time_ns"] // 10**9, float(r["mg_dl"])) for r in db.select_rows("Glucose", ["mg_dl"], since=timedelta(days=days))
            if r["mg_dl"] is not None and r["time_ns"] // 10**9 <= now.timestamp()]
    if not rows:
        raise HTTPException(status_code=404, detail="No glucose readings found.")
    slots: dict[int, list[float]] = defaultdict(list)
    by_day: dict[str, list[tuple[int, float]]] = defaultdict(list)
    for at, v in rows:
        slots[at // SLOT].append(v)
        by_day[datetime.fromtimestamp(at, zone).date().isoformat()].append((at, v))
    levels = [fmean(v) for v in slots.values()]
    covered = min(100.0, 100 * len(slots) / (days * 86400 / SLOT))
    out = GlucoseResponse(days=days, covered_pct=round(covered, 1), enough=covered >= COVERED, low=low, high=high, newest=max(by_day), daily=[
        GlucoseDay(date=d, mean=round(fmean(v for _, v in p), 1), lowest=min(v for _, v in p), highest=max(v for _, v in p),
                   covered_pct=round(min(100.0, 100 * len({at // SLOT for at, _ in p}) / (86400 / SLOT)), 1)) for d, p in sorted(by_day.items())],
        points=[GlucosePoint(at=datetime.fromtimestamp(at, zone).isoformat(), mg_dl=v) for at, v in by_day[max(by_day)]])
    if out.enough:
        def share(keep) -> float:
            return round(100 * sum(map(keep, levels)) / len(levels), 1)
        out.mean, out.in_range_pct, out.in_tight_range_pct = round(fmean(levels), 1), share(lambda v: low <= v <= high), share(lambda v: LOW <= v <= TIGHT)
        out.below_pct, out.above_pct = share(lambda v: v < low), share(lambda v: v > high)
    return out
