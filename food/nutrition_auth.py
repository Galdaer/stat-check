"""Bearer-token guard for nutrition-api, as plain ASGI middleware.

Kept free of FastAPI imports so the unit tests can load it directly.
"""

from __future__ import annotations

import hmac
import json
import os
from typing import Callable, Optional

OPEN_PATHS = {"/health"}


def token_ok(header: Optional[bytes], expected: str) -> bool:
    """Constant-time check of an Authorization header against the token."""
    if not expected or not header:
        return False
    value = header.decode("latin-1").strip()
    scheme, _, presented = value.partition(" ")
    if scheme.lower() != "bearer" or not presented:
        return False
    return hmac.compare_digest(presented.strip().encode(), expected.encode())


class BearerTokenMiddleware:
    """Pure ASGI, so it also guards the mounted MCP app and its streams."""

    def __init__(self, app, token_env: str = "NUTRITION_API_TOKEN",
                 skip: Optional[Callable[[str], bool]] = None):
        self.app = app
        self.token_env = token_env
        # Paths another guard owns, such as /mcp and the OAuth routes when
        # Claude signs in through OpenID Connect.
        self.skip = skip

    async def __call__(self, scope, receive, send):
        path = scope.get("path") or ""
        if (scope["type"] != "http" or path in OPEN_PATHS
                or (self.skip is not None and self.skip(path))):
            await self.app(scope, receive, send)
            return
        expected = os.environ.get(self.token_env, "")
        if not expected:
            await _json(send, 503, {"error": "NUTRITION_API_TOKEN is not configured"})
            return
        headers = dict(scope.get("headers") or [])
        if not token_ok(headers.get(b"authorization"), expected):
            # No WWW-Authenticate pointer: this server has no OAuth, and a
            # resource_metadata hint would send Claude looking for one.
            await _json(send, 401, {"error": "missing or wrong bearer token"})
            return
        await self.app(scope, receive, send)


async def _json(send, status: int, body: dict) -> None:
    payload = json.dumps(body).encode()
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"application/json"),
                            (b"content-length", str(len(payload)).encode())]})
    await send({"type": "http.response.body", "body": payload})
