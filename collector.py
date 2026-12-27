"""Runs garmin-grafana's collector inside its own, unchanged container.

It waits until someone has signed in on the settings page, fetches their last
90 days, and then keeps up. It starts over when they sign in again and when the
clocks change, and says how it is going in status.json. It is copied into that
container's volume (python main.py keys), which has none of Stat Check in it.
"""

import json
import os
import signal
import subprocess
import sys
import threading
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

HISTORY_DAYS = 90
AGAIN = 300  # after a failure, so Garmin isn't asked over and over
LOOK = 5
REFUSED = "login information not present"  # what it says when the saved sign-in no longer works
FETCHED = "health metrics for date "


def ahead(zone: str):
    """How far that time zone is from UTC right now."""
    try:
        return datetime.now(ZoneInfo(zone)).utcoffset() if zone else None
    except (KeyError, ValueError, OSError):  # one this container doesn't know
        return None


class Collector:
    def __init__(self, folder: Path, command: list, look: float = LOOK, again: float = AGAIN):
        self.folder, self.command, self.look, self.again = folder, command, look, again
        self.child = None
        self.state, self.told = "waiting", 0.0

    def _text(self, name: str) -> str:
        try:
            return (self.folder / name).read_text().strip()
        except OSError:
            return ""

    def _keep(self, name: str, text: str) -> None:
        new = self.folder / (name + ".new")
        new.write_text(text)
        os.replace(new, self.folder / name)

    def who(self) -> str:
        """Different after each sign-in. Empty while nobody is signed in."""
        return self._text("signed-in") if self._text("garmin_tokens.json") else ""

    def setup(self) -> tuple:
        """What to start over for. The collector reads the clock's offset only when it
        starts. An hour out, it moves on to the next day early and misses the last steps."""
        zone = self._text("timezone")
        return self.who(), zone, ahead(zone)

    def tell(self, state: str = "") -> None:
        """state, or just that this is still running."""
        if state and state != self.state or time.time() - self.told > 60 or not self.told:
            self.state, self.told = state or self.state, time.time()
            self._keep("status.json", json.dumps({"state": self.state, "at": self.told, "back_to": self.progress()[1]}))

    def progress(self) -> tuple:
        """(whether all the history is in, the day it has got back to)."""
        try:
            kept = json.loads(self._text("history.json") or "{}")
        except ValueError:
            kept = {}
        return (bool(kept.get("done")), kept.get("day")) if kept.get("who") == self.who() else (False, None)

    def wait(self, seconds: float, setup: tuple) -> None:
        """Up to so long, or until any of that changes."""
        until = time.monotonic() + seconds
        while time.monotonic() < until and self.setup() == setup:
            self.tell()
            time.sleep(self.look)

    def _listen(self, who: str, said: dict) -> None:
        for line in self.child.stdout:
            sys.stdout.write(line)
            sys.stdout.flush()
            if REFUSED in line:
                said["refused"] = True
            if said["history"] and FETCHED in line and "Success" in line:
                day = line.split(FETCHED, 1)[1][:10]
                self._keep("history.json", json.dumps({"who": who, "day": day, "done": False}))
                self.told = 0.0

    def once(self) -> None:
        setup = self.setup()
        who, zone, _ = setup
        if not who:
            self.tell("waiting")
            time.sleep(self.look)
            return
        done, day = self.progress()
        env = {**os.environ, "TOKEN_DIR": str(self.folder)}
        if os.environ.get("POSTGRES_PASSWORD_FILE"):
            env["POSTGRES_PASSWORD"] = Path(os.environ["POSTGRES_PASSWORD_FILE"]).read_text().strip()
        if zone:
            env["USER_TIMEZONE"] = zone
        if not done:  # newest day first; after a stop it goes on from where it was
            env["MANUAL_START_DATE"] = (date.today() - timedelta(days=HISTORY_DAYS)).isoformat()
            env["MANUAL_END_DATE"] = max(day or date.today().isoformat(), env["MANUAL_START_DATE"])
        said = {"refused": False, "history": not done}
        self.tell("collecting" if done else "history")
        self.child = subprocess.Popen(self.command, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, text=True, errors="replace")
        ears = threading.Thread(target=self._listen, args=(who, said), daemon=True)
        ears.start()
        while self.child.poll() is None and self.setup() == setup:
            self.tell()
            time.sleep(self.look)
        self.stop()
        ears.join(5)
        if self.setup() != setup:
            return
        if said["refused"]:
            self.tell("refused")
            self.wait(float("inf"), setup)
        elif not done and self.child.returncode == 0:
            self._keep("history.json", json.dumps({"who": who, "day": self.progress()[1], "done": True}))
        else:
            self.tell("again")
            self.wait(self.again, setup)

    def stop(self) -> None:
        if self.child and self.child.poll() is None:
            self.child.terminate()
            try:
                self.child.wait(8)
            except subprocess.TimeoutExpired:
                self.child.kill()
                self.child.wait()


def main() -> None:
    collector = Collector(Path(os.environ.get("GARMIN_FOLDER") or "/garmin"), [sys.executable, "-u", "garmin_grafana/garmin_fetch.py"])

    def leave(*_):
        collector.stop()
        os._exit(0)
    signal.signal(signal.SIGTERM, leave)
    signal.signal(signal.SIGINT, leave)
    while True:
        collector.once()


if __name__ == "__main__":
    main()
