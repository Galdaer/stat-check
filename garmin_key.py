"""Data from a Garmin watch, with a key its owner makes on Garmin's website.

Garmin calls this the Personal API: official, read-only, and for your own data
and your own use. Nobody types a Garmin password here. A key lasts a year at
most, and then a new one is needed.

This writes under the names the other way in uses (garmin-grafana's collector,
collector.py), with the same times and tags, so changing from one to the other
updates a day instead of doubling it. The Personal API leaves some things out:
the sleep stages in order, heart rate, steps and stress through the day, and the lifestyle
journal.
"""

from __future__ import annotations

import base64
import io
import json
import logging
import os
import re
import threading
import time
import zipfile
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Optional
from zoneinfo import ZoneInfo

import requests

import kept

log = logging.getLogger("stat-check")
AT = "https://personal.connectapi.garmin.com"
TOKEN = "/personalapitoken-service/personal-api/personal-api-key/token"
MAKE_ONE = "https://connect.garmin.com/app/settings/personalApiToken"
FIRST, CHUNK, AGAIN, REVISED = 90, 10, 2, 7  # days: at first, per round, each time, and once a day
EVERY, SLOWER, PAUSE = 600, 3600, 0.3  # seconds: between rounds, after Garmin says to slow down, between requests
BIGGEST_FILE = 60_000_000
DAILY = ("activeKilocalories", "bmrKilocalories", "totalSteps", "totalDistanceMeters", "highlyActiveSeconds", "activeSeconds",
         "sedentarySeconds", "sleepingSeconds", "moderateIntensityMinutes", "vigorousIntensityMinutes", "floorsAscendedInMeters",
         "floorsDescendedInMeters", "floorsAscended", "floorsDescended", "minHeartRate", "maxHeartRate", "restingHeartRate",
         "minAvgHeartRate", "maxAvgHeartRate", "stressDuration", "restStressDuration", "activityStressDuration",
         "uncategorizedStressDuration", "totalStressDuration", "lowStressDuration", "mediumStressDuration", "highStressDuration",
         "stressPercentage", "restStressPercentage", "activityStressPercentage", "uncategorizedStressPercentage", "lowStressPercentage",
         "mediumStressPercentage", "highStressPercentage", "bodyBatteryChargedValue", "bodyBatteryDrainedValue", "bodyBatteryHighestValue",
         "bodyBatteryLowestValue", "bodyBatteryDuringSleep", "bodyBatteryAtWakeTime", "averageSpo2", "lowestSpo2")
NIGHTLY = ("sleepTimeSeconds", "deepSleepSeconds", "lightSleepSeconds", "remSleepSeconds", "awakeSleepSeconds", "averageSpO2Value",
           "lowestSpO2Value", "highestSpO2Value", "averageRespirationValue", "lowestRespirationValue", "highestRespirationValue",
           "awakeCount", "avgSleepStress")
WEIGHED = ("weight", "bmi", "bodyFat", "bodyWater", "boneMass", "muscleMass", "physiqueRating", "visceralFat")
# Whole numbers in the collector's tables, though Garmin's description calls some of them decimals, and the other way round.
DECIMAL = {"activeKilocalories", "bmrKilocalories", "floorsAscendedInMeters", "floorsDescendedInMeters", "floorsAscended", "floorsDescended",
           "averageSpo2", "averageSpO2Value", "averageRespirationValue", "lowestRespirationValue", "highestRespirationValue", "avgSleepStress",
           "weight", "bmi", "bodyFat", "bodyWater"}


class CantConnect(Exception):
    """said is written for the person at the settings page. wait is how long to leave Garmin alone."""

    def __init__(self, said: str, wait: float = EVERY, refused: bool = False):
        super().__init__(said)
        self.said, self.wait, self.refused = said, wait, refused


