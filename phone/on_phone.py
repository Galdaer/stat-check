"""Stat Check inside a phone app, with no server. See docs/ON_A_PHONE.md.

    start(folder, timezone, foods, shrink, safe)   once, before anything else
    ask(verb, path, body)            what the app server would have answered
    photo(key)                       a picture's bytes, or None
    save(to)                         everything, as one zip file (phone_backup.py)
    look(file)                       the day such a file was made, or why it can't be used
    bring_back(file)                 takes one. It is put in place at the next start
    said()                           what came of that, once

Everything is kept in `folder`. Nothing listens on the network: the three parts
are called straight from here, with the same code a server runs.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import logging
import os
import secrets
import shutil
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import parse_qsl, unquote, urlsplit

log = logging.getLogger("stat-check")
WENT_WRONG = "Something went wrong in the app."
WAITING = "restore.zip"
PICTURE_SIDE = 1200  # pixels: plenty for a phone, and Android only backs up 25 MB of an app
_app: Any = None
_food: Any = None
_starting = threading.Lock()
# A server's database lets changes wait for each other. Here they take turns.
_changing = threading.RLock()


def _settings(folder: Path, timezone: str) -> dict[str, str]:
    kept = folder / "stat-check"
    kept.mkdir(parents=True, exist_ok=True)
    return {
        "DATABASE_BACKEND": "sqlite", "SQLITE_PATH": str(kept / "health.db"),
        "FOOD_SQLITE_DIR": str(kept), "NUTRITION_DB_NAME": "food", "STAT_CHECK_DATA": str(kept),
        "HEALTH_METRICS_TZ": timezone, "HEALTH_APP_TZ": timezone, "NUTRITION_TZ": timezone,
        # Nobody can call it from outside, so these only have to be there.
        "NUTRITION_API_TOKEN": secrets.token_urlsafe(32), "HEALTH_API_KEY": "",
        # The phone's own lock is the login. An issuer turns the built-in one off.
        "HEALTH_APP_OIDC_ISSUER": "https://none.invalid",
        "RESTAURANT_CHARTS": "off",
    }


def load_foods(store: Any, packed: str) -> int:
    """USDA's generic foods and cooking losses, from pack_foods.py's file. Only when that file is
    new, and a food already saved is left alone. The number of foods read."""
    import kept

    this = hashlib.sha256(Path(packed).read_bytes()).hexdigest()[:16]
    if kept.read().get("foods") == this:
        return 0
    with gzip.open(packed, "rt", encoding="utf-8") as f:
        got = json.load(f)
    store.add_fdc_foods(got["foods"])
    if not store.retention_count():
        store.load_retention(got["retention"])
    kept.change(foods=this)
    return len(got["foods"])


def _put_back() -> None:
    """The backup that was picked before this start, if any. Nothing has the files open yet."""
    import backup
    import kept
    import phone_backup

    file = kept.folder() / WAITING
    if not file.exists():
        return
    said = {}
    try:
        told = phone_backup.load(file, _files()[0], _files()[1])
        day = datetime.fromisoformat(told["saved"])
        said = {"done": f"Your data from {day:%B} {day.day}, {day.year} is back."}
    except backup.Bad as e:
        said = {"problem": e.said + " Nothing was changed."}
    now = kept.read()
    kept.change(data_said=said, **({"foods": None} if "done" in said else {}),
                # What the backup misses is read again from the phone's health store.
                **({"wearables_now": {"state": "history"}} if "done" in said and now.get("wearables") else {}))
    file.unlink()


def _files() -> tuple[str, str]:
    return str(Path(os.environ["FOOD_SQLITE_DIR"]) / f"{os.environ['NUTRITION_DB_NAME']}.db"), os.environ["SQLITE_PATH"]


def save(to: str) -> None:
    """Changes wait until it's written, so the two files are from one moment."""
    import phone_backup

    with _changing:
        phone_backup.save(*_files(), to, os.environ["HEALTH_METRICS_TZ"])


def look(file: str) -> str:
    """{"saved"}, the day it was made, or {"problem"} in words for the person."""
    import backup

    try:
        return json.dumps({"saved": backup.check(file)["saved"]})
    except backup.Bad as e:
        return json.dumps({"problem": e.said})


def bring_back(file: str) -> str:
    """The same, and it takes the place of everything here once the app is started again."""
    import backup
    import kept

    try:
        with open(file, "rb") as f:
            told = backup.check(f)
        os.replace(shutil.copyfile(file, kept.folder() / (WAITING + ".new")), kept.folder() / WAITING)
        return json.dumps({"saved": told["saved"]})
    except backup.Bad as e:
        return json.dumps({"problem": e.said})
    except OSError:
        return json.dumps({"problem": "This phone has no room for it."})


def said() -> str:
    import kept

    told = kept.read().get("data_said") or {}
    if told:
        kept.change(data_said=None)
    return json.dumps(told)


