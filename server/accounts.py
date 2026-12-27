"""The built-in login: one account, and the devices signed in to it.

Passwords are kept as scrypt hashes and sign-ins as SHA-256 hashes of random
tokens, so a copy of the database lets nobody in. The second step (codes from
an authenticator app) needs its secret itself, so that is encrypted with
APP_SECRET_KEY, which only the server's settings hold. A device holds an access
token for an hour and a refresh token that is replaced each time it is used.

Forgotten password or lost authenticator: docker exec -it stat-check-app python accounts.py reset
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets
import threading
import time
from collections import deque
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

ACCESS = timedelta(hours=1)
REFRESH = timedelta(days=90)  # from the last use
PASSWORD_MIN, PASSWORD_MAX = 12, 200
_HASHING = threading.Semaphore(1)  # each takes 128 MB

SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
    id          serial PRIMARY KEY,
    name        text NOT NULL,
    password    text NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS accounts_name_idx ON accounts (lower(name));
-- The authenticator's secret, encrypted, and the last code used, which can't
-- be used again.
ALTER TABLE accounts ADD COLUMN IF NOT EXISTS second_step bytea;
ALTER TABLE accounts ADD COLUMN IF NOT EXISTS second_used bigint NOT NULL DEFAULT 0;
CREATE TABLE IF NOT EXISTS sign_ins (
    id             serial PRIMARY KEY,
    account_id     integer NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    device         text NOT NULL,
    access_hash    bytea NOT NULL UNIQUE,
    access_until   timestamptz NOT NULL,
    refresh_hash   bytea NOT NULL UNIQUE,
    refresh_until  timestamptz NOT NULL,
    -- The refresh token before this one. It still works until the device has
    -- used what replaced it, in case that answer never arrived.
    old_hash       bytea,
    arrived        boolean NOT NULL DEFAULT false,
    created_at     timestamptz NOT NULL DEFAULT now(),
    seen_at        timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS sign_ins_old_idx ON sign_ins (old_hash);
"""


class Refused(ValueError):
    """What was typed can't be used. said is written for them."""

    def __init__(self, said: str):
        super().__init__(said)
        self.said = said


class Unavailable(Exception):
    """The database didn't answer, so nobody can be checked."""


def _digest(token: str) -> bytes:
    return hashlib.sha256(token.encode("utf-8", "surrogatepass")).digest()


def _scrypt(password: str, salt: bytes) -> bytes:
    with _HASHING:
        return hashlib.scrypt(password.encode("utf-8", "surrogatepass"), salt=salt, n=2**17, r=8, p=1, maxmem=2**28, dklen=32)


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    return f"scrypt17${salt.hex()}${_scrypt(password, salt).hex()}"


def password_matches(password: str, kept: str) -> bool:
    _, salt, want = kept.split("$")
    return hmac.compare_digest(_scrypt(password, bytes.fromhex(salt)), bytes.fromhex(want))


NOBODY = "scrypt17$" + "00" * 16 + "$" + "00" * 32  # a wrong name takes as long as a wrong password


def clean_account(name: str, password: str) -> tuple[str, str]:
    name = " ".join(name.split())
    if not 1 <= len(name) <= 60 or not name.isprintable():
        raise Refused("Choose a name of up to 60 ordinary characters.")
    if not PASSWORD_MIN <= len(password) <= PASSWORD_MAX:
        raise Refused(f"The password needs {PASSWORD_MIN} to {PASSWORD_MAX} characters. A few random words work well.")
    if password.casefold() == name.casefold() or len(set(password)) < 5:
        raise Refused("That password is too easy to guess.")
    return name, password


def new_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode()


def code_at(secret: str, step: int) -> str:
    """RFC 6238: six digits, a new one every 30 seconds."""
    mac = hmac.new(base64.b32decode(secret), step.to_bytes(8, "big"), hashlib.sha1).digest()
    at = mac[-1] & 15
    return f"{(int.from_bytes(mac[at:at + 4], 'big') & 0x7FFFFFFF) % 1_000_000:06d}"