class Garmin:
    def __init__(self, key: str, get: Callable = requests.get, post: Callable = requests.post, pause: float = PAUSE):
        self.key, self._get, self._post, self.pause = key, get, post, pause
        self._token, self._until = "", 0.0
        self._lock = threading.Lock()

    def _send(self, how: Callable, path: str, **more: Any) -> Any:
        try:  # no redirects: the key goes to Garmin, nowhere else
            return how(AT + path, timeout=60, allow_redirects=False, **more)
        except requests.RequestException as e:
            log.warning("Garmin didn't answer (%s)", type(e).__name__)
            raise CantConnect("Garmin didn't answer.") from None

    def _check(self, r: Any, path: str) -> Any:
        if r.status_code == 429:
            raise CantConnect("Garmin asked this server to slow down.", SLOWER)
        if r.status_code not in (200, 204):
            log.warning("Garmin answered %s to %s", r.status_code, path.split("?")[0])
            raise CantConnect(f"Garmin didn't answer the way it should ({r.status_code}).")
        return r

    def token(self, fresh: bool = False) -> str:
        """Garmin gives a token for the key, good for a day."""
        with self._lock:
            if fresh or time.time() > self._until - 600:
                r = self._send(self._post, TOKEN, headers={"Authorization": f"ApiKey {self.key}"})
                if r.status_code in (400, 401, 403, 404):
                    raise CantConnect("Garmin didn't accept that key. It may have expired. Make a new one and paste it here.", SLOWER, True)
                given = self._check(r, TOKEN).text.strip()  # the token itself, not JSON
                try:
                    part = given.split(".")[1]
                    until = float(json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))["exp"])
                except (IndexError, KeyError, TypeError, ValueError):
                    raise CantConnect("Garmin didn't answer the way it should.") from None
                self._token, self._until = given, until
            return self._token

    def _ask(self, path: str, asked: Optional[dict] = None, **more: Any) -> Any:
        time.sleep(self.pause)
        for fresh in (False, True):
            r = self._send(self._get, path, params=asked, headers={"Authorization": f"Bearer {self.token(fresh)}"}, **more)
            if r.status_code != 401:  # a token can end early
                break
        return r

    def ask(self, path: str, **asked: Any) -> Any:
        """None where Garmin has nothing for that day."""
        r = self._ask(path, asked or None)
        if r.status_code in (204, 404) or r.status_code == 200 and not r.content:
            return None
        try:
            return self._check(r, path).json()
        except ValueError:
            raise CantConnect("Garmin didn't answer the way it should.") from None

    # what the chest-strap and sleep-score parts ask for (rr_extractor.py, sleep_scores.py)
    class ActivityDownloadFormat:
        ORIGINAL = "original"

    def download_activity(self, activity: str, dl_fmt: Any = None) -> bytes:
        if not re.fullmatch(r"\d{1,20}", str(activity)):
            raise ValueError("not an activity")
        path = f"/download-service/files/activity/{activity}"
        r = self._check(self._ask(path, stream=True), path)
        out = b""
        for piece in r.iter_content(1 << 16):
            out += piece
            if len(out) > BIGGEST_FILE:
                raise CantConnect("That activity's file is too big.")
        return out

    def get_sleep_data(self, day: str) -> dict:
        return {"dailySleepDTO": self.ask("/sleep-service/sleep/dailySleep", date=day) or {}}


# from Garmin's form to ours ------------------------------------------------------

Points = dict[str, list[tuple[int, dict, dict]]]


def _time(given: Any) -> datetime:
    """Garmin's description says text. Its other answers use milliseconds, so both are read."""
    if isinstance(given, (int, float)):
        return datetime.fromtimestamp(given / 1000, timezone.utc)
    if re.fullmatch(r"\d{12,14}", given):
        return _time(int(given))
    at = datetime.fromisoformat(given.replace("Z", "+00:00"))
    return at if at.tzinfo else at.replace(tzinfo=timezone.utc)


def _ns(t: datetime) -> int:
    whole = int(t.replace(microsecond=0).timestamp())
    return whole * 10**9 + t.microsecond * 1000


