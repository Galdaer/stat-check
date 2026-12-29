"""Oura's and Whoop's own daily scores, each under its brand's name.

They are the brand's numbers from the brand's formula, which isn't published.
Nothing here is compared with another brand's score or with Stat Check's own
readiness, and none of it goes into that. The words are the brands' own, from
their help pages, read 2026-12-28:
Oura: https://support.ouraring.com/hc/en-us/articles/360025589793, as updated
2026-12-07. Its new Readiness, rolled out that month, leaves activity out but
kept the words and where they start.
Whoop: https://developer.whoop.com/docs/whoop-101 and
https://www.whoop.com/thelocker/how-does-whoop-strain-work-101"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import NamedTuple

from fastapi import HTTPException, Query
from pydantic import BaseModel

import db
from statcheck.web import app


class Kind(NamedTuple):
    name: str
    top: int
    words: tuple[tuple[float, str], ...]  # from this value up


OURA = ((85, "Optimal"), (70, "Good"), (60, "Fair"), (0, "Pay attention"))
KINDS = {("oura", "readiness"): Kind("Oura Readiness", 100, OURA), ("oura", "activity"): Kind("Oura Activity", 100, OURA),
         ("whoop", "recovery"): Kind("Whoop Recovery", 100, ((67, "Green"), (34, "Yellow"), (0, "Red"))),
         ("whoop", "strain"): Kind("Whoop Day Strain", 21, ((18, "All out"), (14, "High"), (10, "Moderate"), (0, "Light")))}


class ScorePoint(BaseModel):
    date: date
    value: float


class DeviceScore(BaseModel):
    brand: str
    score: str
    name: str
    top: int  # they all start at 0
    latest: ScorePoint
    word: str  # the brand's own word for the latest
    points: list[ScorePoint]


class DeviceScoresResponse(BaseModel):
    days: int
    scores: list[DeviceScore]


def _word(kind: Kind, value: float) -> str:
    # The brands show whole numbers against these, so 66.6 is a 67.
    return next((word for start, word in kind.words if round(value) >= start), kind.words[-1][1])


@app.get("/health-device-scores", response_model=DeviceScoresResponse)
def get_health_device_scores(days: int = Query(90, ge=1, le=365, description="How many days back to look")):
    """Oura Readiness and Activity, and Whoop Recovery and Day Strain, day by
    day under the brand's own name and with its own word for the newest. Each
    brand has its own formula, so they can't be compared with each other or
    with Stat Check's readiness."""
    by_kind: dict[tuple[str, str], dict[date, float]] = {}
    for row in db.select_rows("DeviceScores", ["Brand", "Score", "value"], since=timedelta(days=days)):
        kind = (row["Brand"], row["Score"])
        if kind in KINDS and row["value"] is not None:
            by_kind.setdefault(kind, {})[datetime.fromtimestamp(row["time_ns"] // 10**9, timezone.utc).date()] = float(row["value"])
    if not by_kind:
        raise HTTPException(status_code=404, detail="No scores from Oura or Whoop.")
    out = []
    for kind, known in KINDS.items():
        if values := by_kind.get(kind):
            points = [ScorePoint(date=d, value=round(v, 1)) for d, v in sorted(values.items())]
            out.append(DeviceScore(brand=kind[0], score=kind[1], name=known.name, top=known.top, latest=points[-1], word=_word(known, points[-1].value), points=points))
    return DeviceScoresResponse(days=days, scores=out)
