"""What this install keeps for itself in its data volume, so none of it has to
be typed into a file: the key that encrypts saved keys, and what the setup page
was told about the server. The environment always wins over it.
"""

from __future__ import annotations

import json
import logging
import os
import secrets
import signal
import threading
from pathlib import Path

log = logging.getLogger("stat-check")
_lock = threading.Lock()


def folder() -> Path:
    return Path(os.environ.get("STAT_CHECK_DATA") or "/data")


def write(path: Path, text: str, mode: int = 0o600) -> None:
    """All of it or none: a power cut mustn't leave half a key."""
    new = path.with_name(path.name + ".new")
    fd = os.open(new, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, "w") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(new, path)


def secret(path: Path, mode: int = 0o600) -> str:
    """Made once, then the same every time. Empty if it can't be kept: one that
    changed at each start would lock away everything it had encrypted."""
    try:
        if not path.exists():
            write(path, secrets.token_hex(32), mode)
        return path.read_text().strip()
    except OSError as e:
        log.warning("%s can't be kept here (%s).", path.name, type(e).__name__)
        return ""


def read() -> dict:
    try:
        got = json.loads((folder() / "server.json").read_text())
        return got if isinstance(got, dict) else {}
    except (OSError, ValueError):
        return {}


def change(**given) -> None:
    with _lock:
        write(folder() / "server.json", json.dumps({**read(), **given}), 0o600)


def restart(after: float = 1.0) -> None:
    """Ends the program, once the page saying so has gone out. Docker starts it again."""
    t = threading.Timer(after, os.kill, (os.getpid(), signal.SIGTERM))
    t.daemon = True
    t.start()
