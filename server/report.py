"""A report to bring to an appointment: what someone keeps here, on a few pages.

It says what was recorded and how much of it there is. It never says what a
result means: no blood pressure stage, no advice, no "normal", only the lab's
own range beside a lab's result. The app lets people leave out any part, and
draws the pages itself, so nothing here needs a PDF service.

    {"from", "to", "days", "parts": [part], "missing": [title]}
    part: {"key", "title", "note", "tables": [{"title", "columns", "rows", "each"}]}

"each" marks a full list, such as every reading. Those go on the last pages, so
the first one is the overview.

A part with nothing in it is left out. One that couldn't be loaded is named in
"missing", because a page without someone's medicines reads as "takes none".
"""

from __future__ import annotations

import statistics
from datetime import date, datetime, timedelta
from typing import Any, Callable, Optional

from health_app_core import block, points_of, together

LENGTHS = (30, 90, 180, 365)
FOOD_LONGEST = 90  # days the food service averages at once
CHANGE_LONGEST = 90
MISSED_DAYS = 30  # as far back as the food service lists them
MOST_ROWS = 60
LB_PER_KG, MG_PER_MMOL = 2.2046226, 18.018
HOW_BAD = {1: "Mild", 2: "Moderate", 3: "Severe"}
MOMENTS = {"fasting": "Fasting", "before": "Before a meal", "after": "After a meal"}
MEASURED = (  # Stat Check's name, what to call it, its unit, decimals
    ("restingHeartRate", "Resting heart rate", "bpm", 0), ("avgOvernightHrv", "Heart rate variability overnight (RMSSD)", "ms", 0),
    ("avgOvernightHrvSdnn", "Heart rate variability (SDNN)", "ms", 0), ("sleepTimeSeconds", "Time asleep", "h", 1),
    ("averageRespirationValue", "Breathing rate overnight", "a minute", 1), ("averageSpO2Value", "Blood oxygen overnight", "%", 0),
    ("totalSteps", "Steps", "", 0), ("VO2_max_value", "VO2 max, estimated", "mL/kg/min", 0))
EATEN = ("energy_kcal", "protein_g", "carbs_g", "fat_g", "sat_fat_g", "fiber_g", "added_sugars_g", "sodium_mg", "potassium_mg",
         "calcium_mg", "iron_mg", "magnesium_mg", "vit_d_ug", "b12_ug", "folate_dfe_ug", "caffeine_mg", "alcohol_g")
CHANGED = {"increasing": "Higher", "decreasing": "Lower", "stable": "About the same", "inconclusive": "Can't tell"}


def num(value: float, places: int = 0) -> str:
    text = f"{value:,.{places}f}"
    return text.rstrip("0").rstrip(".") if places else text


def said(day: str) -> str:
    d = date.fromisoformat(day[:10])
    return f"{d:%b} {d.day}, {d.year}"


def table(columns: list[str], rows: list[list[str]], title: str = "", each: bool = False) -> list[dict]:
    """Nothing for no rows. The newest rows come first, and only so many fit a page or two."""
    if not rows:
        return []
    more = len(rows) - MOST_ROWS
    return [{"title": title + (f" (the newest {MOST_ROWS} of {len(rows)})" if more > 0 else ""), "columns": columns, "rows": rows[:MOST_ROWS], "each": each}]


def part(key: str, title: str, tables: list[dict], note: str = "") -> Optional[dict]:
    return {"key": key, "title": title, "note": note, "tables": tables} if tables else None


def named_diet(keys: list[str], lists: list[dict]) -> str:
    """Foods from a long list are counted, not written out."""
    whole = {x["key"]: x["name"] for x in lists}
    out = [k.replace("_", " ") for k in keys if "." not in k]
    for key, name in whole.items():
        n = sum(k.startswith(key + ".") for k in keys)
        if n:
            out.append(f"{n} {'food' if n == 1 else 'foods'} on the {name[0].lower() + name[1:]} list")
    return ", ".join(out)


