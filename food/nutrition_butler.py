"""Notes from the health app to Claude, and Claude's answers.

The app saves a note here and this service calls a Claude scheduled task's API
trigger. The run reads the notes through the read_app_notes tool, does what
they ask and answers with reply_in_app. The trigger call carries no part of the
note: the words stay in Postgres until Claude reads them.

Every accepted call starts another run (Anthropic has no idempotency key), so a
call is never repeated on its own. A note that couldn't be passed on is kept,
with why, and the app offers to send it again.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Optional

import requests
from said import Missing, Wrong, words

TRIGGER = r"https://api\.anthropic\.com/v1/claude_code/routines/trig_[A-Za-z0-9_-]{4,120}/fire"
VERSION = "2026-10-21"
RUN_PAGE = "https://claude.ai/"
LONGEST_NOTE, LONGEST_REPLY = 2000, 6000
SHOWN = 60
# A run reads every waiting note, so one sent right after another needs no second run.
ONE_RUN = timedelta(seconds=60)
SAYS = "There is a new note in the Health app. Read it with read_app_notes."


def call_trigger(url: str, token: str, post: Callable[..., Any] = requests.post) -> str:
    """Start one run. Returns its page, or raises ValueError with a sentence."""
    if not re.fullmatch(TRIGGER, url):
        raise Wrong("That isn't a Claude trigger address.")
    try:
        # No redirects: the token goes to this address and nowhere else.
        r = post(url, json={"text": SAYS}, timeout=12, allow_redirects=False,
                 headers={"Authorization": f"Bearer {token}", "anthropic-version": VERSION})
    except requests.RequestException:
        raise Wrong("Claude didn't confirm it got the message.") from None
    if r.status_code == 200:
        try:
            page = str(r.json().get("claude_code_session_url") or "")
        except (ValueError, AttributeError):
            page = ""
        return page if page.startswith(RUN_PAGE) else ""
    raise Wrong({
        400: "Claude's scheduled task is paused or can't take messages.",
        401: "Claude refused that token.",
        403: "Your Claude account can't use this trigger.",
        404: "That Claude scheduled task doesn't exist any more.",
        429: "Claude has reached its limit for now. Try again later.",
    }.get(r.status_code, "Claude isn't available right now. Try again in a few minutes."))


def _shown(m: dict) -> dict:
    out = {"id": m["id"], "from": m["sender"], "text": m["text"], "at": m["created_at"].isoformat()}
    if m["sender"] == "me":
        out.update(state="answered" if m["answered_at"] else "read" if m["read_at"]
                   else "failed" if m["problem"] else "sent", problem=m["problem"] or None, run=m["run_url"] or None,
                   tried=m["fired_at"].isoformat() if m["fired_at"] else None)
    else:
        out["answers"] = m["reply_to"]
    return out


def chat(store: Any, connected: bool) -> dict:
    return {"connected": connected, "messages": [_shown(m) for m in store.butler_messages(SHOWN)]}


def _pass_on(store: Any, note_id: int, wake: Callable[[], str]) -> None:
    try:
        store.butler_fired(note_id, wake(), "")
    except ValueError as e:
        store.butler_fired(note_id, "", words(e))


def _clean(text: str, longest: int, what: str) -> str:
    text = text.strip()
    if not text:
        raise Wrong(f"The {what} is empty.")
    if len(text) > longest:
        raise Wrong(f"The {what} is over {longest:,} characters.")
    return text


def send(store: Any, wake: Callable[[], str], key: str, text: str, now: Optional[datetime] = None) -> dict:
    text = _clean(text, LONGEST_NOTE, "note")
    now = now or datetime.now(timezone.utc)
    waiting = [m for m in store.butler_messages(SHOWN) if m["sender"] == "me" and not m["read_at"]
               and not m["answered_at"] and not m["problem"] and m["fired_at"] and now - m["fired_at"] < ONE_RUN]
    note_id, new = store.add_butler_note(text, key)
    if new:
        if waiting:
            store.butler_fired(note_id, waiting[-1]["run_url"], "")
        else:
            _pass_on(store, note_id, wake)
    return {"id": note_id}


def _note(store: Any, note_id: int) -> dict:
    m = store.butler_message(note_id)
    if m is None or m["sender"] != "me":
        raise Missing("That note isn't there any more.")
    return m


def again(store: Any, wake: Callable[[], str], note_id: int) -> dict:
    if _note(store, note_id)["answered_at"]:
        raise Wrong("That note has been answered.")
    _pass_on(store, note_id, wake)
    return {"id": note_id}


def drop(store: Any, message_id: int) -> dict:
    if not store.drop_butler(message_id):
        raise Missing("That message isn't there any more.")
    return {"id": message_id, "deleted": True}


def for_claude(store: Any) -> dict:
    """The notes still to answer, and what was said before them."""
    rows = store.butler_messages(SHOWN)
    todo = [m for m in rows if m["sender"] == "me" and not m["answered_at"]]
    store.butler_read([m["id"] for m in todo])
    waiting = {m["id"] for m in todo}
    return {"to_answer": [{"note_id": m["id"], "sent": m["created_at"].isoformat(), "text": m["text"]} for m in todo],
            "earlier": [{"from": "them" if m["sender"] == "me" else "you", "sent": m["created_at"].isoformat(),
                         "text": m["text"]} for m in rows if m["id"] not in waiting][-20:]}


def reply(store: Any, note_id: int, text: str) -> dict:
    text = _clean(text, LONGEST_REPLY, "reply")
    note = _note(store, note_id)
    if note["answered_at"] or store.answer_butler(note_id, text) is None:
        return {"posted": False, "why": "That note was already answered. Nothing was posted twice."}
    return {"posted": True}
