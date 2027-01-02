"""What an app's screens show, built from Stat Check and the food service.

No FastAPI import, so the unit tests can load it directly. `stat` and `food`
are callables: (method, path, params, body) -> parsed JSON. They raise
Upstream on any failure. Each block of a screen fails on its own: a block
that couldn't load is {"error": ...}, never an empty result.
"""

from __future__ import annotations

import math
import re
import statistics
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar, copy_context
from datetime import date, datetime, timedelta
from typing import Any, Callable, Iterable, Optional

METRICS = {"hrv": "avgOvernightHrv", "rhr": "restingHeartRate",
           "sleep": "sleepScore", "steps": "totalSteps"}
OTHERWISE = {"hrv": "avgOvernightHrvSdnn", "sleep": "sleepTimeSeconds"}  # for a device without the first
STAGES = {"deep": "deepSleepSeconds", "rem": "remSleepSeconds", "light": "lightSleepSeconds"}
PERIODS = (28, 56, 90)
RANGE_DAYS = 30
# Fewer readings than this don't describe a normal range.
RANGE_MIN_POINTS = 7
FOOD_DAYS = 7
ACTIVE_REST_DAYS = 60
ACTIVE_DAYS = 14  # what "a usual day" of moving is averaged over
ACTIVE_MIN_DAYS = 4


# Quests won by the request being answered, as the food service sent them.
WINS: ContextVar[Optional[list]] = ContextVar("wins", default=None)


class Upstream(Exception):
    """status is the other service's HTTP status, or 0 if it didn't answer."""

    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status, self.detail = status, detail


def block(fn: Callable, *args) -> Any:
    try:
        return fn(*args)
    except Upstream as e:
        # Stat Check answers 404 for no data and 422 for too little of it.
        return {"error": "no_data" if e.status in (404, 422) else "unavailable", "detail": e.detail}


def together(**jobs: Callable[[], Any]) -> dict:
    with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
        futures = {k: pool.submit(copy_context().run, block, fn) for k, fn in jobs.items()}
        return {k: f.result() for k, f in futures.items()}


def normal_range(points: list[dict], before: str) -> Optional[dict]:
    """Mean +/- 1 SD of the 30 days before `before`. That day is left out, so
    it can't widen its own range (Stat Check's readiness does the same)."""
    start = (date.fromisoformat(before) - timedelta(days=RANGE_DAYS)).isoformat()
    values = [p["value"] for p in points if start <= p["date"] < before]
    if len(values) < RANGE_MIN_POINTS:
        return None
    mean, sd = statistics.fmean(values), statistics.stdev(values)
    return {"mean": mean, "sd": sd, "low": mean - sd, "high": mean + sd, "n": len(values)}


def points_of(stat: Callable, metric: str, days: int) -> list[dict]:
    return stat("GET", "/health-metric", {"metric": metric, "days": days}, None)["points"]


def name_of(stat: Callable, metric: str) -> str:
    """HRV is RMSSD, unless their device only measures the other kind. Sleep is
    its score, or the time asleep from a device that gives no score."""
    if metric not in OTHERWISE:
        return METRICS[metric]
    for name in (METRICS[metric], OTHERWISE[metric]):
        try:
            points_of(stat, name, HEART_DAYS)
            return name
        except Upstream as e:
            if e.status != 404:
                break
    return METRICS["hrv"]


def reading(stat: Callable, metric: str, today: str) -> dict:
    points = points_of(stat, metric, RANGE_DAYS + 5)
    latest = points[-1] if points else None
    return {"latest": latest, "is_today": latest is not None and latest["date"] == today,
            "range": normal_range(points, latest["date"] if latest else today)}


def slept(stat: Callable, today: str) -> dict:
    """The sleep score, or hours asleep and `by_time` where there is no score."""
    name = name_of(stat, "sleep")
    got = reading(stat, name, today)
    if name == METRICS["sleep"]:
        return got
    return {"by_time": True, "is_today": got["is_today"], "latest": got["latest"] and in_hours(got["latest"], "value"),
            "range": got["range"] and in_hours(got["range"], "mean", "sd", "low", "high")}


def in_hours(of: dict, *keys: str) -> dict:
    return {**of, **{k: round(of[k] / 3600, 3) for k in keys}}


def battery(stat: Callable, today: str) -> dict:
    wake = reading(stat, "bodyBatteryAtWakeTime", today)
    low = points_of(stat, "bodyBatteryLowestValue", 3)
    # The level now is what a battery gauge means; waking is only context.
    wake["now"] = block(lambda: stat("GET", "/health-body-battery-now", {}, None))
    wake["low_today"] = next((p["value"] for p in low if p["date"] == today), None)
    return wake


def tidy_food(what: str) -> str:
    """"1 portion(s) of Chili (batch 2)" -> "Chili", "118 g Bananas, raw" ->
    "Bananas, raw": the name alone, the way the meal list shows it."""
    what = re.sub(r"\s*\(batch \d+\)$", "", what)
    return re.sub(r"^[\d.]+ (?:portion\(s\) of|g) ", "", what)


def food_amount(what: str) -> str:
    m = re.match(r"^([\d.]+) (portion\(s\) of|g) ", what)
    if not m:
        return ""
    if m[2] == "g":
        return f"{m[1]} g"
    return f"{m[1]} portion" + ("" if float(m[1]) == 1 else "s")


def food_measure(what: str) -> dict:
    """The same amount as a number, so it can be shown in their units and changed."""
    m = re.match(r"^([\d.]+) (portion\(s\) of|g) ", what)
    return {} if not m else {"grams" if m[2] == "g" else "portions": float(m[1])}


