"""Stat Check as one program.

Up to four parts, each with a port of its own, in one process:

    analysis  8011  readiness, HRV, trends and the rest (api.py), always on
    food      8016  meals, recipes, pantry and suggestions (food_api.py)
    app       8018  what a phone app talks to, with its login (app_api.py)
    garmin    8014  chest-strap beats and sleep score details, read from Garmin
                    with your key or the collector's sign-in (sleep_scores.py)

STAT_CHECK_PARTS says which of the rest to run: "food", "garmin", or "app",
which needs food and turns it on.

It also watches itself. A part that stops answering for a few minutes, or
stops, ends the whole program, and Docker starts it again. That needs no
access to Docker, unlike a separate repair tool.

    python main.py                         run it
    python main.py check                   is every part answering? (Docker's health check)
    python main.py keys                    what the other containers need, before they start
    python main.py load-foods <zip files>  USDA's generic foods
    python main.py tandoor copy            leaving Tandoor: see tandoor_copy.py
    python main.py reset-password          a new password for the built-in login
"""

from __future__ import annotations

import logging
import os
import secrets
import shutil
import signal
import sys
import threading
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

import alerts
import garmin_key
import kept
import wearables

log = logging.getLogger("stat-check")


@dataclass(frozen=True)
class Part:
    name: str
    module: str
    port: int
    # The app's guard needs the address that really connected.
    proxy_headers: bool = True


PARTS = {p.name: p for p in (Part("analysis", "api", 8011), Part("food", "food_api", 8016), Part("app", "app_api", 8018, False),
                              Part("garmin", "sleep_scores", 8014))}
CHECK_EVERY, ANSWER_WITHIN = 30, 10
MISSES = 5  # in a row, so a slow minute isn't mistaken for a stop
STARTING = 300  # what a slow machine may need before its first answer


def wanted(given: str) -> list[Part]:
    names = {n.strip().lower() for n in given.replace(",", " ").split()}
    if unknown := names - PARTS.keys():
        raise SystemExit(f"STAT_CHECK_PARTS has {', '.join(sorted(unknown))}. Use food, app or garmin.")
    return [p for p in PARTS.values() if p.name == "analysis" or p.name in names or (p.name == "food" and "app" in names)]


def settings(env, food: bool = True) -> None:
    """The parts' own names for what .env says once. An empty line counts as
    not set, and a name that is already set wins."""
    def give(name: str, *values: Optional[str]) -> None:
        if not env.get(name):
            env[name] = next((v for v in values if v), "")
    for name in ("POSTGRES_PASSWORD", "FOOD_DB_PASSWORD"):
        if not env.get(name) and env.get(name + "_FILE"):
            env[name] = Path(env[name + "_FILE"]).read_text().strip()
    for ours, theirs, default in (("HOST", "HOST", "food-db"), ("PORT", "PORT", "5432"), ("NAME", "NAME", "nutrition"),
                                  ("USER", "USER", "nutrition"), ("PASSWORD", "PASSWORD", "")):
        for part in ("NUTRITION", "APP"):
            give(f"{part}_DB_{theirs}", env.get(f"FOOD_DB_{ours}"), default)
    # Only this program uses it unless you set one, so it can change each start.
    give("NUTRITION_API_TOKEN", env.get("FOOD_API_TOKEN"), secrets.token_urlsafe(32))
    if food and not env.get("FOOD_SECRET_KEY"):
        env["FOOD_SECRET_KEY"] = kept.secret(kept.folder() / "secret_key")
    give("NUTRITION_SECRET_KEY", env.get("FOOD_SECRET_KEY"))
    give("APP_SECRET_KEY", env.get("FOOD_SECRET_KEY"))
    env["STAT_CHECK_TZ_FIXED"] = "yes" if env.get("HEALTH_METRICS_TZ") else ""
    give("HEALTH_METRICS_TZ", kept.read().get("timezone"), "UTC")
    give("HEALTH_APP_OIDC_CLIENT_ID", env.get("HEALTH_APP_CLIENT_ID"))
    give("HEALTH_APP_TANDOOR_URL", env.get("TANDOOR_URL"))
    if food:  # its daily totals, as metrics beside sleep and HRV
        give("HEALTH_API_EXTENSION", "food_metrics")
    give("TOKEN_DIR", env.get("GARMIN_FOLDER"), "/tokens")
    give("HEALTH_API_URL", f"http://127.0.0.1:{PARTS['analysis'].port}")
    give("NUTRITION_API_URL", f"http://127.0.0.1:{PARTS['food'].port}")


def demo(env, food: bool = True) -> None:
    """The made-up data, made fresh each day it is used, or removed once it isn't."""
    import demo_data

    now = kept.read()
    if not demo_data.possible(env) or not (now.get("demo") or now.get("demo_day")):
        return
    try:
        if not now.get("demo"):
            demo_data.drop(env)
            kept.change(demo_day=None)
            return
        day = demo_data.today(env["HEALTH_METRICS_TZ"])
        if now.get("demo_day") != day:
            demo_data.make(env)
        demo_data.use(env)
        if now.get("demo_day") != day:
            demo_data.fill(env["HEALTH_METRICS_TZ"])
            if food:
                demo_data.fill_food()
            kept.change(demo_day=day)
        env["STAT_CHECK_DEMO"] = "yes"
    except Exception as e:  # noqa: BLE001 - the real program mustn't be held up by it
        if env.get("POSTGRES_DATABASE", "").endswith("_demo"):  # half made: start over next time
            kept.change(demo_day=None)
            raise SystemExit(f"The made-up data couldn't be loaded ({type(e).__name__}). Trying again.") from None
        log.warning("the made-up data isn't ready (%s)", type(e).__name__)


