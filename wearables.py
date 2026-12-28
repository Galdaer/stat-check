"""Data from other watches, rings and phones, through Open Wearables, and
keeping up with whichever other device is connected (ultrahuman.py is one).

Open Wearables (openwearables.io, MIT license) is a separate program someone
runs themselves. It signs in to Oura, Whoop, Polar, Apple Health and others and
puts what they send into one form. This reads that form and stores it the way
the Garmin collector does, so everything else works the same.

Two rules keep the numbers honest. HRV comes in two kinds, RMSSD and SDNN,
which can't be compared, so each has its own metric. And while a Garmin watch
is connected here directly, only what it can't measure is taken from Open
Wearables: two watches in one day's average would describe neither.
"""

from __future__ import annotations

import logging
import os
import re
import threading
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, Optional
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import requests

import kept

log = logging.getLogger("stat-check")
HEADER = "X-Open-Wearables-API-Key"
DEVICE = "open-wearables"  # the Device tag on everything written here
OTHERS = {DEVICE, "ultrahuman", "health-connect"}  # what this connects. Any other Device is a Garmin's.
FIRST, CHUNK, AGAIN, REVISED = 90, 10, 2, 14  # days: at first, per request, each time, and once a day
EVERY = 600
MOST_PAGES = 200
STAGES = {"deep": 0, "light": 1, "rem": 2, "awake": 3}  # as Garmin numbers them
# One value a day -> the night it belongs to.
NIGHTLY = {"resting_heart_rate": "restingHeartRate", "heart_rate_variability_rmssd": "avgOvernightHrv", "heart_rate_variability_sdnn": "avgOvernightHrvSdnn",
           "oxygen_saturation": "averageSpO2Value", "respiratory_rate": "averageRespirationValue", "skin_temperature_deviation": "avgSkinTempDeviationC"}
DAILY = {"steps": "totalSteps", "distance_walking_running": "totalDistanceMeters", "active_energy": "activeKilocalories",
         "basal_energy": "bmrKilocalories", "resting_heart_rate": "restingHeartRate"}


# What each brand works out for itself, kept under its own name (api/statcheck/device_scores.py).
# Their sleep scores are in SleepSummary with everyone's.
SCORES = {"oura": ("readiness", "activity"), "whoop": ("recovery", "strain")}
WHOLE = {"totalSteps", "restingHeartRate"}


class CantConnect(Exception):
    """said is written for the person at the settings page."""

    def __init__(self, said: str):
        super().__init__(said)
        self.said = said


def address(given: str) -> str:
    """Where Open Wearables answers. Home addresses are fine: that's where it usually is."""
    given = given.strip().rstrip("/")
    try:
        u = urlsplit(given)
        ok = u.scheme in ("http", "https") and u.hostname and not u.username and not u.query and not u.fragment and (u.port is None or u.port)
    except ValueError:
        ok = False
    if not ok or len(given) > 300 or re.search(r"[\s\x00-\x1f\\]", given):
        raise CantConnect("That isn't a full address. It looks like http://192.168.1.20:8000.")
    return given