def known(nutrient: dict, day: dict) -> float:
    """How much of the day's food says how much of this it has, by calories: what they
    logged and the planned meals still to come. With nothing logged, nothing is missing."""
    eaten = sum(e.get("kcal") or 0 for e in day["entries"])
    if not day["entries"]:
        return 1.0
    says, to_come = nutrient.get("coverage", 1.0) * eaten, 0.0
    for m in (day.get("planned") or {}).get("meals") or []:
        amounts = m.get("amounts") or {}
        kcal = amounts.get("energy_kcal") or 0.0
        to_come += kcal
        says += kcal if nutrient["key"] in amounts else 0.0
    return round(says / (eaten + to_come), 2) if eaten + to_come else nutrient.get("coverage", 1.0)


def food_day(food: Callable, day: str) -> dict:
    raw = food("GET", "/api/day", {"date": day, "by_food": "true"}, None)
    raw["nutrients"] = [{**n, "coverage": known(n, raw)} for n in raw["nutrients"]]
    return {"date": day, "nutrients": raw["nutrients"], "finished": raw.get("finished"), "counts": raw.get("counts", True),
            "supplements": raw.get("supplements", []), "planned": raw.get("planned"),
            "entries": [{"id": e.get("entry_id"), "meal": e.get("meal") or "other", "name": tidy_food(e["what"]),
                         "amount": food_amount(e["what"]), "kcal": e["kcal"],
                         "amounts": e.get("amounts", {}), "liquid": e.get("liquid", False),
                         **food_measure(e["what"])} for e in raw["entries"]]}


def targets(stat: Callable, food: Callable, today: str) -> dict:
    """The day's calorie target: resting, what the watch says they burn moving,
    and the extra they set to gain weight. Early in the day the watch has counted
    little, so a usual day's burn stands in until today's passes it. kcal is
    None until they have set their resting calories."""
    theirs = food("GET", "/api/settings", None, None)
    try:
        got = food("GET", "/api/goal", None, None)
    except Upstream:  # what they typed in Settings still works
        got = {}
    plan = got.get("plan") or {}
    last = {"last_lb": got["days"][-1]["lb"] if got.get("days") else None, "units": theirs.get("units", "us"),
            "pages_off": theirs.get("pages_off", []), "boxes_off": theirs.get("boxes_off", []), "pinned_nutrients": theirs.get("pinned_nutrients", [])}
    if plan.get("calories"):
        return {**goal_targets(stat, theirs, got["goal"]["kind"], plan, today, got.get("watch")), **last}
    out = {"kcal": None, "resting": theirs["resting_kcal"], "gain": theirs["gain_kcal"] or 0, "active": None, "usual": None,
           "protein_low": theirs["protein_low_g"], "protein_high": theirs["protein_high_g"], "by_day": {}, "burned": got.get("watch"), **last}
    if plan:  # a goal, but no recent weight to work from
        out["goal"] = {"kind": got["goal"]["kind"], "status": plan["status"]}
    if out["resting"] is None:
        return out
    try:
        burned = {p["date"]: p["value"] for p in points_of(stat, "activeKilocalories", ACTIVE_DAYS + 1)}
    except Upstream as e:
        return {**out, "detail": e.detail}
    before = [v for d, v in burned.items() if d < today]
    usual = statistics.fmean(before) if len(before) >= ACTIVE_MIN_DAYS else None
    if usual is None and today not in burned:
        return out
    active = max(burned.get(today, 0), usual or 0)
    base = out["resting"] + out["gain"]
    out.update(kcal=round(base + active), active=round(active), usual=usual and round(usual),
               by_day={**{d: round(base + v) for d, v in burned.items() if d < today}, today: round(base + active)})
    return out


def goal_targets(stat: Callable, theirs: dict, kind: str, plan: dict, today: str, watch: Optional[dict] = None) -> dict:
    """The same shape from the weight goal. Its calories are for a usual day,
    so the watch only adds what they moves beyond that; adding all of it would
    count their usual movement twice."""
    out = {"kcal": plan["calories"], "resting": plan["burn"], "gain": plan["extra"], "active": None, "usual": None,
           "protein_low": theirs["protein_low_g"] or plan["protein_g"], "protein_high": theirs["protein_high_g"],
           "by_day": {today: plan["calories"]}, "burned": watch, "goal": {"kind": kind, "status": plan["status"]}}
    try:
        # The same four weeks the goal's calories came from, when it has them.
        burned = {d["date"]: d["active"] for d in watch["days"]} if watch and watch["ready"] else {
            p["date"]: p["value"] for p in points_of(stat, "activeKilocalories", ACTIVE_DAYS + 1)}
    except Upstream as e:
        return {**out, "detail": e.detail}
    before = [v for d, v in burned.items() if d < today]
    if watch and watch["ready"]:
        usual = watch["usual_active"]
    elif len(before) >= ACTIVE_MIN_DAYS:
        usual = statistics.fmean(before)
    else:
        return out
    active = max(burned.get(today, 0), usual)
    rest = plan["burn"] - usual
    base = rest + plan["extra"]
    out.update(kcal=round(base + active), resting=round(rest), active=round(active), usual=round(usual),
               by_day={**{d: round(base + max(v, usual)) for d, v in burned.items() if d < today}, today: round(base + active)})
    return out


def food_average(food: Callable, today: str) -> dict:
    """The complete days among the seven before today. Today is still being eaten, and counting
    it would pull every average down until dinner."""
    end = date.fromisoformat(today) - timedelta(days=1)
    start = end - timedelta(days=FOOD_DAYS - 1)
    raw = food("GET", "/api/period", {"start": start.isoformat(), "end": end.isoformat()}, None)
    return {"days_logged": raw["days_logged"],
            "nutrients": raw["daily_average"] if raw["days_logged"] else []}