def _some(names: tuple, got: dict) -> dict[str, Any]:
    return {n: float(got[n]) if n in DECIMAL or "Percentage" in n else round(got[n]) for n in names if got.get(n) is not None}


def _midnight(day: date) -> datetime:
    return datetime.combine(day, datetime.min.time(), timezone.utc)


def collect(garmin: Garmin, first: date, last: date, tag: dict[str, str], now: Optional[datetime] = None) -> Points:
    """Everything from first to last, both included, as measurement -> points."""
    now = now or datetime.now(timezone.utc)
    out: Points = {}
    a, b = first.isoformat(), last.isoformat()

    def add(name: str, at: datetime, fields: dict, **tags: str) -> None:
        fields = {k: v for k, v in fields.items() if v is not None}
        if at <= now and fields:
            out.setdefault(name, []).append((_ns(at), {**tag, **tags}, fields))

    resting: dict[str, int] = {}
    day = first
    while day <= last:
        got = garmin.ask("/usersummary-service/usersummary/daily", calendarDate=day.isoformat()) or {}
        if got.get("wellnessStartTimeGmt"):
            fields = _some(DAILY, got)
            add("DailyStats", _time(got["wellnessStartTimeGmt"]), fields)
            if "restingHeartRate" in fields:
                resting[day.isoformat()] = fields["restingHeartRate"]
        age = garmin.ask(f"/fitnessage-service/fitnessage/v2/{day}")
        age = (age[0] if age else None) if isinstance(age, list) else age
        if age:
            add("FitnessAge", _midnight(day), {k: float(age[k]) for k in ("chronologicalAge", "fitnessAge", "achievableFitnessAge") if age.get(k)})
        day += timedelta(days=1)

    hrv = {x["calendarDate"]: x.get("lastNightAvg") for x in (garmin.ask(f"/hrv-service/hrv/daily/{a}/{b}") or {}).get("hrvSummaries") or []}
    for n in garmin.ask("/sleep-service/sleep/dailySleepSummariesByDate", startDate=a, endDate=b) or []:
        if not n.get("sleepEndTimestampGMT") or not n.get("sleepTimeSeconds"):
            continue
        end, on = _time(n["sleepEndTimestampGMT"]), n.get("calendarDate")
        score = ((n.get("sleepScores") or {}).get("overall") or {}).get("value")
        heart = float(hrv[on]) if hrv.get(on) is not None else None
        add("SleepSummary", end, {**_some(NIGHTLY, n), "sleepScore": score, "avgOvernightHrv": heart, "restingHeartRate": resting.get(on)})
        if n.get("sleepStartTimestampGMT"):  # when it began, which the stages in order would have said
            add("SleepWindow", end, {"seconds": int((end - _time(n["sleepStartTimestampGMT"])).total_seconds())})

    for report in garmin.ask("/wellness-service/wellness/bodyBattery/reports/daily", startDate=a, endDate=b, chunks=48) or []:
        where = {x.get("bodyBatteryValueDescriptorKey"): x.get("bodyBatteryValueDescriptorIndex") for x in report.get("bodyBatteryValueDescriptorDTOList") or []}
        at, level = where.get("timestamp", 0), where.get("bodyBatteryLevel", 1)
        for x in report.get("bodyBatteryValuesArray") or []:
            if len(x) > max(at, level) and isinstance(x[level], (int, float)):
                add("BodyBatteryIntraday", _time(x[at]), {"BodyBatteryLevel": round(x[level])})

    for x in garmin.ask(f"/metrics-service/metrics/maxmet/daily/{a}/{b}") or []:
        for kind, name in (("generic", "VO2_max_value"), ("cycling", "VO2_max_value_cycling")):
            if (one := x.get(kind)) and one.get("vo2MaxPreciseValue"):
                add("VO2_Max", _midnight(date.fromisoformat(one["calendarDate"][:10])), {name: float(one["vo2MaxPreciseValue"])})
    for x in garmin.ask(f"/weight-service/weight/all/{a}/{b}") or []:
        if x.get("timestampGMT"):
            add("BodyComposition", _time(x["timestampGMT"]), _some(WEIGHED, x), Frequency="Intraday", SourceType=str(x.get("sourceType") or "Unknown"))

    for x in garmin.ask("/activitylist-service/activities/search/activities", startDate=a, endDate=b, limit=200) or []:
        if not x.get("startTimeGMT") or not x.get("activityId"):
            continue
        kind = x.get("activityType") or {}
        kind = ((kind[0] if kind else {}) if isinstance(kind, list) else kind).get("typeKey") or "Unknown"
        at = _time(x["startTimeGMT"])
        num = {k: float(x[k]) for k in ("distance", "elevationGain", "elevationLoss", "elapsedDuration", "movingDuration", "averageSpeed", "maxSpeed",
                                        "calories", "bmrCalories", "averageHR", "maxHR") if x.get(k) is not None}
        add("ActivitySummary", at, {"Activity_ID": int(x["activityId"]), "activityName": x.get("activityName"), "activityType": kind, **num},
            ActivityID=str(x["activityId"]), ActivitySelector=f"{at:%Y%m%dT%H%M%SUTC}-{kind}")
    return out


