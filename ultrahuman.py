"""Data from an Ultrahuman ring or glucose sensor, with its owner's own key.

Ultrahuman calls it a Personal API token, made at vision.ultrahuman.com. This
turns one day of its answer into our rows. wearables.py does the rest: when to
ask, where to store it, and never averaging two devices.

Ultrahuman's published sample and what rings really send differ in how they lay
out the night, so both are read. Its sleep HRV is RMSSD, as Garmin's is.
"""

from __future__ import annotations

import logging
import time
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Optional
from zoneinfo import ZoneInfo

import requests

from wearables import STAGES, CantConnect, Points, _ns

log = logging.getLogger("stat-check")
AT = "https://partner.ultrahuman.com/api/v1/partner/daily_metrics"
MAKE_ONE = "https://vision.ultrahuman.com/developer-docs"
DEVICE = "ultrahuman"  # the Device tag on everything written here
PAUSE = 0.3


class Ring:
    def __init__(self, key: str, get: Callable = requests.get, pause: float = PAUSE):
        self.key, self._get, self.pause = key, get, pause

    def day(self, day: date) -> list[dict]:
        """What it has for that day, as [{"type", "object"}]. Empty when there is nothing."""
        time.sleep(self.pause)
        try:  # no redirects: the key goes to Ultrahuman, nowhere else
            r = self._get(AT, params={"date": day.isoformat()}, headers={"Authorization": self.key}, timeout=60, allow_redirects=False)
        except requests.RequestException as e:
            log.warning("Ultrahuman didn't answer (%s)", type(e).__name__)
            raise CantConnect("Ultrahuman didn't answer.") from None
        if r.status_code in (401, 403):
            raise CantConnect("Ultrahuman didn't accept that key. Make a new one there and paste it here.")
        if r.status_code == 404:
            return []
        try:
            if r.status_code == 200:
                metrics = (r.json().get("data") or {}).get("metrics") or {}
                return [m for m in metrics.get(day.isoformat()) or [] if isinstance(m, dict) and isinstance(m.get("object"), dict)]
        except (ValueError, AttributeError):
            pass
        log.warning("Ultrahuman answered %s", r.status_code)
        raise CantConnect(f"Ultrahuman didn't answer the way it should ({r.status_code}).")


def _at(seconds: Any) -> datetime:
    return datetime.fromtimestamp(int(seconds), timezone.utc)


def _seconds(has: dict, night: dict, name: str) -> Optional[int]:
    """How long that part of the night was, from either layout."""
    if value := (has.get(name) or {}).get("value"):
        return round(value)
    part = night.get(name) or {}
    if part.get("seconds"):
        return round(part["seconds"])
    return round(part["minutes"] * 60) if part.get("minutes") is not None else None


def collect(ring: Ring, first: date, last: date, tz: ZoneInfo, garmin: bool = False, taken: frozenset[date] = frozenset(),
            now: Optional[datetime] = None) -> Points:
    """Everything from first to last, both included, as measurement -> points. With a
    Garmin watch connected here, or on days another device has filled, only the glucose."""
    now, tag, out = now or datetime.now(timezone.utc), {"Device": DEVICE}, {}
    last = min(last, now.astimezone(tz).date())

    def add(name: str, at: datetime, fields: dict, **tags: str) -> None:
        fields = {k: v for k, v in fields.items() if v is not None}
        if at <= now and fields:
            out.setdefault(name, []).append((_ns(at), {**tag, **tags}, fields))

    for day in (first + timedelta(days=i) for i in range((last - first).days + 1)):
        has = {m["type"]: m["object"] for m in ring.day(day) if m.get("type")}

        def value(name: str) -> Optional[float]:  # it sends 0 for what it didn't measure
            return float(has[name]["value"]) if (has.get(name) or {}).get("value") else None

        def readings(name: str) -> list[tuple[datetime, float]]:
            return [(_at(x["timestamp"]), float(x["value"])) for x in (has.get(name) or {}).get("values") or [] if x.get("value") is not None and x.get("timestamp")]

        sugar = has.get("glucose") or {}
        if "mmol" not in f"{sugar.get('title')} {sugar.get('unit')}".lower():  # it says mg/dL, and the wrong unit would be dangerous
            for at, v in readings("glucose"):
                if v:
                    add("Glucose", at, {"mg_dl": v}, Source="sensor")
        if garmin or day in taken:
            continue

        steps, beats, resting = readings("steps"), [v for _, v in readings("hr") if v], value("sleep_rhr")
        if resting is None and (has.get("night_rhr") or {}).get("avg"):
            resting = float(has["night_rhr"]["avg"])
        total = (has.get("steps") or {}).get("total")
        add("DailyStats", datetime.combine(day, datetime.min.time(), tz), {
            "totalSteps": round(total) if total else round(sum(v for _, v in steps)) if steps else None,
            "restingHeartRate": round(resting) if resting else None,
            "minHeartRate": round(min(beats)) if beats else None, "maxHeartRate": round(max(beats)) if beats else None})
        for at, v in steps:
            add("StepsIntraday", at, {"StepsCount": round(v)})
        if fit := value("vo2_max"):
            add("VO2_Max", datetime.combine(day, datetime.min.time(), timezone.utc), {"VO2_max_value": fit})

        sleep = has.get("sleep") or {}
        night = sleep.get("details") or sleep
        asleep = _seconds(has, night, "total_sleep") or next((round(q["value"]) for q in night.get("quick_metrics") or [] if q.get("type") == "total_sleep" and q.get("value")), None)
        if not night.get("bedtime_end") or not asleep or sleep.get("is_processing_new_data"):
            continue
        end = _at(night["bedtime_end"])
        if end > now:
            continue
        score = value("sleep_score") or (night.get("sleep_score") or {}).get("score") or sleep.get("score")
        warmer = (has.get("temperature_deviation") or {}).get("value")
        if warmer is None:
            warmer = (night.get("temperature_deviation") or {}).get("celsius")
        oxygen = (has.get("spo2") or {}).get("avg") or (night.get("spo2") or {}).get("value")
        parts = [(p, STAGES[p["type"].removesuffix("_sleep")]) for p in (night.get("sleep_graph") or {}).get("data") or []
                 if p.get("start") and p.get("end") and str(p.get("type")).removesuffix("_sleep") in STAGES]
        awake = sum(p["end"] - p["start"] for p, level in parts if level == STAGES["awake"]) if parts else None
        add("SleepSummary", end, {
            "sleepTimeSeconds": asleep, "deepSleepSeconds": _seconds(has, night, "deep_sleep"), "lightSleepSeconds": _seconds(has, night, "light_sleep"),
            "remSleepSeconds": _seconds(has, night, "rem_sleep"), "awakeSleepSeconds": awake, "sleepScore": round(score) if score else None,
            "restingHeartRate": round(resting) if resting else None, "avgOvernightHrv": value("avg_sleep_hrv"),
            "averageSpO2Value": float(oxygen) if oxygen else None, "avgSkinTempDeviationC": float(warmer) if warmer is not None else None})
        for p, level in parts:
            add("SleepIntraday", _at(p["start"]), {"SleepStageLevel": float(level), "SleepStageSeconds": int(p["end"] - p["start"])})
        if parts:  # the end of the last one, as the Garmin collector marks it
            add("SleepIntraday", _at(parts[-1][0]["end"]), {"SleepStageLevel": float(parts[-1][1])})
    return out