def today_screen(stat: Callable, food: Callable, now: datetime) -> dict:
    today = now.date().isoformat()
    return {"today": today, "loaded_at": now.isoformat(), **together(
        readiness=lambda: stat("GET", "/health-readiness", {}, None),
        hrv=lambda: reading(stat, name_of(stat, "hrv"), today),
        rhr=lambda: reading(stat, METRICS["rhr"], today),
        sleep=lambda: slept(stat, today),
        battery=lambda: battery(stat, today),
        scores=lambda: stat("GET", "/health-device-scores", {"days": 7}, None),
        signs=lambda: stat("GET", "/health-baseline-deviation", {}, None),
        food=lambda: food_day(food, today),
        average=lambda: food_average(food, today),
        target=lambda: targets(stat, food, today),
        water=lambda: food("GET", "/api/water", {"days": 7}, None),
        supplements=lambda: food("GET", "/api/supplements", {"date": today}, None),
        quests=lambda: food("GET", "/api/quests", None, None))}


NOW_READINGS = ("battery", "heart_rate", "stress", "steps")
WIDGET_STATS = (*NOW_READINGS, "readiness", "sleep", "hrv", "rhr", "weight", "burned")


def _todo(got: dict, eaten: dict, today: str) -> dict:
    """What's left to do today. Medicines are only numbers here: their names
    have no place on a Home screen."""
    quests, pills, kept = got["quests"], got["supplements"], got["records"]
    if "error" not in quests:
        log = quests.get("log")
        every = [{k: q[k] for k in ("key", "kind", "title", "status", "so_far")} for q in quests["today"]]
        every += [{"key": "log", "kind": "log", "title": "Log everything you eat", "status": log["status"], "so_far": None}] if log else []
        quests = {"list": every}
    if "error" not in pills:
        had = {t["supplement_id"]: t["entry_id"] for t in pills["taken"]}
        pills = {"all": [{"id": s["id"], "entry": had.get(s["id"])} for s in pills["supplements"]]}
    if "error" not in kept:
        out = {m["id"] for m in kept["missed"] if m["day"] == today}
        kept = {"all": [{"id": m["id"], "taken": m["id"] not in out} for m in kept["medicines"] if not m.get("as_needed")]}
    return {"quests": quests, "supplements": pills, "medicines": kept,
            "meals": sorted({e["meal"] for e in eaten.get("entries", [])})}


def _coming(got: dict, today: str) -> dict:
    """Today's planned meals, each with whether it's eaten."""
    if "error" in got:
        return got
    return {"meals": [{k: m.get(k) for k in ("meal", "name", "meal_kcal", "eaten")} for m in got["meals"] if m["date"] == today]}


def _to_buy(got: dict) -> dict:
    return got if "error" in got else {
        "aisles": got["aisles"], "unplaced": got["unplaced"],
        "items": [{k: i.get(k) for k in ("id", "name", "amount", "got", "spot", "store", "elsewhere")} for i in got["items"]]}


def widget_screen(stat: Callable, food: Callable, now: datetime, asked: list[str], also: Iterable[str] = ()) -> dict:
    """What a Home screen widget shows, and no more than was asked for: it's
    loaded far more often than a page. Each reading keeps its own time or date.
    also: "todo", "shopping" and "coming", for the widgets that show those."""
    today, wanted = now.date().isoformat(), [s for s in WIDGET_STATS if s in asked]
    jobs = {"food": lambda: food_day(food, today), "target": lambda: targets(stat, food, today),
            "water": lambda: food("GET", "/api/water", {"days": 1}, None)}
    if any(s in NOW_READINGS for s in wanted):
        jobs["now"] = lambda: stat("GET", "/health-now", {}, None)
    if "todo" in also:
        jobs |= {"quests": lambda: food("GET", "/api/quests", None, None), "records": lambda: food("GET", "/api/records", None, None),
                 "supplements": lambda: food("GET", "/api/supplements", {"date": today}, None)}
    if "shopping" in also:
        jobs["shopping"] = lambda: food("GET", "/api/shopping", None, None)
    if "coming" in also:
        jobs["coming"] = lambda: food("GET", "/api/week", {"days": 1}, None)
    last = {"readiness": lambda: stat("GET", "/health-readiness", {}, None), "sleep": lambda: slept(stat, today),
            "hrv": lambda: reading(stat, name_of(stat, "hrv"), today), "rhr": lambda: reading(stat, METRICS["rhr"], today)}
    if {"weight", "burned"} & set(wanted):
        jobs["goal"] = lambda: food("GET", "/api/goal", None, None)
    got = together(**jobs, **{k: fn for k, fn in last.items() if k in wanted})
    eaten, aim, right_now = got["food"], got["target"], got.get("now", {})
    none = {"error": "no_data", "detail": "No readings yet."}
    stats: dict[str, Any] = {}
    for s in wanted:
        if s in NOW_READINGS:
            stats[s] = right_now if "error" in right_now else right_now.get(s) or none
        elif s in ("weight", "burned"):
            days = got["goal"].get("days" if s == "weight" else "watch") or []
            if s == "burned":  # so far today: an earlier day's total isn't this one's
                days = [d for d in (days or {}).get("days") or [] if d["date"] == today]
            stats[s] = got["goal"] if "error" in got["goal"] else {
                "date": days[-1]["date"], "value": days[-1]["lb" if s == "weight" else "kcal"]} if days else none
        elif "error" in got[s]:
            stats[s] = got[s]
        elif s == "readiness":
            stats[s] = {k: got[s].get(k) for k in ("date", "readiness_z_score")}
        else:
            stats[s] = {**got[s]["latest"], "by_time": got[s].get("by_time", False)} if got[s]["latest"] else none
    return {"today": today, "loaded_at": now.isoformat(),
            "food": eaten if "error" in eaten else {"nutrients": eaten["nutrients"], "any": bool(eaten["entries"])},
            "target": aim if "error" in aim else {k: aim.get(k) for k in ("kcal", "units", "pages_off")},
            "water": got["water"] if "error" in got["water"] else {k: got["water"].get(k) for k in ("total_ml", "goal_ml")},
            "stats": stats, **({"todo": _todo(got, eaten, today)} if "todo" in also else {}),
            **({"shopping": _to_buy(got["shopping"])} if "shopping" in also else {}),
            **({"coming": _coming(got["coming"], today)} if "coming" in also else {})}


