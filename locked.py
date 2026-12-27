"""A file only its password opens. Phone apps lock the backup they save this way.

    STATLOCK1 | rounds, 4 bytes | salt, 16 bytes | parts

The key is PBKDF2-HMAC-SHA256 of the password's SHA-256 in hex, so letters outside
ASCII give the same key everywhere. Each part is up to 1 MiB, locked with AES-256-GCM.
Its nonce is its number, which is safe because every file has a salt, so a key, of its
own. The start of the file and whether a part is the last one are checked with it, so
nothing can be changed, cut off or moved around without it showing.
"""

from __future__ import annotations

import hashlib
import secrets
import struct
import unicodedata
from typing import BinaryIO

MARK = b"STATLOCK1"
ROUNDS, PART, SEAL = 600_000, 2**20, 16
HEAD = len(MARK) + 4 + 16


class Shut(Exception):
    """The password is wrong, or the file was changed. Nothing tells which."""


def _key(password: str, salt: bytes, rounds: int) -> bytes:
    word = hashlib.sha256(unicodedata.normalize("NFC", password).encode()).hexdigest().encode()
    return hashlib.pbkdf2_hmac("sha256", word, salt, rounds, 32)


def _parts(source: BinaryIO, size: int):
    """(number, part, whether it is the last)"""
    n, now = 0, source.read(size)
    while True:
        after = source.read(size) if len(now) == size else b""
        yield n, now, not after
        if not after:
            return
        n, now = n + 1, after


def is_locked(source: BinaryIO) -> bool:
    start = source.read(len(MARK))
    source.seek(0)
    return start == MARK


def lock(source: BinaryIO, to: BinaryIO, password: str, rounds: int = ROUNDS) -> None:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    head = MARK + struct.pack(">I", rounds) + secrets.token_bytes(16)
    box = AESGCM(_key(password, head[-16:], rounds))
    to.write(head)
    for n, part, last in _parts(source, PART):
        to.write(box.encrypt(n.to_bytes(12, "big"), part, head + bytes([last])))


def unlock(source: BinaryIO, to: BinaryIO, password: str) -> None:
    """What was written to `to` before Shut is raised must be thrown away."""
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    head = source.read(HEAD)
    if len(head) < HEAD or not head.startswith(MARK):
        raise Shut
    rounds = struct.unpack(">I", head[len(MARK):len(MARK) + 4])[0]
    if not 100_000 <= rounds <= 5_000_000:  # or a made-up file could keep this busy for hours
        raise Shut
    box = AESGCM(_key(password, head[-16:], rounds))
    try:
        for n, part, last in _parts(source, PART + SEAL):
            to.write(box.decrypt(n.to_bytes(12, "big"), part, head + bytes([last])))
    except InvalidTag:
        raise Shut from None
