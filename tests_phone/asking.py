"""Ask one version everything a phone app asks, on made-up data, and write the answers down.

    python asking.py server <answers.json>            the real libraries on PostgreSQL
    python asking.py phone <answers.json> <folder>    the stand-ins on SQLite

A process of its own for each, because they are different modules with the same names."""

import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from version import ROOT, OUT, PHONE, TZ, go  # noqa: F401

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
for days in (28, 56, 90): ask("GET", f"patterns?period={days}")
ask("GET", "patterns?period=5")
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
typed = {"name": "Leek pasta", "servings": 4, "ingredients": "1 1/2 lb leeks, sliced\n2 tbsp olive oil\n\u00bd cup breadcrumbs", "steps": "1. Soften the leeks in the oil.\n2. Add the breadcrumbs."}
own = ask("POST", "recipe", typed)["id"]
ask("POST", "recipe", typed)  # the same tap twice
ask("POST", "recipe", {**typed, "name": " "})
steps = [s["id"] for s in ask("GET", f"recipe/{own}")["steps"]]
ask("PUT", f"recipe/{own}", {"seen": steps, "name": "Leeks", "servings": 2, "steps": [{"step_id": steps[0], "text": "Fry."}, {"step_id": steps[1], "remove": True}, {"text": "Serve."}]})
ask("PUT", f"recipe/{own}", {"seen": steps, "name": "An old page"})
ask("PUT", f"recipe/{own}", {"seen": [s["id"] for s in go("GET", f"recipe/{own}")[1]["steps"]], "tags": ["quick", "soup"]})
ask("PUT", "recipe-tags", {"tag": "soup", "to": "Soup"})
ask("PUT", "recipe-tags", {"tag": "nobody has this"})
ask("POST", "recipe/from-link", {"url": "http://127.0.0.1/soup"})  # not a public address
import nutrition_service  # noqa: E402

nutrition_service.look_up = lambda *_: ({"source": "USDA", "name": "Made-up leeks", "serving_description": "1 cup", "serving_grams": 90, "warnings": [], "nutrients_per_serving": {"energy_kcal": 50}}, True,
                                        {"source": "USDA", "ingredients": "Leeks, WHEY, wheat", "allergens": ["en:milk"]})