def demo_on() -> bool:
    return bool(kept.read().get("demo_day"))


def answers(port: int, within: float = ANSWER_WITHIN) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=within) as r:
            return r.status == 200
    except OSError:
        return False


class Watch:
    """Only whether a part answers at all. A database that is down is reported
    by the part itself, and starting again wouldn't bring it back."""

    def __init__(self, parts: list[Part], answering: Callable[[int], bool] = answers, clock: Callable[[], float] = time.monotonic):
        self.parts, self.answering, self.clock = parts, answering, clock
        self.began, self.seen, self.missed = clock(), set(), dict.fromkeys((p.name for p in parts), 0)

    def stuck(self) -> Optional[str]:
        """Look once. The part to give up on, or None."""
        for p in self.parts:
            if self.answering(p.port):
                self.seen.add(p.name)
                self.missed[p.name] = 0
            elif p.name in self.seen or self.clock() - self.began > STARTING:
                self.missed[p.name] += 1
                log.warning("%s didn't answer (%s of %s)", p.name, self.missed[p.name], MISSES)
                if self.missed[p.name] >= MISSES:
                    return p.name
        return None


def run(parts: list[Part]) -> int:
    import uvicorn

    servers = {p.name: uvicorn.Server(uvicorn.Config(f"{p.module}:app", host="0.0.0.0", port=p.port, proxy_headers=p.proxy_headers))
               for p in parts}
    stop, failed = threading.Event(), []

    def serve(name: str) -> None:
        # Each on a thread of its own, with its own event loop and workers, so
        # the app waiting for the other two can't use up what they need.
        try:
            servers[name].run()
        except (Exception, SystemExit):  # uvicorn leaves this way when it can't start
            log.exception("%s failed", name)
        if not stop.is_set():
            failed.append(name)
            stop.set()

    for sign in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sign, lambda *_: stop.set())
    threads = [threading.Thread(target=serve, args=(p.name,), name=p.name, daemon=True) for p in parts]
    for t in threads:
        t.start()
    if any(p.name == "analysis" for p in parts) and not os.environ.get("STAT_CHECK_DEMO"):
        port = next(p.port for p in parts if p.name == "analysis")
        threading.Thread(target=alerts.watch, args=(stop, port), name="alerts", daemon=True).start()
        threading.Thread(target=wearables.watch, args=(stop,), name="wearables", daemon=True).start()
        threading.Thread(target=garmin_key.watch, args=(stop,), name="garmin-key", daemon=True).start()
    if any(p.name == "garmin" for p in parts):
        import rr_extractor

        rr_extractor.instead = garmin_key.client
    watch = Watch(parts)
    while not stop.wait(CHECK_EVERY):
        if stuck := watch.stuck():
            failed.append(stuck)
            break
    stop.set()
    alerts.stopping(failed[0] if failed else "")
    if failed:
        log.error("%s stopped answering, so Stat Check is starting again.", failed[0])
    for s in servers.values():
        s.should_exit = True
    until = time.monotonic() + 8  # Docker waits 10 seconds
    for t in threads:
        t.join(max(0.0, until - time.monotonic()))
    return 1 if failed else 0


def main(argv: list[str]) -> int:
    logging.basicConfig(level=os.environ.get("LOG_LEVEL") or "INFO")
    parts = wanted(os.environ.get("STAT_CHECK_PARTS", ""))
    if argv == ["keys"]:
        # Read by the database's container, which runs as somebody else.
        if garmin := os.environ.get("GARMIN_FOLDER"):
            shutil.copy(Path(__file__).with_name("collector.py"), garmin)
        return 0 if kept.secret(Path(os.environ["POSTGRES_PASSWORD_FILE"]), 0o644) else 1
    settings(os.environ, any(p.name == "food" for p in parts))
    if not argv:
        import backup

        alerts.starting()
        backup.tidy()
        backup.finish(os.environ)
        demo(os.environ, any(p.name == "food" for p in parts))
        if garmin := os.environ.get("GARMIN_FOLDER"):
            kept.write(Path(garmin) / "timezone", os.environ["HEALTH_METRICS_TZ"])
        if os.environ.get("STAT_CHECK_DEMO"):  # Garmin's data mustn't land among the made-up
            parts = [p for p in parts if p.name != "garmin"]
        log.info("Starting: %s", ", ".join(p.name for p in parts))
        code = run(parts)
        logging.shutdown()
        sys.stdout.flush()
        os._exit(code)  # a stuck thread mustn't keep it alive
    if argv == ["check"]:
        if demo_on():
            parts = [p for p in parts if p.name != "garmin"]
        return 0 if all(answers(p.port, 4) for p in parts) else 1
    if argv[0] == "tandoor":
        import tandoor_copy

        return tandoor_copy.command(argv[1:])
    if argv[0] == "load-foods" and len(argv) > 1:
        import nutrition_fdc_import

        nutrition_fdc_import.main(argv[1:])
        return 0
    if argv == ["reset-password"]:
        import accounts

        accounts.reset()
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