def _inside(name: str, app: Any, wins: Any, app_wins: Any, upstream: type[Exception]) -> Callable:
    """What app_api.client() does over HTTP, without the HTTP."""
    def call(verb: str, path: str, params: Optional[dict], body: Optional[dict]) -> Any:
        won: list[dict] = []
        token = app_wins.set(won)
        try:
            status, out = app.call(verb, path, {k: v for k, v in (params or {}).items() if v is not None}, body)
        except Exception:  # noqa: BLE001 - a server answers 500 and writes it down
            log.exception("%s %s", verb, path)
            status, out = 500, {}
        finally:
            app_wins.reset(token)
        if status >= 400:
            detail = out.get("detail") if isinstance(out, dict) else None
            raise upstream(status, detail if isinstance(detail, str) else f"{name} returned an error ({status}).")
        if won and (here := wins.get()) is not None:
            here.append({"titles": [t for w in won for t in w["titles"]], "level": max((w["level"] or 0 for w in won)) or None})
        return out
    return call


def _pictures(shrink: Any) -> None:
    """Python's picture library isn't in the app. The phone has its own: shrink.jpeg(bytes, longest side,
    least side) gives a JPEG, or nothing for what isn't a picture or is smaller than that."""
    import tandoor_picture
    from said import Wrong

    def as_jpeg(data: bytes, longest: int, least: int = 0) -> bytes:
        got = bytes(shrink.jpeg(data, min(longest, PICTURE_SIDE), least) or b"")
        if not got:
            raise Wrong("That isn't a picture this phone can read")
        return got
    tandoor_picture.as_jpeg = as_jpeg


class _Safe:
    """The phone's key store, which does the encrypting. safe.seal(bytes) gives bytes. safe.open(bytes) gives them
    back, or nothing if it can't, as when the phone's key is gone."""

    def __init__(self, safe: Any):
        self._safe = safe

    def encrypt(self, plain: bytes) -> bytes:
        return bytes(self._safe.seal(plain))

    def decrypt(self, sealed: bytes) -> bytes:
        got = self._safe.open(sealed)
        if got is None:
            raise ValueError
        return bytes(got)


KEYS = ("usda",)  # what a phone can use a key for so far


def _usda(fdc: Any) -> None:
    """Without a key there is nothing to ask, so a search that finds nothing says just that."""
    search, by_barcode = fdc.search, fdc.by_barcode
    fdc.search = lambda *a, **k: search(*a, **k) if fdc.api_key else []
    fdc.by_barcode = lambda code: by_barcode(code) if fdc.api_key else None


def start(folder: str, timezone: str, foods: str = "", shrink: Any = None, safe: Any = None) -> int:
    """Ready to answer once this returns. The first time, it also loads the foods."""
    global _app, _food
    with _starting:
        if _app is not None:
            return 0
        os.environ.update(_settings(Path(folder), timezone))
        _put_back()
        # The food service looks for the cooking losses as it starts, and would ask USDA for them.
        from nutrition_db import PostgresStore

        new = load_foods(PostgresStore(), foods) if foods else 0
        import food_api
        import health_app_core as core
        import nutrition_quests
        from api import app as analysis  # with the chest strap pages, which statcheck.web alone lacks

        import app_api

        if shrink is not None:
            _pictures(shrink)
        for name in ("", "nutrition-api"):  # a phone's log can be read by others, so only what went wrong
            logging.getLogger(name).setLevel(logging.WARNING)

        food_api._keys.keep_with(_Safe(safe) if safe is not None else None, KEYS if safe is not None else ())
        _usda(food_api._fdc)
        app_api.stat = _inside("Stat Check", analysis, core.WINS, nutrition_quests.APP_WINS, core.Upstream)
        app_api.food = _inside("The nutrition service", food_api.app, core.WINS, nutrition_quests.APP_WINS, core.Upstream)
        _app, _food = app_api.app, food_api
        return new


def _answer(verb: str, path: str, body: Optional[dict]) -> dict:
    import health_app_core as core

    at = urlsplit(path)
    won: list[dict] = []
    token = core.WINS.set(won)
    try:
        status, out = _app.call(verb, "/api/" + unquote(at.path).lstrip("/"), dict(parse_qsl(at.query, keep_blank_values=True)), body)
    except Exception:  # noqa: BLE001 - as a server would
        log.exception("%s %s", verb, at.path)
        status, out = 500, {"detail": WENT_WRONG}
    finally:
        core.WINS.reset(token)
    if verb == "POST" and at.path.strip("/") == "phone-health" and status < 400:
        _food.get_service().forget_readings()  # or a new weigh-in would show up to half a minute later
    return {"status": status, "body": out, "won": won[-1] if won else None}


def ask(verb: str, path: str, body: str = "") -> str:
    """`path` is what follows /api/ on a server, with any query. JSON in, and {status, body, won} out."""
    given = json.loads(body) if body else None
    if verb == "GET":
        return json.dumps(_answer(verb, path, None), ensure_ascii=False)
    with _changing:
        return json.dumps(_answer(verb, path, given), ensure_ascii=False)


def photo(key: str) -> Optional[bytes]:
    """Never worth an error on screen."""
    try:
        got = _food.get_service().photo(key)
        return bytes(got[0]) if got else None
    except Exception as e:  # noqa: BLE001
        log.info("no picture: %s", type(e).__name__)
        return None
