"""Voice logging helpers: match a spoken recipe name to an open batch, and
word replies for Home Assistant to speak back.

A spoken name is loose ("the butter chicken", "chicken tikka"), so matching
works on words, not exact strings. Replies always say exactly what was
recorded or removed, so a misheard name or number is caught by ear and can
be undone by voice.
"""

from __future__ import annotations

import re
from typing import Any, Optional

STOPWORDS = {"the", "a", "an", "of", "some", "my", "leftover", "leftovers", "bowl",
             "plate", "and", "with"}


def _words(text: str) -> list[str]:
    out = []
    for w in re.findall(r"[a-z0-9]+", (text or "").lower()):
        if w in STOPWORDS:
            continue
        if len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
            w = w[:-1]
        out.append(w)
    return out


def match_score(spoken: str, recipe_name: str) -> float:
    """0 = no match. Every spoken word found in the name scores highest; most
    of them found still counts; a spoken phrase that only shares a word or
    two with a long name does not."""
    said, name = set(_words(spoken)), set(_words(recipe_name))
    if not said or not name:
        return 0.0
    if said <= name:
        return 3.0 + len(said) / len(name)
    if name <= said:
        return 2.5
    overlap = len(said & name) / len(said)
    return 1.0 + overlap if overlap >= 0.5 else 0.0


def pick_batch(spoken: str, batches: list[dict]) -> tuple[Optional[dict], list[str]]:
    """Best open batch for a spoken name, from rows with batch_id, recipe,
    cooked_on and portions_left (list_batches output).

    Returns (batch, []) on a clear match, oldest batch first among batches of
    the same recipe since older leftovers get eaten first; (None, names) when
    two different recipes match equally; (None, []) when nothing matches."""
    scored = [(match_score(spoken, b["recipe"]), b) for b in batches
              if float(b.get("portions_left") or 0) > 0]
    scored = [s for s in scored if s[0] > 0]
    if not scored:
        return None, []
    best = max(s for s, _ in scored)
    top = [b for s, b in scored if s == best]
    names = sorted({b["recipe"] for b in top})
    if len(names) > 1:
        return None, names
    top.sort(key=lambda b: (str(b["cooked_on"]), int(b["batch_id"])))
    return top[0], []


def portions_phrase(p: float) -> str:
    p = float(p)
    if abs(p - 0.5) < 1e-9:
        return "half a portion"
    if abs(p - 1) < 1e-9:
        return "1 portion"
    return f"{p:g} portions"


def left_phrase(left: float) -> str:
    left = round(float(left), 2)
    if left <= 0:
        return "none left"
    if abs(left - 1) < 1e-9:
        return "1 portion left"
    return f"{left:g} portions left"


FRACTION_WORDS = [(0.25, "a quarter"), (1 / 3, "a third"), (0.5, "half"),
                  (2 / 3, "two thirds"), (0.75, "three quarters"), (1.0, "all")]


def fraction_phrase(fraction: float, of: str) -> str:
    """"a third of what you made", "half of what was left", "the rest".
    HA's list sends thirds as rounded decimals, so match with a tolerance."""
    f = float(fraction)
    if of == "left" and abs(f - 1) < 0.01:
        return "the rest"
    word = next((w for v, w in FRACTION_WORDS if abs(f - v) < 0.01), f"{round(f * 100)} percent")
    return f"{word} of " + ("what was left" if of == "left" else "the batch")


def meal_for_hour(hour: int) -> str:
    if hour < 11:
        return "breakfast"
    if hour < 16:
        return "lunch"
    if hour < 21:
        return "dinner"
    return "snack"


def logged_speech(result: dict[str, Any]) -> str:
    """With a "fraction" key the reply names the fraction first and the
    portions it came to second, so the arithmetic can be checked by ear."""
    left = float(result["portions_left"])
    if result.get("fraction"):
        what = (f"{fraction_phrase(result['fraction'], result['of'])} of {result['recipe']}, "
                f"{portions_phrase(result['portions'])}")
    else:
        what = f"{portions_phrase(result['portions'])} of {result['recipe']}"
    text = (f"Logged {what}, about {round(result['kcal'])} calories. "
            f"{left_phrase(left).capitalize()}.")
    if left < 0:
        text += " That's more than the batch had, so check the portion count."
    return text


def today_speech(entries: int, kcal: float, protein_g: float) -> str:
    if entries == 0:
        return "Nothing is logged for today yet."
    plural = "entry" if entries == 1 else "entries"
    return (f"Today so far: about {round(kcal):,} calories and {round(protein_g)} grams "
            f"of protein, from {entries} {plural}.")
