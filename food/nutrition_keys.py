"""Keys for the services nutrition-api talks to, changeable from the app.

A key saved from the app is encrypted (Fernet) before it reaches Postgres,
with NUTRITION_SECRET_KEY, which only the server's config holds. Without that
setting nothing can be saved and the keys from the environment are used, as
before. A saved key wins over the environment; clearing it goes back.

No function here returns a key to a caller outside the service: status() says
only whether one is set and where it came from. A new key is tried against
the real service first, so a typo can't cut the app off. The services'
addresses can't be changed here: a wrong one would send a key to a stranger.
Claude's trigger has an address of its own per task, held to Anthropic's host.

Inside a phone app there is no such setting. The phone's own key store does the
encrypting instead: see keep_with().
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
import threading
from typing import Any, Callable, Collection, Optional

from nutrition_butler import TRIGGER
from said import Missing, Wrong, words

log = logging.getLogger("nutrition-api")

SERVICES: dict[str, dict[str, Any]] = {
    "tandoor": {"name": "Tandoor", "what": "Recipes, meal plan and pantry",
                "fields": {"token": ("API token", "TANDOOR_API_TOKEN")}},
    "kroger": {"name": "Kroger", "what": "Prices, sales and package photos",
               "fields": {"client_id": ("Client ID", "KROGER_CLIENT_ID"),
                          "client_secret": ("Client secret", "KROGER_CLIENT_SECRET"),
                          "location_id": ("Store number", "KROGER_LOCATION_ID")}},
    "usda": {"name": "USDA food data", "what": "Packaged foods and nutrients",
             "fields": {"api_key": ("API key", "FDC_API_KEY")}},
    "claude": {"name": "Claude", "what": "Answers the notes you send from this app",
               "fields": {"address": ("Trigger address", "CLAUDE_TRIGGER_URL"),
                          "token": ("Trigger token", "CLAUDE_TRIGGER_TOKEN")}},
    "logos": {"name": "Logo.dev", "what": "Restaurant logos. Optional, and free for personal use",
              "fields": {"key": ("Secret key", "LOGO_DEV_SECRET_KEY")}},
}
# Shown as it is, because it isn't secret and they may want to check it.
PUBLIC = {("kroger", "location_id")}
# The one address that can be given here, so it has to be Anthropic's own.
SHAPE = {("kroger", "location_id"): (r"\d{8}", "A Kroger store number has 8 digits."),
         ("claude", "address"): (TRIGGER, "The trigger address starts with https://api.anthropic.com/v1/claude_code/routines/trig_ "
                                          "and ends with /fire."),
         ("logos", "key"): (r"sk_[\w-]{8,120}", "Use the secret key, which starts with sk_.")}
# Chosen after the keys work, because the keys are what finds it.
LATER = {("kroger", "location_id"): "Now choose your store."}
PLACEHOLDER = "REPLACE_WITH"


class _Fernet:
    def __init__(self, secret: str):
        from cryptography.fernet import Fernet

        self._it = Fernet(base64.urlsafe_b64encode(hashlib.sha256(secret.encode()).digest()))

    def encrypt(self, plain: bytes) -> bytes:
        return self._it.encrypt(plain)

    def decrypt(self, sealed: bytes) -> bytes:
        from cryptography.fernet import InvalidToken

        try:
            return self._it.decrypt(sealed)
        except InvalidToken:
            raise ValueError from None


class Keys:
    """store needs saved_keys() -> {name: bytes}, save_key(name, bytes) and
    drop_key(name). tests: {service: callable(fields) -> None}, which raises
    ValueError with a sentence to show when the service refuses."""

    def __init__(self, store: Any, tests: dict[str, Callable[[dict[str, str]], None]],
                 secret: Optional[str] = None, changed: Optional[Callable[[str], None]] = None):
        self.store, self.tests, self.changed = store, tests, changed
        secret = os.environ.get("NUTRITION_SECRET_KEY", "") if secret is None else secret
        self._box: Any = None
        if secret and not secret.startswith(PLACEHOLDER):
            self._box = _Fernet(secret)
        self._offered = tuple(SERVICES)
        self._lock = threading.Lock()
        self._kept: Optional[dict[str, dict[str, str]]] = None

    def keep_with(self, box: Any, offered: Collection[str]) -> None:
        """box: encrypt(bytes) and decrypt(bytes), which raises ValueError for what it didn't seal.
        Only the services in offered can have a key."""
        with self._lock:
            self._box, self._offered, self._kept = box, tuple(s for s in SERVICES if s in offered), None

    @property
    def can_save(self) -> bool:
        return self._box is not None

    def _saved(self) -> dict[str, dict[str, str]]:
        with self._lock:
            if self._kept is None:
                self._kept = {}
                if self._box is not None:
                    try:
                        rows = self.store.saved_keys()
                    except Exception as e:  # noqa: BLE001 - the database being down mustn't cost the keys too
                        log.warning("saved keys not read, using the server's own: %s", type(e).__name__)
                        self._kept = None
                        return {}
                    for name, sealed in rows.items():
                        try:
                            self._kept[name] = json.loads(self._box.decrypt(bytes(sealed)))
                        except ValueError:
                            continue  # sealed with an older key: use the environment
            return self._kept

    def get(self, service: str) -> dict[str, str]:
        """The keys in use. For this service's own calls only."""
        saved = self._saved().get(service, {})
        out = {}
        for field, (_label, env) in SERVICES[service]["fields"].items():
            value = saved.get(field) or os.environ.get(env, "")
            out[field] = "" if value.startswith(PLACEHOLDER) else value
        return out

    def ready(self, service: str) -> bool:
        return all(self.get(service).values())

    def status(self) -> dict:
        saved = self._saved()
        out = []
        for sid in self._offered:
            s = SERVICES[sid]
            now = self.get(sid)
            fields = [{"key": f, "label": label, "set": bool(now[f]),
                       "value": now[f] if (sid, f) in PUBLIC else None}
                      for f, (label, _env) in s["fields"].items()]
            out.append({"id": sid, "name": s["name"], "what": s["what"], "fields": fields,
                        "set": all(now.values()), "from_app": sid in saved,
                        "next": self._next(sid, now)})
        return {"connections": out, "can_save": self.can_save}

    @staticmethod
    def _next(service: str, now: dict[str, str]) -> Optional[str]:
        """What is left to choose once the keys themselves are in."""
        missing = [f for f, v in now.items() if not v]
        return LATER.get((service, missing[0])) if len(missing) == 1 else None

    def check(self, service: str, given: Optional[dict[str, str]] = None) -> dict:
        """Try the keys in use, or these, against the service itself."""
        if service not in self._offered:
            raise Missing("There is no such connection.")
        fields = {**self.get(service), **(given or {})}
        after = self._next(service, fields)
        if not all(fields.values()) and not after:
            return {"id": service, "ok": False, "said": f"{SERVICES[service]['name']} needs a key."}
        try:
            self.tests[service](fields)
        except ValueError as e:
            return {"id": service, "ok": False, "said": words(e)}
        return {"id": service, "ok": True, "said": " ".join(filter(None, (f"{SERVICES[service]['name']} answered.", after)))}

    def save(self, service: str, given: dict[str, str]) -> dict:
        if service not in self._offered:
            raise Missing("There is no such connection.")
        if self._box is None:
            raise Wrong("Saving keys isn't set up yet. Add NUTRITION_SECRET_KEY to your server's config first.")
        known = SERVICES[service]["fields"]
        clean = {k: v.strip() for k, v in given.items() if k in known and v and v.strip()}
        if not clean:
            raise Wrong("Type a new key first.")
        for field, value in clean.items():
            if not re.fullmatch(r"[\x21-\x7e]{1,400}", value):
                raise Wrong(f"The {known[field][0]} has a space or a character that can't be in a key.")
            shape = SHAPE.get((service, field))
            if shape and not re.fullmatch(shape[0], value):
                raise Wrong(shape[1])
        tried = self.check(service, clean)
        if not tried["ok"]:
            raise Wrong(f"{tried['said']} Nothing was changed.")
        merged = {**self._saved().get(service, {}), **clean}
        self.store.save_key(service, self._box.encrypt(json.dumps(merged).encode()))
        self._forget(service)
        return {"id": service, "ok": True, "said": " ".join(filter(None, (f"Saved. {SERVICES[service]['name']} accepted it.", self._next(service, self.get(service)))))}

    def clear(self, service: str) -> dict:
        """Back to the key in the server's own config."""
        if service not in self._offered:
            raise Missing("There is no such connection.")
        self.store.drop_key(service)
        self._forget(service)
        return {"id": service, "ok": True, "said": "Removed. Your server's own key is used again." if self.ready(service) else "Removed."}

    def _forget(self, service: str) -> None:
        with self._lock:
            self._kept = None
        if self.changed:
            self.changed(service)
