"""What the app should tell them about, for it to show as phone notifications.

The phone asks for the kinds that are turned on and remembers which it has
told. Each has an id that stays the same for as long as it's the same news, so
nothing is told twice. Nothing here is a diagnosis: it compares someone with
their own usual, and only ever in the direction worth a look.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Callable, Optional

import alerts
import health_app_core as core

KINDS = ("strap", "illness", "unusual", "pressure", "quiet", "reading", "ready", "thaw")
HIDDEN_WITH = {"reading": "strap", "thaw": "food"}  # the page that turns each off in Settings, where its name differs
FRESH = 1  # days old a reading may be: last night's can arrive the day after
MIN_POINTS = 10  # with fewer, the usual spread is itself a guess
QUIET_DAYS, QUIET_LOOK = 3, 30
CAN_DO_THIS = "Poor sleep, alcohol, stress, illness or a hard day can do this."
# metric -> the direction that's worth a word, what to call it, and its unit
UNUSUAL = {"restingHeartRate": (1, "resting heart rate", "beats a minute"), "avgOvernightHrv": (-1, "overnight HRV", "ms"),
           "avgOvernightHrvSdnn": (-1, "overnight HRV", "ms"), "sleepScore": (-1, "sleep score", ""),
           "sleepTimeSeconds": (-1, "time asleep", "")}


def _day(d: str, today: date) -> str:
    ago = (today - date.fromisoformat(d)).days
    return {0: "today", 1: "yesterday"}.get(ago) or f"{date.fromisoformat(d):%A, %B} {date.fromisoformat(d).day}"


def _amount(metric: str, v: float) -> str:
    if metric == "sleepTimeSeconds":
        minutes = round(v / 60)
        return f"{minutes // 60} h {minutes % 60} min"
    unit = UNUSUAL[metric][2]
    return f"{v:.0f}{' ' + unit if unit else ''}"


def _this_morning(stat: Callable, now: datetime) -> Optional[dict]:
    got = stat("GET", "/health-morning-hrv", {"days": 7}, None)["readings"]
    return next((r for r in got if r["date"] == now.date().isoformat()), None)


def reading(stat: Callable, now: datetime) -> list[dict]:
    """This morning's recording is in, and it counts. strap() tells the other kind."""
    r = _this_morning(stat, now)
    if not r or r.get("skipped_reason") or r.get("rmssd_ms") is None:
        return []
    return [{"id": f"reading:{r['start_local']}", "title": "Chest strap reading", "text": f"It counts. HRV {r['rmssd_ms']:.0f} ms, heart rate "
             f"{r['mean_hr']:.0f}, and {r['pct_beats_corrected']:.1f}% of beats misread."}]


READY = {"well_recovered": "You look well recovered.", "typical": "A typical day for you.",
         "possible_incomplete_recovery": "You may not be fully recovered."}


def ready(stat: Callable, now: datetime) -> list[dict]:
    """Today's readiness can be worked out. Told once, though a strap reading may still move it."""
    got = stat("GET", "/health-readiness", {}, None)
    if got["is_stale"] or got["date"] != now.date().isoformat():
        return []
    return [{"id": f"ready:{got['date']}", "title": "Your readiness is in", "text": READY[got["interpretation"]]}]


def thaw(food: Callable, now: datetime) -> list[dict]:
    """What to move from the freezer to the fridge."""
    return [{"id": f"thaw:{i['entry_id']}:{i['on']}", "title": f"Thaw the {i['food'][:1].lower()}{i['food'][1:]}", "text": i["text"]}
            for i in food("GET", "/api/thaw", None, None)["items"]]


def strap(stat: Callable, now: datetime) -> list[dict]:
    """A recording that didn't count, in the morning it was made."""
    if now.hour not in alerts.STRAP_TOLD:
        return []
    today = _this_morning(stat, now)
    said = alerts.strap_message(today, {}, now.hour)
    return [{"id": f"strap:{today['start_local']}", "title": "Chest strap reading", "text": said}] if said else []


def illness(stat: Callable, now: datetime) -> list[dict]:
    got = stat("GET", "/health-baseline-deviation", {}, None)
    if not got["recent_dates"] or date.fromisoformat(got["recent_dates"][-1]) < now.date() - timedelta(days=FRESH):
        return []
    said = []
    if got["flagged"]:
        said.append(("heart", "Your resting heart rate has been well above your usual for 2 days."))
    if got["respiration_flagged"]:
        said.append(("breath", f"You breathed up to {got['respiration_rise']:g} times a minute faster than usual."))
    # One id for as long as it lasts, however many days that is.
    return [{"id": f"illness:{k}", "title": "Signs of illness", "text": f"{t} Getting sick can do this. So can alcohol, hard training, "
             "stress or a poor night."} for k, t in said]


