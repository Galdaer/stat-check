"""The morning check-in: how tired, stressed and sore they feel, and their stomach.

Each is 1 (best) to 5 (worst) and any can be left out. It never changes a
target. Copied to InfluxDB as MorningCheckin, so it can be set beside sleep and
HRV once there are a few weeks of it.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any, Optional

ASKED = ("tired", "stress", "sore", "stomach")
MEASUREMENT = "MorningCheckin"


def clean(answers: dict[str, Any]) -> dict[str, Optional[int]]:
    out: dict[str, Optional[int]] = {}
    for k in ASKED:
        v = answers.get(k)
        if v is not None and (isinstance(v, bool) or v not in (1, 2, 3, 4, 5)):
            raise ValueError("Each answer goes from 1 to 5.")
        out[k] = None if v is None else int(v)
    return out


def line(day: date, answers: dict[str, Optional[int]], stamp_ns: int) -> str:
    return f"{MEASUREMENT} {','.join(f'{k}={float(v)}' for k, v in answers.items() if v is not None)} {stamp_ns}"


def recent(store: Any, today: date, days: int) -> dict:
    rows = store.checkins(today - timedelta(days=days - 1), today)
    said = [{"date": r["day"].isoformat(), **{k: r[k] for k in ASKED}} for r in rows]
    return {"scale": "1 is best, 5 is worst", "today": next((r for r in said if r["date"] == today.isoformat()), None), "days": said}
