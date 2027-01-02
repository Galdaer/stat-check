"""Moving from the last release to this code, with the same .env and database:
it starts, and everything it could answer before it still answers the same.
Needs Docker and the release's git tag, and is skipped without the tag."""
import json
import os
import subprocess
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
BEFORE = os.environ.get("UPGRADE_FROM", "v0.5.0")
NAME = "stat-check-up-" + uuid.uuid4().hex[:8]
# Somewhere it is about noon. In the early morning the demo's last night isn't over, and
# the release then compared readiness with 31 days instead of 30.
MIDDAY = f"Etc/GMT{datetime.now(timezone.utc).hour - 12:+d}"
SETTINGS = {"DATABASE_BACKEND": "postgres", "POSTGRES_HOST": f"{NAME}-db", "POSTGRES_PORT": "5432", "POSTGRES_USER": "garmin",
            "POSTGRES_PASSWORD": "test-only", "POSTGRES_DATABASE": "garmin_stats", "HEALTH_METRICS_TZ": MIDDAY}

# Run inside each container, so no port of this computer's is used.
ASK = """
import json, sys, urllib.error, urllib.request
for method, path, body in json.load(sys.stdin):
    r = urllib.request.Request('http://127.0.0.1:8011' + path, json.dumps(body).encode() if body else None, {'Content-Type': 'application/json'}, method=method)
    try:
        got = urllib.request.urlopen(r, timeout=60); text = got.read().decode()
        print(json.dumps([got.status, json.loads(text) if 'json' in got.headers['Content-Type'] else text]))
    except urllib.error.HTTPError as e:
        print(json.dumps([e.code, None]))
"""
FILL = """
import json, sys
sys.path.insert(0, '/app')
import db
kinds = {}
for name, tags, fields, at in json.load(sys.stdin):
    kinds.setdefault(name, []).append((at * 1_000_000_000, tags, fields))
for name, rows in kinds.items():
    for i in range(0, len(rows), 5000):
        db.write_points(name, rows[i:i + 5000])
"""


def docker(*args, given=None, ok=True):
    run = subprocess.run(["docker", *args], input=given, capture_output=True, text=True)
    assert run.returncode == 0 or not ok, run.stderr[-2000:] + run.stdout[-2000:]
    return run.stdout.strip()


def start(image, env_file, name):
    docker("run", "-d", "--name", name, "--network", NAME, "--env-file", str(env_file), image)
    until = time.monotonic() + 90
    while subprocess.run(["docker", "exec", name, "curl", "-fs", "http://127.0.0.1:8011/health"], capture_output=True).returncode:
        assert time.monotonic() < until, docker("logs", "--tail", "60", name, ok=False)
        time.sleep(1)


def ask(name, calls):
    said = docker("exec", "-i", name, "python", "-c", ASK, given=json.dumps(calls))
    return [json.loads(line) for line in said.splitlines()]


# Changed on purpose since the release: rest stress leaves out today, which isn't over.
ON_PURPOSE = (".generated_at", ".metrics.restStressPercentage")


def missing(before, after, at=""):
    """What the old answer had that the new one lacks or changed. New things may be added."""
    if any(x in at for x in ON_PURPOSE):
        return []
    if isinstance(before, dict) and isinstance(after, dict):
        return [x for k, v in before.items() for x in (missing(v, after[k], f"{at}.{k}") if k in after else [f"{at}.{k} is gone"])]
    if isinstance(before, list) and isinstance(after, list) and before and all(isinstance(x, dict) and "name" in x for x in before):
        now = {x["name"]: x for x in after}  # such as the list of metrics, which grows
        return [x for b in before for x in (missing(b, now[b["name"]], f"{at}.{b['name']}") if b["name"] in now else [f"{at}.{b['name']} is gone"])]
    if isinstance(before, list) and isinstance(after, list) and len(before) == len(after):
        return [x for i, (a, b) in enumerate(zip(before, after)) for x in missing(a, b, f"{at}[{i}]")]
    same = abs(before - after) < 1e-6 if isinstance(before, float) and isinstance(after, (int, float)) else before == after
    return [] if same else [f"{at}: {str(before)[:80]} is now {str(after)[:80]}"]