def heart_rates(garmin: Garmin, activity: str, tags: dict[str, str]) -> list[tuple[int, dict, dict]]:
    """An activity's heart rate, second by second, from its own file."""
    from fitparse import FitFile
    from fitparse.utils import FitParseError

    try:
        with zipfile.ZipFile(io.BytesIO(garmin.download_activity(activity))) as z:
            name = next((i for i in z.infolist() if i.filename.lower().endswith(".fit") and i.file_size <= BIGGEST_FILE), None)
            if not name:
                return []
            rows = [m.get_values() for m in FitFile(io.BytesIO(z.read(name))).get_messages("record")]
    except (zipfile.BadZipFile, FitParseError):
        return []
    return [(_ns(r["timestamp"].replace(tzinfo=timezone.utc)), tags, {"HeartRate": float(r["heart_rate"])})
            for r in rows if r.get("timestamp") and r.get("heart_rate")]


def tags() -> dict[str, str]:
    """The ones already on this watch's data, so a day fetched again is the same row."""
    import db
    from wearables import OTHERS

    rows = [r for r in db.select_rows("DailyStats", ["Device", "Database_Name", "restingHeartRate"], since=timedelta(days=FIRST + 2)) if r["Device"] not in OTHERS]
    last = max(rows, key=lambda r: r["time_ns"], default=None)
    if last and last["Device"]:
        return {"Device": last["Device"], "Database_Name": last["Database_Name"] or ""}
    return {"Device": "Garmin", "Database_Name": os.environ.get("POSTGRES_DATABASE") or os.environ.get("INFLUXDB_DB") or "GarminStats"}