class Source:
    """What Open Wearables says about one person."""

    def __init__(self, to: str, key: str, person: str = "", get: Callable = requests.get):
        self.to, self.key, self.person, self._get = to, key, person, get

    def _ask(self, path: str, asked: Any = None) -> Any:
        try:  # no redirects: the key goes to the address that was typed, nowhere else
            r = self._get(self.to + "/api/v1" + path, params=asked, headers={HEADER: self.key}, timeout=60, allow_redirects=False)
        except requests.RequestException as e:
            log.warning("Open Wearables didn't answer (%s)", type(e).__name__)
            raise CantConnect("Nothing answered at that address.") from None
        if r.status_code in (401, 403):
            raise CantConnect("Open Wearables didn't accept that key. Make one under Settings, Credentials there.")
        try:
            if r.status_code == 200:
                return r.json()
        except ValueError:
            pass
        log.warning("Open Wearables answered %s to %s", r.status_code, path.replace(self.person, "…") if self.person else path)
        raise CantConnect(f"Something answered there, but not the way Open Wearables does ({r.status_code}).")

    def people(self) -> list[dict]:
        got = self._ask("/users", {"limit": 100})
        found = got.get("items") if isinstance(got, dict) else got
        if not isinstance(found, list):
            raise CantConnect("Something answered there, but not the way Open Wearables does.")
        return [{"id": str(p["id"]), "name": " ".join(x for x in (p.get("first_name"), p.get("last_name")) if x) or p.get("email") or str(p["id"])}
                for p in found if re.fullmatch(r"[0-9a-fA-F-]{36}", str(p.get("id")))]

    def all(self, what: str, **asked: Any) -> Iterator[dict]:
        for _ in range(MOST_PAGES):
            got = self._ask(f"/users/{self.person}/{what}", {**asked, "limit": 1000})
            yield from got.get("data") or []
            after = got.get("pagination") or {}
            if not after.get("has_more") or not after.get("next_cursor"):
                return
            asked["cursor"] = after["next_cursor"]

    def scores(self, **asked: Any) -> list[dict]:
        """Every brand's own scores. This list goes by a count, not a cursor."""
        out: list[dict] = []
        for _ in range(MOST_PAGES):
            got = self._ask(f"/users/{self.person}/health-scores", {**asked, "limit": 1000, "offset": len(out)})
            out += got.get("data") or []
            if not got.get("data") or not (got.get("pagination") or {}).get("has_more"):
                break
        return out


# from their form to ours ---------------------------------------------------------

def _time(given: str) -> datetime:
    return datetime.fromisoformat(given.replace("Z", "+00:00")).replace(microsecond=0)


def _ns(t: datetime) -> int:
    return int(t.timestamp()) * 10**9


def _day(point: dict) -> date:
    """The day a daily value is for, by the clock where it was measured."""
    at, offset = _time(point["timestamp"]), point.get("zone_offset")
    if offset and (m := re.fullmatch(r"([+-])(\d\d):?(\d\d)", offset)):
        at = at.astimezone(timezone(timedelta(hours=int(m[2]), minutes=int(m[3])) * (-1 if m[1] == "-" else 1)))
    return at.date()


def _named(names: dict[str, str], got: dict[str, dict]) -> dict[str, Any]:
    """Under our names. Whole numbers where Garmin has them, so one column can hold both."""
    return {ours: round(got[theirs]["value"]) if ours in WHOLE else float(got[theirs]["value"]) for theirs, ours in names.items() if theirs in got}


def _score_day(s: dict, tz: ZoneInfo, nights: Optional[dict[date, dict]] = None) -> date:
    """The day a score is for. Oura gives some as midnight UTC of their day, which is
    the evening before in America. Whoop's for sleep has the time the sleep began."""
    at = _time(s["recorded_at"])
    if s.get("provider") == "whoop" and s.get("category") == "sleep" and nights is not None:
        return next((day for day, n in nights.items() if _time(n["start_time"]) <= at < _time(n["end_time"])), date.min)
    if s.get("provider") != "whoop" and at.astimezone(timezone.utc).time() == datetime.min.time():
        return at.astimezone(timezone.utc).date()
    return _day({"timestamp": s["recorded_at"], "zone_offset": s["zone_offset"]}) if s.get("zone_offset") else at.astimezone(tz).date()


Points = dict[str, list[tuple[int, dict, dict]]]