def readiness_screen(stat: Callable, now: datetime) -> dict:
    """This morning's score, what it's made of, and every morning's score lately."""
    return {"today": now.date().isoformat(), "loaded_at": now.isoformat(), **together(
        readiness=lambda: stat("GET", "/health-readiness", {}, None),
        history=lambda: stat("GET", "/health-readiness-history", {"days": 90}, None),
        scores=lambda: stat("GET", "/health-device-scores", {"days": 90}, None),
        signs=lambda: stat("GET", "/health-baseline-deviation", {}, None))}


def battery_screen(stat: Callable, now: datetime) -> dict:
    """Body Battery now, through the last week, and at waking each day."""
    today = now.date().isoformat()
    return {"today": today, "loaded_at": now.isoformat(), **together(
        battery=lambda: battery(stat, today),
        week=lambda: stat("GET", "/health-body-battery-history", {"hours": 168}, None),
        waking=lambda: {"points": points_of(stat, "bodyBatteryAtWakeTime", 90)})}


def stress_screen(stat: Callable, now: datetime) -> dict:
    """The watch's stress score now, through the last week, and as an average for each day."""
    return {"today": now.date().isoformat(), "loaded_at": now.isoformat(),
            "stress": block(lambda: stat("GET", "/health-stress", {"days": 90}, None))}


def _weight(lb: float, units: str = "us") -> str:
    """Without its sign. Weights come in pounds. Under a kilogram gets a second decimal."""
    v = abs(lb) * (0.45359237 if units == "metric" else 1)
    text = f"{v:.{2 if units == 'metric' and v < 1 else 1}f}".rstrip("0").rstrip(".")
    return f"{text} {'kg' if units == 'metric' else 'lb'}"


def _moving(v: float, units: str = "us") -> str:
    return "no change" if abs(v) < 0.05 else f"{_weight(v, units)} {'up' if v > 0 else 'down'}"


GOING = {"on_track": "That fits your goal.", "wrong_way": "That's the opposite of your goal, so eat closer to the target.",
         "too_slow": "That's slower than your goal.", "too_fast": "That's faster than your goal.",
         "unclear": "It varies too much to say whether that fits your goal yet.",
         "holding": "Your weight is holding steady.", "gaining": "You're gaining.", "losing": "You're losing."}


def goal_words(got: dict) -> dict:
    """The goal in sentences, so the phone and the web page can't disagree."""
    goal, plan, units = got["goal"], got["plan"], got.get("units", "us")
    if goal is None:
        return {"title": "Set a weight goal", "lead": "Gain, maintain or lose. The app works out the calories and protein "
                "for it, and corrects them as you log food and weight.", "lines": [], "about": [], "trend": None, "learning": None}
    if plan["status"] == "needs_weight":
        last = got["days"][-1]["date"] if got["days"] else None
        when = f"Your last weigh-in was {date.fromisoformat(last):%B} {date.fromisoformat(last).day}, which is too old " \
            "to work from." if last else "There are no weigh-ins yet."
        return {"title": "Log your weight to start", "lead": when, "lines": [], "about": [], "trend": None, "learning": None}
    rate, status = plan["lb_per_week"], plan["status"]
    aim = f"gain about {_weight(rate, units)} a week" if rate > 0 else f"lose about {_weight(rate, units)} a week" if rate < 0 else "hold your weight"
    lines: list[str] = []  # what changes what they do, on the page itself
    about: list[str] = []  # where the numbers come from, behind an (i)
    if status == "reached":
        lines.append(f"You've reached {_weight(goal['target_lb'], units)}, so these calories hold you there. Set a new goal to keep going.")
    if status == "stopped":
        lines.append("You're at the bottom of the healthy range for your height, so these calories hold your weight instead.")
    if plan["at_floor"]:
        lines.append(f"{plan['calories']:,} is the least this app will suggest, so you may lose more slowly than you chose.")
    if plan.get("log_short"):
        lines.append("Your finished days add up to less than your body burns at rest, so some food is probably missing "
                     f"from the log. These calories come from {plan['burn_from']} until that's fixed.")
    elif plan["burn_from"] == "your watch":
        w = got["watch"]
        about.append(f"Your watch has you burning about {w['usual']:,} a day over the last 4 weeks"
                     + (f", and {w['week']:,} over the last 7 days" if w["week"] else "")
                     + f". Watches are often off, so it could really be anywhere from {plan['burn_low']:,} to {plan['burn_high']:,}.")
    elif plan["burn_from"] == "an equation":
        about.append(f"This is a first estimate. An equation puts what you burn at about {plan['burn']:,} a day, but it "
                     f"could be anywhere from {plan['burn_low']:,} to {plan['burn_high']:,}.")
    else:
        about.append(f"Going by your own food and weight, you burn about {plan['burn']:,} a day, probably between "
                     f"{plan['burn_low']:,} and {plan['burn_high']:,}.")
    if plan["weeks_left"]:
        n = plan["weeks_left"]
        about.append(f"At that rate, {_weight(goal['target_lb'], units)} is about {n} week{'' if n == 1 else 's'} away.")
    if plan["underweight"]:
        about.append(f"The healthy range for your height starts at about {_weight(plan['healthy_from_lb'], units)}."
                     + (" If you've lost weight without trying to, tell your doctor." if got.get("weight_note", True) else ""))
    if goal["kind"] == "gain" and not goal["trains"]:
        about.append("Without strength training, more of what you gain will be fat.")
    about.append("On days you move more than usual, the target on Today goes up by what your watch counts.")
    t, s = plan["trend"], plan["learning"]
    trend = f"{t['weighins']} of the {t['weighins_needed']} weigh-ins a trend needs, over at least two weeks." if not t["ready"] \
        else f"Each week, probably between {_moving(t['low'], units)} and {_moving(t['high'], units)}. {GOING[plan['progress']]}"
    learning = None if s["ready"] else {
        "text": "Once both bars are full and cover the same four weeks, your own numbers start correcting the estimate.",
        "bars": [{"label": "Days you weighed in", "have": s["weighins"], "need": s["weighins_needed"]},
                 {"label": "Finished days of food", "have": s["food_days"], "need": s["food_days_needed"]}]}
    return {"title": f"Eat about {plan['calories']:,} calories a day",
            "lead": f"To {aim}, with at least {plan['protein_g']:.0f} g of protein.", "lines": lines, "about": about, "trend": trend,
            "learning": learning}


