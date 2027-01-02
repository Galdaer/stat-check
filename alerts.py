"""Messages to the owner's phone, sent only where they chose on the settings
page: an ntfy topic, or a webhook such as Home Assistant's. Off until then.

Two things are worth one: a chest strap reading that didn't count, while there
is time for another, and Stat Check starting again and again.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from typing import Optional
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import kept

log = logging.getLogger("stat-check")
KINDS = {"strap": "A chest strap reading that didn't count", "restarts": "Stat Check keeps starting again"}
WITHIN, TOO_MANY = 6 * 3600, 3
STRAP_HOURS = range(4, 12)  # when a recording counts as a morning one, in beats.py
STRAP_TOLD = range(STRAP_HOURS.start, STRAP_HOURS.stop + 2)  # one from just before noon still takes a while to arrive
STRAP_EVERY = 600


class CantSend(Exception):
    pass


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_):
        return None  # a message goes to the address that was typed, nowhere else


_open = urllib.request.build_opener(_NoRedirects).open


def address(given: str) -> str:
    """An address a message can go to. Home addresses are fine: that's where most are."""
    given = given.strip()
    try:
        u = urlsplit(given)
        ok = u.scheme in ("http", "https") and u.hostname and not u.username and u.path.strip("/") and (u.port is None or u.port)
    except ValueError:
        ok = False
    if not ok or len(given) > 500 or re.search(r"[\s\x00-\x1f]", given):
        raise CantSend("That isn't a full address. It starts with https:// and has something after the name.")
    return given


def send(to: dict, title: str, message: str) -> None:
    if to.get("how") == "ntfy":
        body, headers = message.encode(), {"Title": title, "Content-Type": "text/plain; charset=utf-8"}
    else:
        body, headers = json.dumps({"title": title, "message": message}).encode(), {"Content-Type": "application/json"}
    try:
        with _open(urllib.request.Request(to["to"], body, headers, method="POST"), timeout=8) as r:
            r.read(1000)
    except urllib.error.HTTPError as e:
        raise CantSend(f"It answered with an error ({e.code}).") from None
    except (OSError, ValueError, KeyError) as e:
        log.warning("an alert didn't go out: %s", type(e).__name__)  # never the address: whoever has it can send too
        raise CantSend("Nothing answered at that address.") from None


def wanted(kind: str) -> Optional[dict]:
    to = kept.read().get("alerts")
    return to if isinstance(to, dict) and to.get("to") and kind in (to.get("kinds") or []) else None


def _keep(**given) -> None:
    try:
        kept.change(**given)
    except OSError:
        pass  # without a data volume there is nothing to count with


# starting again and again ---------------------------------------------------------

def starting(clock=time.time) -> None:
    """At each start, before the parts, because a part that broke can't send it.
    Says so once, then not again until six hours pass without a stop."""
    was, now = kept.read(), clock()
    stops = [s for s in was.get("stops") or [] if 0 <= now - s[0] < WITHIN]
    told = bool(was.get("stops_told")) and bool(stops)
    if was.get("running"):  # it never got to say it was stopping
        stops.append([now, ""])
    if len(stops) >= TOO_MANY and not told and (to := wanted("restarts")):
        part = next((p for _, p in reversed(stops) if p), "")
        try:
            send(to, "Stat Check keeps starting again", f"It stopped {len(stops)} times in the last 6 hours. "
                 + (f"The part that stopped was {part}. " if part else "") + "Its log on the server says more.")
            told = True
        except CantSend:
            pass  # tried again at the next start
    _keep(stops=stops[-20:], stops_told=told, running=True)


def stopping(part: str = "", clock=time.time) -> None:
    """With the part that failed, or without one when it was asked to stop."""
    _keep(running=False, **({"stops": [*(kept.read().get("stops") or []), [clock(), part]]} if part else {}))


# a chest strap reading that didn't count ----------------------------------------

def strap_message(today: Optional[dict], told: dict, hour: int) -> Optional[str]:
    """What to say about this morning's recording, or None. A good one is only
    worth a word after one that was rejected."""
    if today is None or told.get("start") == today["start_local"]:
        return None
    reason = today.get("skipped_reason")
    if not reason:
        return "Your retake is good, so today's reading counts." if told.get("date") == today["date"] and told.get("bad") else None
    limit = re.search(r"misread \(> ([\d.]+)%", reason)
    why = (f"{today.get('pct_beats_corrected') or 0:.0f}% of the beats were misread, and the limit is {float(limit[1]):g}%. Wet the strap, tighten it a "
           "little and sit still" if limit else "It was too short. Record for 4 to 5 minutes")
    return f"This morning's reading didn't count. {why}, then try again{' before noon.' if hour < STRAP_HOURS.stop else ' tomorrow morning.'}"


def check_strap(port: int, now: Optional[datetime] = None) -> None:
    to = wanted("strap")
    now = now or datetime.now(ZoneInfo(os.environ.get("HEALTH_METRICS_TZ") or "UTC"))
    if not to or now.hour not in STRAP_TOLD:
        return
    ask = urllib.request.Request(f"http://127.0.0.1:{port}/health-morning-hrv?days=7", headers={"X-API-Key": os.environ.get("HEALTH_API_KEY", "")})
    try:
        with urllib.request.urlopen(ask, timeout=60) as r:
            readings = json.load(r)["readings"]
    except (OSError, ValueError, KeyError):
        return  # no recordings yet, or not up yet
    today = next((x for x in readings if x["date"] == now.date().isoformat()), None)
    if message := strap_message(today, kept.read().get("strap_told") or {}, now.hour):
        try:
            send(to, "Chest strap reading", message)
        except CantSend:
            return
        _keep(strap_told={"date": today["date"], "start": today["start_local"], "bad": bool(today.get("skipped_reason"))})


def watch(stop: threading.Event, port: int) -> None:
    while not stop.wait(STRAP_EVERY):
        try:
            check_strap(port)
        except Exception:  # noqa: BLE001 - an alert mustn't take the rest down
            log.exception("checking for a rejected reading failed")