def about(settings: dict, lists: list[dict]) -> Optional[dict]:
    rows = []
    if settings.get("birth_year"):
        rows.append(["Year of birth", str(settings["birth_year"])])
    if settings.get("sex"):
        rows.append(["Sex", settings["sex"].capitalize()])
    if settings.get("status"):
        rows.append(["Now", settings["status"].capitalize()])
    if inches := settings.get("height_in"):
        whole = round(inches)
        rows.append(["Height", f"{num(inches * 2.54)} cm" if settings.get("units") == "metric" else f"{whole // 12} ft {whole % 12} in"])
    diet = settings.get("diet") or {}
    for how, name in (("strict", "Never eats"), ("prefer", "Avoids when possible")):
        if named := named_diet([rule for rule, level in sorted(diet.items()) if level == how], lists):
            rows.append([name, named])
    return part("about", "About", table(["", ""], rows))


def medicines(records: dict, pills: Optional[dict], start: str) -> Optional[dict]:
    now = [[m["name"], m.get("how") or "", "Only when needed" if m.get("as_needed") else said(m["since"]) if m.get("since") else ""]
           for m in records["medicines"]]
    stopped = [[m["name"], m.get("how") or "", said(m["stopped_on"])] for m in records["stopped"] if m["stopped_on"] >= start]
    skipped: dict[str, int] = {}
    for m in records["missed"]:
        skipped[m["name"]] = skipped.get(m["name"], 0) + 1
    extra = [[s["name"], s.get("dose") or s.get("serving") or "", said(s["since"]) if s.get("since") else ""]
             for s in (pills or {}).get("supplements", [])]
    return part("medicines", "Medicines and supplements",
                table(["Medicine", "How it's taken", "Since"], now)
                + table(["Medicine", "How it was taken", "Until"], stopped, "Stopped in this time")
                + table(["Medicine", "Days"], [[k, str(n)] for k, n in sorted(skipped.items())], f"Marked as not taken, last {MISSED_DAYS} days")
                + table(["Supplement", "Amount", "Since"], extra, "Supplements"), "As typed into the app, not a pharmacy's list.")


def symptoms(records: dict, start: str) -> Optional[dict]:
    kept = [s for s in records["symptoms"] if s["day"] >= start]
    by: dict[str, list[dict]] = {}
    for s in kept:
        by.setdefault(s["what"].strip().casefold(), []).append(s)
    often = sorted(by.values(), key=lambda v: (-len({s["day"] for s in v}), v[0]["what"]))
    return part("symptoms", "Symptoms",
                table(["Symptom", "Days", "Worst", "Last"], [[v[0]["what"], str(len({s["day"] for s in v})), HOW_BAD[max(s["how_bad"] for s in v)],
                                                                said(max(s["day"] for s in v))] for v in often])
                + table(["Day", "Symptom", "How bad", "Note"], [[said(s["day"]), s["what"], HOW_BAD[s["how_bad"]], s.get("note") or ""] for s in kept], "Each symptom", True))


def pressure(got: dict, tz: Any) -> Optional[dict]:
    rows = sorted(got["readings"], key=lambda r: r["timestamp"], reverse=True)
    average = []
    for posture in ("sitting", "standing"):
        mine = [r for r in rows if r["posture"] == posture]
        if mine:
            pulses = [r["pulse"] for r in mine if r.get("pulse")]
            average.append([posture.capitalize(), f"{num(statistics.fmean(r['systolic'] for r in mine))}/{num(statistics.fmean(r['diastolic'] for r in mine))}",
                            num(statistics.fmean(pulses)) if pulses else "", str(len(mine))])
    each = []
    for r in rows:
        at = datetime.fromisoformat(r["timestamp"]).astimezone(tz)
        each.append([f"{said(at.date().isoformat())}, {at.hour % 12 or 12}:{at:%M} {'am' if at.hour < 12 else 'pm'}", r["posture"].capitalize(),
                     f"{num(r['systolic'])}/{num(r['diastolic'])}", num(r["pulse"]) if r.get("pulse") else ""])
    return part("pressure", "Blood pressure", table(["Position", "Average (mmHg)", "Pulse", "Readings"], average)
                + table(["When", "Position", "mmHg", "Pulse"], each, "Each blood pressure reading", True), "Measured at home and typed in.")


