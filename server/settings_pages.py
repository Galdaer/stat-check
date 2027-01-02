"""Settings in a browser: the rest of setup, and the same pages afterwards.

They change what an app's own Settings change, through the food service, and
the few things that belong to the server. Only with the built-in login. A
browser stays signed in for an hour. Everything is plain forms: no scripts run
here, no key is ever shown, and each form carries a mark only this sign-in has,
so another site can't send one.
"""

from __future__ import annotations

import hashlib
import hmac
import html
import logging
import os
import re
import secrets
import tempfile
import threading
import time
from datetime import datetime
from typing import Any, Callable, Optional
from zoneinfo import ZoneInfo, available_timezones

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response, StreamingResponse
from starlette.concurrency import run_in_threadpool

import alerts
import brand_steps
import garmin_key
import ultrahuman
import wearables
import backup
import kept
from accounts import Throttle, Unavailable
from garmin_link import CantSignIn, GarminLink
from health_app_core import Upstream
from sign_in import SignIn, _form, _page, _wrong

log = logging.getLogger("stat-check-app")
COOKIE = "stat_check_settings"
STEPS = ("about", "diet", "pages", "watch", "keys", "server")
NAMES = {"about": "About you", "diet": "What you eat", "pages": "Pages in the app", "watch": "Your watch", "wearables": "Other watches and rings", "keys": "Connections",
         "server": "This server", "alerts": "Alerts", "devices": "Signed-in devices", "data": "Your data", "delete": "Delete everything"}
PAGES = {"quests": "Castle and quests", "food": "Food", "water": "Water", "supplements": "Supplements", "weight": "Weight goal", "weigh_in": "Typing in your weight",
         "pressure": "Blood pressure", "strap": "Chest strap", "illness": "Signs of illness", "butler": "Notes to Claude"}
LEVELS = (("off", "Off"), ("prefer", "Prefer not"), ("strict", "Strict"))
MOST, FIELDS = 20_000, 60
MOST_FILE = 2 * 2**30


def esc(x: Any) -> str:
    return html.escape("" if x is None else str(x), quote=True)


def text(name: str, label: str, value: Any = "", more: str = "", hint: str = "") -> str:
    return (f"<label for={name}>{esc(label)}</label><input id={name} name={name} value=\"{esc(value)}\" {more}>"
            + (f"<small>{esc(hint)}</small>" if hint else ""))


def choice(name: str, label: str, options, now: Any) -> str:
    inside = "".join(f'<option value="{esc(v)}"{" selected" if v == ("" if now is None else now) else ""}>{esc(t)}</option>' for v, t in options)
    return f"<label for={name}>{esc(label)}</label><select id={name} name={name}>{inside}</select>"


def tick(name: str, label: str, on: bool) -> str:
    return f'<label class=tick><input type=checkbox name={name} value=yes{" checked" if on else ""}> {esc(label)}</label>'


def _first(request: Request) -> bool:
    """Whether this is the first time through, also after a page was refused."""
    return bool(request.query_params.get("first") or getattr(request.state, "first", ""))


def number(given: str, what: str) -> Optional[float]:
    if not given.strip():
        return None
    try:
        got = float(given)
    except ValueError:
        got = float("nan")
    if not abs(got) < 1e6:
        raise Upstream(422, f"{what} should be a number.")
    return got


def _today() -> str:
    return datetime.now(ZoneInfo(os.environ.get("HEALTH_METRICS_TZ") or "UTC")).date().isoformat()


def zones() -> list[str]:
    return ["UTC"] + sorted(z for z in available_timezones() if "/" in z and not z.startswith(("Etc/", "posix/", "right/", "SystemV/")))