def unusual(stat: Callable, now: datetime) -> list[dict]:
    """Yesterday's or today's reading, far outside the last 30 days (Iglewicz and
    Hoaglin's test), in the direction that's worth a look. Good news isn't told."""
    today, out = now.date(), []
    for metric in (core.METRICS["rhr"], core.name_of(stat, "hrv"), core.name_of(stat, "sleep")):
        try:
            got = stat("GET", "/health-outliers", {"metric": metric, "days": 30}, None)
        except core.Upstream as e:
            if e.status in (404, 422):  # none of it, or too little: the others can still say something
                continue
            raise
        way, name, _ = UNUSUAL[metric]
        for o in got["outliers"]:
            if (got["point_count"] >= MIN_POINTS and way * (o["value"] - got["median"]) > 0
                    and today - timedelta(days=FRESH) <= date.fromisoformat(o["date"]) <= today):
                out.append({"id": f"unusual:{metric}:{o['date']}", "title": f"Unusual {name}",
                            "text": f"Your {name} {_day(o['date'], today)} was {_amount(metric, o['value'])}. Your usual is about "
                                    f"{_amount(metric, got['median'])}. {CAN_DO_THIS}"})
    return out


def pressure(stat: Callable, now: datetime) -> list[dict]:
    """The latest reading of each posture, when it's in the stage 2 range or
    above. `at` lets the phone leave out one that was typed in on it."""
    latest: dict[str, dict] = {}
    for r in stat("GET", "/heart-vitals-history", {"days": 2}, None)["readings"]:
        if r["posture"] not in latest or r["timestamp"] > latest[r["posture"]]["timestamp"]:
            latest[r["posture"]] = r
    out = []
    for posture, r in latest.items():
        said = {"Severe Hypertension": "That is very high. With chest pain, shortness of breath, back pain, numbness, weakness, a change in "
                "vision or trouble speaking, call 911 now. No symptoms? Wait at least one minute and measure again. If it is still that "
                "high, contact your doctor as soon as possible.",
                "Stage 2 Hypertension": "That's in the stage 2 range. One high reading isn't a diagnosis. Sit quietly for 5 minutes, "
                "then measure again."}.get(r["single_reading_category"])
        if said:
            out.append({"id": f"pressure:{posture}:{r['timestamp']}", "title": "High blood pressure reading", "at": r["timestamp"],
                        "text": f"{posture.capitalize()}, {r['systolic']:.0f}/{r['diastolic']:.0f}. {said}"})
    return out


def quiet(stat: Callable, now: datetime) -> list[dict]:
    """Nothing from their watch for days. Someone who never had one isn't told."""
    newest: Optional[str] = None
    for metric in ("totalSteps", "restingHeartRate", "sleepTimeSeconds"):
        try:
            points = core.points_of(stat, metric, QUIET_LOOK)
        except core.Upstream as e:
            if e.status == 404:
                continue
            raise  # not answering isn't the same as no data
        newest = max([p["date"] for p in points] + ([newest] if newest else []), default=None)
    if newest is None or (now.date() - date.fromisoformat(newest)).days < QUIET_DAYS:
        return []
    return [{"id": f"quiet:{newest}", "title": "No new watch data", "text": f"The last day with any was {_day(newest, now.date())}. "
             "Check that your watch is charged and syncing, then open the app."}]


def notices(stat: Callable, food: Callable, now: datetime, kinds: list[str]) -> dict:
    """`unread` names the kinds that couldn't be checked, so the phone doesn't
    take their silence for good news and tell the same thing again later."""
    asked = [k for k in KINDS if k in kinds]
    if asked:
        theirs = core.block(lambda: food("GET", "/api/settings", None, None))
        asked = [k for k in asked if HIDDEN_WITH.get(k, k) not in theirs.get("pages_off", [])]  # hidden in Settings, so it stays quiet too
    got = core.together(**{k: (lambda look=globals()[k], ask=food if k == "thaw" else stat: look(ask, now)) for k in asked}) if asked else {}
    said = [{"kind": k, **a} for k in asked if isinstance(got[k], list) for a in got[k]]
    if any(a["id"] == "illness:heart" for a in said):  # already about their heart rate
        said = [a for a in said if not a["id"].startswith("unusual:restingHeartRate:")]
    return {"today": now.date().isoformat(), "alerts": said,
            "unread": [k for k in asked if isinstance(got[k], dict) and got[k]["error"] != "no_data"]}
