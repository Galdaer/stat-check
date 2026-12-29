"""Active minutes against the World Health Organization's advice, and heart rate through the day."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta
from typing import Optional
from zoneinfo import ZoneInfo

from fastapi import HTTPException, Query
from pydantic import BaseModel

import db
from . import data
from .web import app

# At least 150 minutes a week of moderate activity, or 75 vigorous, or a mix (Bull et al. 2020, British
# Journal of Sports Medicine, 10.1136/bjsports-2020-102955). So a vigorous minute counts as two.
ACTIVE_WEEK = 150
VIGOROUS_COUNTS = 2
# A week needs this many days with readings before it gets a total, or a watch left off reads as rest.
ACTIVE_WEEK_MIN_DAYS = 6


class ActiveDay(BaseModel):
    date: str
    moderate: float
    vigorous: float
    week: Optional[float] = None  # the 7 days ending here, a vigorous minute counting as two


class ActiveMinutesResponse(BaseModel):
    days: int
    advised: int
    moderate: float  # in the last 7 days, today so far included
    vigorous: float
    week: float
    daily: list[ActiveDay]


@app.get("/health-active-minutes", response_model=ActiveMinutesResponse)
def get_health_active_minutes(days: int = Query(90, ge=1, le=365, description="How many days back, today included")):
    """Minutes of moderate and vigorous activity, as the watch counts them, each
    day and in every 7 days, against the 150 a week the World Health Organization
    advises. A vigorous minute counts as two. In 82 older adults a Garmin
    Forerunner 55 agreed poorly with a research device on these
    (https://doi.org/10.2196/105610), so go by the change over time."""
    today = datetime.now(ZoneInfo(data.LOCAL_TZ)).date()
    reach = max(days, 7) + 6
    kinds = [{p.date: p.value for p in data.query_daily(f, "DailyStats", reach)} for f in ("moderateIntensityMinutes", "vigorousIntensityMinutes")]
    known = {d: (kinds[0].get(d, 0.0), kinds[1].get(d, 0.0)) for d in sorted(set(kinds[0]) | set(kinds[1]))}

    def seven(end) -> list[tuple[float, float]]:
        return [known[d] for i in range(7) if (d := (end - timedelta(days=i)).isoformat()) in known]

    last = seven(today)
    if not last:
        raise HTTPException(status_code=404, detail="No active minutes in the last 7 days.")
    daily = []
    for i in range(days - 1, -1, -1):
        day = today - timedelta(days=i)
        if day.isoformat() in known:
            week = seven(day)
            daily.append(ActiveDay(date=day.isoformat(), moderate=known[day.isoformat()][0], vigorous=known[day.isoformat()][1],
                                   week=sum(m + VIGOROUS_COUNTS * v for m, v in week) if len(week) >= ACTIVE_WEEK_MIN_DAYS else None))
    moderate, vigorous = (sum(x) for x in zip(*last))
    return ActiveMinutesResponse(days=days, advised=ACTIVE_WEEK, moderate=moderate, vigorous=vigorous,
                                 week=moderate + VIGOROUS_COUNTS * vigorous, daily=daily)


class PulsePoint(BaseModel):
    at: str
    value: float


class PulseDay(BaseModel):
    date: str
    low: float
    high: float


class HeartRateDayResponse(BaseModel):
    points: list[PulsePoint]
    daily: list[PulseDay]


@app.get("/health-heart-rate-day", response_model=HeartRateDayResponse)
def get_health_heart_rate_day(days: int = Query(30, ge=1, le=90, description="How many days of lowest and highest")):
    """Heart rate through the last week as an average for each quarter hour, and
    the lowest and highest the watch reported for each day."""
    now = datetime.now(ZoneInfo(data.LOCAL_TZ))
    quarters: dict[int, list[tuple[datetime, float]]] = defaultdict(list)
    week = int((now - timedelta(days=7)).timestamp() // 900)  # from a whole quarter hour, so none is partly there
    for at, v in db.series("HeartRateIntraday", "HeartRate", since=timedelta(days=8), min_value=1):
        if (quarter := int(at.timestamp() // 900)) > week:
            quarters[quarter].append((at.astimezone(now.tzinfo), v))
    low, high = ({p.date: p.value for p in data.query_daily(f, "DailyStats", days)} for f in ("minHeartRate", "maxHeartRate"))
    daily = [PulseDay(date=d, low=low[d], high=high[d]) for d in sorted(low) if d in high]
    if not quarters and not daily:
        raise HTTPException(status_code=404, detail="No heart rate through the day in the last week.")
    return HeartRateDayResponse(daily=daily, points=[
        PulsePoint(at=q[-1][0].isoformat(), value=round(sum(v for _, v in q) / len(q), 1)) for _, q in sorted(quarters.items())])


class NowReading(BaseModel):
    value: float
    at: Optional[str] = None  # local time of the reading, when that's known


class NowResponse(BaseModel):
    battery: Optional[NowReading] = None
    heart_rate: Optional[NowReading] = None
    stress: Optional[NowReading] = None
    steps: Optional[NowReading] = None  # today's only, so yesterday's total is never shown as today's


@app.get("/health-now", response_model=NowResponse)
def get_health_now():
    """The newest readings that change through the day, each with its own time,
    for a widget. Only as fresh as the watch's last sync. A reading older than
    2 days is left out, and so is one this device doesn't take."""
    tz = ZoneInfo(data.LOCAL_TZ)
    today = datetime.now(tz).date()

    def newest(measurement: str, field: str, least: float) -> Optional[NowReading]:
        got = db.series(measurement, field, since=timedelta(days=2), min_value=least, descending=True, limit=1)
        return NowReading(value=got[0][1], at=got[0][0].astimezone(tz).isoformat()) if got else None

    heart = newest("HeartRateIntraday", "HeartRate", 1)
    steps = next((p.value for p in data.query_daily("totalSteps", "DailyStats", 2) if p.date == today.isoformat()), None)
    counted = newest("StepsIntraday", "StepsCount", 0)
    at = max((r.at for r in (counted, heart) if r and datetime.fromisoformat(r.at).date() == today), key=datetime.fromisoformat, default=None)
    return NowResponse(battery=newest("BodyBatteryIntraday", "BodyBatteryLevel", 0), heart_rate=heart,
                       stress=newest("StressIntraday", "stressLevel", 0),
                       steps=None if steps is None else NowReading(value=steps, at=at))