def collect(source: Source, first: date, last: date, tz: ZoneInfo, garmin: bool = False, taken: frozenset[date] = frozenset(),
            now: Optional[datetime] = None) -> Points:
    """Everything from first to last, both included, as measurement -> points.
    With a Garmin watch connected here, or on days another watch has already
    filled (taken), only what is measured apart from the watch, and the brand's own scores."""
    now = now or datetime.now(timezone.utc)
    tag = {"Device": DEVICE}
    out: Points = {}
    span = {"start_time": first.isoformat(), "end_time": last.isoformat()}
    raw = list(source.all("timeseries", types=["blood_glucose", "weight", "body_fat_percentage", "blood_pressure_systolic", "blood_pressure_diastolic"],
                          resolution="raw", source_selection="per_range", **span))

    def add(name: str, at: datetime, tags: dict, fields: dict) -> None:
        if at <= now and any(v is not None for v in fields.values()):
            out.setdefault(name, []).append((_ns(at), tags, fields))

    at_once: dict[datetime, dict] = {}
    for p in raw:
        if garmin and (p.get("source") or {}).get("provider") == "garmin":
            continue  # it is here already
        at, value = _time(p["timestamp"]), float(p["value"])
        if p["type"] == "blood_glucose":
            add("Glucose", at, {**tag, "Source": "sensor"}, {"mg_dl": value})
        elif p["type"] in ("weight", "body_fat_percentage"):
            add("BodyComposition", at, {**tag, "Frequency": "Intraday", "SourceType": DEVICE},
                {"weight": value * 1000} if p["type"] == "weight" else {"bodyFat": value})
        else:
            at_once.setdefault(at, {})[p["type"]] = value
    pairs = {at: v for at, v in at_once.items() if len(v) == 2}
    if pairs:
        # A cuff sends the pulse as a heart rate at the same moment. Without one the reading is left out:
        # the sitting and standing comparison needs it.
        pulse = {_time(p["timestamp"]): float(p["value"])
                 for at in pairs for p in source.all("timeseries", types=["heart_rate"], resolution="raw", source_selection="per_range",
                                                     start_time=(at - timedelta(minutes=2)).isoformat(), end_time=(at + timedelta(minutes=2)).isoformat())}
        for at, v in pairs.items():
            near = min(pulse, key=lambda t: abs(t - at), default=None)
            if near is not None and abs(near - at) <= timedelta(minutes=2):
                add("HeartVitalsManual", at, {"posture": "sitting"},
                    {"systolic": v["blood_pressure_systolic"], "diastolic": v["blood_pressure_diastolic"], "pulse": pulse[near]})
    # A night starts on one day and ends on the next, and their days may not be ours. Ask
    # a day wider, and keep the nights that ended on the days asked for.
    wider = {"start_date": (first - timedelta(days=1)).isoformat(), "end_date": (last + timedelta(days=1)).isoformat()}
    given = source.scores(**wider)
    for s in given:
        brand, kind = s.get("provider"), s.get("category")
        # Whoop also scores each workout. Those are tied to it; the day's own isn't.
        if kind not in SCORES.get(brand, ()) or s.get("value") is None or kind == "strain" and s.get("event_record_id"):
            continue
        day = _score_day(s, tz)
        if first <= day <= last:
            add("DeviceScores", datetime.combine(day, datetime.min.time(), timezone.utc), {**tag, "Brand": brand, "Score": kind}, {"value": float(s["value"])})
    if garmin:
        return out

    by_day: dict[date, dict[str, dict]] = {}
    for p in source.all("timeseries", types=sorted({*NIGHTLY, *DAILY, "heart_rate", "vo2_max"}), resolution="1day", source_selection="per_period", **span):
        by_day.setdefault(_day(p), {})[p["type"]] = p
    for day, got in sorted(by_day.items()):
        if day in taken:
            continue
        fields = _named(DAILY, got)
        if stats := (got.get("heart_rate") or {}).get("stats"):
            fields |= {k: round(stats[v]) for k, v in (("minHeartRate", "min"), ("maxHeartRate", "max")) if stats.get(v) is not None}
        add("DailyStats", datetime.combine(day, datetime.min.time(), tz), tag, fields)
        if "vo2_max" in got:
            add("VO2_Max", datetime.combine(day, datetime.min.time(), timezone.utc), tag, {"VO2_max_value": float(got["vo2_max"]["value"])})

    for p in source.all("timeseries", types=["steps"], resolution="15min", source_selection="per_period", **span):
        at = _time(p["timestamp"])
        if at.astimezone(tz).date() not in taken:
            add("StepsIntraday", at, tag, {"StepsCount": int(p["value"])})

    nights: dict[date, dict] = {}
    for n in source.all("events/sleep", **wider, include="stages", is_nap=False, source_selection="per_session"):
        day = _time(n["end_time"]).astimezone(tz).date()
        if day not in nights or (n.get("sleep_duration_seconds") or 0) > (nights[day].get("sleep_duration_seconds") or 0):
            nights[day] = n
    slept: dict[date, int] = {}
    for s in given:
        day = _score_day(s, tz, nights)
        # The device's own score, or the one Open Wearables' add-on works out ("internal").
        if s.get("category", "sleep") == "sleep" and s.get("value") is not None and (day not in slept or s.get("provider") != "internal"):
            slept[day] = round(s["value"])
    for day, n in nights.items():
        end, stages = _time(n["end_time"]), n.get("stages") or {}
        if end > now or day in taken or not first <= day <= last:
            continue
        seconds = {ours: stages[f"{k}_minutes"] * 60 for k, ours in
                   (("deep", "deepSleepSeconds"), ("light", "lightSleepSeconds"), ("rem", "remSleepSeconds"), ("awake", "awakeSleepSeconds")) if stages.get(f"{k}_minutes") is not None}
        got = by_day.get(day, {})
        add("SleepSummary", end, tag, {"sleepTimeSeconds": n.get("sleep_duration_seconds"), **seconds, "sleepScore": slept.get(day),
                                       **_named(NIGHTLY, got)})
        parts = [(p, STAGES[p["stage"]]) for p in n.get("sleep_stage_intervals") or [] if p["stage"] in STAGES]
        for p, level in parts:
            a, b = _time(p["start_time"]), _time(p["end_time"])
            add("SleepIntraday", a, tag, {"SleepStageLevel": float(level), "SleepStageSeconds": int((b - a).total_seconds())})
        if parts:  # the end of the last one, as the Garmin collector marks it
            add("SleepIntraday", _time(parts[-1][0]["end_time"]), tag, {"SleepStageLevel": float(parts[-1][1])})
    return out


