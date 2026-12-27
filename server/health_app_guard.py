"""Who may use the app, as plain ASGI middleware (no FastAPI import).

An app uses /app/, with an access token from the built-in login (accounts.py)
or from your own sign-in service (health_app_token.py).

A browser uses the plain paths, and only through a reverse proxy that signs
people in and passes the name on in Remote-User. That header is worth trusting
only from the proxy itself, so with no proxy set these paths answer nobody, and
/app/ always ignores it.
"""

from __future__ import annotations

import asyncio
import json

from health_app_token import SignInUnavailable

OPEN = {"/health", "/.well-known/stat-check"}
APP_PREFIX = "/app"
# The browser fetches these without the sign-in cookie. They hold no data.
PUBLIC_FILES = {"/manifest.webmanifest", "/icon-192.png", "/icon-512.png"}
SECURITY_HEADERS = [
    (b"content-security-policy",
     b"default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
     b"frame-ancestors 'none'; base-uri 'none'; form-action 'self'"),
    (b"x-content-type-options", b"nosniff"),
    (b"referrer-policy", b"no-referrer"),
]


class Guard:
    def __init__(self, app, proxy: str, users: str, tokens=None, open_paths=()):
        self.app, self.proxy, self.tokens = app, proxy, tokens
        self.open = OPEN | set(open_paths)  # the login's own pages
        self.users = {u.strip().lower() for u in users.split(",") if u.strip()}

    def refusal(self, scope) -> str | None:
        path = scope.get("path") or ""
        if path in self.open:
            return None
        if not self.proxy or (scope.get("client") or ("",))[0] != self.proxy:
            return "Open the app at its web address."
        if path in PUBLIC_FILES:
            return None
        headers = {k.lower(): v.decode("latin-1") for k, v in scope.get("headers") or []}
        if headers.get(b"remote-user", "").strip().lower() not in self.users:
            return "This account isn't allowed to use the health app."
        if scope["method"] not in ("GET", "HEAD"):
            # Another site can't make a signed-in browser change anything:
            # browsers always send this header, and pages can't forge it.
            if headers.get(b"sec-fetch-site") != "same-origin":
                return "Changes are only accepted from the app itself."
        return None

    async def app_refusal(self, scope) -> tuple[tuple[int, str] | None, str, dict]:
        """For the app: (why not, who, what the login adds). 401 means sign in again, 403 means
        don't. With a proxy set, it has to come through that."""
        if self.proxy and (scope.get("client") or ("",))[0] != self.proxy:
            return (403, "Open the app at its web address."), "", {}
        headers = {k.lower(): v.decode("latin-1") for k, v in scope.get("headers") or []}
        kind, _, token = headers.get(b"authorization", "").partition(" ")
        if self.tokens is None or kind.lower() != "bearer":
            return (401, "You need to sign in."), "", {}
        try:
            found = await asyncio.to_thread(self.tokens.user, token.strip())
        except SignInUnavailable:
            return (503, "The sign-in service didn't answer."), "", {}
        name, extra = found if isinstance(found, tuple) else (found, {})
        if name is None:
            return (401, "You need to sign in again."), "", {}
        if not self.tokens.allowed(name):
            return (403, "This account isn't allowed to use the health app."), "", {}
        return None, name, extra

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            return await self.app(scope, receive, send)
        if scope["type"] != "http":
            return None
        path = scope.get("path") or ""
        if path == APP_PREFIX or path.startswith(APP_PREFIX + "/"):
            why, name, extra = await self.app_refusal(scope)
            if why is None and not path.startswith(APP_PREFIX + "/api/"):
                why = 404, "Not found."
            path = path[len(APP_PREFIX):]
            scope = {**scope, "path": path, "raw_path": path.encode()}
        else:
            why, extra = self.refusal(scope), {}
            why = why and (403, why)
            name = next((v.decode("latin-1") for k, v in scope.get("headers") or [] if k.lower() == b"remote-user"), "")
        scope = {**scope, "state": {**(scope.get("state") or {}), "account": name.strip(), **extra}}
        api = path.startswith("/api/") or why is not None

        async def add_headers(message):
            if message["type"] == "http.response.start":
                sent = {k.lower() for k, _ in message.get("headers") or []}
                extra = [h for h in SECURITY_HEADERS if h[0] not in sent] + ([(b"cache-control", b"no-store")] if api else [])
                message = {**message, "headers": list(message.get("headers") or []) + extra}
            await send(message)

        if why is None:
            return await self.app(scope, receive, add_headers)
        status, detail = why
        body = json.dumps({"detail": detail}).encode()
        await add_headers({"type": "http.response.start", "status": status,
                           "headers": [(b"content-type", b"application/json"),
                                       (b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})