def goal_screen(food: Callable, now: datetime) -> dict:
    base = {"today": now.date().isoformat(), "loaded_at": now.isoformat()}
    try:
        got = food("GET", "/api/goal", None, None)
        return {**got, "words": goal_words(got), **base}
    except Upstream as e:
        return {**base, "error": "unavailable", "detail": e.detail}


def food_screen(food: Callable, now: datetime, stat: Optional[Callable] = None) -> dict:
    today = now.date()
    days = [(today - timedelta(days=i)).isoformat() for i in range(FOOD_DAYS - 1, -1, -1)]
    got = together(average=lambda: food_average(food, today.isoformat()),
                   **{f"d{i}": (lambda d=d: food_day(food, d)) for i, d in enumerate(days)})
    # Without the targets the days are still worth showing.
    target = block(lambda: targets(stat, food, today.isoformat())) if stat else None
    pills = block(lambda: food("GET", "/api/supplements", None, None))
    # Seven bars with one missing would look like a day nothing was eaten.
    failed = next((v for v in got.values() if "error" in v), None)
    base = {"today": today.isoformat(), "loaded_at": now.isoformat()}
    if failed:
        return {**base, "error": "unavailable", "detail": failed.get("detail", "")}
    return {**base, "average": got["average"], "target": target, "supplements": pills, "days": [got[f"d{i}"] for i in range(len(days))]}


def nutrients_screen(food: Callable, now: datetime) -> dict:
    """Each nutrient day by day, up to yesterday: today is still being eaten."""
    got = food("GET", "/api/nutrient-history", {"days": max(PERIODS)}, None)
    return {"today": now.date().isoformat(), "loaded_at": now.isoformat(), **got}


def plain_serving(portion: dict) -> dict:
    """USDA names some portions in its own shorthand: RACC is the serving
    size its label rules use, and NLEA serving means the same."""
    name = re.sub(r"\b(?:RACC|NLEA serving)\b", "standard serving", portion.get("description") or "serving")
    return {**portion, "description": name}


def recent_foods(food: Callable, now: datetime) -> dict:
    """What can be logged again in a tap."""
    got = food("GET", "/api/recent", None, None)
    for x in [*got["foods"], *got.get("drinks", [])]:
        if x["item"].get("serving"):
            x["item"]["serving"] = plain_serving(x["item"]["serving"])
    return {"today": now.date().isoformat(), "loaded_at": now.isoformat(), **got}


def find_foods(food: Callable, q: str) -> dict:
    """What they have first, then their own foods, then USDA's plain ones."""
    got = food("GET", "/api/foods/search", {"q": q, "limit": 15, "on_hand": True}, None)
    return {"on_hand": got.get("on_hand") or [],
            "foods": [{"food_id": f["food_id"], "name": f["description"]}
                      for f in [*got["own_foods"], *got["fdc_foods"]]]}


def one_food(food: Callable, food_id: int) -> dict:
    got = food("GET", f"/api/foods/{food_id}", None, None)
    kcal = (got["per_100g"].get("energy_kcal") or {}).get("amount")
    return {"food_id": food_id, "name": got["description"], "kcal_per_100g": kcal, "liquid": got.get("liquid"),
            "servings": [plain_serving(p) for p in got["portions"] if p.get("grams")][:6]}


def recipe_url(tandoor: str, key: str) -> Optional[str]:
    """The recipe's own page. Keys of recipes that are in Tandoor are "recipe:t<id>"."""
    m = re.fullmatch(r"recipe:t(\d{1,9})", key)  # the built-in recipes have ten digits, and no page there
    return f"{tandoor.rstrip('/')}/recipe/{m[1]}" if m and tandoor.startswith("https://") else None


def with_recipe_urls(plan: dict, tandoor: str) -> dict:
    for m in plan.get("meals") or []:
        m["recipe_url"] = recipe_url(tandoor, f"recipe:t{m.get('tandoor_id')}")
    return plan


def recipe_screen(food: Callable, now: datetime, tandoor_id: int, tandoor: str = "") -> dict:
    """One recipe, to read or cook from."""
    got = food("GET", f"/api/recipe-page/{tandoor_id}", None, None)
    key = f"recipe:t{tandoor_id}"
    link = got.get("source_url") or ""
    return {**got, "source_url": link if link.startswith("https://") else None, "recipe_url": recipe_url(tandoor, key),
            "photo": key if got.get("has_picture") else None,
            "today": now.date().isoformat(), "loaded_at": now.isoformat()}