def store(garmin: Garmin, points: Points, tag: dict[str, str]) -> None:
    import db

    tz = ZoneInfo(os.environ.get("HEALTH_METRICS_TZ") or "UTC")
    for name, field in (("SleepSummary", "sleepTimeSeconds"), ("SleepWindow", "seconds")):
        for end, _, _ in points.get(name, []):
            # A night fetched before it was over comes again, longer. Its first end must go, or the day has two.
            morning = datetime.combine(datetime.fromtimestamp(end // 10**9, tz).date(), datetime.min.time(), tz)
            for old in db.select_rows(name, [field], tags=tag, start_ns=_ns(morning), end_ns=_ns(morning + timedelta(days=1)) - 1):
                if old["time_ns"] != end:
                    db.delete_point(name, old["time_ns"], tag)
    for name, rows in points.items():
        db.write_points(name, rows)
    for _, activity_tags, _ in points.get("ActivitySummary", []):
        if not db.tag_value_exists("ActivityGPS", "ActivityID", activity_tags["ActivityID"]):
            rows = heart_rates(garmin, activity_tags["ActivityID"], activity_tags)
            for i in range(0, len(rows), 2000):
                db.write_points("ActivityGPS", rows[i:i + 2000])


# connecting, and keeping up ------------------------------------------------------

_now: Optional[Garmin] = None


def saved() -> str:
    key = kept.read().get("garmin_key")
    return key if isinstance(key, str) else ""


def client() -> Optional[Garmin]:
    """One for the whole program, so they share a token."""
    global _now
    key = saved()
    if not key:
        _now = None
    elif not _now or _now.key != key:
        _now = Garmin(key)
    return _now


def connect(key: str, garmin: Optional[Garmin] = None) -> None:
    key = "".join(key.split())
    if not key or len(key) > 4000 or not key.isascii() or not key.isprintable():
        raise CantConnect("That isn't a key. Copy the whole key from Garmin.")
    (garmin or Garmin(key)).token()
    same = saved()  # a new key for the same watch goes on where the old one stopped
    kept.change(garmin_key=key, **({} if same else {"garmin_key_now": {"state": "history"}}))
    if same:
        kept.change(garmin_key_now={**(kept.read().get("garmin_key_now") or {}), "state": "starting", "said": ""})


def forget() -> None:
    if saved():
        kept.change(garmin_key=None, garmin_key_now=None)


def status() -> tuple[bool, str]:
    now = kept.read().get("garmin_key_now") or {}
    if not saved():
        return False, "Not connected."
    back = f" It has got back to {now['back_to']}." if now.get("back_to") else ""
    return True, {"history": f"Connected with your key. It is fetching your last {FIRST} days, newest first.{back}",
                  "starting": "Connected with your key.",
                  "refused": "Garmin no longer accepts your key, which happens when it expires. Make a new one and paste it here.",
                  "collecting": "Connected with your key. New data is looked for every 10 minutes."}.get(
        now.get("state", ""), f"Connected with your key, but the last try failed. {now.get('said', '')} It tries again by itself.")


def step(today: date, garmin: Garmin) -> float:
    """One round. How many seconds to wait before the next."""
    key = saved()
    now = kept.read().get("garmin_key_now") or {}
    oldest = today - timedelta(days=FIRST)

    def note(**given: Any) -> None:
        if saved() == key:  # not disconnected, or changed, meanwhile
            kept.change(garmin_key_now={**now, "said": "", **given})
    try:
        tag = tags()
        if not now.get("finished"):
            last = date.fromisoformat(now["back_to"]) - timedelta(days=1) if now.get("back_to") else today
            first = max(oldest, last - timedelta(days=CHUNK - 1))
            points = collect(garmin, first, last, tag)
            if saved() != key:
                return 0.0
            store(garmin, points, tag)
            done = first <= oldest
            note(back_to=first.isoformat(), finished=done, state="collecting" if done else "history")
            return float(EVERY) if done else 0.0
        revise = now.get("revised") != today.isoformat()
        points = collect(garmin, today - timedelta(days=REVISED if revise else AGAIN), today, tag)
        if saved() == key:
            store(garmin, points, tag)
            note(state="collecting", revised=today.isoformat())
    except CantConnect as e:
        note(state="refused" if e.refused else "failed", said=e.said)
        return e.wait
    except (KeyError, TypeError, ValueError, AttributeError, IndexError) as e:
        log.warning("Garmin sent something unexpected (%s)", type(e).__name__)
        note(state="failed", said="Garmin sent something this version can't read.")
    return float(EVERY)


def watch(stop: threading.Event) -> None:
    tz = ZoneInfo(os.environ.get("HEALTH_METRICS_TZ") or "UTC")
    due, key = 0.0, ""
    while not stop.wait(5):
        if (now := saved()) != key:
            key, due = now, 0.0  # just connected: start right away
        if not key or time.monotonic() < due:
            continue
        try:
            wait = step(datetime.now(tz).date(), client() or Garmin(key))
        except Exception as e:  # noqa: BLE001 - the database may be down; the rest mustn't be
            log.warning("fetching from Garmin failed (%s)", type(e).__name__)
            wait = EVERY
        due = time.monotonic() + wait
