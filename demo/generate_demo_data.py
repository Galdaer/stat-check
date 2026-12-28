"""Write 90 days of made-up Garmin data to an InfluxDB 1.x database, in the
same layout garmin-grafana uses, so the API, the MCP server and Grafana can
be tried without a Garmin account. Nothing here is anyone's real data.

The data has a story the analyses can find:
  - resting heart rate improves slowly (about 55 to 51 bpm over 90 days)
  - a travel week 18-24 days ago: resting HR up, HRV down, sleep worse
  - weight falls slowly (about 82 to 80 kg), weighed most mornings
  - more active days are followed by better sleep scores
  - a Garmin Connect lifestyle journal, logged on most days: nights after
    alcohol have lower sleep scores and HRV and a higher resting HR the next
    morning; morning caffeine makes no difference

Usage (standard library only):
  python3 demo/generate_demo_data.py --influx-url http://localhost:8086 \\
      --database GarminStats --tz America/Chicago
"""

import argparse
import math
import os
import random
import urllib.request
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

DAYS = 90
TRAVEL_DAYS = range(18, 25)  # days ago
TAGS = "Database_Name=GarminStats,Device=demo-watch"


def line(measurement, fields, when, tags=()):
    parts = []
    for key, value in fields.items():
        parts.append(f"{key}={value}i" if isinstance(value, int) else f"{key}={float(value)!r}")
    return f"{','.join([measurement, TAGS, *(f'{k}={v}' for k, v in tags)])} {','.join(parts)} {int(when.timestamp())}"


def journal_line(behavior, category, status, value, day):
    """garmin-grafana's LifestyleJournal: one point per behavior per logged
    day, at UTC midnight of that date, status 1 = yes."""
    tags = f"{TAGS},behavior={behavior.replace(' ', chr(92) + ' ')},category={category}"
    when = datetime(day.year, day.month, day.day, tzinfo=timezone.utc)
    return f"LifestyleJournal,{tags} status={status}i,value={float(value)!r} {int(when.timestamp())}"