code = "049000028911"
scans = [ask("GET", f"barcode/{code}"), ask("POST", f"barcode/{code}", {"name": "Made-up leeks", "serving_grams": 90, "nutrients_per_serving": {"energy_kcal": 50}}), ask("GET", f"barcode/{code}")]
assert all(x["listing"]["ingredients"] == "Leeks, WHEY, wheat" for x in scans), scans
ask("POST", "pantry", {"food": "leeks", "amount": 2, "unit": "", "location": "Fridge", "code": code})
ask("POST", "pantry", {"food": "leeks", "amount": 2, "unit": "", "location": "Fridge", "code": "x"})
assert food_api.get_service()._shelf({"dairy": "strict", "soy": "strict"})("Leeks") == {"dairy"}
ask("GET", "dishes")
ask("GET", "food")
ask("DELETE", f"recipe/{own}")
ask("DELETE", f"recipe/{own}")
ask("DELETE", "recipe/14")
key = "key-{:08d}".format
day = demo_data.today(TZ)
ask("POST", "water", {"key": key(1), "ml": 500})
ask("POST", "water", {"key": key(1), "ml": 500})  # the same tap twice
ask("POST", "water", {"key": key(2), "ml": 0})
ask("POST", "water", {"key": "x", "ml": 5})
ask("GET", "water")
milk = ask("POST", "barcode/0051500255162", {"name": "Oat milk", "serving_description": "1 cup", "serving_grams": 240, "nutrients_per_serving": {"energy_kcal": 70}})["food"]["food_id"]
ask("GET", f"foods/{milk}/label")
ask("PUT", f"foods/{milk}/label", {"name": "Oat milk", "serving_description": "1 cup", "serving_grams": 240, "nutrients_per_serving": {"energy_kcal": 70, "carbs_g": 3}})
ask("GET", "barcode/0051500255162")
ask("GET", "foods/-99999/label")
on = ask("GET", "food")["today"]
had = ask("POST", "eaten", {"key": key(3), "items": [{"food_id": milk, "grams": 240}], "eaten_on": on, "meal": "drink", "confirmed": True})["entry_ids"][0]
assert ask("PATCH", f"eaten/{had}", {"amount": 120.5, "confirmed": True})["changed"]
ask("PATCH", f"eaten/{had}", {"amount": 0})
mine = [e for e in ask("GET", "food")["days"][-1]["entries"] if e["id"] == had]
assert [(e["grams"], e["liquid"]) for e in mine] == [(120.5, True)]
ask("DELETE", f"eaten/{had}")
ask("PATCH", f"eaten/{had}", {"amount": 5, "confirmed": True})  # gone
pots = ask("GET", "leftovers")["batches"]
assert pots, "the made-up food has leftovers"
pot = pots[0]["batch_id"]
ask("PUT", f"leftovers/{pot}/left", {"fridge": 1.5, "frozen": 6, "room_temp": 0.25})
assert ask("GET", "leftovers")["batches"][0]["portions_left"] == 7.75
ask("PUT", f"leftovers/{pot}/left", {"fridge": 40, "frozen": 40, "room_temp": 0})
ask("PUT", f"leftovers/{pot}/left", {"fridge": -1, "frozen": 0, "room_temp": 0})
ask("GET", "plan")
ask("PUT", f"leftovers/{pot}/left", {"fridge": 0, "frozen": 0, "room_temp": 0})
assert pot not in [b["batch_id"] for b in ask("GET", "leftovers")["batches"]]
ask("PUT", f"leftovers/{pot}/left", {"fridge": 1, "frozen": 0, "room_temp": 0})
ask("PUT", "checkin", {"tired": 2, "stress": 3})
ask("PUT", "checkin", {"tired": 7})
ask("PUT", "checkin", {"nope": 1})
ask("POST", "records/medicines", {"name": "Example", "how": "10 mg"})
ask("POST", "records/symptoms", {"what": "Headache", "how_bad": 2, "key": key(3)})
woke = datetime.now(timezone.utc).replace(hour=0, minute=1, second=0, microsecond=0).isoformat()
nap = ask("POST", "records/naps", {"minutes": 30, "ended_at": woke, "key": key(3)})["id"]
assert ask("POST", "records/naps", {"minutes": 30, "ended_at": woke, "key": key(3)})["id"] == nap  # the same tap twice
ask("POST", "records/naps", {"minutes": 2000, "ended_at": woke, "key": key(4)})
assert [n["minutes"] for n in ask("GET", "sleep")["naps"]["naps"]] == [30]
ask("PUT", f"records/naps/{nap}", {"minutes": 45, "ended_at": woke, "key": key(3)})
ask("DELETE", f"records/naps/{nap}")
ask("POST", f"records/naps/{nap}/back")
ask("GET", "records")
ask("POST", "shopping", {"name": "Eggs", "amount": "12"})
ask("GET", "shopping")
rope = next(i["id"] for i in ask("POST", "shopping", {"name": "Paper towels", "store": "Costco"})["items"] if i["name"] == "Paper towels")
ask("PATCH", f"shopping/{rope}", {"store": "costco"})
ask("PATCH", f"shopping/{rope}", {"removed": True})
assert next(i["store"] for i in ask("POST", "shopping", {"name": "Paper towels"})["items"] if i["name"] == "Paper towels") == "Costco"
ask("PATCH", f"shopping/{rope + 1}", {"store": ""})
ask("PATCH", f"shopping/{rope + 1}", {"for_whom": "guest"})
pet = ask("PUT", "settings", {"pets": [{"id": "0a1b2c3d", "name": "Rex", "kind": "dog", "avoid": ["chicken"]}]})["pets"][0]["id"]
ask("PATCH", f"shopping/{rope + 1}", {"for_whom": f"pet:{pet}"})
ask("PATCH", f"shopping/{rope + 1}", {"removed": True})
assert ask("POST", "shopping", {"name": "Paper towels"})["items"][-1]["for_names"] == ["Rex"]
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
