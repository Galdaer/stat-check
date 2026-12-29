"""Health records they keep by hand: medicines, symptoms, blood tests and
finger-stick glucose.

A record and nothing more. It never says what a result means beyond the lab's
own range, and never advises on a dose, a medicine or what to eat for a
reading. A medicine counts as taken unless they say it wasn't, or it's only
for when it's needed. They can turn that off, and then a day counts only once
they tick it.
No network here.
"""

from __future__ import annotations

import math
from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional

from said import Missing, Wrong

SCHEMA = """
-- Health records. See nutrition_records.py.
CREATE TABLE IF NOT EXISTS medicines (
    id          serial PRIMARY KEY,
    name        text NOT NULL,
    how         text NOT NULL DEFAULT '',
    since       date,
    as_needed   boolean NOT NULL DEFAULT false,  -- never counted as taken
    created_at  timestamptz NOT NULL DEFAULT now(),
    stopped_on  date
);
-- Only the days one wasn't taken.
CREATE TABLE IF NOT EXISTS medicine_missed (
    medicine_id  integer NOT NULL REFERENCES medicines(id),
    day          date NOT NULL,
    PRIMARY KEY (medicine_id, day)
);
-- Days they ticked themselves. Only looked at for days when nothing was ticked for them.
CREATE TABLE IF NOT EXISTS medicine_ticked (
    medicine_id  integer NOT NULL REFERENCES medicines(id),
    day          date NOT NULL,
    PRIMARY KEY (medicine_id, day)
);
-- how_bad: 1 mild, 2 moderate, 3 severe.
CREATE TABLE IF NOT EXISTS symptoms (
    id          serial PRIMARY KEY,
    what        text NOT NULL,
    how_bad     smallint NOT NULL CHECK (how_bad BETWEEN 1 AND 3),
    day         date NOT NULL,
    note        text NOT NULL DEFAULT '',
    client_key  text UNIQUE,
    created_at  timestamptz NOT NULL DEFAULT now(),
    deleted_at  timestamptz
);
-- low and high are the lab's own range, either of them optional.
CREATE TABLE IF NOT EXISTS lab_results (
    id          serial PRIMARY KEY,
    test        text NOT NULL,
    value       double precision NOT NULL,
    unit        text NOT NULL DEFAULT '',
    low         double precision,
    high        double precision,
    day         date NOT NULL,
    client_key  text UNIQUE,
    created_at  timestamptz NOT NULL DEFAULT now(),
    deleted_at  timestamptz
);
CREATE TABLE IF NOT EXISTS glucose_readings (
    id          serial PRIMARY KEY,
    mg_dl       double precision NOT NULL CHECK (mg_dl BETWEEN 10 AND 1000),
    taken_at    timestamptz NOT NULL,
    moment      text NOT NULL DEFAULT 'other' CHECK (moment IN ('fasting', 'before', 'after', 'other')),
    client_key  text UNIQUE,
    created_at  timestamptz NOT NULL DEFAULT now(),
    deleted_at  timestamptz
);
-- Typed in: watches miss many naps. day is the one they woke up on, where they were.
CREATE TABLE IF NOT EXISTS naps (
    id          serial PRIMARY KEY,
    ended_at    timestamptz NOT NULL,
    day         date NOT NULL,
    minutes     smallint NOT NULL CHECK (minutes BETWEEN 5 AND 300),
    client_key  text UNIQUE,
    created_at  timestamptz NOT NULL DEFAULT now(),
    deleted_at  timestamptz
);
"""
TABLES = ("medicines", "medicine_missed", "medicine_ticked", "symptoms", "lab_results", "glucose_readings", "naps")
KINDS = {"symptoms": "symptoms", "labs": "lab_results", "glucose": "glucose_readings", "naps": "naps"}
MOMENTS = ("fasting", "before", "after", "other")
MG_PER_MMOL = 18.018
# mg/dL. The international consensus target for people with diabetes (Battelino et al. 2019, 10.2337/dci19-0028).
# Only where it starts: their care team's range, once they enter it, takes its place.
LOW, HIGH = 70, 180
LOW_SAID = ("That's low. Follow the plan your care team gave you. If you're confused, about to pass out or it isn't coming up, "
            "get someone to help and call emergency services (911 in the US).")
SYMPTOM_DAYS, GLUCOSE_DAYS = 365, 90
STILL_TRACKING = 30  # days since a reading