def build(tz_name, seed=7):
    rng = random.Random(seed)
    # The journal draws from its own random stream, so it doesn't shift the
    # other random draws; only nights after alcohol change.
    journal_rng = random.Random(seed + 1000)
    scale_rng = random.Random(seed + 2000)
    prev_drank = False
    tz = ZoneInfo(tz_name)
    # Two copies made for comparing are given the same moment.
    now = datetime.fromisoformat(at).astimezone(tz) if (at := os.environ.get("DEMO_NOW")) else datetime.now(tz)
    today = now.date()
    lines = []
    prev_steps = 9000
    for days_ago in range(DAYS, -1, -1):
        day = today - timedelta(days=days_ago)
        travel = days_ago in TRAVEL_DAYS
        progress = (DAYS - days_ago) / DAYS

        steps = int(rng.gauss(9000, 2600) * (0.55 if travel else 1.0))
        steps = max(2500, min(17000, steps))
        if days_ago == 0:
            steps = int(steps * 0.45)  # today isn't over yet
        rhr = round(55 - 4 * progress + rng.gauss(0, 1.1) + (5 if travel else 0) + (2 if prev_drank else 0))
        stress = rng.gauss(30, 7) + (12 if travel else 0)
        midnight = datetime.combine(day, datetime.min.time(), tz)

        # Last night's sleep, scored on waking this morning. It follows
        # yesterday's activity, which is what the active/rest analysis finds.
        sleep_hours = rng.gauss(7.3, 0.45) - (0.9 if travel else 0)
        score = 74 + (prev_steps - 9000) / 900 + rng.gauss(0, 4) - (14 if travel else 0)
        score = int(max(45, min(96, score - (7 if prev_drank else 0))))
        hrv = rng.gauss(52 + 4 * progress, 3.5) - (11 if travel else 0) - (6 if prev_drank else 0)
        bedtime = midnight - timedelta(minutes=60 - rng.gauss(0, 25 if not travel else 55))
        wake = bedtime + timedelta(hours=sleep_hours)
        total = int(sleep_hours * 3600)
        deep, rem = int(total * rng.uniform(0.15, 0.22)), int(total * rng.uniform(0.18, 0.25))

        lines.append(line("DailyStats", {
            "restingHeartRate": rhr,
            "minHeartRate": rhr - rng.randint(3, 7),
            "maxHeartRate": rng.randint(118, 165),
            "totalSteps": steps,
            "totalDistanceMeters": int(steps * 0.78),
            "activeKilocalories": round(steps * 0.045 + rng.gauss(0, 40), 1),
            "bmrKilocalories": round(1790.0 * (now - midnight).total_seconds() / 86400, 1) if days_ago == 0 else 1790.0,
            "restStressPercentage": round(max(5.0, stress), 2),
            "moderateIntensityMinutes": max(0, int((steps - 6000) / 180)),
            "vigorousIntensityMinutes": 24 if days_ago % 4 == 1 else 0,
            "bodyBatteryHighestValue": min(100, int(score * 0.9 + rng.gauss(10, 5))),
            "bodyBatteryLowestValue": int(max(5, rng.gauss(22, 7))),
            "bodyBatteryAtWakeTime": min(100, int(score * 0.85 + rng.gauss(8, 5))),
        }, midnight))
        lines.append(line("SleepSummary", {
            "sleepTimeSeconds": total,
            "deepSleepSeconds": deep,
            "remSleepSeconds": rem,
            "lightSleepSeconds": total - deep - rem,
            "sleepScore": score,
            "avgOvernightHrv": round(hrv, 1),
            "avgSleepStress": round(max(5.0, rng.gauss(18, 4) + (8 if travel else 0)), 1),
            "averageSpO2Value": round(rng.gauss(95.5, 0.8), 1),
            "averageRespirationValue": round(rng.gauss(14.2, 0.4) + (0.6 if travel else 0), 1),
            "restingHeartRate": rhr,
        }, wake.astimezone(timezone.utc)))

        # Per-minute sleep stages (0 deep, 1 light, 2 REM, 3 awake).
        minute = bedtime
        while minute < wake:
            cycle = ((minute - bedtime).total_seconds() / 60) % 90
            stage = 0 if cycle < 20 else 1 if cycle < 60 else 2
            if rng.random() < 0.03:
                stage = 3
            lines.append(line("SleepIntraday", {"SleepStageLevel": float(stage), "SleepStageSeconds": 60}, minute))
            minute += timedelta(minutes=1)

        # Steps in 15-minute buckets, mostly between 7 a.m. and 9 p.m.
        weights = [max(0.0, math.sin(math.pi * (q / 4 - 7) / 14)) if 7 <= q / 4 < 21 else 0.0 for q in range(96)]
        scale = steps / sum(weights)
        for q, w in enumerate(weights):
            if w:
                count = int(w * scale * rng.uniform(0.5, 1.5))
                lines.append(line("StepsIntraday", {"StepsCount": count}, midnight + timedelta(minutes=15 * q)))

        # Body Battery every 3 minutes: charges in bed, drains while awake.
        level = 30.0
        for m in range(0, 24 * 60, 3):
            t = midnight + timedelta(minutes=m)
            asleep = t < wake or t >= bedtime + timedelta(days=1)
            level += 0.18 if asleep else -0.09 - steps / 9_000_000 * 3
            level = max(5.0, min(100.0, level))
            if t <= now:
                lines.append(line("BodyBatteryIntraday", {"BodyBatteryLevel": int(level)}, t))

        # Stress every 3 minutes: low in bed, up and down by day, and nothing while moving about.
        stress_rng = random.Random(f"stress {days_ago}")
        for m in range(0, 24 * 60, 3):
            t = midnight + timedelta(minutes=m)
            asleep = t < wake or t >= bedtime + timedelta(days=1)
            if t <= now:
                level = stress_rng.gauss(15, 5) if asleep else 38 + 18 * math.sin(m / 95 + days_ago) + stress_rng.gauss(0, 6)
                lines.append(line("StressIntraday", {"stressLevel": int(max(1, min(100, level))) if asleep or stress_rng.random() > 0.15 else -2}, t))

        # Heart rate every 2 minutes, and a run every fourth day.
        beat_rng = random.Random(f"beat {days_ago}")
        ran = midnight + timedelta(hours=17, minutes=30)
        for m in range(0, 24 * 60, 2):
            t = midnight + timedelta(minutes=m)
            asleep = t < wake or t >= bedtime + timedelta(days=1)
            running = days_ago % 4 == 1 and ran <= t < ran + timedelta(minutes=30)
            if t <= now and days_ago < 10:
                lines.append(line("HeartRateIntraday", {"HeartRate": int(rhr + (beat_rng.gauss(1, 2) if asleep else beat_rng.gauss(95, 5) if running else beat_rng.gauss(18, 6)))}, t))
        if days_ago % 4 == 1:
            lines.append(line("ActivitySummary", {
                "Activity_ID": 9000 + days_ago, "activityName": "Evening run", "activityType": "running", "elapsedDuration": 1800.0, "distance": 5000.0,
                "calories": 320.0, "averageHR": 148.0, "maxHR": 171.0, "aerobicTrainingEffect": 3.2, "anaerobicTrainingEffect": 0.8,
                **{f"hrTimeInZone_{i}": s for i, s in enumerate((60.0, 240.0, 780.0, 600.0, 120.0), 1)},
                **{f"hrZoneLowBoundary_{i}": b for i, b in enumerate((95, 114, 133, 152, 171), 1)}}, ran))
        if days_ago == 1:  # every 5 seconds: up to 171 at the end, then two minutes standing still
            for s in range(0, 1800, 5):
                hr = 110 + 61 * min(1.0, s / 1680) if s <= 1680 else 171 - 31 * min(1.0, (s - 1680) / 70)
                lines.append(line("ActivityGPS", {"HeartRate": float(round(hr))}, ran + timedelta(seconds=s), [("ActivityID", str(9000 + days_ago))]))

        if day.day == 1 or days_ago == DAYS:
            utc_midnight = datetime.combine(day, datetime.min.time(), timezone.utc)
            lines.append(line("VO2_Max", {"VO2_max_value": round(45.0 + 2 * progress, 1)}, utc_midnight))
        prev_steps = steps

        # Garmin Connect's weigh-ins, in grams.
        weighed = scale_rng.random() < 0.7
        grams = round((82 - 2 * progress + scale_rng.gauss(0, 0.4)) * 1000)
        if weighed and wake + timedelta(minutes=15) <= now:
            lines.append(line("BodyComposition", {"weight": float(grams)}, wake + timedelta(minutes=15)))

        # Today's journal (most days logged; unlogged days have no points).
        logged = journal_rng.random() < 0.85
        drank = journal_rng.random() < (0.35 if travel else 0.2)
        caffeine = journal_rng.random() < 0.5
        if logged:
            lines.append(journal_line("Alcohol", "Substances", int(drank), journal_rng.choice([1, 2, 2, 3]) if drank else 0, day))
            lines.append(journal_line("Morning Caffeine", "Substances", int(caffeine), 1 if caffeine else 0, day))
        prev_drank = logged and drank
    return lines


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--influx-url", default="http://localhost:8086")
    parser.add_argument("--database", default="GarminStats")
    parser.add_argument("--tz", default="America/Chicago", help="IANA time zone; use the same HEALTH_METRICS_TZ")
    args = parser.parse_args()

    urllib.request.urlopen(urllib.request.Request(
        f"{args.influx_url}/query", data=f"q=CREATE DATABASE {args.database}".encode(), method="POST"))
    lines = build(args.tz)
    for i in range(0, len(lines), 5000):
        body = "\n".join(lines[i:i + 5000]).encode()
        req = urllib.request.Request(f"{args.influx_url}/write?db={args.database}&precision=s", data=body, method="POST")
        urllib.request.urlopen(req)
    print(f"Wrote {len(lines)} points for {DAYS + 1} days to {args.database} (time zone {args.tz}).")


if __name__ == "__main__":
    main()