def labs(records: dict, start: str) -> Optional[dict]:
    def lab_range(x: dict) -> str:
        low, high = x.get("low"), x.get("high")
        return (f"{num(low, 3)} to {num(high, 3)}" if low is not None and high is not None else f"{num(low, 3)} or more" if low is not None
                else f"{num(high, 3)} or less" if high is not None else "")
    rows = [[x["test"], f"{num(x['value'], 3)} {x.get('unit') or ''}".strip(), lab_range(x),
             {"below": "Below", "above": "Above", "within": "Within"}.get(x.get("compared") or "", ""), said(x["day"])] for x in records["labs"] if x["day"] >= start]
    return part("labs", "Blood tests", table(["Test", "Result", "Lab's range", "", "Day"], rows), "Copied from lab reports by hand or photo. The lab's own report is the record.")


def glucose(records: dict, sensor: Optional[dict], start: str, days: int, metric: bool, tz: Any) -> Optional[dict]:
    unit = "mmol/L" if metric else "mg/dL"

    def sugar(v: float) -> str:
        return num(v / MG_PER_MMOL, 1) if metric else num(v)
    at = [(datetime.fromisoformat(r["taken_at"]).astimezone(tz), r) for r in records["glucose"]]
    typed = [(when, r) for when, r in at if when.date().isoformat() >= start]
    own = [[MOMENTS.get(m, "Other times"), sugar(statistics.fmean(v)), f"{sugar(min(v))} to {sugar(max(v))}", str(len(v))]
           for m in (*MOMENTS, "other") if (v := [r["mg_dl"] for _, r in typed if (r["moment"] if r["moment"] in MOMENTS else "other") == m])]
    worn = []
    if sensor and sensor.get("enough"):
        worn = [["Average", f"{sugar(sensor['mean'])} {unit}"], [f"Between {sugar(sensor['low'])} and {sugar(sensor['high'])}", f"{num(sensor['in_range_pct'])}%"],
                ["Below", f"{num(sensor['below_pct'])}%"], ["Above", f"{num(sensor['above_pct'])}%"], ["Time with readings", f"{num(sensor['covered_pct'])}%"]]
    return part("glucose", "Glucose", table(["Meter readings", f"Average ({unit})", "Lowest to highest", "Readings"], own, "Typed in, last 90 days" if own and days > 90 else "")
                + table(["Sensor", ""], worn, f"From a sensor, last {min(days, 90)} days"), "Sensor readings are estimates." if worn else "")


def weight(goal: dict, start: str) -> Optional[dict]:
    days = [d for d in goal.get("days") or [] if d["date"] >= start]
    if not days:
        return None
    metric = goal.get("units") == "metric"

    def heavy(lb: float) -> str:
        return f"{num(lb / LB_PER_KG if metric else lb, 1)} {'kg' if metric else 'lb'}"
    first, last = days[0], days[-1]
    rows = [["Latest", heavy(last["lb"]), said(last["date"])]]
    if len(days) > 1:
        rows += [["First in this time", heavy(first["lb"]), said(first["date"])]]
        for name, one in (("Lowest", min(days, key=lambda d: d["lb"])), ("Highest", max(days, key=lambda d: d["lb"]))):
            rows.append([name, heavy(one["lb"]), said(one["date"])])
    return part("weight", "Weight", table(["", "Weight", "Day"], rows), f"From {len(days)} {'day' if len(days) == 1 else 'days'} with a weigh-in, at home.")


def device(stat: Callable, days: int, start: str) -> Optional[dict]:
    span = min(days, CHANGE_LONGEST)

    def one(metric: str) -> Callable[[], dict]:
        return lambda: {"points": [p for p in points_of(stat, metric, days) if p["date"] >= start],
                        "change": block(lambda: stat("GET", "/health-trend", {"metric": metric, "period_days": span}, None)).get("direction")}
    got = together(**{m: one(m) for m, *_ in MEASURED})
    rows = []
    for metric, name, unit, places in MEASURED:
        if got[metric].get("error") == "unavailable":
            raise RuntimeError(name)
        values = [p["value"] / (3600 if metric == "sleepTimeSeconds" else 1) for p in got[metric].get("points", [])]
        if values:
            rows.append([name, f"{num(statistics.fmean(values), places)} {unit}".strip(), f"{num(min(values), places)} to {num(max(values), places)}",
                         str(len(values)), CHANGED.get(got[metric].get("change") or "", "")])
    return part("device", "From a watch or ring", table(["", "Average", "Lowest to highest", "Days", f"Last {span} days against the {span} before"], rows),
                "Estimates from a consumer device, useful for changes over time. They aren't medical measurements.")