def _text(v: Any, most: int, name: str, needed: bool = True) -> str:
    out = " ".join(str(v or "").split())
    if needed and not out:
        raise Wrong(f"{name} is empty.")
    if len(out) > most or "\x00" in out:
        raise Wrong(f"{name} is too long.")
    return out


def _number(v: Any, name: str) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or abs(v) > 1e9:
        raise Wrong(f"{name} should be a plain number.")
    return float(v)


def _day(v: Optional[str], today: date, name: str = "The day") -> date:
    try:
        d = date.fromisoformat(v) if v else today
    except ValueError:
        raise Wrong(f"{name} should look like 2026-12-27.") from None
    if d > today:
        raise Wrong("That day hasn't happened yet.")
    if d < date(1900, 1, 1):
        raise Wrong(f"{name} is too long ago.")
    return d


def compared(value: float, low: Optional[float], high: Optional[float]) -> Optional[str]:
    """Where a result sits in the lab's own range. None when it gave none."""
    if low is None and high is None:
        return None
    return "below" if low is not None and value < low else "above" if high is not None and value > high else "within"


def _iso(row: dict) -> dict:
    return {k: v.isoformat() if isinstance(v, (date, datetime)) else v for k, v in row.items()}


class Records:
    def __init__(self, store: Any, today: Any):
        self.store, self.today = store, today

    # reading ------------------------------------------------------------
    def all(self) -> dict:
        q, d = self.store._all, self.today()
        labs = [{**_iso(r), "compared": compared(r["value"], r["low"], r["high"])}
                for r in q("SELECT id, test, value, unit, low, high, day FROM lab_results WHERE deleted_at IS NULL ORDER BY day DESC, id DESC")]
        missed = self._missed(d - timedelta(days=30), d)
        out = {(m["id"], m["day"]) for m in missed}
        return {
            "today": d.isoformat(), "daily": self.daily(),
            "medicines": [{**_iso(r), "taken": not r["as_needed"] and (r["id"], d) not in out} for r in q(
                "SELECT id, name, how, since, as_needed FROM medicines WHERE stopped_on IS NULL ORDER BY id")],
            "stopped": [_iso(r) for r in q("""SELECT id, name, how, since, stopped_on FROM medicines
                WHERE stopped_on IS NOT NULL ORDER BY stopped_on DESC, id DESC LIMIT 50""")],
            "missed": [_iso(m) for m in missed],
            "symptoms": [_iso(r) for r in q("""SELECT id, what, how_bad, day, note FROM symptoms
                WHERE deleted_at IS NULL AND day >= %s ORDER BY day DESC, id DESC""", (d - timedelta(days=SYMPTOM_DAYS),))],
            "labs": labs, "range": self.range(),
            "glucose": [_iso(r) for r in q("""SELECT id, mg_dl, taken_at, moment FROM glucose_readings
                WHERE deleted_at IS NULL AND taken_at >= %s ORDER BY taken_at DESC, id DESC""", (datetime.now(timezone.utc) - timedelta(days=GLUCOSE_DAYS),))],
        }

    def range(self) -> dict:
        his = self.store.food_settings().get("glucose_range")
        return {"low": his[0], "high": his[1], "theirs": True} if his else {"low": LOW, "high": HIGH, "theirs": False}

    def set_range(self, low: Optional[float], high: Optional[float], mmol: bool = False) -> dict:
        """Their own range, or none to go back to the published one."""
        if low is None and high is None:
            self.store.set_food_setting("glucose_range", None)
            return self.range()
        if low is None or high is None:
            raise Wrong("Enter both ends of your range.")
        a, b = (round(_number(v, "The range") * (MG_PER_MMOL if mmol else 1), 1) for v in (low, high))
        if not 40 <= a < b <= 400:
            raise Wrong("That range looks wrong. Check the numbers and whether they're mg/dL or mmol/L.")
        self.store.set_food_setting("glucose_range", [a, b])
        return self.range()

    def tracks_glucose(self) -> bool:
        """Whether they typed in a glucose reading lately."""
        return bool(self.store._one("SELECT 1 AS yes FROM glucose_readings WHERE deleted_at IS NULL AND taken_at >= %s LIMIT 1",
                                    (datetime.now(timezone.utc) - timedelta(days=STILL_TRACKING),)))

    # medicines ----------------------------------------------------------
    def _by_hand(self) -> list[tuple[date, Optional[date]]]:
        """The days they tick medicines themselves: from, and up to but not on. The last can be open."""
        return [(date.fromisoformat(a), date.fromisoformat(b) if b else None) for a, b in self.store.food_settings().get("medicines_by_hand") or []]

    def daily(self) -> bool:
        """Whether a medicine is ticked for them each day."""
        spans = self._by_hand()
        return not spans or spans[-1][1] is not None

    def set_daily(self, on: bool) -> None:
        """From today. Days before it stay as they were."""
        if on == self.daily():
            return
        spans, d = self._by_hand(), self.today()
        if not on:
            spans.append((d, None))
        else:
            a, _ = spans.pop()
            if a < d:
                spans.append((a, d))
        self.store.set_food_setting("medicines_by_hand", [[a.isoformat(), b.isoformat() if b else None] for a, b in spans] or None)

    def _missed(self, start: date, end: date) -> list[dict]:
        """Each medicine and day that doesn't count as taken, newest first."""
        q = self.store._all
        out = {(r["id"], r["day"]): r for r in q("""SELECT m.id, m.name, x.day FROM medicine_missed x JOIN medicines m ON m.id = x.medicine_id
            WHERE x.day BETWEEN %s AND %s""", (start, end))}
        spans = self._by_hand()
        if spans:
            ticked = {(r["medicine_id"], r["day"]) for r in q("SELECT medicine_id, day FROM medicine_ticked WHERE day BETWEEN %s AND %s", (start, end))}
            for m in q("SELECT id, name, since FROM medicines WHERE stopped_on IS NULL AND NOT as_needed"):
                for a, b in spans:
                    day = max(a, start, m["since"] or a)
                    while day <= end and (b is None or day < b):
                        if (m["id"], day) not in ticked:
                            out.setdefault((m["id"], day), {"id": m["id"], "name": m["name"], "day": day})
                        day += timedelta(days=1)
        return sorted(sorted(out.values(), key=lambda r: r["name"]), key=lambda r: r["day"], reverse=True)

    def save_medicine(self, name: str, how: str = "", since: Optional[str] = None, medicine_id: Optional[int] = None,
                      as_needed: bool = False) -> dict:
        v = (_text(name, 80, "The name"), _text(how, 160, "How you take it", False), _day(since, self.today(), "The first day") if since else None, bool(as_needed))
        row = (self.store._one("INSERT INTO medicines (name, how, since, as_needed) VALUES (%s, %s, %s, %s) RETURNING id", v) if medicine_id is None else
               self.store._one("UPDATE medicines SET name = %s, how = %s, since = %s, as_needed = %s WHERE id = %s RETURNING id", (*v, medicine_id)))
        if row is None:
            raise Missing("That medicine isn't on your list.")
        return {"id": row["id"]}

    def stop_medicine(self, medicine_id: int, again: bool = False) -> dict:
        row = (self.store._one("UPDATE medicines SET stopped_on = NULL WHERE id = %s AND stopped_on IS NOT NULL RETURNING id", (medicine_id,)) if again else
               self.store._one("UPDATE medicines SET stopped_on = %s WHERE id = %s AND stopped_on IS NULL RETURNING id", (self.today(), medicine_id)))
        if row is None:
            raise Missing("That medicine isn't on your list.")
        return {"id": medicine_id}

    def took(self, medicine_id: int, taken: bool, day: Optional[str] = None) -> dict:
        d = _day(day, self.today())
        if not self.store._one("SELECT id FROM medicines WHERE id = %s", (medicine_id,)):
            raise Missing("That medicine isn't on your list.")
        add, drop = ("medicine_ticked", "medicine_missed") if taken else ("medicine_missed", "medicine_ticked")
        self.store._all(f"INSERT INTO {add} (medicine_id, day) VALUES (%s, %s) ON CONFLICT DO NOTHING RETURNING day", (medicine_id, d))
        self.store._all(f"DELETE FROM {drop} WHERE medicine_id = %s AND day = %s RETURNING day", (medicine_id, d))
        return {"id": medicine_id, "day": d.isoformat(), "taken": taken}

    # the rest -----------------------------------------------------------
    def _add(self, table: str, values: dict) -> dict:
        """Once for each client_key, so trying again can't save it twice. Table and column names are this module's own."""
        cols = list(values)
        row = self.store._one(f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))}) "
                              "ON CONFLICT (client_key) DO NOTHING RETURNING id", tuple(values.values())) \
            or self.store._one(f"SELECT id FROM {table} WHERE client_key = %s", (values["client_key"],))
        return {"id": row["id"]}

    def add_symptom(self, what: str, how_bad: int, day: Optional[str] = None, note: str = "", key: Optional[str] = None) -> dict:
        if how_bad not in (1, 2, 3) or isinstance(how_bad, bool):
            raise Wrong("How bad goes from 1 to 3.")
        return self._add("symptoms", {"what": _text(what, 60, "The symptom"), "how_bad": how_bad, "day": _day(day, self.today()),
                                      "note": _text(note, 300, "The note", False), "client_key": key})

    def add_lab(self, test: str, value: float, unit: str = "", low: Optional[float] = None, high: Optional[float] = None,
                day: Optional[str] = None, key: Optional[str] = None) -> dict:
        low, high = (None if x is None else _number(x, "The lab's range") for x in (low, high))
        if low is not None and high is not None and low >= high:
            raise Wrong("The lab's range should start below where it ends.")
        return self._add("lab_results", {"test": _text(test, 80, "The test"), "value": _number(value, "The result"), "unit": _text(unit, 24, "The unit", False),
                                         "low": low, "high": high, "day": _day(day, self.today()), "client_key": key})

    def add_glucose(self, value: float, mmol: bool = False, at: Optional[str] = None, moment: str = "other", key: Optional[str] = None) -> dict:
        v = _number(value, "The reading") * (MG_PER_MMOL if mmol else 1)
        if not 10 <= v <= 1000:
            raise Wrong("That reading looks wrong. Check the number and whether it's mg/dL or mmol/L.")
        if moment not in MOMENTS:
            raise Wrong("Say whether it was fasting, before or after a meal, or other.")
        now = datetime.now(timezone.utc)
        try:
            when = datetime.fromisoformat(at) if at else now
        except ValueError:
            raise Wrong("The time isn't one I can read.") from None
        if when.tzinfo is None or when > now + timedelta(minutes=5) or when < now - timedelta(days=3650):
            raise Wrong("The time should be in the past, with its time zone.")
        return {**self._add("glucose_readings", {"mg_dl": round(v, 1), "taken_at": when, "moment": moment, "client_key": key}),
                "note": LOW_SAID if v < min(LOW, self.range()["low"]) else None}

    def save_nap(self, minutes: int, ended_at: str, key: Optional[str] = None, nap_id: Optional[int] = None) -> dict:
        """A new one, or with nap_id a correction of that one."""
        if isinstance(minutes, bool) or not isinstance(minutes, int) or not 5 <= minutes <= 300:
            raise Wrong("A nap is from 5 minutes to 5 hours.")
        try:
            end = datetime.fromisoformat(ended_at)
        except ValueError:
            raise Wrong("The time isn't one I can read.") from None
        now = datetime.now(timezone.utc)
        if end.tzinfo is None or end > now + timedelta(minutes=5) or end < now - timedelta(days=60):
            raise Wrong("The time you woke up should be in the last 60 days.")
        start = end - timedelta(minutes=minutes)
        for n in self.store._all("""SELECT id, ended_at, minutes, client_key FROM naps WHERE deleted_at IS NULL
                                    AND ended_at BETWEEN %s AND %s""", (start - timedelta(hours=6), end + timedelta(hours=6))):
            if n["id"] != nap_id and (key is None or n["client_key"] != key) and n["ended_at"] > start and n["ended_at"] - timedelta(minutes=n["minutes"]) < end:
                raise Wrong("You already logged a nap at that time.")
        if nap_id is not None:
            if not self.store._one("UPDATE naps SET ended_at = %s, day = %s, minutes = %s WHERE id = %s AND deleted_at IS NULL RETURNING id",
                                   (end, end.date(), minutes, nap_id)):
                raise Missing("That nap isn't there.")
            return {"id": nap_id}
        return self._add("naps", {"ended_at": end, "day": end.date(), "minutes": minutes, "client_key": key})

    def naps(self, days: int = 30) -> dict:
        since = self.today() - timedelta(days=days - 1)
        return {"naps": [_iso(n) for n in self.store._all("""SELECT id, ended_at, day, minutes FROM naps
            WHERE deleted_at IS NULL AND day >= %s ORDER BY ended_at DESC""", (since,))]}

    def drop(self, kind: str, entry_id: int, back: bool = False) -> dict:
        table = KINDS.get(kind)
        if table is None:
            raise Missing("There's no such list.")
        if not self.store._one(f"UPDATE {table} SET deleted_at = {'NULL' if back else 'now()'} "
                               f"WHERE id = %s AND deleted_at IS {'NOT ' if back else ''}NULL RETURNING id", (entry_id,)):
            raise Missing("That entry isn't there.")
        return {"id": entry_id, "deleted": not back}
