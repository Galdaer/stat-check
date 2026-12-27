"""Errors whose words are written for the person reading them.

Only these reach the app or Claude as they are. Any other error's own text can
hold addresses, file names or bits of code, so it goes to the log, and they get
a general sentence.
"""

from __future__ import annotations

import logging

log = logging.getLogger("nutrition-api")
GENERAL = "Something went wrong on the server. Its log has the details."


class Said(Exception):
    def __init__(self, said: str = ""):
        super().__init__(said)
        self.said = said


class Wrong(Said, ValueError):
    """Something in what was sent."""


class Missing(Said, LookupError):
    """Something that isn't there."""


class NotReady(Said, RuntimeError):
    """Something that isn't set up, or didn't answer."""


def words(e: BaseException, otherwise: str = GENERAL) -> str:
    said = getattr(e, "said", None)  # weight_goal.py has its own
    if isinstance(said, str):
        return said
    log.warning("not shown to them: %s: %s", type(e).__name__, e)
    return otherwise
