"""Signs in to Garmin Connect once, for the collector (collector.py).

The password goes to Garmin and is then forgotten. What is kept is what Garmin
gives back, in a folder only this and the collector can read. Garmin's own
words about a failure can hold addresses and page contents, so they stay in the
log.
"""

from __future__ import annotations

import json
import logging
import secrets
import time
from pathlib import Path
from typing import Any, Callable, Optional

log = logging.getLogger("stat-check-app")
WRONG = "Garmin didn't accept that email and password."
WRONG_CODE = "Garmin didn't accept that code. Check it, or start again for a new one."
BUSY = "Garmin is refusing sign-ins from here for now. Wait an hour, then try once."
DOWN = "Garmin didn't answer the way it should. Try again later."
QUIET_AFTER = 180  # seconds without a word from the collector


class CantSignIn(Exception):
    def __init__(self, said: str):
        super().__init__(said)
        self.said = said


def _garmin(email: str, password: str) -> Any:
    from garminconnect import Garmin

    return Garmin(email, password, return_on_mfa=True)


class GarminLink:
    def __init__(self, folder: str, make: Callable[[str, str], Any] = _garmin):
        self.folder, self.make = Path(folder), make

    def _ask(self, fn: Callable, *args, refused: str) -> Any:
        from garminconnect import GarminConnectAuthenticationError, GarminConnectTooManyRequestsError

        try:
            return fn(*args)
        except GarminConnectAuthenticationError:
            raise CantSignIn(refused) from None
        except GarminConnectTooManyRequestsError:
            raise CantSignIn(BUSY) from None
        except Exception as e:  # noqa: BLE001 - the library lets several kinds through
            log.warning("Garmin sign-in failed: %s", type(e).__name__)
            raise CantSignIn(DOWN) from None

    def start(self, email: str, password: str) -> Optional[tuple]:
        """None once it's done, or what finish() needs when Garmin has sent a code."""
        garmin = self.make(email, password)
        state, more = self._ask(garmin.login, refused=WRONG)
        if state == "needs_mfa":
            garmin.password = None
            return garmin, more
        self._save(garmin)
        return None

    def finish(self, waiting: tuple, code: str) -> None:
        self._ask(waiting[0].resume_login, waiting[1], code, refused=WRONG_CODE)
        self._save(waiting[0])

    def _save(self, garmin: Any) -> None:
        try:
            garmin.client.dump(str(self.folder))
            self._mark(secrets.token_hex(8))
        except OSError:
            raise CantSignIn("This server has nowhere to keep the sign-in. Check its garmin volume.") from None

    def _mark(self, who: str) -> None:
        """Tells the collector to start over."""
        new = self.folder / "signed-in.new"
        new.write_text(who)
        new.replace(self.folder / "signed-in")

    def forget(self) -> None:
        for name in ("signed-in", "garmin_tokens.json", "history.json"):
            (self.folder / name).unlink(missing_ok=True)

    def status(self) -> tuple[bool, str]:
        """(signed in, how it is going)."""
        if not (self.folder / "signed-in").exists():
            return False, "Not connected."
        try:
            now = json.loads((self.folder / "status.json").read_text())
        except (OSError, ValueError):
            now = {}
        if time.time() - (now.get("at") or 0) > QUIET_AFTER:
            return True, "Signed in, but the collector isn't running. Check that its container (garmin) is up."
        back = f" It has got back to {now['back_to']}." if now.get("back_to") else ""
        return True, {
            "history": f"Connected. It is fetching your last 90 days, newest first, which usually takes 10 to 20 minutes.{back}",
            "collecting": "Connected. New data arrives a few minutes after your watch syncs.",
            "refused": "Garmin ended the sign-in. Sign in again below.",
            "again": "Connected, but the last try failed. It tries again every 5 minutes, and its log has the details.",
        }.get(now.get("state", ""), "Signed in. The collector is starting. Open this page again in a minute to see how it is going.")