def suggestions_screen(food: Callable, now: datetime, tandoor: str = "", everything: bool = False) -> dict:
    """What to eat next. The food service picks, checks and ranks; this shows it.
    everything: with what doesn't fit their diet or their day, kept apart under "others"."""
    base = {"today": now.date().isoformat(), "loaded_at": now.isoformat()}
    try:
        got = food("GET", "/api/suggestions", {"everything": "true"} if everything else None, None)
        rest = got.get("others") or {}
        for c in [*(got.get("eat_now") or []), *(got.get("cook") or []), *rest.get("eat_now", []), *rest.get("cook", [])]:
            c["recipe_url"] = recipe_url(tandoor, c["key"])
            c["photo"] = c["key"] if re.fullmatch(r"recipe:t\d+", c["key"]) else None
        for c in [*(got.get("on_sale") or []), *(got.get("everyday") or []), *rest.get("on_sale", []), *rest.get("everyday", [])]:
            c["photo"] = c["key"] if c.get("image") else None
        return {**got, **base}
    except Upstream as e:
        return {**base, "error": "unavailable", "detail": e.detail}


def settings_screen(stat: Callable, food: Callable, now: datetime, account: str) -> dict:
    return {"today": now.date().isoformat(), "loaded_at": now.isoformat(), "account": account, **together(
        food=lambda: food("GET", "/api/settings", None, None),
        diets=lambda: food("GET", "/api/diet-lists", None, None),
        connections=lambda: food("GET", "/api/connections", None, None),
        target=lambda: targets(stat, food, now.date().isoformat()))}


def service_check(stat: Callable, food: Callable, service: str) -> dict:
    """Stat Check's and the nutrition service's keys stay in the server's
    config: a wrong one saved from here would leave no way back in."""
    name, call = {"stat": ("Stat Check", lambda: points_of(stat, METRICS["steps"], 3)),
                  "food": ("The nutrition service", lambda: food("GET", "/api/ready", None, None))}[service]
    try:
        call()
    except Upstream as e:
        if e.status not in (404, 422):  # it answered, with no data
            return {"id": service, "ok": False, "said": f"{name} refused the server's key."
                    if e.status in (401, 403) else f"{name} didn't answer."}
    return {"id": service, "ok": True, "said": f"{name} answered."}


def sleep_by_activity(stat: Callable) -> dict:
    """Stat Check's comparison, plus the nights behind it for the dots. The
    grouping follows its rule: active = active calories above the median it
    returns, and each night is matched with the day before it."""
    params = {"outcome_metric": METRICS["sleep"], "lag_days": 1, "days": ACTIVE_REST_DAYS}
    result = stat("GET", "/health-active-rest-comparison", params, None)
    active = {p["date"]: p["value"]
              for p in points_of(stat, "activeKilocalories", ACTIVE_REST_DAYS)}
    nights: dict[str, list] = {"active": [], "rest": []}
    for p in points_of(stat, METRICS["sleep"], ACTIVE_REST_DAYS):
        before = (date.fromisoformat(p["date"]) - timedelta(days=1)).isoformat()
        if before in active:
            group = "active" if active[before] > result["active_day_threshold_kcal"] else "rest"
            nights[group].append(p["value"])
    return {**result, "nights": nights}


ENOUGH_SLEEP = 7 * 3600  # the 7 hours or more advised for adults


def sleep_screen(stat: Callable, now: datetime, food: Optional[Callable] = None) -> dict:
    """Last night, stage by stage, and what Garmin made of each part. Naps they
    typed in stand beside it, and never change a score."""
    naps = block(lambda: food("GET", "/api/naps", {"days": 30}, None)) if food else {"naps": []}

    def lately() -> dict:
        start = (now.date() - timedelta(days=29)).isoformat()
        nights = sleep_stages(stat, 30, start)
        asleep = [sum(n[k] for k in STAGES) for n in nights]
        on = {n["date"] for n in nights}
        napped = 60 * sum(n["minutes"] for n in naps.get("naps", []) if n["day"] in on)
        return {"nights": len(asleep), "average_seconds": round(sum(asleep) / len(asleep)) if asleep else None,
                "enough": sum(s >= ENOUGH_SLEEP for s in asleep),
                "with_naps_seconds": round((sum(asleep) + napped) / len(asleep)) if asleep and napped else None}

    return {"today": now.date().isoformat(), "loaded_at": now.isoformat(), "naps": naps,
            **together(scores=lambda: points_of(stat, METRICS["sleep"], HEART_YEAR),
                       asleep=lambda: points_of(stat, OTHERWISE["sleep"], HEART_YEAR),
                       stages=lambda: sleep_stages(stat, HEART_YEAR, (now.date() - timedelta(days=HEART_YEAR)).isoformat()),
                       lately=lately, night=lambda: stat("GET", "/health-sleep-night", {"unscored": True}, None),
                       regularity=lambda: stat("GET", "/health-sleep-regularity", {"days": 30}, None))}


def sleep_stages(stat: Callable, days: int, start: str) -> list[dict]:
    """Seconds in each stage per night, for the nights that have all three."""
    with ThreadPoolExecutor(max_workers=3) as pool:
        got = dict(zip(STAGES, pool.map(lambda m: points_of(stat, m, days), STAGES.values())))
    by = {k: {p["date"]: p["value"] for p in points} for k, points in got.items()}
    return [{"date": d, **{k: by[k][d] for k in STAGES}} for d in sorted(by["deep"])
            if d >= start and all(d in by[k] for k in STAGES)]


