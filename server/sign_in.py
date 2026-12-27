"""The built-in login's pages, in the shape of a normal OpenID sign-in (code
with PKCE), so an app signs in here the same way as at Authelia.

/setup                    makes the one account, with a code from the log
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
from urllib.parse import parse_qs, urlencode, urlsplit

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool

from accounts import Accounts, Throttle, Unavailable

log = logging.getLogger("stat-check-app")
CODE_SECONDS = 120
MAX_BODY = 8000
ASKED = ("client_id", "redirect_uri", "response_type", "state", "code_challenge", "code_challenge_method", "device")
STYLE = """:root{color-scheme:light dark}body{font:17px/1.5 system-ui,sans-serif;max-width:24rem;margin:12vh auto;padding:0 1.2rem}
h1{font-size:1.5rem}label{display:block;margin:1rem 0 .3rem}input,button{font:inherit;width:100%;box-sizing:border-box;padding:.7rem;
border:1px solid #888;border-radius:.5rem}button{margin-top:1.4rem;background:#1d5c4a;color:#fff;border-color:#1d5c4a}
.wrong{border-left:4px solid #c0392b;padding-left:.8rem}"""


def _page(title: str, body: str, status: int = 200, goes_to: str = "") -> HTMLResponse:
    # A browser also holds the redirect after a form to form-action.
    csp = f"default-src 'none'; style-src 'unsafe-inline'; form-action 'self' {goes_to}; frame-ancestors 'none'; base-uri 'none'"
    return HTMLResponse(f"<!doctype html><html lang=en><meta charset=utf-8><meta name=viewport content='width=device-width'>"
                        f"<title>{html.escape(title)}</title><style>{STYLE}</style><h1>{html.escape(title)}</h1>{body}</html>",
                        status, headers={"Content-Security-Policy": csp})


def _wrong(message: str) -> str:
    return f"<p class=wrong role=alert>{html.escape(message)}</p>" if message else ""


async def _form(request: Request) -> dict[str, str]:
    body = b""
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_BODY:
            return {}
    try:
        return {k: v[0] for k, v in parse_qs(body.decode(), keep_blank_values=True, max_num_fields=20).items()}
    except ValueError:
        return {}


class SignIn:
    def __init__(self, accounts: Accounts, client_id: str, redirects: list[str], address: Callable[[Request], str],
                 throttle: Optional[Throttle] = None):
        self.accounts, self.client_id, self.redirects, self.address = accounts, client_id, redirects, address
        self.throttle = throttle or Throttle()
        self._codes: dict[str, tuple] = {}
        self._lock = threading.Lock()
        self.setup_code = ""
        self.router = APIRouter()
        for path, method, fn in (("/setup", "GET", self.setup_page), ("/setup", "POST", self.setup),
                                 ("/api/oidc/authorization", "GET", self.page), ("/api/oidc/authorization", "POST", self.submit),
                                 ("/api/oidc/token", "POST", self.token)):
            self.router.add_api_route(path, fn, methods=[method], include_in_schema=False, response_model=None)

    PATHS = {"/setup", "/api/oidc/authorization", "/api/oidc/token"}
    BUSY = "Too many tries. Wait 15 minutes and try again."
    DOWN = "The server can't reach its database. Try again in a minute."

    def announce(self) -> None:
        """Until there is an account, the log holds the code that makes one."""
        try:
            if not self.accounts.exists():
                self.setup_code = "-".join(secrets.token_hex(3) for _ in range(3))
                log.warning("No account yet. Open /setup and enter this code: %s", self.setup_code)
        except Unavailable:
            log.warning("The database didn't answer, so setup can't start yet. Restart this once it's up.")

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
        return self._setup_form() if self.setup_code else _page("Already set up", "<p>Open the app to sign in.</p>", 404)

    async def setup(self, request: Request) -> Response:
        f, address = await _form(request), self.address(request)
        if not self.setup_code:
            return self.setup_page()
        if not self.throttle.take(address):
            return self._setup_form(self.BUSY, 429)
        if not hmac.compare_digest(f.get("code", "").strip().lower().encode(), self.setup_code.encode()):
            return self._setup_form("That isn't the code in the log.", 403)
        self.throttle.right(address)
        if f.get("password") != f.get("again"):
            return self._setup_form("The two passwords don't match.", 422)
        try:
            await run_in_threadpool(self.accounts.create_first, f.get("name", ""), f.get("password", ""))
        except ValueError as e:
            return self._setup_form(str(e), 422)
        except Unavailable:
            return self._setup_form(self.DOWN, 503)
        except LookupError:
            pass
        self.setup_code = ""
        return _page("You're set up", "<p>Open the app and sign in with that name and password.</p>")

    # signing in ---------------------------------------------------------------
    def _asked(self, given: dict) -> tuple[dict, str]:
        """What the app asked for, or why it can't have it. A wrong return
        address is never followed."""
        q = {k: str(given.get(k) or "")[:500] for k in ASKED}
        if q["client_id"] != self.client_id or q["redirect_uri"] not in self.redirects:
            return q, "This server doesn't know that app."
        if q["response_type"] != "code" or q["code_challenge_method"] != "S256" or not re.fullmatch(r"[\w-]{43}", q["code_challenge"]):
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
        except Unavailable:
            return self._sign_in_form(q, self.DOWN, 503)
        if account is None:
            return self._sign_in_form(q, "That name and password don't match.", 403)
        self.throttle.right(address)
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