def food_part(food: Callable, today: date, days: int) -> Optional[dict]:
    """Up to yesterday: today is still being eaten."""
    span = min(days, FOOD_LONGEST)
    got = food("GET", "/api/period", {"start": (today - timedelta(days=span)).isoformat(), "end": (today - timedelta(days=1)).isoformat()}, None)
    if not got["days_logged"]:
        return None
    by = {n["key"]: n for n in got["daily_average"]}
    rows = [[n["label"], f"{num(n['amount'], 0 if n['amount'] >= 10 else 1)} {'mcg' if n['unit'] in ('ug', 'µg') else n['unit']}",
             "Some foods have no number for this" if (n.get("coverage") if n.get("coverage") is not None else 1) < .9 else ""]
            for k in EATEN if (n := by.get(k)) and n.get("amount") is not None]
    return part("food", "Food and drink", table(["Each day, on average", "Amount", ""], rows),
                f"From {got['days_logged']} complete {'day' if got['days_logged'] == 1 else 'days'} of food logged in the last {span}, supplements not counted.")


TITLES = {"about": "About", "medicines": "Medicines and supplements", "symptoms": "Symptoms", "pressure": "Blood pressure", "labs": "Blood tests",
          "glucose": "Glucose", "weight": "Weight", "device": "From a watch or ring", "food": "Food and drink"}


def report(stat: Callable, food: Callable, now: datetime, days: int = 90) -> dict:
    today = now.date()
    start = (today - timedelta(days=days - 1)).isoformat()
    got = together(
        settings=lambda: food("GET", "/api/settings", None, None), lists=lambda: food("GET", "/api/diet-lists", None, None), records=lambda: food("GET", "/api/records", None, None),
        pills=lambda: food("GET", "/api/supplements", None, None), goal=lambda: food("GET", "/api/goal", None, None),
        pressure=lambda: stat("GET", "/heart-vitals-history", {"days": days}, None))
    down = {k for k, v in got.items() if v.get("error") == "unavailable"}
    own = got["records"].get("range") or {}
    sensor = block(lambda: stat("GET", "/health-glucose", {"days": min(days, 90), **{k: own[k] for k in ("low", "high") if k in own}}, None))
    if sensor.get("error") == "unavailable":
        down.add("sensor")
    metric = got["settings"].get("units") == "metric"
    makers: dict[str, tuple[set, Callable[[], Optional[dict]]]] = {
        "about": ({"settings", "lists"}, lambda: about(got["settings"], got["lists"].get("lists", []))),
        "medicines": ({"records", "pills"}, lambda: medicines(got["records"], got["pills"], start)),
        "symptoms": ({"records"}, lambda: symptoms(got["records"], start)),
        "pressure": ({"pressure"}, lambda: None if got["pressure"].get("error") else pressure(got["pressure"], now.tzinfo)),
        "labs": ({"records"}, lambda: labs(got["records"], start)),
        "glucose": ({"records", "sensor"}, lambda: glucose(got["records"], None if sensor.get("error") else sensor, start, days, metric, now.tzinfo)),
        "weight": ({"goal"}, lambda: weight(got["goal"], start)),
        "device": (set(), lambda: device(stat, days, start)),
        "food": (set(), lambda: food_part(food, today, days))}
    parts, missing = [], []
    for key, (needs, make) in makers.items():
        if needs & down:
            missing.append(TITLES[key])
            continue
        try:
            made = block(make)
        except RuntimeError:  # one of the device's numbers didn't load
            made = {"error": "unavailable"}
        if made and made.get("error"):
            if made["error"] == "unavailable":
                missing.append(TITLES[key])
        elif made:
            parts.append(made)
    return {"from": start, "to": today.isoformat(), "days": days, "loaded_at": now.isoformat(), "parts": parts, "missing": missing}