@pytest.fixture(scope="module")
def images(tmp_path_factory):
    old = subprocess.run(["git", "-C", str(ROOT), "archive", BEFORE], capture_output=True)
    if old.returncode:
        pytest.skip(f"{BEFORE} isn't in this copy of the repository")
    folder = tmp_path_factory.mktemp("before")
    subprocess.run(["tar", "-x", "-C", str(folder)], input=old.stdout, check=True)
    names = f"{NAME}-old", f"{NAME}-new"
    env_file = folder / "both.env"
    lines = [x for x in (folder / ".env.example").read_text().splitlines()
             if "=" in x and not x.startswith("#") and x.split("=")[0] not in SETTINGS]
    env_file.write_text("\n".join([*lines, *(f"{k}={v}" for k, v in SETTINGS.items())]) + "\n")
    try:
        docker("build", "-q", "-t", names[0], str(folder / "api"))
        docker("build", "-q", "-t", names[1], str(ROOT))
        docker("network", "create", NAME)
        docker("run", "-d", "--name", f"{NAME}-db", "--network", NAME, "-e", "POSTGRES_USER=garmin", "-e", "POSTGRES_PASSWORD=test-only",
               "-e", "POSTGRES_DB=garmin_stats", "postgres:16-alpine")
        until = time.monotonic() + 60
        while subprocess.run(["docker", "exec", f"{NAME}-db", "psql", "-h", "127.0.0.1", "-U", "garmin", "-d", "garmin_stats", "-c", "select 1"],
                             capture_output=True).returncode:
            assert time.monotonic() < until
            time.sleep(1)
        yield *names, env_file
    finally:
        docker("rm", "-fv", f"{NAME}-was", f"{NAME}-is", f"{NAME}-db", ok=False)
        docker("network", "rm", NAME, ok=False)
        docker("rmi", *names, ok=False)


# Changed on purpose since the last release. Empty this at the next one.
MEANT = {"/health-sleep-regularity?days=180": "[1].interpretation:",  # now the study's words: more_regular, typical, less_regular
         "/health-circadian-rhythm": tuple(f"[1].{k}:" for k in (  # no longer counts an hour that's only partly there
             "day_count", "interdaily_stability", "intradaily_variability", "relative_amplitude", "interpretation"))}


def test_the_last_releases_answers_survive_the_update(images):
    old, new, env_file = images
    was, now_is = f"{NAME}-was", f"{NAME}-is"
    sys.path[:0] = [str(ROOT / "demo")]
    import generate_demo_data as demo
    now = datetime.now(timezone.utc)
    demo.line = lambda name, fields, when, tags=(): (name, {"Device": "demo-watch", **dict(tags)}, fields, int(when.timestamp()))
    demo.journal_line = lambda behavior, category, status, value, day: (
        "LifestyleJournal", {"behavior": behavior, "category": category}, {"status": status, "value": float(value)},
        int(datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp()))
    # A watch never sends what hasn't happened yet.
    points = [p for p in demo.build(SETTINGS["HEALTH_METRICS_TZ"]) if p[3] <= now.timestamp()]

    start(old, env_file, was)
    docker("exec", "-i", was, "python", "-c", FILL, given=json.dumps(points))
    docker("restart", was)  # nothing it remembers from before there was data
    time.sleep(5)
    day = (now - timedelta(days=4)).date().isoformat()
    wrote = ask(was, [["POST", "/annotation", {"text": "travel week", "date": day}],
                      *(["POST", "/heart-vitals", {"posture": "sitting", "systolic": 121, "diastolic": 79, "pulse": 60, "timestamp": (now - timedelta(days=d, minutes=m)).isoformat()}]
                        for d in (3, 4, 5) for m in (0, 5))])  # enough for the average to have a category
    assert {s for s, _ in wrote} == {200}, wrote
    questions = [["GET", p, None] for p in (
        "/annotations", "/heart-vitals-history?days=30", "/health-metrics/available", "/health-summary", "/health-readiness", "/health-drift",
        "/health-lifestyle-effects", "/health-sleep-regularity?days=180",  # all the demo has: half a night at the edge no longer counts
        "/health-circadian-rhythm",
        "/health-sleep-night", "/health-calories-burned", "/health-weekend-pattern?metric=totalSteps&days=60", "/health-day-patterns?days=60",
        "/health-correlation?metric_a=totalSteps&metric_b=sleepScore&days=60",
        *(f"/health-trend?metric={m}&period_days=28" for m in ("restingHeartRate", "sleepScore", "avgOvernightHrv", "totalSteps")),
        *(f"/health-metric?metric={m}&days=60" for m in ("restingHeartRate", "sleepScore", "avgOvernightHrv", "totalSteps", "bp_systolic_sitting")))]
    questions.append(["POST", "/health-weight-goal", {"kind": "lose", "rate_pct_per_week": 0.5, "sex": "male", "birth_year": 1988, "height": 180}])
    before = ask(was, questions)
    answered = sum(status == 200 for status, _ in before)
    assert answered >= len(questions) - 2, [(q[1], s) for q, (s, _) in zip(questions, before) if s != 200]
    docker("stop", was)

    start(new, env_file, now_is)

    def wrong_with(before, after):
        found = {q[1]: [m for m in missing(a, b) if not m.startswith(MEANT.get(q[1], "\n"))][:5] for q, a, b in zip(questions, before, after)}
        return {path: lines for path, lines in found.items() if lines}

    wrong = wrong_with(before, ask(now_is, questions))
    # "The last 30 days" moves on by the second, so an old night can drop out between the
    # two answers. Asked together, only a real change still differs, and it does every time.
    if wrong:
        docker("start", was)
        time.sleep(5)
    for _ in range(3):
        if wrong:
            wrong = wrong_with(ask(was, questions), ask(now_is, questions))
    assert not wrong, json.dumps(wrong, indent=1)