class SettingsPages:
    PATHS = {"/settings", "/settings/sign-in", "/settings/sign-out", "/settings/keys/stores", "/settings/demo", "/settings/start", "/settings/done", "/settings/data/restore",
             *(f"/settings/{p}" for p in NAMES)}

    def __init__(self, login: SignIn, food: Callable, garmin: Optional[GarminLink] = None):
        self.login, self.accounts, self.food, self.garmin = login, login.accounts, food, garmin
        self.garmin_tries = Throttle(each=5, overall=5)  # Garmin locks accounts that are tried too often
        self._waiting: dict[str, tuple] = {}  # sign-ins that need Garmin's code: ticket -> (account, sign-in, until)
        self._lock, self._busy = threading.Lock(), threading.Lock()
        login.after_setup = lambda account, https: self._signed_in(account, "/settings/start", https)
        self.router = APIRouter()
        for path, method, fn in (
                ("/settings", "GET", self.menu), ("/settings/sign-in", "POST", self.sign_in), ("/settings/sign-out", "POST", self.sign_out),
                ("/settings/start", "GET", self.start), ("/settings/done", "GET", self.done), ("/settings/demo", "POST", self.demo),
                ("/settings/keys/stores", "POST", self.stores), ("/settings/data/restore", "POST", self.restore),
                *((f"/settings/{p}", "GET", self.show) for p in NAMES), *((f"/settings/{p}", "POST", self.save) for p in NAMES)):
            self.router.add_api_route(path, fn, methods=[method], include_in_schema=False, response_model=None)

    # who is asking ------------------------------------------------------------
    def _who(self, request: Request) -> Optional[tuple[str, int, int]]:
        token = request.cookies.get(COOKIE, "")
        return self.accounts.who(token) if token else None

    @staticmethod
    def _mark(request: Request) -> str:
        return hashlib.sha256(b"settings form:" + request.cookies.get(COOKIE, "").encode("utf-8", "surrogatepass")).hexdigest()

    def _signed_in(self, account: int, to: str, https: bool = False) -> Response:
        token = self.accounts.sign_in(account, "Browser, for settings", once=True)["access_token"]
        r = RedirectResponse(to, 303)
        # Path keeps it off the app's own addresses, which don't take it anyway.
        r.set_cookie(COOKIE, token, max_age=3600, path="/settings", httponly=True, samesite="strict", secure=https)
        return r

    def _form_page(self, message: str = "", status: int = 200) -> Response:
        return _page("Sign in", _wrong(message) + """<form method=post action=/settings/sign-in>
<label for=name>Name</label><input id=name name=name required autocomplete=username>
<label for=password>Password</label><input id=password name=password type=password required autocomplete=current-password>
<label for=code>Code from your authenticator app, if you turned that on</label>
<input id=code name=code inputmode=numeric autocomplete=one-time-code maxlength=7><button>Sign in</button></form>""", status)

    async def sign_in(self, request: Request) -> Response:
        f, address = await _form(request), self.login.address(request)
        return await run_in_threadpool(self._sign_in, f, address, request.headers.get("x-forwarded-proto") == "https")

    def _sign_in(self, f: dict, address: str, https: bool) -> Response:
        login = self.login
        if not login.throttle.take(address):
            return self._form_page(login.BUSY, 429)
        try:
            account = self.accounts.check_password(f.get("name", ""), f.get("password", ""))
            if account is None:
                return self._form_page("That name and password don't match.", 403)
            login.throttle.right(address)
            if self.accounts.has_second(account):
                if not f.get("code", "").strip():
                    return self._form_page("This account also needs the code from your authenticator app.", 403)
                if not login.code_throttle.take(address):
                    return self._form_page(login.BUSY, 429)
                if not self.accounts.check_second(account, f["code"]):
                    return self._form_page("That code isn't right, or was used already. Wait for the next one.", 403)
                login.code_throttle.right(address)
            return self._signed_in(account, "/settings", https)
        except Unavailable:
            return self._form_page(login.DOWN, 503)

    async def sign_out(self, request: Request) -> Response:
        f = await _form(request, MOST, FIELDS)

        def out() -> Response:
            who = self._who(request)
            if who and hmac.compare_digest(f.get("mark", "").encode(), self._mark(request).encode()):
                self.accounts.remove_device(who[1], who[2])
            r = RedirectResponse("/settings", 303)
            r.delete_cookie(COOKIE, path="/settings")
            return r
        return await run_in_threadpool(out)

    # the pages ------------------------------------------------------------------
    def _open(self, request: Request, build: Callable[[], Response]) -> Response:
        """A page for someone signed in, or the sign-in page."""
        try:
            if wait := self.login._not_yet():
                return wait
            if self.login.setup_code:
                return RedirectResponse("/setup", 303)
            if self._who(request) is None:
                return self._form_page(status=401)
            return build()
        except Unavailable:
            return _page("Not ready", _wrong(self.login.DOWN), 503)
        except Upstream as e:
            return self._frame(request, "Not ready", _wrong(e.detail) + "<p><a href=/settings>Back</a></p>", 502)

    def _frame(self, request: Request, title: str, body: str, status: int = 200) -> HTMLResponse:
        demo = ""
        if os.environ.get("STAT_CHECK_DEMO"):
            demo = ("<p class=wrong>This is made-up data. Nothing you change here is kept, except the devices and this server's time zone.</p>"
                    f"<form method=post action=/settings/demo>{self._hidden(request)}<button name=do value=stop class=quiet>Stop, and use my own</button></form>")
        return _page(title, demo + body, status)

    def _hidden(self, request: Request) -> str:
        first = "<input type=hidden name=first value=yes>" if _first(request) else ""
        return f"<input type=hidden name=mark value={self._mark(request)}>{first}"

    def menu(self, request: Request) -> Response:
        def build() -> Response:
            said = "<p role=status>Saved.</p>" if request.query_params.get("saved") else ""
            links = "".join(f"<li><a href=/settings/{p}>{esc(n)}</a></li>" for p, n in NAMES.items() if p != "watch" or self.garmin)
            return self._frame(request, "Settings", f"{said}<ul>{links}</ul><form method=post action=/settings/sign-out>{self._hidden(request)}"
                                                    "<button class=quiet>Sign out</button></form>")
        return self._open(request, build)

    def start(self, request: Request) -> Response:
        demo = "" if not self._demo_possible() or os.environ.get("STAT_CHECK_DEMO") else (
            f"<form method=post action=/settings/demo>{self._hidden(request)}<button name=do value=start class=quiet>Look around with made-up data first</button>"
            "<small>It is kept apart from yours, and removed when you stop.</small></form>")
        return self._open(request, lambda: self._frame(request, "Your account is ready", "<p>A few short pages come next. You can skip any of them and "
                                                       "change everything later, here or in the app.</p><p><a class=button href='/settings/about?first=yes'>Set it up</a></p>"
                                                       + ("<p>Moving from another computer? <a href=/settings/data>Put a backup back</a></p>" if self._data_here() else "") + demo))

    def done(self, request: Request) -> Response:
        return self._open(request, lambda: self._frame(request, "You're set up", "<p>Open the app and sign in with your name and password. Its address has to "
                          "start with https: see docs/SECURE_ADDRESS.md.</p><p><a href=/settings>All settings</a></p>"))

    def show(self, request: Request) -> Response:
        page = request.url.path.rsplit("/", 1)[-1]
        return self._open(request, lambda: self._page(request, page))

    def _page(self, request: Request, page: str, message: str = "", status: int = 200) -> Response:
        said = ("<p role=status>Saved.</p>" if request.query_params.get("saved") else
                ("<p role=status>A test was sent. Check your phone.</p>" if page == "alerts" else "<p role=status>Connected. The first data arrives in a minute or two.</p>" if page == "wearables" else "<p role=status>It answered. That connection works.</p>") if request.query_params.get("works") else "")
        body = getattr(self, "_" + page)(request)
        first = _first(request)
        after = (f"<p><a href='{self._after(page)}'>{'Next' if page in ('keys', 'watch') else 'Skip'}</a></p>" if first and page in STEPS
                 else "<p><a href=/settings>All settings</a></p>")
        return self._frame(request, NAMES[page], _wrong(message) + said + body + after, status)

    def _after(self, page: str) -> str:
        steps = [s for s in STEPS if s != "watch" or self.garmin]
        at = steps.index(page) + 1 if page in steps else 0
        return f"/settings/{steps[at]}?first=yes" if at < len(steps) else "/settings/done"

    async def save(self, request: Request) -> Response:
        f, page = await _form(request, MOST, FIELDS), request.url.path.rsplit("/", 1)[-1]
        request.state.first = f.get("first", "")

        def work() -> Response:
            if not hmac.compare_digest(f.get("mark", "").encode(), self._mark(request).encode()):
                return self._frame(request, "That page was old", "<p><a href=/settings>Open settings again</a></p>", 403)
            try:
                who = self._who(request) or ("", 0, 0)
                to = (self._save_devices(f, who[1]) if page == "devices" else self._save_watch(request, f, who[1]) if page == "watch"
                      else self._save_wearables(request, f) if page == "wearables"
                      else self._save_delete(request, f, who) if page == "delete"
                      else getattr(self, "_save_" + page)(f))
            except Upstream as e:
                return self._page(request, page, e.detail, 422)
            if isinstance(to, Response):
                return to
            if to is None:
                to = self._after(page) if f.get("first") and page in STEPS else "/settings?saved=yes"
            return RedirectResponse(to, 303)
        return await run_in_threadpool(self._open, request, work)

    # about you
    def _about(self, request: Request) -> str:
        s = self.food("GET", "/api/settings", None, None)
        metric, tall = s["units"] == "metric", s.get("height_in")
        height = (text("height", "Height in centimeters", round(tall * 2.54) if tall else "", "inputmode=decimal") if metric else
                  text("feet", "Height, feet", int(tall // 12) if tall else "", "inputmode=numeric")
                  + text("inches", "and inches", f"{tall % 12:g}" if tall else "", "inputmode=decimal"))
        return ("<p>Vitamin and mineral targets depend on these. Leave out anything you'd rather not say. Under 18, targets stay off.</p>"
                f"<form method=post action=/settings/about>{self._hidden(request)}"
                + choice("units", "Units", (("us", "Pounds, feet and ounces"), ("metric", "Kilograms, centimeters and milliliters")), s["units"])
                + text("birth_year", "Year you were born", s.get("birth_year"), "inputmode=numeric maxlength=4")
                + choice("sex", "Sex, as the published tables divide it", (("", "Not said"), ("female", "Female"), ("male", "Male")), s.get("sex"))
                + choice("status", "Pregnant or breastfeeding", (("", "No"), ("pregnant", "Pregnant"), ("breastfeeding", "Breastfeeding")), s.get("status"))
                + f"<input type=hidden name=was value={'metric' if metric else 'us'}>" + height + "<button>Save</button></form>")

    def _save_about(self, f: dict) -> None:
        if f.get("was") == "metric":
            cm = number(f.get("height", ""), "Height")
            tall = cm / 2.54 if cm else None
        else:
            feet, inches = number(f.get("feet", ""), "Feet"), number(f.get("inches", ""), "Inches")
            tall = (feet or 0) * 12 + (inches or 0) or None
        born = number(f.get("birth_year", ""), "The year")
        self.food("PUT", "/api/settings", None, {
            "units": "metric" if f.get("units") == "metric" else "us", "sex": f.get("sex") or None, "status": f.get("status") or None,
            "birth_year": int(born) if born else None, "height_in": round(tall, 1) if tall else None})

    # what you eat
    def _diet(self, request: Request) -> str:
        s = self.food("GET", "/api/settings", None, None)
        def one(r: dict) -> str:
            return choice(f"diet_{r['key']}", r["name"], LEVELS, s["diet"].get(r["key"], "off"))
        rules = "".join(one(r) for r in s["diet_rules"])
        for x in self.food("GET", "/api/diet-lists", None, None)["lists"]:
            on = any(f["key"] in s["diet"] for f in x["foods"])
            rules += (f"<details><summary>{esc(x['name'])}{' (on)' if on else ''}</summary>" + "".join(f"<p>{esc(t)}</p>" for t in x["about"])
                      + ("" if on else tick(f"start_{x['key']}", "Turn on with the usual choices", False))
                      + "".join(one(f) for f in x["foods"]) + "</details>")
        return ("<p><b>Strict</b> hides anything not known to fit. <b>Prefer not</b> shows it with a note. Nothing here can promise that a food is "
                f"safe for you: always read the label.</p><form method=post action=/settings/diet>{self._hidden(request)}{rules}"
                + tick("traces_ok", "Hide warnings about cross-contamination", s["traces_ok"])
                + tick("low_sodium", "Put lower-sodium choices first", s["low_sodium"])
                + "<label for=never_eat>Foods you never eat, one on each line</label>"
                  f"<textarea id=never_eat name=never_eat rows=5>{esc(chr(10).join(s['never_eat']))}</textarea><button>Save</button></form>")

    def _save_diet(self, f: dict) -> None:
        diet = {k[5:]: v for k, v in f.items() if k.startswith("diet_") and v in ("strict", "prefer")}
        if any(k.startswith("start_") for k in f):
            for x in self.food("GET", "/api/diet-lists", None, None)["lists"]:
                if f"start_{x['key']}" in f:  # what they chose themselves stays
                    diet = {**{i["key"]: i["start"] for i in x["foods"] if i["start"] != "off"}, **diet}
        self.food("PUT", "/api/settings", None, {
            "diet": diet,
            "traces_ok": "traces_ok" in f, "low_sodium": "low_sodium" in f,
            "never_eat": [line.strip() for line in f.get("never_eat", "").splitlines() if line.strip()][:60]})

    # pages
    def _pages(self, request: Request) -> str:
        off = self.food("GET", "/api/settings", None, None)["pages_off"]
        return ("<p>Turn off what you won't use. What you logged is kept.</p>"
                f"<form method=post action=/settings/pages>{self._hidden(request)}" + "".join(tick(k, n, k not in off) for k, n in PAGES.items())
                + "<button>Save</button></form>")

    def _save_pages(self, f: dict) -> None:
        self.food("PUT", "/api/settings", None, {"pages_off": [k for k in PAGES if k not in f]})

    # the watch
    def _watch(self, request: Request) -> str:
        if not self.garmin:
            return "<p>This install doesn't collect from a watch itself.</p>"
        if os.environ.get("STAT_CHECK_DEMO"):
            return "<p>Stop the made-up data first, then connect your watch.</p>"
        keyed, said = garmin_key.status()
        on = keyed
        if not keyed:
            on, said = self.garmin.status()
        form = f"<form method=post action=/settings/watch>{self._hidden(request)}"
        off = f"{form}<button name=do value=off class=quiet>Disconnect</button><small>What was collected is kept.</small></form>" if on else ""
        return (f"<p>For a Garmin watch. For anything else, see <a href=/settings/wearables>Other watches and rings</a>. <b>{esc(said)}</b></p>"
                f"<h2>With a key from Garmin</h2><p>This is Garmin's official way, and it's free. You don't type your Garmin password here.</p>"
                f"<ol><li>Open <a href='{garmin_key.MAKE_ONE}' target=_blank rel=noreferrer>Personal API Key</a> on Garmin's website and sign in.</li>"
                "<li>Choose Create Key and how long it should last. A year is the most.</li><li>Garmin shows it once. Copy it and paste it here.</li></ol>"
                + form + text("key", "Garmin key", "", "type=password autocomplete=off maxlength=4000 required", "Garmin emails you about a week before it expires.")
                + f"<button name=do value=key>{'Save the new key' if keyed else 'Connect'}</button><small>Left out by Garmin: the night's sleep stages in order, heart rate, steps and stress "
                  "through the day, and the lifestyle journal. Garmin says a key is for your own use of your own data.</small></form>"
                f"<h2>With your Garmin password</h2><p>This brings the parts a key leaves out.</p>{form}"
                + text("email", "Garmin Connect email", "", "type=email autocomplete=off required")
                + text("password", "Garmin Connect password", "", "type=password autocomplete=off required",
                       "It goes to Garmin once and isn't kept. Garmin may then send you a code.")
                + f"<button name=do value=on>{'Sign in again' if on and not keyed else 'Use this instead' if keyed else 'Connect'}</button><small>Signing in can take a minute. This reads your own data "
                  "the way Garmin's app does. Garmin doesn't offer or support it, and could stop it.</small></form>" + off)

    def _save_watch(self, request: Request, f: dict, account: int) -> Any:
        if not self.garmin or os.environ.get("STAT_CHECK_DEMO"):
            raise Upstream(409, "A watch can't be connected here.")
        back = "/settings/watch?" + ("first=yes" if f.get("first") else "saved=yes")
        if f.get("do") == "off":
            garmin_key.forget()
            self.garmin.forget()
            return back
        if f.get("do") == "key":
            try:
                garmin_key.connect(f.get("key", ""))
            except garmin_key.CantConnect as e:
                raise Upstream(422, f"{e.said} Nothing was changed.") from None
            except OSError:
                raise Upstream(500, "This server has nowhere to keep that. Give it a data volume.") from None
            self.garmin.forget()  # one way in at a time
            return back
        if not self.garmin_tries.take("garmin"):
            raise Upstream(429, "Too many tries. Wait 15 minutes, so Garmin doesn't lock your account.")
        try:
            if f.get("do") == "code":
                return self._garmin_code(request, f, account, back)
            if not f.get("email", "").strip() or not f.get("password"):
                raise Upstream(422, "Type your Garmin email and password.")
            waiting = self.garmin.start(f["email"].strip(), f["password"])
        except CantSignIn as e:
            raise Upstream(422, e.said) from None
        if waiting is None:
            self.garmin_tries.right("garmin")
            garmin_key.forget()
            return back
        ticket, now = secrets.token_urlsafe(32), time.monotonic()
        with self._lock:
            self._waiting = {k: v for k, v in self._waiting.items() if v[-1] > now}
            self._waiting[ticket] = (account, waiting, now + 600)
        return self._code_page(request, ticket)

    def _code_page(self, request: Request, ticket: str, message: str = "", status: int = 200) -> Response:
        return self._frame(request, "Garmin sent you a code", _wrong(message) + f"<form method=post action=/settings/watch>{self._hidden(request)}"
                           f"<input type=hidden name=ticket value=\"{esc(ticket)}\">"
                           + text("code", "The code from Garmin's email or text", "", "inputmode=numeric autocomplete=one-time-code maxlength=12 required")
                           + "<button name=do value=code>Continue</button></form><p><a href=/settings/watch>Start again</a></p>", status)

    def _garmin_code(self, request: Request, f: dict, account: int, back: str) -> Any:
        ticket = f.get("ticket", "")
        with self._lock:
            kept_one = self._waiting.get(ticket)
        if not kept_one or kept_one[0] != account or kept_one[2] < time.monotonic():
            raise Upstream(410, "That took too long. Sign in to Garmin again.")
        try:
            self.garmin.finish(kept_one[1], "".join(f.get("code", "").split()))
        except CantSignIn as e:
            return self._code_page(request, ticket, e.said, 422)
        with self._lock:
            self._waiting.pop(ticket, None)
        self.garmin_tries.right("garmin")
        garmin_key.forget()
        return back

    # keys
    def _keys(self, request: Request, stores: Optional[list] = None) -> str:
        got = self.food("GET", "/api/connections", None, None)
        out = ["<p>All optional. Each key is tried before it is kept, stored encrypted, and never shown again.</p>"]
        if not got["can_save"]:
            return "<p>Keys can't be saved: this server has nowhere to keep the key that encrypts them. Give it a data volume, or set FOOD_SECRET_KEY.</p>"
        for c in got["connections"]:
            fields = "".join(text(f"{c['id']}_{x['key']}", x["label"], x["value"], "autocomplete=off" + ("" if x["value"] else " type=password"),
                                  "Set. Leave empty to keep it." if x["set"] and not x["value"] else "") for x in c["fields"])
            out.append(f"<section><h2>{esc(c['name'])}</h2><p>{esc(c['what'])}. {'Connected.' if c['set'] else 'Not connected.'} {esc(c['next'])}</p>"
                       f"<form method=post action=/settings/keys>{self._hidden(request)}<input type=hidden name=service value={esc(c['id'])}>{fields}"
                       "<button name=do value=save>Save</button>"
                       + ("<button name=do value=test class=quiet>Test it</button>" if c["set"] else "")
                       + ("<button name=do value=clear class=quiet>Remove</button>" if c["from_app"] else "") + "</form>")
            if c["id"] == "kroger" and all(x["set"] for x in c["fields"] if x["key"] != "location_id"):
                if stores:
                    out.append(f"<form method=post action=/settings/keys>{self._hidden(request)}<input type=hidden name=service value=kroger><input type=hidden name=do value=save>"
                               + "".join(f"<button class=quiet name=kroger_location_id value=\"{esc(s['id'])}\">{esc(s['name'])}, {esc(s['address'])}</button>" for s in stores) + "</form>")
                else:
                    out.append(f"<form method=post action=/settings/keys/stores>{self._hidden(request)}"
                               + text("zip", "Find a store near this ZIP code", "", "inputmode=numeric maxlength=5") + "<button class=quiet>Find stores</button></form>")
            out.append("</section>")
        return "".join(out)

    def _save_keys(self, f: dict) -> Optional[str]:
        service, back = f.get("service", ""), "/settings/keys?saved=yes" + ("&first=yes" if f.get("first") else "")
        if service not in ("tandoor", "kroger", "usda", "claude", "logos"):
            raise Upstream(422, "There is no such connection.")
        where = f"/api/connections/{service}"
        if f.get("do") == "clear":
            self.food("DELETE", where, None, None)
        elif f.get("do") == "test":
            got = self.food("POST", where + "/test", None, None)
            if not got["ok"]:
                raise Upstream(422, got["said"])
            return back.replace("saved=yes", "works=yes")
        else:
            fields = {k[len(service) + 1:]: v.strip() for k, v in f.items() if k.startswith(service + "_") and v.strip()}
            if not fields:
                raise Upstream(422, "Type a new key first.")
            self.food("PUT", where, None, {"fields": fields})
        return back

    async def stores(self, request: Request) -> Response:
        f = await _form(request, MOST, FIELDS)
        request.state.first = f.get("first", "")

        def work() -> Response:
            if not hmac.compare_digest(f.get("mark", "").encode(), self._mark(request).encode()):
                return self._frame(request, "That page was old", "<p><a href=/settings/keys>Open it again</a></p>", 403)
            zip_code = f.get("zip", "").strip()
            if not (len(zip_code) == 5 and zip_code.isascii() and zip_code.isdigit()):
                return self._page(request, "keys", "A ZIP code has 5 digits.", 422)
            try:
                found = self.food("POST", "/api/connections/kroger/stores", None, {"zip": zip_code})["stores"]
            except Upstream as e:
                return self._page(request, "keys", e.detail, 422)
            return self._frame(request, "Choose your store", self._keys(request, found) if found else "<p>No stores near there. <a href=/settings/keys>Back</a></p>")
        return await run_in_threadpool(self._open, request, work)

    # this server
    @staticmethod
    def _demo_possible() -> bool:
        return (os.environ.get("DATABASE_BACKEND") or "").strip().lower() == "postgres"

    def _server(self, request: Request) -> str:
        now = os.environ.get("HEALTH_METRICS_TZ") or "UTC"
        if os.environ.get("STAT_CHECK_TZ_FIXED"):
            zone = f"<p>Your time zone is {esc(now)}. It is set in this server's own settings (HEALTH_METRICS_TZ), so it can't be changed here.</p>"
        else:
            zone = (f"<form method=post action=/settings/server>{self._hidden(request)}" + choice("zone", "Your time zone, which decides when a day starts",
                    [(z, z.replace("_", " ")) for z in zones()], now) + "<button>Save</button><small>Stat Check starts again to use it, which takes about half a minute.</small></form>")
        if self._demo_possible() and not os.environ.get("STAT_CHECK_DEMO") and not _first(request):
            zone += (f"<h2>Made-up data</h2><p>Look around with 90 days of it, meals included. It is kept apart from yours, and removed when you stop.</p>"
                     f"<form method=post action=/settings/demo>{self._hidden(request)}<button name=do value=start class=quiet>Look around</button></form>")
        return zone

    def _save_server(self, f: dict) -> Any:
        zone = f.get("zone", "")
        if os.environ.get("STAT_CHECK_TZ_FIXED") or zone not in zones():
            raise Upstream(422, "Choose a time zone from the list.")
        to = "/settings/done" if f.get("first") else "/settings"
        if zone == (os.environ.get("HEALTH_METRICS_TZ") or "UTC"):
            return to
        return self._again(to, timezone=zone)

    def _again(self, to: str, told: str = "This takes about half a minute.", **given) -> Response:
        try:
            kept.change(**given)
        except OSError:
            raise Upstream(500, "This server has nowhere to keep that. Give it a data volume.") from None
        kept.restart()
        r = _page("Starting again", f"<p>{esc(told)} The page then opens by itself.</p><p><a href={to}>Open it now</a></p>")
        r.headers["Refresh"] = f"25;url={to}"
        return r

    # other watches and rings
    def _wearables(self, request: Request, people: tuple = (), given: Optional[dict] = None) -> str:
        if os.environ.get("STAT_CHECK_DEMO"):
            return "<p>Stop the made-up data first, then connect.</p>"
        on, said = wearables.status()
        now, form = given or wearables.saved(), f"<form method=post action=/settings/wearables>{self._hidden(request)}"
        who = choice("person", "Whose data is it?", [(p["id"], p["name"]) for p in people], "") if people else ""
        ring = now.get("brand") == "ultrahuman"
        return (f"<p><b>{esc(said)}</b> One of these can be connected at a time.</p><h2>Ultrahuman</h2><p>For the ring and the glucose sensor.</p><ol><li>Open "
                f"<a href='{ultrahuman.MAKE_ONE}' target=_blank rel=noreferrer>Ultrahuman's developer page</a> and sign in with your Ultrahuman account.</li>"
                f"<li>Make a Personal API token. Copy it and paste it here.</li></ol>{form}" + text("ring_key", "Ultrahuman key", "", "type=password autocomplete=off maxlength=4000 required")
                + f"<button name=do value=ring>{'Save the new key' if ring else 'Connect'}</button><small>Tested with Ultrahuman's published example only, so please report anything odd."
                "</small></form><h2>Other brands</h2><p>For Oura, Whoop, Polar, Apple Health and others. Stat Check reads them through <a href=https://openwearables.io rel=noreferrer>Open Wearables</a>, "
                f"a separate free program you run yourself.</p><ol><li><a href='{brand_steps.GUIDE}' target=_blank rel=noreferrer>Install it</a>.</li>"
                f"<li>Register your own free app with your brand:{brand_steps.steps(self._secure_name(request))}</li>"
                "<li>In Open Wearables, choose <b>Users</b>, <b>Add user</b> and add yourself. Copy your pairing link, open it, and choose your brand.</li>"
                f"<li>Then choose <b>Settings</b>, <b>New key</b>, and paste the key here.</li></ol>{form}"
                + text("to", "Its address", now.get("to", ""), 'type=url autocomplete=off maxlength=300 required placeholder="http://192.168.1.20:8000"', f"{brand_steps.INSIDE} if you installed it with our guide.")
                + text("key", "API key", "", "type=password autocomplete=off maxlength=300",
                       "One is saved. Leave this empty to keep it." if now.get("key") and not ring else "Made there, under Settings, New key.")
                + who + f"<button name=do value=on>{'Save' if now.get('to') else 'Connect'}</button><small>While a Garmin watch is connected here directly, only glucose, blood "
                "pressure and weight are taken from another device. Tested with made-up data only, so please report anything odd.</small></form>"
                + (f"{form}<button name=do value=off class=quiet>Disconnect</button><small>What was collected is kept.</small></form>" if on else ""))

    @staticmethod
    def _secure_name(request: Request) -> str:
        """This server's name, if the page was opened at an https address. It's only shown, never trusted."""
        name = request.url.hostname or ""
        return name if request.headers.get("x-forwarded-proto") == "https" and re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)+", name) else ""

    def _save_wearables(self, request: Request, f: dict) -> Any:
        if os.environ.get("STAT_CHECK_DEMO"):
            raise Upstream(409, "Stop the made-up data first.")
        try:
            if f.get("do") == "off":
                wearables.forget()
                return "/settings?saved=yes"
            if f.get("do") == "ring":
                wearables.connect_ring(f.get("ring_key", ""))
                return "/settings/wearables?works=yes"
            now, to = wearables.saved(), wearables.address(f.get("to", ""))
            # A saved key only goes where it was saved for.
            key = f.get("key", "").strip() or (now.get("key", "") if to == now.get("to") else "")
            if not key or not key.isascii() or not key.isprintable():
                raise Upstream(422, "Type the API key.")
            people = wearables.Source(to, key).people()
            if not people:
                raise Upstream(422, "Open Wearables has nobody in it yet. Add yourself there and connect your device first.")
            person = f.get("person") or (people[0]["id"] if len(people) == 1 else now.get("person") if to == now.get("to") else "")
            if person not in {p["id"] for p in people}:
                return self._frame(request, NAMES["wearables"], "<p role=status>It answered. Choose who you are, and type the key once more.</p>"
                                   + self._wearables(request, tuple(people), {"to": to}))
            wearables.connect(to, key, person)
        except wearables.CantConnect as e:
            raise Upstream(422, f"{e.said} Nothing was changed.") from None
        except OSError:
            raise Upstream(500, "This server has nowhere to keep that. Give it a data volume.") from None
        return "/settings/wearables?works=yes"

    # alerts
    def _alerts(self, request: Request) -> str:
        now = kept.read().get("alerts") or {}
        on = now.get("kinds", list(alerts.KINDS))
        return ("<p>Stat Check can send a message to your phone. Nothing is sent until you fill this in.</p>"
                f"<form method=post action=/settings/alerts>{self._hidden(request)}"
                + choice("how", "Send it to", (("ntfy", "The ntfy app"), ("webhook", "A webhook, such as Home Assistant's")), now.get("how", "ntfy"))
                + text("to", "Address", "", 'type=url autocomplete=off maxlength=500 placeholder="https://ntfy.sh/your-topic"',
                       "One is saved. Leave this empty to keep it." if now.get("to") else "In ntfy, pick a long topic name nobody could guess. Anyone who knows it can read the messages.")
                + "".join(tick(k, n, k in on) for k, n in alerts.KINDS.items())
                + "<button>Save and send a test</button></form>"
                + (f"<form method=post action=/settings/alerts>{self._hidden(request)}<button name=do value=off class=quiet>Stop sending</button></form>" if now.get("to") else ""))

    def _save_alerts(self, f: dict) -> str:
        try:
            if f.get("do") == "off":
                kept.change(alerts=None)
                return "/settings?saved=yes"
            to = {"how": "webhook" if f.get("how") == "webhook" else "ntfy", "kinds": [k for k in alerts.KINDS if k in f],
                  "to": alerts.address(f["to"]) if f.get("to", "").strip() else (kept.read().get("alerts") or {}).get("to")}
            if not to["to"]:
                raise Upstream(422, "Fill in the address first.")
            alerts.send(to, "Stat Check", "This is a test. Alerts will arrive here.")
            kept.change(alerts=to)
        except alerts.CantSend as e:
            raise Upstream(422, f"{e} Nothing was changed.") from None
        except OSError:
            raise Upstream(500, "This server has nowhere to keep that. Give it a data volume.") from None
        return "/settings/alerts?works=yes"

    async def demo(self, request: Request) -> Response:
        f = await _form(request, MOST, FIELDS)

        def work() -> Response:
            if not hmac.compare_digest(f.get("mark", "").encode(), self._mark(request).encode()) or not self._demo_possible():
                return self._frame(request, "That page was old", "<p><a href=/settings>Open settings again</a></p>", 403)
            on = f.get("do") == "start"
            return self._again("/settings" if on else "/settings/start", demo=on)
        return await run_in_threadpool(self._open, request, work)

    # their data
    @staticmethod
    def _data_here() -> bool:
        return backup.possible(os.environ) and not os.environ.get("STAT_CHECK_DEMO")

    @staticmethod
    def _not_here() -> str:
        if os.environ.get("STAT_CHECK_DEMO"):
            return "<p>Stop the made-up data first.</p>"
        return "<p>This install keeps its data in databases of your own, so back those up instead.</p>"

    def _data(self, request: Request) -> str:
        if not self._data_here():
            return self._not_here()
        now = kept.read()
        told = now.get("data_said") or {}
        said = _wrong(told.get("problem", "")) + (f"<p role=status>{esc(told['done'])}</p>" if told.get("done") else "")
        last = f"<p>Last saved from here on {esc(now['saved_on'])}.</p>" if now.get("saved_on") else "<p>Nothing has been saved from here yet.</p>"
        return (f"{said}<h2>Save a copy</h2><p>One zip file with everything you logged and everything from your watch. The files inside open in a spreadsheet "
                f"program.</p>{last}<form method=post action=/settings/data>{self._hidden(request)}<button>Save a copy</button>"
                "<small>It holds health information and isn't locked, so keep it somewhere private, and not only on this computer. Your password, saved "
                "keys and Garmin sign-in are left out.</small></form>"
                "<h2>Put a copy back</h2><p>This <b>replaces</b> everything here with what is in the file. Your account stays as it is. "
                "A backup saved in a phone app works too, which is how you move from a phone to this server.</p>"
                f"<form method=post action=/settings/data/restore enctype=multipart/form-data>{self._hidden(request)}"
                "<label for=file>The file</label><input id=file name=file type=file accept=.zip,.locked required>"
                + text("file_password", "The file's password, if it has one", "", "type=password autocomplete=off")
                + text("password", "Your password here", "", "type=password autocomplete=current-password required")
                + "<button class=quiet>Replace everything with this copy</button></form>")

    def _save_data(self, f: dict) -> Response:
        if not self._data_here():
            raise Upstream(409, "There is nothing to save from here.")
        if not self._busy.acquire(blocking=False):
            raise Upstream(409, "A copy is being made already. Wait for that one.")
        try:
            # It has no name on the disk, so nothing is left if the browser goes away.
            made = tempfile.TemporaryFile(dir=kept.folder())
            backup.save(os.environ, made)
            size = made.seek(0, 2)
            made.seek(0)
            kept.change(saved_on=_today(), data_said=None)
        except Exception as e:  # noqa: BLE001 - the database or the disk
            log.warning("a copy couldn't be made: %s", type(e).__name__)
            raise Upstream(500, "The copy couldn't be made. This server's log has the details.") from None
        finally:
            self._busy.release()
        return StreamingResponse(iter(lambda: made.read(backup.CHUNK), b""), media_type="application/zip", headers={
            "Content-Length": str(size), "Cache-Control": "no-store",
            "Content-Disposition": f'attachment; filename="stat-check-{_today()}.zip"'})

    def _is_them(self, request: Request, who: tuple, password: str) -> None:
        address = self.login.address(request)
        if not self.login.throttle.take(address):
            raise Upstream(429, self.login.BUSY)
        if self.accounts.check_password(who[0], password) != who[1]:
            raise Upstream(403, "That isn't your password. Nothing was changed.")
        self.login.throttle.right(address)

    async def restore(self, request: Request) -> Response:
        size = request.headers.get("content-length", "")
        if not size.isdigit() or int(size) > MOST_FILE:
            return _page("That's too big", "<p>A copy can be up to 2 GB here. <a href=/settings/data>Back</a></p>", 413)
        # Before anything is read: only someone signed in may send that much.
        ok = await run_in_threadpool(self._open, request, lambda: Response(status_code=204))
        if ok.status_code != 204:
            return ok
        async with request.form(max_files=1, max_fields=5) as f:
            def work() -> Response:
                if not hmac.compare_digest(str(f.get("mark", "")).encode(), self._mark(request).encode()):
                    return self._frame(request, "That page was old", "<p><a href=/settings/data>Open it again</a></p>", 403)
                if not self._data_here():
                    return self._page(request, "data", "A copy can't be put back here.", 409)
                try:
                    self._is_them(request, self._who(request) or ("", 0, 0), str(f.get("password", "")))
                    if not hasattr(f.get("file"), "file"):
                        raise Upstream(422, "Choose the file first.")
                    told = backup.keep(f["file"].file, str(f.get("file_password", "")))
                except backup.Bad as e:
                    return self._page(request, "data", e.said + " Nothing was changed.", 422)
                except Upstream as e:
                    return self._page(request, "data", e.detail, 422)
                return self._again("/settings/data", f"Putting back your data from {told['saved'][:10]}. A big one can take a few minutes.",
                                   restore=True, data_said=None)
            return await run_in_threadpool(self._open, request, work)

    def _delete(self, request: Request) -> str:
        if not self._data_here():
            return self._not_here()
        return ("<p>This deletes everything you logged, everything from your watch, your settings and saved keys, and disconnects Garmin. <b>It can't be "
                "undone.</b> Your account and signed-in devices stay.</p><p>Copies you saved aren't touched. <a href=/settings/data>Save one first</a></p>"
                f"<form method=post action=/settings/delete>{self._hidden(request)}" + text("word", "Type DELETE", "", "autocomplete=off required")
                + text("password", "Your password here", "", "type=password autocomplete=current-password required")
                + "<button>Delete everything</button></form>")

    def _save_delete(self, request: Request, f: dict, who: tuple) -> Response:
        if not self._data_here():
            raise Upstream(409, "There is nothing to delete here.")
        if f.get("word", "").strip().upper() != "DELETE":
            raise Upstream(422, "Type DELETE to go on. Nothing was deleted.")
        self._is_them(request, who, f.get("password", ""))
        if self.garmin:
            self.garmin.forget()
        return self._again("/settings/data", delete=True, restore=None, data_said=None)

    # devices
    def _devices(self, request: Request) -> str:
        _, account, this = self._who(request) or ("", 0, 0)
        rows = "".join(f"<li>{esc(d['device'])}{' (this one)' if d['id'] == this else ''}, last used {d['seen_at']:%Y-%m-%d}"
                       f"<form method=post action=/settings/devices>{self._hidden(request)}<button class=quiet name=id value={d['id']}>Sign it out</button></form></li>"
                       for d in self.accounts.devices(account))
        return f"<p>Lost a phone? Sign it out here.</p><ul class=devices>{rows}</ul>"

    def _save_devices(self, f: dict, account: int) -> str:
        self.accounts.remove_device(account, int(f["id"]) if f.get("id", "").isascii() and f.get("id", "").isdigit() and len(f["id"]) < 10 else 0)
        return "/settings/devices"