def trends_screen(stat: Callable, now: datetime, metric: str, period: int) -> dict:
    if metric not in METRICS or period not in PERIODS:
        raise ValueError("unknown metric or period")
    today, name = now.date().isoformat(), name_of(stat, metric)
    start = (now.date() - timedelta(days=period - 1)).isoformat()
    extra = {"stages": lambda: sleep_stages(stat, period, start)} if metric == "sleep" else {}
    got = together(
        **extra,
        points=lambda: points_of(stat, name, max(period, RANGE_DAYS + 1)),
        trend=lambda: stat("GET", "/health-trend", {"metric": name, "period_days": period}, None),
        activity=lambda: sleep_by_activity(stat),
        notes=lambda: stat("GET", "/annotations", {"days": period}, None)["annotations"])
    points = got["points"]
    if name == OTHERWISE["sleep"]:
        got["by_time"] = True
        if isinstance(points, list):
            points = [in_hours(p, "value") for p in points]
    if isinstance(points, list):
        got["range"] = normal_range(points, today)
        got["points"] = [p for p in points if p["date"] >= start]
        got["start"] = start
    return {"today": today, "loaded_at": now.isoformat(), "metric": metric, "period": period, **got}


def patterns_screen(stat: Callable, now: datetime, period: int) -> dict:
    """What goes with what in their own days, and every day's steps and sleep."""
    if period not in PERIODS:
        raise ValueError("unknown period")
    start = (now.date() - timedelta(days=period - 1)).isoformat()

    def days(metric: str) -> dict:
        name = name_of(stat, metric)
        by_time = name == OTHERWISE.get(metric)
        points = [p for p in points_of(stat, name, period) if p["date"] >= start]
        return {"by_time": by_time, "points": [in_hours(p, "value") for p in points] if by_time else points}

    return {"today": now.date().isoformat(), "loaded_at": now.isoformat(), "period": period, "start": start, **together(
        patterns=lambda: stat("GET", "/health-day-patterns", {"days": period}, None)["patterns"],
        steps=lambda: days("steps"), sleep=lambda: days("sleep"),
        notes=lambda: stat("GET", "/annotations", {"days": period}, None)["annotations"])}


def morning(stat: Callable, food: Callable, now: datetime) -> dict:
    """What's done this morning, for the phone's reminder. A part that couldn't
    be read is null, not "not done"."""
    today = now.date().isoformat()

    def strap() -> bool:
        got = stat("GET", "/health-morning-hrv", {"days": 7}, None)["readings"]
        return any(r["date"] == today and not r.get("skipped_reason") for r in got)

    done = together(weigh=lambda: any(d["date"] == today for d in food("GET", "/api/goal", None, None)["days"]),
                    strap=strap, checkin=lambda: food("GET", "/api/checkin", {"days": 1}, None)["today"] is not None)
    return {"today": today, "done": {k: (False if v.get("error") == "no_data" else None) if isinstance(v, dict) else v
                                     for k, v in done.items()}}


def log_screen(stat: Callable, food: Callable, now: datetime) -> dict:
    def readings() -> list[dict]:
        rows = stat("GET", "/heart-vitals-history", {"days": 365}, None)["readings"]
        newest: dict[str, str] = {}
        for r in rows:
            newest[r["posture"]] = max(newest.get(r["posture"], ""), r["timestamp"])
        return [{**{k: r[k] for k in ("timestamp", "posture", "systolic", "diastolic", "pulse")},
                 "category": r["single_reading_category"],
                 # Stat Check can only delete the newest reading of a posture.
                 "deletable": r["timestamp"] == newest[r["posture"]]} for r in rows]

    return {"today": now.date().isoformat(), "loaded_at": now.isoformat(), **together(
        readings=readings, checkin=lambda: {"answers": food("GET", "/api/checkin", {"days": 1}, None)["today"]},
        notes=lambda: stat("GET", "/annotations", {"days": 365}, None)["annotations"])}


HEART_DAYS = 90
HEART_YEAR = 365  # the heart page graphs up to a year


def _nights(stat: Callable, name: str, today: str, days: int = HEART_DAYS) -> dict:
    points = points_of(stat, name, days)
    latest = points[-1] if points else None
    return {"points": points, "latest": latest, "is_today": latest is not None and latest["date"] == today,
            "range": normal_range(points, latest["date"] if latest else today)}


def _workouts(stat: Callable, food: Callable, days: int) -> list[dict]:
    """Newest first, without the recordings they name as chest strap readings."""
    named = block(lambda: food("GET", "/api/settings", None, None)).get("strap_name")
    return stat("GET", "/health-workouts", {"days": days, "strap_name": named}, None)["workouts"]


def _workout_minutes(workouts: list[dict]) -> list[dict]:
    """Minutes on each day with a workout, oldest first."""
    days: dict[str, float] = {}
    for w in workouts:
        if w.get("seconds"):
            days[w["date"]] = days.get(w["date"], 0) + w["seconds"] / 60
    return [{"date": d, "value": round(v, 1)} for d, v in sorted(days.items())]


def _pressure_days(rows: list[dict], tz) -> list[dict]:
    """The average of each day's readings, oldest first."""
    days: dict[str, list[dict]] = {}
    for r in rows:
        days.setdefault(datetime.fromisoformat(r["timestamp"]).astimezone(tz).date().isoformat(), []).append(r)
    return [{"date": d, **{k: round(statistics.fmean(r[k] for r in rs)) for k in ("systolic", "diastolic")}} for d, rs in sorted(days.items())]


def moving_screen(stat: Callable, food: Callable, now: datetime) -> dict:
    """Active minutes, workouts, heart rate through the day, and the shape of an average day."""
    return {"today": now.date().isoformat(), "loaded_at": now.isoformat(), **together(
        active=lambda: stat("GET", "/health-active-minutes", {"days": HEART_DAYS}, None),
        workouts=lambda: _workouts(stat, food, 30),
        pulse=lambda: stat("GET", "/health-heart-rate-day", {"days": 30}, None),
        rhythm=lambda: stat("GET", "/health-circadian-rhythm", {"days": 28}, None))}


