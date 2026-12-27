"""Checks an app's sign-in against your own sign-in service. No FastAPI import.

The app signs in there itself and sends the access token. Two checks: the
token is that service's and was issued to this app (another client's token for
the same person is refused), then its userinfo says whose it is, which also
refuses a token that has been revoked. The addresses are Authelia's; the
built-in login (accounts.py) needs none of this.
"""

from __future__ import annotations

import hashlib
import threading
import time
from typing import Callable, Optional

import jwt
import requests

CACHE_SECONDS = 300
# Added in PyJWT 2.8; the tests may run on an older one.
KeysUnavailable = getattr(jwt.exceptions, "PyJWKClientConnectionError", jwt.exceptions.PyJWKClientError)


class SignInUnavailable(Exception):
    """The sign-in service didn't answer, so nobody can be checked."""


class TokenCheck:
    def __init__(self, issuer: str, client_id: str, audience: str, users: str,
                 key_for: Optional[Callable] = None, userinfo: Optional[Callable] = None):
        self.issuer, self.client_id = issuer.rstrip("/"), client_id
        self.audience = audience
        self.users = {u.strip().lower() for u in users.split(",") if u.strip()}
        if key_for is None:
            jwks = jwt.PyJWKClient(self.issuer + "/jwks.json", timeout=8)
            self._key_for: Callable = lambda token: jwks.get_signing_key_from_jwt(token).key
        else:
            self._key_for = key_for
        self._userinfo = userinfo or self._ask_userinfo
        self._seen: dict[str, tuple[str, float]] = {}
        self._lock = threading.Lock()

    def _ask_userinfo(self, token: str) -> Optional[dict]:
        try:
            r = requests.get(self.issuer + "/api/oidc/userinfo", timeout=8,
                             headers={"Authorization": f"Bearer {token}"})
        except requests.RequestException:
            raise SignInUnavailable from None
        if r.status_code >= 500:
            raise SignInUnavailable
        return r.json() if r.ok else None

    def user(self, token: str) -> Optional[str]:
        """The user name, or None if the token isn't good. Whether that user
        may come in is allowed()."""
        if not (self.issuer and self.client_id and self.audience and token):
            return None
        try:
            claims = jwt.decode(token, self._key_for(token), algorithms=["RS256"],
                                issuer=self.issuer, audience=self.audience,
                                options={"require": ["exp", "iss", "aud", "client_id"]})
        except KeysUnavailable:
            raise SignInUnavailable from None
        except jwt.PyJWTError:
            return None
        if claims["client_id"] != self.client_id:
            return None
        key, now = hashlib.sha256(token.encode()).hexdigest(), time.time()
        with self._lock:
            hit = self._seen.get(key)
        if hit and hit[1] > now:
            return hit[0]
        info = self._userinfo(token) or {}
        name = info.get("preferred_username")
        if not name or info.get("sub") != claims.get("sub"):
            return None
        with self._lock:
            self._seen = {k: v for k, v in self._seen.items() if v[1] > now}
            self._seen[key] = (name, min(now + CACHE_SECONDS, claims["exp"]))
        return name

    def allowed(self, name: str) -> bool:
        return name.strip().lower() in self.users