def store(points: Points, tz: ZoneInfo, device: str = DEVICE) -> int:
    import db

    for end_ns, _, _ in points.get("SleepSummary", []):
        # A night sent before it was over is sent again, longer. Its first end must go, or the day has two.
        morning = datetime.combine(datetime.fromtimestamp(end_ns // 10**9, tz).date(), datetime.min.time(), tz)
        for old in db.select_rows("SleepSummary", ["sleepTimeSeconds"], tags={"Device": device}, start_ns=_ns(morning), end_ns=_ns(morning + timedelta(days=1)) - 1):
            if old["time_ns"] // 10**9 != end_ns // 10**9:
                db.delete_point("SleepSummary", old["time_ns"], {"Device": device})
    for name, rows in points.items():
        for i in range(0, len(rows), 2000):
            db.write_points(name, rows[i:i + 2000])
    return sum(map(len, points.values()))


# connecting, and keeping up ------------------------------------------------------

def garmin_here() -> bool:
    """Signed in on this server, or another program is collecting into the same database."""
    import db

    if kept.read().get("garmin_key"):
        return True
    folder = os.environ.get("GARMIN_FOLDER")
    if folder and (Path(folder) / "signed-in").exists():
        return True
    return any(x["Device"] not in OTHERS for x in db.select_rows("DailyStats", ["Device", "restingHeartRate"], since=timedelta(days=2)))


def taken(tz: ZoneInfo, device: str = DEVICE) -> frozenset[date]:
    """Days another watch has filled, such as a Garmin worn before."""
    import db

    rows = db.select_rows("DailyStats", ["Device", "restingHeartRate"], since=timedelta(days=FIRST + 2))
    return frozenset(datetime.fromtimestamp(x["time_ns"] / 1e9, tz).date() for x in rows if x["Device"] != device)


def saved() -> dict:
    now = kept.read().get("wearables")
    return now if isinstance(now, dict) and now.get("person") else {}


def connect(to: str, key: str, person: str) -> None:
    kept.change(wearables={"to": to, "key": key, "person": person}, wearables_now={"state": "history"})


def connect_ring(key: str) -> None:
    """An Ultrahuman ring, in place of Open Wearables: one other device at a time."""
    import ultrahuman

    key = "".join(key.split())
    if not key or len(key) > 4000 or not key.isascii() or not key.isprintable():
        raise CantConnect("That isn't a key. Copy the whole key from Ultrahuman.")
    ultrahuman.Ring(key).day(datetime.now(timezone.utc).date())
    kept.change(wearables={"brand": "ultrahuman", "key": key, "person": "me"}, wearables_now={"state": "history"})


def forget() -> None:
    kept.change(wearables=None, wearables_now=None)


def status() -> tuple[bool, str]:
    now = kept.read().get("wearables_now") or {}
    if not saved():
        return False, "Not connected."
    if saved().get("brand") == "phone":
        return True, f"Your phone's health data is connected, from the app. Last sent: {now.get('sent') or 'not yet'}."
    back = f" It has got back to {now['back_to']}." if now.get("back_to") else ""
    return True, {"history": f"Connected. It is fetching your last {FIRST} days, newest first.{back}",
                  "collecting": "Connected. New data is looked for every 10 minutes."}.get(
        now.get("state", ""), f"Connected, but the last try failed. {now.get('said', '')} It tries again every 10 minutes.")


def step(today: date, tz: ZoneInfo, source: Any = None) -> bool:
    """One round. True while there is more history to fetch."""
    who = saved()
    if not who or who.get("brand") == "phone":  # the phone sends its own (phone_health.py)
        return False
    if who.get("brand") == "ultrahuman":
        import ultrahuman

        source, gather, device = source or ultrahuman.Ring(who["key"]), ultrahuman.collect, ultrahuman.DEVICE
    else:
        source, gather, device = source or Source(who["to"], who["key"], who["person"]), collect, DEVICE
    now = kept.read().get("wearables_now") or {}
    oldest = today - timedelta(days=FIRST)

    def note(**given: Any) -> None:
        if saved() == who:  # not disconnected, or changed, meanwhile
            kept.change(wearables_now={**now, "said": "", **given})
    try:
        if not now.get("finished"):
            last = date.fromisoformat(now["back_to"]) - timedelta(days=1) if now.get("back_to") else today + timedelta(days=1)
            first = max(oldest, last - timedelta(days=CHUNK - 1))
            points = gather(source, first, last, tz, garmin_here(), taken(tz, device))
            if saved() != who:
                return False
            store(points, tz, device)
            done = first <= oldest
            note(back_to=first.isoformat(), finished=done, state="collecting" if done else "history")
            return not done
        revise = now.get("revised") != today.isoformat()
        points = gather(source, today - timedelta(days=REVISED if revise else AGAIN), today + timedelta(days=1), tz, garmin_here(), taken(tz, device))
        if saved() == who:
            store(points, tz, device)
            note(state="collecting", revised=today.isoformat())
    except CantConnect as e:
        note(state="failed", said=e.said)
    except (KeyError, TypeError, ValueError, AttributeError) as e:
        log.warning("%s sent something unexpected (%s)", device, type(e).__name__)
        note(state="failed", said="It sent something this version can't read.")
    return False


def watch(stop: threading.Event) -> None:
    tz = ZoneInfo(os.environ.get("HEALTH_METRICS_TZ") or "UTC")
    looked, who = 0.0, {}
    while not stop.wait(5):
        if (now := saved()) != who:
            who, looked = now, 0.0  # just connected: start right away
        if not who or (looked and time.monotonic() - looked < EVERY):
            continue
        try:
            more = step(datetime.now(tz).date(), tz)
        except Exception as e:  # noqa: BLE001 - the database may be down; the rest mustn't be
            log.warning("fetching from the other watch or ring failed (%s)", type(e).__name__)
            more = False
        looked = 0.0 if more else time.monotonic()
