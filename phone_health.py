"""Data a phone app reads from its health store, such as Android's Health Connect.

The phone sends what it has for some days. This decides what counts and turns
it into our rows. It takes the one place there is for another device
(wearables.py), so a day is never an average of two. What arrives has no sleep
score, because Health Connect has none, so readiness uses time asleep.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Annotated, Any, Literal, Optional
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field

import kept
import wearables
from wearables import STAGES, Points, _ns

DEVICE = "health-connect"  # the Device tag on everything written here
FIRST, AGAIN, REVISED, MOST = 90, 2, 7, 15  # days: at first, each time, once a day, and in one go
WHOLE_EVERY = 7  # days between looks through all of it

Moment = Annotated[int, Field(ge=1_500_000_000, le=4_000_000_000)]  # seconds


def number(low: float, high: float) -> Any:
    return Annotated[float, Field(ge=low, le=high, allow_inf_nan=False)]


Beats = number(20, 260)


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class DayIn(Strict):
    day: date
    steps: Optional[Annotated[int, Field(ge=0, le=200_000)]] = None
    meters: Optional[number(0, 400_000)] = None
    active_kcal: Optional[number(0, 20_000)] = None
    total_kcal: Optional[number(0, 25_000)] = None
    resting: Optional[Beats] = None
    low: Optional[Beats] = None
    high: Optional[Beats] = None


class NightIn(Strict):
    start: Moment
    end: Moment
    stages: list[tuple[Moment, Moment, Literal["deep", "light", "rem", "awake", "asleep"]]] = Field(default=[], max_length=2000)


class PressureIn(Strict):
    at: Moment
    systolic: number(40, 300)
    diastolic: number(20, 200)
    pulse: Optional[Beats] = None
    posture: Literal["sitting", "standing", "lying", ""] = ""


class WorkoutIn(Strict):
    start: Moment
    end: Moment
    kind: Annotated[str, Field(pattern=r"^[a-z][a-z_]{0,39}$")] = "workout"
    meters: Optional[number(0, 1_000_000)] = None
    kcal: Optional[number(0, 20_000)] = None
    average: Optional[Beats] = None
    high: Optional[Beats] = None


def readings(low: float, high: float) -> Any:
    return Annotated[list[tuple[Moment, number(low, high)]], Field(max_length=20_000)]


class SentIn(Strict):
    first: date
    last: date
    days: list[DayIn] = Field(default=[], max_length=MOST + 2)
    nights: list[NightIn] = Field(default=[], max_length=100)
    pressure: list[PressureIn] = Field(default=[], max_length=500)
    steps: readings(0, 20_000) = []  # each quarter hour
    hrv: readings(1, 400) = []  # RMSSD, in milliseconds
    oxygen: readings(50, 100) = []
    breaths: readings(3, 60) = []
    glucose: readings(10, 1000) = []  # mg/dL
    weight: readings(2, 500) = []  # kg
    fat: readings(1, 80) = []
    water: readings(1, 300) = []  # kg, as are bone and lean
    bone: readings(0.2, 20) = []
    lean: readings(2, 300) = []
    bmr: readings(300, 6000) = []  # kcal a day, as the scale works it out
    skin: readings(-10, 10) = []  # degrees C from the device's own baseline
    workouts: list[WorkoutIn] = Field(default=[], max_length=300)
    vo2: readings(5, 100) = []


class Refused(Exception):
    """said is written for the person with the phone."""

    def __init__(self, said: str):
        super().__init__(said)
        self.said = said


def _at(seconds: int) -> datetime:
    return datetime.fromtimestamp(seconds, timezone.utc)


def _asleep(night: NightIn) -> int:
    parts = sum(b - a for a, b, stage in night.stages if stage != "awake" and b > a)
    return parts or night.end - night.start


def _beside(at: int, of: list[tuple[int, float]]) -> Optional[float]:
    """What was measured on the same step onto the scale: apps save each number apart."""
    near = min(of, key=lambda x: abs(x[0] - at), default=None)
    return near[1] if near and abs(near[0] - at) <= 120 else None


def collect(sent: SentIn, tz: ZoneInfo, garmin: bool = False, taken: frozenset[date] = frozenset(), now: Optional[datetime] = None) -> Points:
    """What was sent, as measurement -> points. With a Garmin watch connected here, or on days
    another device has filled, only what is measured apart from a watch."""
    now, tag, out = now or datetime.now(timezone.utc), {"Device": DEVICE}, {}

    def add(name: str, at: datetime, tags: dict, fields: dict, day: Optional[date] = None) -> None:
        fields = {k: v for k, v in fields.items() if v is not None}
        if at <= now and fields and sent.first <= (day or at.astimezone(tz).date()) <= sent.last:
            out.setdefault(name, []).append((_ns(at), tags, fields))

    for at, v in sent.glucose:
        add("Glucose", _at(at), {**tag, "Source": "sensor"}, {"mg_dl": v})
    for at, v in sent.weight:
        fat, water, bone, lean, bmr = (_beside(at, x) for x in (sent.fat, sent.water, sent.bone, sent.lean, sent.bmr))
        muscle = lean - bone if lean and bone and lean > bone else None  # lean mass is everything but fat
        add("BodyComposition", _at(at), {**tag, "Frequency": "Intraday", "SourceType": DEVICE}, {
            "weight": v * 1000, "bodyFat": fat, "bodyWater": round(water / v * 100, 1) if water and water < v else None,
            "boneMass": bone and bone * 1000, "leanMass": lean and lean * 1000, "muscleMass": muscle and round(muscle * 1000, 1), "bmr": bmr})
    for p in sent.pressure:
        if p.pulse and p.posture != "lying" and p.systolic > p.diastolic:  # the sitting and standing comparison needs both
            add("HeartVitalsManual", _at(p.at), {"posture": p.posture or "sitting"}, {"systolic": p.systolic, "diastolic": p.diastolic, "pulse": p.pulse})
    if garmin:
        return out

    resting: dict[date, int] = {}
    for d in sent.days:
        if d.day in taken:
            continue
        resting_now = round(d.resting) if d.resting else None
        if resting_now:
            resting[d.day] = resting_now
        both = d.total_kcal is not None and d.active_kcal is not None and d.total_kcal > d.active_kcal
        add("DailyStats", datetime.combine(d.day, datetime.min.time(), tz), tag, {
            "totalSteps": d.steps, "totalDistanceMeters": round(d.meters) if d.meters is not None else None, "activeKilocalories": d.active_kcal,
            "bmrKilocalories": d.total_kcal - d.active_kcal if both else None, "restingHeartRate": resting_now,
            "minHeartRate": round(d.low) if d.low else None, "maxHeartRate": round(d.high) if d.high else None})
    for at, v in sent.steps:
        if _at(at).astimezone(tz).date() not in taken:
            add("StepsIntraday", _at(at), tag, {"StepsCount": round(v)})
    for x in sent.workouts:
        if 0 < x.end - x.start < 86_400 and _at(x.end) <= now and _at(x.start).astimezone(tz).date() not in taken:
            add("Workouts", _at(x.start), tag, {"kind": x.kind, "seconds": x.end - x.start, "distance": x.meters, "calories": x.kcal, "averageHR": x.average, "maxHR": x.high})
    for at, v in sent.vo2:
        day = _at(at).astimezone(tz).date()
        if day not in taken:
            add("VO2_Max", datetime.combine(day, datetime.min.time(), timezone.utc), tag, {"VO2_max_value": v})

    nights: dict[date, NightIn] = {}
    for n in sent.nights:  # naps, and the same night from a second app, give way to the longest
        day = _at(n.end).astimezone(tz).date()
        if 0 < n.end - n.start < 86_400 and (day not in nights or _asleep(n) > _asleep(nights[day])):
            nights[day] = n
    for day, n in nights.items():
        if day in taken or not sent.first <= day <= sent.last or _at(n.end) > now:
            continue

        def mean(of: list[tuple[int, float]], places: int = 1) -> Optional[float]:
            during = [v for at, v in of if n.start <= at <= n.end]
            return round(sum(during) / len(during), places) if during else None

        parts = sorted((a, b, STAGES[stage]) for a, b, stage in n.stages if stage in STAGES and b > a)
        told = any(level != STAGES["awake"] for _, _, level in parts)  # some apps only know asleep or awake
        length = {level: sum(b - a for a, b, x in parts if x == level) for level in STAGES.values()}
        add("SleepSummary", _at(n.end), tag, {
            "sleepTimeSeconds": _asleep(n), **({"deepSleepSeconds": length[0], "lightSleepSeconds": length[1], "remSleepSeconds": length[2]} if told else {}),
            "awakeSleepSeconds": length[3] if n.stages else None, "avgOvernightHrv": mean(sent.hrv), "averageSpO2Value": mean(sent.oxygen),
            "averageRespirationValue": mean(sent.breaths),
            "avgSkinTempDeviationC": mean(sent.skin, 2), "restingHeartRate": resting.get(day)})
        if told:
            for a, b, level in parts:
                add("SleepIntraday", _at(a), tag, {"SleepStageLevel": float(level), "SleepStageSeconds": b - a}, day)  # its evening may be before the first day
            add("SleepIntraday", _at(parts[-1][1]), tag, {"SleepStageLevel": float(parts[-1][2])}, day)
        else:
            add("SleepWindow", _at(n.end), tag, {"seconds": n.end - n.start})
    return out


def _on() -> bool:
    return wearables.saved().get("brand") == "phone"


def _whole_due(now: dict, today: date) -> bool:
    """Whether to read everything again: until something has come, and then once a
    week. Another app can add older days long after this was turned on."""
    return not now.get("finished") or not now.get("whole") or (today - date.fromisoformat(now["whole"])).days >= WHOLE_EVERY


def state(today: date) -> dict:
    """For the app: whether this is on, the day to send from, and how it is going."""
    if not _on():
        other = wearables.saved()
        return {"on": False, "why_not": "Another watch or ring is connected on your server. Disconnect it there first." if other else ""}
    now = kept.read().get("wearables_now") or {}
    back = FIRST if _whole_due(now, today) else REVISED if now.get("revised") != today.isoformat() else AGAIN
    return {"on": True, "why_not": "", "from": (today - timedelta(days=back)).isoformat(), "most_days": MOST, "beside_garmin": wearables.garmin_here(), "last": now.get("sent")}


def turn(on: bool) -> None:
    if on and not _on():
        if wearables.saved():
            raise Refused("Another watch or ring is connected on your server. Disconnect it there first.")
        kept.change(wearables={"brand": "phone", "person": "me"}, wearables_now={"state": "history"})
    elif not on and _on():
        wearables.forget()


def take(sent: SentIn, tz: ZoneInfo, now: Optional[datetime] = None) -> int:
    now = now or datetime.now(timezone.utc)
    today = now.astimezone(tz).date()
    if not _on():
        raise Refused("Sending from a phone is turned off on your server.")
    if not today - timedelta(days=FIRST + 10) <= sent.first <= sent.last <= today + timedelta(days=1) or (sent.last - sent.first).days >= MOST:
        raise Refused("Those days can't be sent.")
    stored = wearables.store(collect(sent, tz, wearables.garmin_here(), wearables.taken(tz, DEVICE), now), tz, DEVICE)
    if _on():
        before = kept.read().get("wearables_now") or {}
        any_yet = bool(stored or before.get("any"))
        # The last part always ends today. With nothing in any of them, the history isn't here yet.
        done = {"finished": True, "state": "collecting", "revised": today.isoformat()} if sent.last >= today and any_yet else {}
        if done and _whole_due(before, today):
            done["whole"] = today.isoformat()
        kept.change(wearables_now={**before, **done, "any": any_yet, "sent": now.replace(microsecond=0).isoformat()})
    return stored