def effects_screen(stat: Callable, now: datetime) -> dict:
    """What followed days with alcohol, caffeine and whatever else they keep in their watch's journal."""
    return {"today": now.date().isoformat(), "effects": block(lambda: stat("GET", "/health-lifestyle-effects", {"days": 365}, None))}


def breathing_screen(stat: Callable, now: datetime) -> dict:
    """Breathing rate and blood oxygen, each averaged over the night, and VO2 max from a watch that estimates it."""
    today = now.date().isoformat()
    return {"today": today, "loaded_at": now.isoformat(), **together(
        breaths=lambda: _nights(stat, "averageRespirationValue", today), oxygen=lambda: _nights(stat, "averageSpO2Value", today),
        vo2=lambda: {"points": points_of(stat, "VO2_max_value", 365)})}


def heart_screen(stat: Callable, food: Callable, now: datetime) -> dict:
    """Everything about the heart in one place: the watch's nights, the chest
    strap's mornings, blood pressure and what the scale said."""
    today = now.date().isoformat()

    def nightly(metric: str) -> dict:
        name = name_of(stat, metric)
        return {**_nights(stat, name, today, HEART_YEAR),
                "trend": block(lambda: stat("GET", "/health-trend", {"metric": name, "period_days": 28}, None))}

    def stress() -> dict:
        got = stat("GET", "/health-stress", {"days": HEART_DAYS}, None)  # as far back as it goes
        return {**got["now"], "points": [{"date": x["date"], "value": x["average"]} for x in got["daily"]]}

    def active() -> dict:
        got = stat("GET", "/health-active-minutes", {"days": HEART_YEAR}, None)
        return {**{k: v for k, v in got.items() if k != "daily"},
                "points": [{"date": x["date"], "value": x["week"]} for x in got["daily"] if x["week"] is not None]}

    def mornings() -> dict:
        got = stat("GET", "/health-morning-hrv", {"days": HEART_YEAR}, None)
        mean = got.get("ln_rmssd_7d_mean")
        return {"readings": [{**{k: r.get(k) for k in ("date", "start_local", "mean_hr", "rmssd_ms")},
                              "misread_pct": r.get("pct_beats_corrected"), "refused": r.get("skipped_reason")}
                             for r in got["readings"]],
                "this_week": got["last_7_days_count"], "week_ms": round(math.exp(mean), 1) if mean is not None else None}

    def pressure() -> dict:
        got = stat("GET", "/heart-vitals-history", {"days": 365}, None)
        rows = got["readings"]
        sitting = [r for r in rows if r["posture"] == "sitting"]
        last = max(rows, key=lambda r: r["timestamp"], default=None)
        return {"latest": last and {k: last[k] for k in ("timestamp", "posture", "systolic", "diastolic", "pulse")},
                "sitting": len(sitting), "points": _pressure_days(sitting, now.tzinfo),
                "systolic": got["rolling_avg_systolic_by_posture"].get("sitting"),
                "diastolic": got["rolling_avg_diastolic_by_posture"].get("sitting"),
                "enough": got["rolling_avg_category_by_posture"].get("sitting") is not None}

    def scale() -> dict:
        body = food("GET", "/api/goal", None, None).get("body") or {}
        keys = ("heart_rate_bpm", "cardiac_index")
        return {"date": body.get("date"), "parts": [p for p in body.get("parts", []) if p["key"] in keys],
                "history": {k: v for k, v in body.get("history", {}).items() if k in keys}}

    got = {"today": today, "loaded_at": now.isoformat(), **together(
        stress=stress, active=active,
        breaths=lambda: _nights(stat, "averageRespirationValue", today, HEART_YEAR),
        oxygen=lambda: _nights(stat, "averageSpO2Value", today, HEART_YEAR),
        rhr=lambda: nightly("rhr"), hrv=lambda: nightly("hrv"), mornings=mornings, pressure=pressure, scale=scale,
        workouts=lambda: _workouts(stat, food, HEART_YEAR))}
    if isinstance(year := got["workouts"], list):
        since = (now.date() - timedelta(days=30)).isoformat()
        got |= {"workouts": [w for w in year if w["date"] >= since], "workout_days": {"points": _workout_minutes(year)}}
    return got


def records_screen(stat: Callable, food: Callable, now: datetime) -> dict:
    """What they keep by hand, with a sensor's glucose and the night's skin
    temperature beside it. Each part can be missing on its own."""
    kept = together(records=lambda: food("GET", "/api/records", None, None))
    own = kept["records"].get("range") or {}  # their care team's, or the published one
    return {"today": now.date().isoformat(), **kept, **together(
        sensor=lambda: stat("GET", "/health-glucose", {"days": 14, **{k: own[k] for k in ("low", "high") if k in own}}, None),
        skin=lambda: {"points": points_of(stat, "avgSkinTempDeviationC", HEART_DAYS)})}


def delete_reading(stat: Callable, posture: str, timestamp: str) -> dict:
    """Delete one reading, but only if it is still the newest of its posture:
    Stat Check deletes "the last one", which may not be the one on screen."""
    rows = stat("GET", "/heart-vitals-history", {"days": 365}, None)["readings"]
    times = [r["timestamp"] for r in rows if r["posture"] == posture]
    if not times or max(times) != timestamp:
        raise Upstream(409, "A newer reading has been logged since. Reload and try again.")
    return stat("DELETE", "/heart-vitals/last", {"posture": posture}, None)
