"""Ask one version everything a phone app asks, on made-up data, and write the answers down.

    python asking.py server <answers.json>            the real libraries on PostgreSQL
    python asking.py phone <answers.json> <folder>    the stand-ins on SQLite

A process of its own for each, because they are different modules with the same names."""

import json
import os
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
WHICH, OUT = sys.argv[1], sys.argv[2]
TZ = "America/Chicago"
PHONE = WHICH == "phone"
sys.path[1:1] = [str(ROOT / p) for p in (*(["phone/standins", "phone"] if PHONE else []), "", "server", "food", "api", "demo")]
if PHONE:
    import on_phone

    on_phone.start(sys.argv[3], TZ)
    go = lambda verb, path, body=None: (lambda a: (a["status"], a["body"], a["won"]))(  # noqa: E731
        json.loads(on_phone.ask(verb, path, json.dumps(body) if body is not None else "")))
else:
    os.environ.update(DATABASE_BACKEND="postgres", HEALTH_METRICS_TZ=TZ, HEALTH_APP_TZ=TZ, NUTRITION_TZ=TZ, NUTRITION_API_TOKEN="t",
                      HEALTH_API_KEY="", HEALTH_APP_OIDC_ISSUER="https://none.invalid", RESTAURANT_CHARTS="off", STAT_CHECK_DATA=str(Path(OUT).parent))
    from fastapi.testclient import TestClient

    import app_api
    import food_api
    import health_app_core as core
    from api import app as analysis

    def client(name, app):
        c = TestClient(app, headers={"Authorization": "Bearer t", "X-From-App": "1"})

        def call(verb, path, params, body):
            r = c.request(verb, path, params=params, json=body)
            if r.status_code >= 400:
                detail = r.json().get("detail")
                raise core.Upstream(r.status_code, detail if isinstance(detail, str) else f"{name} returned an error ({r.status_code}).")
            if (won := r.headers.get("X-Quests-Won")) and core.WINS.get() is not None:
                core.WINS.get().append(won)
            return r.json()
        return call

    food_api._fdc.search = lambda *_, **__: []  # neither may ask USDA
    app_api.stat, app_api.food = client("Stat Check", analysis), client("The nutrition service", food_api.app)
    app_api.app.user_middleware = [m for m in app_api.app.user_middleware if m.cls is app_api.Wins]  # nobody signs in here
    real = TestClient(app_api.app, raise_server_exceptions=False)

    def go(verb, path, body=None):
        from urllib.parse import unquote

        r = real.request(verb, "/api/" + path, json=body)
        won = r.headers.get("X-Quests-Won")
        try:
            return r.status_code, r.json(), json.loads(unquote(won)) if won else None
        except ValueError:
            return r.status_code, "not JSON", None

import demo_data  # noqa: E402

demo_data.fill(TZ)
demo_data.fill_food()
import food_api  # noqa: E402

food_api.get_service().forget_tandoor()
food_api.get_service()._read_ideas(False)  # otherwise done on the side, and one may be done first
answers = []


def ask(verb, path, body=None):
    status, got, won = go(verb, path, body)
    if status == 422 and isinstance(got.get("detail"), list):
        got = "refused"  # the libraries word it differently
    answers.append({"asked": f"{verb} {path} {json.dumps(body) if body is not None else ''}".strip(), "status": status, "got": got, "won": won})
    return got


routes = re.findall(r'@app\.get\("/api/([^"{]*)"\)', (ROOT / "server/app_api.py").read_text())
for path in routes:
    ask("GET", path)
for metric in ("hrv", "rhr", "sleep", "steps"):
    for days in (28, 56, 90):
        ask("GET", f"trends?metric={metric}&period={days}")
ask("GET", "trends?metric=no")
ask("GET", "trends?period=5")
for words in ("oat", "o", "100%25 nothing"):
    ask("GET", f"foods?q={words}")
recipe = 0
ask("GET", "recipe/12345")
for n in range(1000000000, 1000000040):
    if go("GET", f"recipe/{n}")[0] == 200:
        recipe = n
        ask("GET", f"recipe/{n}")
        break
assert recipe, "the made-up food has a recipe"
key = "key-{:08d}".format
day = demo_data.today(TZ)
ask("POST", "water", {"key": key(1), "ml": 500})
ask("POST", "water", {"key": key(1), "ml": 500})  # the same tap twice
ask("POST", "water", {"key": key(2), "ml": 0})
ask("POST", "water", {"key": "x", "ml": 5})
ask("GET", "water")
ask("PUT", "checkin", {"tired": 2, "stress": 3})
ask("PUT", "checkin", {"tired": 7})
ask("PUT", "checkin", {"nope": 1})
ask("POST", "records/medicines", {"name": "Example", "how": "10 mg"})
ask("POST", "records/symptoms", {"what": "Headache", "how_bad": 2, "key": key(3)})
ask("GET", "records")
ask("POST", "shopping", {"name": "Eggs", "amount": "12"})
ask("GET", "shopping")
ask("PUT", "settings", {"never_eat": ["mushroom"], "pinned_nutrients": ["iron_mg"]})
ask("PUT", "settings", {"diet": {"gluten": "strict", "dairy": "strict"}})
ask("PUT", "settings", {"pinned_nutrients": ["x"]})
ask("POST", "weight", {"key": key(5), "weight_lb": 150.5, "date": day})
ask("POST", "weight", {"key": key(6), "weight_lb": 2000, "date": day})
food_api.get_service()._read_ideas(False)  # the diet changed
noon = int(datetime.combine(datetime.fromisoformat(day).date() - timedelta(days=95), datetime.min.time(), ZoneInfo(TZ)).timestamp()) + 43_200
sent = {"first": str(datetime.fromisoformat(day).date() - timedelta(days=98)), "last": str(datetime.fromisoformat(day).date() - timedelta(days=92)),
        "days": [{"day": str(datetime.fromisoformat(day).date() - timedelta(days=95)), "steps": 8000, "resting": 58, "active_kcal": 400, "total_kcal": 2200}],
        "nights": [{"start": noon - 50_000, "end": noon - 22_000, "stages": [[noon - 50_000, noon - 40_000, "light"], [noon - 40_000, noon - 30_000, "deep"], [noon - 30_000, noon - 22_000, "rem"]]}],
        "hrv": [[noon - 45_000, 41.5], [noon - 25_000, 48.0]], "weight": [[noon, 70.2]], "fat": [[noon + 5, 21.0]], "glucose": [[noon, 101]],
        "pressure": [{"at": noon, "systolic": 118, "diastolic": 76, "pulse": 61, "posture": "sitting"}],
        "workouts": [{"start": noon + 3600, "end": noon + 5400, "kind": "running", "meters": 5000, "average": 140}]}
ask("GET", "phone-health")
ask("POST", "phone-health", sent)  # before it's turned on
ask("PUT", "phone-health", {"on": True})
ask("POST", "phone-health", sent)
ask("POST", "phone-health", sent)  # the same again is stored once
ask("POST", "phone-health", {**sent, "weight": [[noon, 9000]]})
food_api.get_service().forget_readings()  # a server shows them within half a minute
ask("GET", "phone-health")
ask("GET", "heart")
ask("GET", "records")
for path in ("suggestions", "settings", "food", "today", "quests", "goal", "nothing-here"):
    ask("GET", path)
Path(OUT).write_text(json.dumps(answers))
os._exit(0)  # the food service's helpers are still running
