"""The built-in login's pages, in the shape of a normal OpenID sign-in (code
with PKCE), so an app signs in here the same way as at Authelia.

/setup                    makes the one account, with a code from the log
/setup/second-step        adds an authenticator app to it
/api/oidc/authorization   the sign-in page
/api/oidc/token           swaps the code, or a refresh token, for new tokens
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import html
import logging
import re
import secrets
import threading
import time
from typing import Callable, Optional
from urllib.parse import parse_qs, quote, urlencode, urlsplit

import segno
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool

from accounts import Accounts, Refused, Throttle, Unavailable, new_secret

log = logging.getLogger("stat-check-app")
CODE_SECONDS = 120
SECOND_SECONDS = 600  # to finish adding an authenticator, or type its code
MAX_BODY = 8000
ASKED = ("client_id", "redirect_uri", "response_type", "state", "code_challenge", "code_challenge_method", "device")
STYLE = """:root{color-scheme:light dark}body{font:17px/1.5 system-ui,sans-serif;max-width:24rem;margin:12vh auto;padding:0 1.2rem}
h1{font-size:1.5rem}label{display:block;margin:1rem 0 .3rem}input,button{font:inherit;width:100%;box-sizing:border-box;padding:.7rem;
border:1px solid #888;border-radius:.5rem}button{margin-top:1.4rem;background:#1d5c4a;color:#fff;border-color:#1d5c4a}
svg{display:block;margin:1rem auto;background:#fff}.key{word-break:break-all;font-family:monospace}.quiet{background:none;color:inherit}
select,textarea{font:inherit;width:100%;box-sizing:border-box;padding:.7rem;border:1px solid #888;border-radius:.5rem}small{display:block;margin-top:.3rem}
.tick input{width:auto;margin-right:.5rem}h2{font-size:1.15rem;margin:2rem 0 0}.button{display:block;text-align:center;padding:.7rem;border-radius:.5rem;background:#1d5c4a;color:#fff}
code{overflow-wrap:anywhere}.wrong{border-left:4px solid #c0392b;padding-left:.8rem}"""


def _page(title: str, body: str, status: int = 200, goes_to: str = "") -> HTMLResponse:
    # A browser also holds the redirect after a form to form-action.
    csp = f"default-src 'none'; style-src 'unsafe-inline'; form-action 'self' {goes_to}; frame-ancestors 'none'; base-uri 'none'"
    return HTMLResponse(f"<!doctype html><html lang=en><meta charset=utf-8><meta name=viewport content='width=device-width'>"
                        f"<title>{html.escape(title)}</title><style>{STYLE}</style><h1>{html.escape(title)}</h1>{body}</html>",
                        status, headers={"Content-Security-Policy": csp})


def otpauth(name: str, secret: str) -> str:
    return f"otpauth://totp/Stat%20Check:{quote(name)}?secret={secret}&issuer=Stat%20Check"


def _wrong(message: str) -> str:
    return f"<p class=wrong role=alert>{html.escape(message)}</p>" if message else ""


async def _form(request: Request, most: int = MAX_BODY, fields: int = 20) -> dict[str, str]:
    body = b""
    async for chunk in request.stream():
        body += chunk
        if len(body) > most:
            return {}
    try:
        return {k: v[0] for k, v in parse_qs(body.decode(), keep_blank_values=True, max_num_fields=fields).items()}
    except ValueError:
        return {}


class SignIn:
    def __init__(self, accounts: Accounts, client_id: str, redirects: list[str], address: Callable[[Request], str],
                 throttle: Optional[Throttle] = None):
        self.accounts, self.client_id, self.redirects, self.address = accounts, client_id, redirects, address
        self.throttle = throttle or Throttle()
        # Where the browser goes once there is an account, given its id and whether it came by https.
        self.after_setup: Optional[Callable[[int, bool], Response]] = None
        # Codes are only six digits, so wrong ones run out sooner.
        self.code_throttle = Throttle(each=5, overall=10)
        self._codes: dict[str, tuple] = {}
        self._halfway: dict[str, tuple] = {}  # ticket -> (account, name, what it's for, until)
        self._lock = threading.Lock()
        self.setup_code = ""
        self._known, self._asking = False, threading.Lock()  # whether there is an account yet
        self.router = APIRouter()
        for path, method, fn in (("/setup", "GET", self.setup_page), ("/setup", "POST", self.setup), ("/setup/second-step", "POST", self.setup_second),
                                 ("/api/oidc/second-step", "POST", self.second),
                                 ("/api/oidc/authorization", "GET", self.page), ("/api/oidc/authorization", "POST", self.submit),
                                 ("/api/oidc/token", "POST", self.token)):
            self.router.add_api_route(path, fn, methods=[method], include_in_schema=False, response_model=None)

    PATHS = {"/setup", "/setup/second-step", "/api/oidc/second-step", "/api/oidc/authorization", "/api/oidc/token"}
    BUSY = "Too many tries. Wait 15 minutes and try again."
    DOWN = "The server can't reach its database. Try again in a minute."

    def _ticket(self, *what) -> str:
        ticket, now = secrets.token_urlsafe(32), time.monotonic()
        with self._lock:
            self._halfway = {k: v for k, v in self._halfway.items() if v[-1] > now}
            self._halfway[ticket] = (*what, now + SECOND_SECONDS)
        return ticket

    def _halfway_there(self, ticket: str, setting_up: bool) -> Optional[tuple]:
        with self._lock:
            got = self._halfway.get(ticket)
        return got if got and got[-1] > time.monotonic() and isinstance(got[2], str) == setting_up else None

    def _finished(self, ticket: str) -> bool:
        """Once only, even if it's sent twice at the same moment."""
        with self._lock:
            return self._halfway.pop(ticket, None) is not None

    def announce(self) -> None:
        """Until there is an account, the log holds the code that makes one."""
        self.setup_code, self._known = "", False
        try:
            exists, self._known = self.accounts.exists(), True
            if not exists:
                self.setup_code = "-".join(secrets.token_hex(3) for _ in range(3))
                log.warning("No account yet. Open /setup and enter this code: %s", self.setup_code)
        except Unavailable:
            log.warning("The database didn't answer yet. Setup will look again when it's opened.")

    def _not_yet(self) -> Optional[Response]:
        """A page to show while it isn't known whether there is an account:
        after a power cut, this can be up before the database is."""
        with self._asking:
            if not self._known:
                self.announce()
            return None if self._known else _page("Not ready yet", "<p>The database didn't answer. Try again in a minute.</p>", 503)

    # the first account ------------------------------------------------------
    def _setup_form(self, message: str = "", status: int = 200) -> Response:
        return _page("Set up Stat Check", _wrong(message) + """<form method=post action=/setup>
<label for=code>Setup code, from the server's log</label><input id=code name=code required autocomplete=off>
<label for=name>Your name</label><input id=name name=name required maxlength=60 autocomplete=username>
<label for=password>Password, 12 characters or more</label>
<input id=password name=password type=password required minlength=12 maxlength=200 autocomplete=new-password>
<label for=again>Password again</label><input id=again name=again type=password required autocomplete=new-password>
<button>Create account</button></form>""", status)

    def setup_page(self) -> Response:
        if wait := self._not_yet():
            return wait
        return self._setup_form() if self.setup_code else _page("Already set up", "<p>Open the app to sign in.</p>", 404)

    async def setup(self, request: Request) -> Response:
        f, address = await _form(request), self.address(request)
        if not self.setup_code:
            return await run_in_threadpool(self.setup_page)
        if not self.throttle.take(address):
            return self._setup_form(self.BUSY, 429)
        if not hmac.compare_digest(f.get("code", "").strip().lower().encode(), self.setup_code.encode()):
            return self._setup_form("That isn't the code in the log.", 403)
        self.throttle.right(address)
        if f.get("password") != f.get("again"):
            return self._setup_form("The two passwords don't match.", 422)
        try:
            await run_in_threadpool(self.accounts.create_first, f.get("name", ""), f.get("password", ""))
        except Refused as e:
            return self._setup_form(e.said, 422)
        except Unavailable:
            return self._setup_form(self.DOWN, 503)
        except LookupError:
            pass
        self.setup_code = ""
        name = " ".join(f.get("name", "").split())
        account = await run_in_threadpool(self.accounts.check_password, name, f.get("password", ""))
        if account is None:
            return self.setup_page()
        if not self.accounts.can_second:
            return await self._ready(request, account, "<p>The second step can't be used until <code>APP_SECRET_KEY</code> is set. "
                                              "Don't open this server to the internet without it.</p>")
        secret = new_secret()
        return self._second_form(self._ticket(account, name, secret), name, secret)

    async def _ready(self, request: Request, account: int, more: str = "") -> Response:
        if self.after_setup:
            return await run_in_threadpool(self.after_setup, account, request.headers.get("x-forwarded-proto") == "https")
        return _page("You're set up", "<p>Open the app and sign in with that name and password.</p>" + more)

    def _second_form(self, ticket: str, name: str, secret: str, message: str = "", status: int = 200) -> Response:
        link = otpauth(name, secret)
        picture = segno.make(link, micro=False).svg_inline(scale=4, border=3)
        return _page("Add a second step", _wrong(message) + f"""<p>Scan this with an authenticator app. After that, signing in on a new
phone also asks for the code it shows, so a stolen password isn't enough.</p>{picture}
<p>On this phone already? <a href="{html.escape(link, quote=True)}">Open your authenticator</a>, or type this key into it:</p>
<p class=key>{secret}</p>
<form method=post action=/setup/second-step><input type=hidden name=ticket value="{ticket}">
<label for=code>The 6-digit code it shows</label><input id=code name=code inputmode=numeric autocomplete=one-time-code maxlength=7>
<button name=do value=add>Turn it on</button>
<button name=do value=skip class=quiet formnovalidate>Skip. This server is only on my private network</button></form>""", status)

    async def setup_second(self, request: Request) -> Response:
        f, address = await _form(request), self.address(request)
        ticket = f.get("ticket", "")
        got = self._halfway_there(ticket, setting_up=True)
        if got is None:
            return _page("That took too long", "<p>Your account is ready, without the second step. Sign in on the app, or start again with "
                                               "<code>python main.py reset-password</code> on the server.</p>", 410)
        if f.get("do") == "skip":
            self._finished(ticket)
            return await self._ready(request, got[0])
        if not self.code_throttle.take(address):
            return self._second_form(ticket, *got[1:3], self.BUSY, 429)
        try:
            if not await run_in_threadpool(self.accounts.turn_on_second, got[0], got[2], f.get("code", "")):
                return self._second_form(ticket, *got[1:3], "That isn't the code it's showing now.", 403)
        except Unavailable:
            return self._second_form(ticket, *got[1:3], self.DOWN, 503)
        self.code_throttle.right(address)
        self._finished(ticket)
        return await self._ready(request, got[0], "<p>The second step is on.</p>")

    # signing in ---------------------------------------------------------------
    def _asked(self, given: dict) -> tuple[dict, str]:
        """What the app asked for, or why it can't have it. A wrong return
        address is never followed."""
        q = {k: str(given.get(k) or "")[:500] for k in ASKED}
        if q["client_id"] != self.client_id or q["redirect_uri"] not in self.redirects:
            return q, "This server doesn't know that app."
        if q["response_type"] != "code" or q["code_challenge_method"] != "S256" or not re.fullmatch(r"[A-Za-z0-9_-]{43}", q["code_challenge"]):
            return q, "The app asked in a way this server doesn't support."
        return q, ""

    def _sign_in_form(self, q: dict, message: str = "", status: int = 200) -> Response:
        kept = "".join(f'<input type=hidden name={k} value="{html.escape(v, quote=True)}">' for k, v in q.items())
        return _page("Sign in", _wrong(message) + f"""<form method=post action=/api/oidc/authorization>{kept}
<label for=name>Name</label><input id=name name=name required autocomplete=username>
<label for=password>Password</label><input id=password name=password type=password required autocomplete=current-password>
<button>Sign in</button></form>""", status, urlsplit(q["redirect_uri"]).scheme + ":")

    def page(self, request: Request) -> Response:
        q, why = self._asked(dict(request.query_params))
        if why:
            return _page("Can't sign in", _wrong(why), 400)
        if wait := self._not_yet():
            return wait
        if self.setup_code:
            return _page("Not set up yet", "<p>Open <a href=/setup>setup</a> first to make your account.</p>", 409)
        return self._sign_in_form(q)

    async def submit(self, request: Request) -> Response:
        f, address = await _form(request), self.address(request)
        q, why = self._asked(f)
        if why:
            return _page("Can't sign in", _wrong(why), 400)
        if not self.throttle.take(address):
            return self._sign_in_form(q, self.BUSY, 429)
        try:
            account = await run_in_threadpool(self.accounts.check_password, f.get("name", ""), f.get("password", ""))
            second = account is not None and await run_in_threadpool(self.accounts.has_second, account)
        except Unavailable:
            return self._sign_in_form(q, self.DOWN, 503)
        if account is None:
            return self._sign_in_form(q, "That name and password don't match.", 403)
        self.throttle.right(address)
        if second:
            return self._code_form(self._ticket(account, "", q), q)
        return self._let_in(account, q)

    def _code_form(self, ticket: str, q: dict, message: str = "", status: int = 200) -> Response:
        return _page("One more step", _wrong(message) + f"""<form method=post action=/api/oidc/second-step>
<input type=hidden name=ticket value="{ticket}"><label for=code>The 6-digit code from your authenticator app</label>
<input id=code name=code required inputmode=numeric autocomplete=one-time-code maxlength=7 autofocus><button>Sign in</button></form>""",
                     status, urlsplit(q["redirect_uri"]).scheme + ":")

    async def second(self, request: Request) -> Response:
        f, address = await _form(request), self.address(request)
        ticket = f.get("ticket", "")
        got = self._halfway_there(ticket, setting_up=False)
        if got is None:
            return _page("That took too long", "<p>Go back to the app and sign in again.</p>", 410)
        account, _, q, _ = got
        if not self.code_throttle.take(address):
            return self._code_form(ticket, q, self.BUSY, 429)
        try:
            good = await run_in_threadpool(self.accounts.check_second, account, f.get("code", ""))
        except Unavailable:
            return self._code_form(ticket, q, self.DOWN, 503)
        if not good:
            log.warning("A wrong authenticator code came after the right password. If that wasn't you, change your password.")
            return self._code_form(ticket, q, "That code isn't right, or was used already. Wait for the next one.", 403)
        if not self._finished(ticket):
            return _page("That took too long", "<p>Go back to the app and sign in again.</p>", 410)
        self.code_throttle.right(address)
        return self._let_in(account, q)

    def _let_in(self, account: int, q: dict) -> Response:
        code, now = secrets.token_urlsafe(32), time.monotonic()
        device = " ".join(re.sub(r"[^\w .,'()-]", " ", q["device"]).split())[:60] or "Phone"
        with self._lock:
            self._codes = {k: v for k, v in self._codes.items() if v[-1] > now}
            self._codes[code] = (account, q["redirect_uri"], q["code_challenge"], device, now + CODE_SECONDS)
        joined = "&" if urlsplit(q["redirect_uri"]).query else "?"
        return RedirectResponse(q["redirect_uri"] + joined + urlencode({"code": code, "state": q["state"]}), 303)

    async def token(self, request: Request) -> Response:
        f = await _form(request)
        over = JSONResponse({"error": "invalid_grant"}, 400)
        if f.get("client_id") != self.client_id:
            return JSONResponse({"error": "invalid_client"}, 401)
        try:
            if f.get("grant_type") == "refresh_token":
                got = await run_in_threadpool(self.accounts.refresh, f.get("refresh_token", ""))
                return JSONResponse(got) if got else over
            if f.get("grant_type") != "authorization_code":
                return JSONResponse({"error": "unsupported_grant_type"}, 400)
            with self._lock:
                kept = self._codes.pop(f.get("code", ""), None)
            if kept is None or kept[-1] < time.monotonic() or kept[1] != f.get("redirect_uri"):
                return over
            made = base64.urlsafe_b64encode(hashlib.sha256(f.get("code_verifier", "").encode()).digest()).rstrip(b"=").decode()
            if not hmac.compare_digest(made, kept[2]):
                return over
            return JSONResponse(await run_in_threadpool(self.accounts.sign_in, kept[0], kept[3]))
        except Unavailable:
            return JSONResponse({"error": "temporarily_unavailable"}, 503)