def step_of(secret: str, code: str, now: Optional[float] = None) -> Optional[int]:
    """Which 30 seconds a code is for: now, or one either side for a clock
    that's a little off."""
    code, at = "".join(code.split()), int((time.time() if now is None else now) // 30)
    found = [s for s in (at - 1, at, at + 1) if hmac.compare_digest(code_at(secret, s).encode(), code.encode())]
    return found[-1] if found else None


class Accounts:
    def __init__(self, conninfo: Optional[str] = None, secret: Optional[str] = None):
        self._secret = os.environ.get("APP_SECRET_KEY", "") if secret is None else secret
        self.conninfo = conninfo or " ".join(f"{k}='{str(v).replace(chr(92), chr(92) * 2).replace(chr(39), chr(92) + chr(39))}'" for k, v in {
            "host": os.environ.get("APP_DB_HOST", "localhost"), "port": os.environ.get("APP_DB_PORT", "5432"),
            "dbname": os.environ.get("APP_DB_NAME", "nutrition"), "user": os.environ.get("APP_DB_USER", "nutrition"),
            "password": os.environ.get("APP_DB_PASSWORD", ""), "connect_timeout": "5"}.items())
        self._ready = False
        self._lock = threading.Lock()

    def _connect(self) -> Any:
        import psycopg
        from psycopg.rows import dict_row

        try:
            conn = psycopg.connect(self.conninfo, row_factory=dict_row)
            with self._lock:
                if not self._ready:
                    conn.execute(SCHEMA)
                    conn.commit()
                    self._ready = True
            return conn
        except psycopg.Error as e:
            raise Unavailable(type(e).__name__) from None

    def exists(self) -> bool:
        with self._connect() as conn:
            return conn.execute("SELECT 1 FROM accounts LIMIT 1").fetchone() is not None

    def create_first(self, name: str, password: str) -> None:
        """The only account. LookupError if there is one already."""
        name, password = clean_account(name, password)
        hashed = hash_password(password)
        with self._connect() as conn:
            conn.execute("LOCK TABLE accounts IN EXCLUSIVE MODE")
            if conn.execute("SELECT 1 FROM accounts LIMIT 1").fetchone():
                raise LookupError("There is an account already.")
            conn.execute("INSERT INTO accounts (name, password) VALUES (%s, %s)", (name, hashed))

    def check_password(self, name: str, password: str) -> Optional[int]:
        name, row = " ".join(name.split()), None
        if name.isprintable() and len(name) <= 60:  # nobody else can have an account
            with self._connect() as conn:
                row = conn.execute("SELECT id, password FROM accounts WHERE lower(name) = lower(%s)", (name,)).fetchone()
        ok = password_matches(password[:PASSWORD_MAX + 1], row["password"] if row else NOBODY)
        return row["id"] if row and ok else None

    def set_password(self, account_id: int, password: str, keep: Optional[int] = None) -> None:
        """Signs every device out, but for the sign-in given as keep."""
        with self._connect() as conn:
            name = conn.execute("SELECT name FROM accounts WHERE id = %s", (account_id,)).fetchone()["name"]
        clean_account(name, password)
        hashed = hash_password(password)
        with self._connect() as conn:
            conn.execute("UPDATE accounts SET password = %s WHERE id = %s", (hashed, account_id))
            conn.execute("DELETE FROM sign_ins WHERE account_id = %s AND id IS DISTINCT FROM %s", (account_id, keep))

    # the second step ---------------------------------------------------------
    @property
    def can_second(self) -> bool:
        return bool(self._secret)

    def _box(self) -> Any:
        from cryptography.fernet import Fernet

        return Fernet(base64.urlsafe_b64encode(hashlib.sha256(b"app-server second step:" + self._secret.encode()).digest()))

    def _second(self, conn: Any, account_id: int) -> Optional[bytes]:
        row = conn.execute("SELECT second_step FROM accounts WHERE id = %s", (account_id,)).fetchone()
        return row and row["second_step"]

    def has_second(self, account_id: int) -> bool:
        with self._connect() as conn:
            return self._second(conn, account_id) is not None

    def turn_on_second(self, account_id: int, secret: str, code: str) -> bool:
        """Only with a code from the app that was just given the secret."""
        step = step_of(secret, code)
        if step is None or not self.can_second:
            return False
        with self._connect() as conn:
            conn.execute("UPDATE accounts SET second_step = %s, second_used = %s WHERE id = %s",
                         (self._box().encrypt(secret.encode()), step, account_id))
        return True

    def turn_off_second(self, account_id: int) -> None:
        with self._connect() as conn:
            conn.execute("UPDATE accounts SET second_step = NULL, second_used = 0 WHERE id = %s", (account_id,))

    def check_second(self, account_id: int, code: str) -> bool:
        """Each code works once. A secret that can't be read, because
        APP_SECRET_KEY changed, lets nobody by."""
        from cryptography.fernet import InvalidToken

        with self._connect() as conn:
            kept = self._second(conn, account_id)
            try:
                step = step_of(self._box().decrypt(bytes(kept)).decode(), code) if kept and self.can_second else None
            except InvalidToken:
                step = None
            return step is not None and conn.execute(
                "UPDATE accounts SET second_used = %s WHERE id = %s AND second_used < %s", (step, account_id, step)).rowcount == 1

    # devices ---------------------------------------------------------------
    @staticmethod
    def _tokens() -> tuple[dict, tuple]:
        access, refresh, now = secrets.token_urlsafe(32), secrets.token_urlsafe(32), datetime.now(timezone.utc)
        return ({"access_token": access, "refresh_token": refresh, "token_type": "bearer", "expires_in": int(ACCESS.total_seconds())},
                (_digest(access), now + ACCESS, _digest(refresh), now + REFRESH))

    def sign_in(self, account_id: int, device: str) -> dict:
        out, kept = self._tokens()
        with self._connect() as conn:
            conn.execute("DELETE FROM sign_ins WHERE refresh_until < now()")
            conn.execute("""INSERT INTO sign_ins (account_id, device, access_hash, access_until, refresh_hash, refresh_until)
                            VALUES (%s, %s, %s, %s, %s, %s)""", (account_id, device, *kept))
        return out

    def refresh(self, token: str) -> Optional[dict]:
        """New tokens, or None if this one is over. One that was already
        replaced, by something the device went on to use, has been copied:
        that sign-in ends for whoever holds it."""
        given = _digest(token)
        with self._connect() as conn:
            row = conn.execute("""SELECT id, refresh_hash, arrived FROM sign_ins
                                  WHERE (refresh_hash = %s OR old_hash = %s) AND refresh_until > now() FOR UPDATE""", (given, given)).fetchone()
            if row is None:
                return None
            if row["refresh_hash"] != given and row["arrived"]:
                conn.execute("DELETE FROM sign_ins WHERE id = %s", (row["id"],))
                return None
            out, kept = self._tokens()
            conn.execute("""UPDATE sign_ins SET access_hash = %s, access_until = %s, refresh_hash = %s, refresh_until = %s,
                            old_hash = %s, arrived = false, seen_at = now() WHERE id = %s""", (*kept, given, row["id"]))
            return out

    def who(self, token: str) -> Optional[tuple[str, int, int]]:
        """(name, account, sign-in) for a good access token."""
        with self._connect() as conn:
            row = conn.execute("""SELECT a.name, a.id AS account_id, s.id, s.arrived, s.seen_at < now() - interval '5 minutes' AS stale
                                  FROM sign_ins s JOIN accounts a ON a.id = s.account_id
                                  WHERE s.access_hash = %s AND s.access_until > now()""", (_digest(token),)).fetchone()
            if row is None:
                return None
            if not row["arrived"] or row["stale"]:
                conn.execute("UPDATE sign_ins SET arrived = true, seen_at = now() WHERE id = %s", (row["id"],))
            return row["name"], row["account_id"], row["id"]

    def devices(self, account_id: int) -> list[dict]:
        with self._connect() as conn:
            return conn.execute("""SELECT id, device, created_at, seen_at FROM sign_ins
                                   WHERE account_id = %s AND refresh_until > now() ORDER BY seen_at DESC""", (account_id,)).fetchall()

    def remove_device(self, account_id: int, sign_in_id: int) -> bool:
        with self._connect() as conn:
            return conn.execute("DELETE FROM sign_ins WHERE id = %s AND account_id = %s", (sign_in_id, account_id)).rowcount == 1


class Throttle:
    """Wrong guesses: a few from one address, then more from everywhere, and
    then nobody can try for a while. Devices already signed in aren't affected."""

    def __init__(self, each: int = 6, overall: int = 40, seconds: int = 900, clock=time.monotonic):
        self.each, self.overall, self.seconds, self.clock = each, overall, seconds, clock
        self._wrong: deque[tuple[float, str]] = deque()
        self._lock = threading.Lock()

    def take(self, address: str) -> bool:
        """Counts a try before it is checked, so many at once can't slip by."""
        with self._lock:
            now = self.clock()
            while self._wrong and self._wrong[0][0] < now - self.seconds:
                self._wrong.popleft()
            if len(self._wrong) >= self.overall or sum(a == address for _, a in self._wrong) >= self.each:
                return False
            self._wrong.append((now, address))
            return True

    def right(self, address: str) -> None:
        with self._lock:
            self._wrong = deque(x for x in self._wrong if x[1] != address)


def _reset() -> None:
    import getpass

    accounts = Accounts()
    with accounts._connect() as conn:
        row = conn.execute("SELECT id, name FROM accounts ORDER BY id LIMIT 1").fetchone()
    if row is None:
        raise SystemExit("There is no account yet. Open /setup to make one.")
    new = getpass.getpass(f"New password for {row['name']}: ")
    if new != getpass.getpass("Again: "):
        raise SystemExit("Those don't match. Nothing was changed.")
    try:
        accounts.set_password(row["id"], new)
        accounts.turn_off_second(row["id"])
    except Refused as e:
        raise SystemExit(e.said) from None
    print("Changed. Every device has to sign in again, and the second step is off until you turn it back on.")


if __name__ == "__main__":
    import sys

    if sys.argv[1:] != ["reset"]:
        raise SystemExit("Usage: python accounts.py reset")
    _reset()
