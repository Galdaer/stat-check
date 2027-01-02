"""The app server: what each screen is told, and who is let in."""

import asyncio
import importlib.util
import json
import sys
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

APP = Path(__file__).resolve().parents[1] / "server"


def _load(name):
    spec = importlib.util.spec_from_file_location(name, APP / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


core = _load("health_app_core")
token_mod = _load("health_app_token")
guard = _load("health_app_guard")
NOW = datetime(2026, 12, 21, 21, 30, tzinfo=ZoneInfo("America/New_York"))


def _points(values, end=21):
    return [{"date": f"2026-12-{end - len(values) + 1 + i:02d}", "value": v}
            for i, v in enumerate(values)]


class TestRanges:
    def test_the_day_itself_is_left_out(self):
        r = core.normal_range(_points([50, 52] * 5 + [90]), "2026-12-21")
        assert r["n"] == 10 and r["mean"] == 51

    def test_too_few_readings_give_no_range(self):
        assert core.normal_range(_points([50] * 6), "2026-12-22") is None

    def test_yesterdays_reading_is_not_called_todays(self):
        def stat(*a):
            return {"points": _points([50, 52] * 5, end=20)}

        got = core.reading(stat, "x", "2026-12-21")
        assert got["is_today"] is False and got["latest"]["date"] == "2026-12-20"


class TestFailures:
    def test_one_service_down_leaves_the_rest(self):
        def food(*a):
            raise core.Upstream(0, "The nutrition service didn't answer.")

        def stat(method, path, params, body):
            return {"points": _points([50, 52] * 5)} if path == "/health-metric" else {"ok": 1}

        got = core.today_screen(stat, food, NOW)
        assert got["food"]["error"] == "unavailable"
        assert got["readiness"] == {"ok": 1} and got["hrv"]["is_today"] is True

    def test_no_data_is_told_apart_from_a_failure(self):
        def raiser(status):
            def fn():
                raise core.Upstream(status, "x")
            return fn
        assert core.block(raiser(404))["error"] == "no_data"
        assert core.block(raiser(500))["error"] == "unavailable"

    def test_a_missing_day_is_not_drawn_as_an_empty_one(self):
        def food(method, path, params, body):
            if (params or {}).get("date") == "2026-12-18":
                raise core.Upstream(500, "boom")
            return {"entries": [], "nutrients": [], "days_logged": 0, "daily_average": []}
        got = core.food_screen(food, NOW)
        assert got["error"] == "unavailable" and "days" not in got


class TestSuggestions:
    def test_passes_the_list_on(self):
        got = core.suggestions_screen(lambda *a: {"cook": [{"key": "recipe:t44"}, {"key": "recipe:9"}], "date": "2026-12-20"}, NOW, "https://t.example/")
        assert [c["recipe_url"] for c in got["cook"]] == ["https://t.example/recipe/44", None] and got["today"] == NOW.date().isoformat() and got["loaded_at"]

    def test_only_cards_with_a_picture_ask_for_one(self):
        cards = {"cook": [{"key": "recipe:t44"}, {"key": "recipe:idea-hash"}],
                 "on_sale": [{"key": "kroger:1", "image": "https://x"}, {"key": "kroger:2", "image": None}]}
        got = core.suggestions_screen(lambda *a: cards, NOW)
        assert [c["photo"] for c in got["cook"] + got["on_sale"]] == ["recipe:t44", None, "kroger:1", None]

    def test_failure_is_said(self):
        def food(*a):
            raise core.Upstream(0, "The nutrition service didn't answer.")
        got = core.suggestions_screen(food, NOW)
        assert got["error"] == "unavailable" and "didn't answer" in got["detail"]


class TestFood:
    def test_average_stops_at_yesterday(self):
        asked = {}

        def food(method, path, params, body):
            asked.update(params)
            return {"days_logged": 1, "daily_average": [{"key": "a"}]}
        core.food_average(food, "2026-12-21")
        assert asked == {"start": "2026-12-14", "end": "2026-12-20"}

    @pytest.mark.parametrize("what,name,amount", [
        ("2 portion(s) of Garlic Shrimp (Skinnytaste) (batch 2)", "Garlic Shrimp (Skinnytaste)", "2 portions"),
        ("1 portion(s) of Chili (batch 6)", "Chili", "1 portion"),
        ("118 g Bananas, raw", "Bananas, raw", "118 g"),
        ("Something else", "Something else", ""),
    ])
    def test_names(self, what, name, amount):
        assert core.tidy_food(what) == name and core.food_amount(what) == amount


def test_planned_meals_link_to_their_recipe():
    plan = {"meals": [{"tandoor_id": 7}, {"tandoor_id": None}, {}]}
    got = core.with_recipe_urls(plan, "https://recipes.example")["meals"]
    assert [m["recipe_url"] for m in got] == ["https://recipes.example/recipe/7", None, None]
    assert core.with_recipe_urls({}, "https://recipes.example") == {}


class TestSleepByActivity:
    def test_nights_follow_stat_checks_grouping(self):
        kcal = _points([100, 300, 100, 300], end=20)
        sleep = _points([60, 80, 61, 81], end=21)

        def stat(method, path, params, body):
            if path == "/health-active-rest-comparison":
                return {"active_day_threshold_kcal": 200.0}
            return {"points": kcal if params["metric"] == "activeKilocalories" else sleep}
        assert core.sleep_by_activity(stat)["nights"] == {"active": [80, 81], "rest": [60, 61]}


class TestWidget:
    """A widget is asked for often and read at a glance, so it gets only what it shows, with the time of each reading."""

    def _ask(self, *stats, now=None, goal=None):
        asked = []

        def stat(method, path, params, body):
            asked.append(path)
            if path == "/health-now":
                return now or {"battery": {"value": 58, "at": "2026-12-21T12:36:00-05:00"}, "steps": None}
            return {"points": _points([50, 52] * 5, end=20)} if path == "/health-metric" else {"date": "2026-12-21", "readiness_z_score": .4, "x": 1}

        def food(method, path, params, body):
            asked.append(path)
            return {"/api/day": {"nutrients": [], "entries": []}, "/api/water": {"total_ml": 900, "goal_ml": 2700, "drinks": []},
                    "/api/settings": {"units": "us", "resting_kcal": None, "gain_kcal": 0, "protein_low_g": None, "protein_high_g": None},
                    "/api/goal": goal or {"days": [{"date": "2026-12-19", "lb": 150.2}],
                                          "watch": {"days": [{"date": "2026-12-20", "kcal": 2400}]}}}[path]
        return core.widget_screen(stat, food, NOW, list(stats)), asked

    def test_each_reading_keeps_its_time_or_date(self):
        got, _ = self._ask("battery", "rhr", "weight", "readiness")
        assert got["stats"] == {"battery": {"value": 58, "at": "2026-12-21T12:36:00-05:00"},
                                "readiness": {"date": "2026-12-21", "readiness_z_score": .4},
                                "rhr": {"date": "2026-12-20", "value": 52, "by_time": False},
                                "weight": {"date": "2026-12-19", "value": 150.2}}
        assert got["water"] == {"total_ml": 900, "goal_ml": 2700}

    def _also(self, *also, **answers):
        def food(method, path, params, body):
            got = {"/api/day": {"nutrients": [], "entries": [{"entry_id": 1, "meal": "lunch", "what": "Oats", "kcal": 1}]}, "/api/water": {},
                   "/api/settings": {"resting_kcal": None, "gain_kcal": 0, "protein_low_g": None, "protein_high_g": None}, "/api/goal": {}, **answers}.get(path)
            if got is None:
                raise core.Upstream(0, "x")
            return got
        return core.widget_screen(food, food, NOW, [], also)

    def test_only_todays_meals_come_with_whether_they_are_eaten(self):
        def meal(name, date="2026-12-21", eaten=False):
            return {"plan_id": 1, "date": date, "meal": "Dinner", "name": name, "eat": 1.0, "grams": 150, "meal_kcal": 195, "eaten": eaten, "missing": ["salt"]}
        got = self._also("coming", **{"/api/week": {"meals": [meal("Oats", eaten=True), meal("Rice"), meal("Stew", "2026-12-22")]}})["coming"]
        assert got == {"meals": [{"meal": "Dinner", "name": n, "meal_kcal": 195, "eaten": e} for n, e in (("Oats", True), ("Rice", False))]}
        assert self._also("coming")["coming"]["error"] == "unavailable" and "coming" not in self._also("todo")

    def test_what_is_left_today_names_no_medicine(self):
        got = self._also("todo", **{
            "/api/quests": {"today": [{"key": "water", "kind": "reach", "title": "Drink more", "status": "open", "so_far": 44, "points": 5}], "log": {"status": "won", "points": 5}},
            "/api/supplements": {"supplements": [{"id": 1, "name": "Zinc"}, {"id": 2, "name": "D"}], "taken": [{"entry_id": 9, "supplement_id": 2}]},
            "/api/records": {"medicines": [{"id": 3, "name": "Private"}, {"id": 4, "name": "Private"}, {"id": 5, "name": "Private", "as_needed": True}],
                             "missed": [{"id": 3, "day": "2026-12-21"}, {"id": 4, "day": "2026-12-20"}]}})["todo"]
        assert "Private" not in str(got) and got["meals"] == ["lunch"]
        assert got["medicines"] == {"all": [{"id": 3, "taken": False}, {"id": 4, "taken": True}]}
        assert got["supplements"] == {"all": [{"id": 1, "entry": None}, {"id": 2, "entry": 9}]}
        assert [(q["title"], q["status"]) for q in got["quests"]["list"]] == [("Drink more", "open"), ("Log everything you eat", "won")]

    def test_the_shopping_list_keeps_its_aisles(self):
        spot = {"name": "Aisle 12", "aisle": 12, "sure": True}
        got = self._also("shopping", **{"/api/shopping": {"aisles": True, "unplaced": 1, "total": 5, "items": [
            {"id": 1, "name": "oats", "amount": "2 lb", "got": False, "spot": spot, "product": {"name": "x"}, "warn": None, "store": "Costco", "elsewhere": True}]}})
        assert got["shopping"] == {"aisles": True, "unplaced": 1, "items": [{"id": 1, "name": "oats", "amount": "2 lb", "got": False, "spot": spot, "store": "Costco", "elsewhere": True}]}
        assert "todo" not in got

    def test_a_list_that_did_not_load_says_so(self):
        got = self._also("todo", "shopping")
        assert got["shopping"]["error"] == got["todo"]["quests"]["error"] == got["todo"]["medicines"]["error"] == "unavailable"

    def test_nothing_from_yesterday_passes_for_today(self):
        got, _ = self._ask("steps", "burned")
        assert got["stats"]["steps"]["error"] == got["stats"]["burned"]["error"] == "no_data"

    def test_only_what_was_asked_for_is_read(self):
        got, asked = self._ask("", "made-up")
        assert got["stats"] == {} and not [p for p in asked if p.startswith("/health")]

    def test_one_side_down_leaves_the_other(self):
        def down(*_):
            raise core.Upstream(0, "x")
        got = core.widget_screen(down, down, NOW, ["battery", "weight", "sleep"])
        assert {v["error"] for v in got["stats"].values()} == {"unavailable"} and got["food"]["error"] == got["water"]["error"] == "unavailable"


class TestBodyBattery:
    def _stat(self, now):
        def stat(method, path, params, body):
            return now() if path == "/health-body-battery-now" else {"points": _points([5, 59])}
        return stat

    def test_the_current_level_is_not_the_waking_one(self):
        got = core.battery(self._stat(lambda: {"value": 16, "at": "x"}), NOW.date().isoformat())
        assert got["now"]["value"] == 16 and got["latest"]["value"] == 59

    def test_waking_still_shows_when_the_current_level_fails(self):
        def down():
            raise core.Upstream(0, "x")
        got = core.battery(self._stat(down), NOW.date().isoformat())
        assert got["now"]["error"] == "unavailable" and got["latest"]["value"] == 59


class TestReadinessAndBatteryPages:
    def test_each_part_stands_alone(self):
        asked = []

        def stat(method, path, params, body):
            asked.append((path, params))
            if path == "/health-readiness-history":
                raise core.Upstream(404, "none yet")
            return {"points": _points([5, 59])} if path == "/health-metric" else {"value": 16}
        got = core.readiness_screen(stat, NOW)
        assert got["readiness"] == {"value": 16} and got["history"]["error"] == "no_data"
        got = core.battery_screen(stat, NOW)
        assert ("/health-body-battery-history", {"hours": 168}) in asked
        assert [p["value"] for p in got["waking"]["points"]] == [5, 59] and got["battery"]["latest"]["value"] == 59


class TestDeletingReadings:
    ROWS = [{"posture": "sitting", "timestamp": t, "systolic": 1, "diastolic": 1, "pulse": 1,
             "single_reading_category": "Normal"} for t in ("2026-12-01T10:00:00+00:00",
                                                            "2026-12-02T10:00:00+00:00")]

    def _stat(self, calls):
        def stat(method, path, params, body):
            calls.append((method, path, params))
            return {"readings": self.ROWS, "annotations": []}
        return stat

    def test_only_the_newest_can_be_deleted(self):
        calls = []
        with pytest.raises(core.Upstream) as e:
            core.delete_reading(self._stat(calls), "sitting", self.ROWS[0]["timestamp"])
        assert e.value.status == 409 and all(c[0] == "GET" for c in calls)
        core.delete_reading(self._stat(calls), "sitting", self.ROWS[1]["timestamp"])
        assert calls[-1] == ("DELETE", "/heart-vitals/last", {"posture": "sitting"})

    def test_the_screen_offers_delete_only_there(self):
        got = core.log_screen(self._stat([]), lambda *a: {"today": None}, NOW)
        assert [r["deletable"] for r in got["readings"]] == [False, True]


def _ask(path="/api/today", method="GET", client="10.0.0.2", **headers):
    async def app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"{}"})
    sent = []

    async def send(m):
        sent.append(m)
    scope = {"type": "http", "path": path, "method": method, "client": (client, 1),
             "headers": [(k.replace("_", "-").encode(), v.encode()) for k, v in headers.items()]}
    asyncio.run(guard.Guard(app, "10.0.0.2", "sam, Pat")(scope, None, send))
    return sent[0]["status"], dict(sent[0]["headers"]), json.loads(sent[1]["body"])


class TestGuard:
    def test_listed_user_through_the_proxy(self):
        status, headers, _ = _ask(remote_user="Sam")
        assert status == 200 and headers[b"cache-control"] == b"no-store"

    def test_everyone_else_is_refused(self):
        assert _ask()[0] == 403
        assert _ask(remote_user="guest")[0] == 403
        assert _ask(client="192.168.1.20", remote_user="sam")[0] == 403
        assert _ask("/manifest.webmanifest", client="192.168.1.20")[0] == 403

    def test_an_empty_list_or_proxy_lets_nobody_in(self):
        g = guard.Guard(None, "", "")
        scope = {"path": "/api/today", "method": "GET", "client": ("", 1), "headers": [(b"remote-user", b"")]}
        assert g.refusal(scope)
        g = guard.Guard(None, "1.1.1.1", "")
        assert g.refusal({**scope, "client": ("1.1.1.1", 1)})

    def test_an_app_can_ask_what_this_is_before_signing_in(self):
        assert _ask("/.well-known/stat-check", client="127.0.0.1")[0] == 200
        for near in ("/.well-known/", "/.well-known/stat-check/x", "/app/.well-known/stat-check"):
            assert _ask(near, client="127.0.0.1")[0] in (401, 403, 404)

    def test_open_paths(self):
        assert _ask("/health", client="127.0.0.1")[0] == 200
        assert _ask("/icon-192.png")[0] == 200

    def test_changes_must_come_from_the_app(self):
        assert _ask(method="POST", remote_user="sam")[0] == 403
        assert _ask(method="POST", remote_user="sam", sec_fetch_site="same-site")[0] == 403
        assert _ask(method="POST", remote_user="sam", sec_fetch_site="same-origin")[0] == 200


jwt = pytest.importorskip("jwt")
rsa = pytest.importorskip("cryptography.hazmat.primitives.asymmetric.rsa")
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
ISSUER = "https://auth.example.test"


def _token(key=KEY, **over):
    claims = {"iss": ISSUER, "sub": "s1", "client_id": "health-android",
              "aud": ["https://health.example.test"],
              "exp": time.time() + 600, **over}
    return jwt.encode({k: v for k, v in claims.items() if v is not None}, key, algorithm="RS256")


def _checker(info=None, asked=None):
    def userinfo(token):
        if asked is not None:
            asked.append(token)
        if isinstance(info, Exception):
            raise info
        return info
    return token_mod.TokenCheck(ISSUER, "health-android", "https://health.example.test", "sam",
                                key_for=lambda t: KEY.public_key(), userinfo=userinfo)


ME = {"sub": "s1", "preferred_username": "Sam"}


class TestAndroidSignIn:
    def test_good_token_asks_the_service_once(self):
        asked = []
        check, token = _checker(ME, asked), _token()
        assert check.user(token) == check.user(token) == "Sam"
        assert len(asked) == 1 and check.allowed("Sam")

    @pytest.mark.parametrize("over", [
        {"client_id": "kroger-mcp"}, {"client_id": None}, {"aud": None}, {"aud": "https://other.test"}, {"iss": "https://evil.test"},
        {"exp": 1}, {"sub": "someone-else"},
        {"key": rsa.generate_private_key(public_exponent=65537, key_size=2048)}])
    def test_bad_tokens(self, over):
        assert _checker(ME).user(_token(**over)) is None

    def test_unsigned_opaque_and_revoked(self):
        assert _checker(ME).user("authelia_at_abc") is None
        assert _checker(ME).user(jwt.encode({"client_id": "health-android"}, None, "none")) is None
        assert _checker(None).user(_token()) is None

    def _ask_app(self, check, path="/app/api/today", client="10.0.0.2", **headers):
        seen, sent = [], []

        async def app(scope, receive, send):
            seen.append(scope["path"])
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"{}"})

        async def send(m):
            sent.append(m)
        scope = {"type": "http", "path": path, "method": "POST", "client": (client, 1),
                 "headers": [(k.replace("_", "-").encode(), v.encode()) for k, v in headers.items()]}
        asyncio.run(guard.Guard(app, "10.0.0.2", "sam", check)(scope, None, send))
        return sent[0]["status"], seen

    def test_the_app_route(self):
        bearer = {"authorization": "Bearer " + _token()}
        assert self._ask_app(_checker(ME), **bearer) == (200, ["/api/today"])
        assert self._ask_app(_checker(ME), client="192.168.1.20", **bearer) == (403, [])
        other = {"sub": "s1", "preferred_username": "guest"}
        assert self._ask_app(_checker(other), **bearer) == (403, [])
        down = token_mod.SignInUnavailable()
        assert self._ask_app(_checker(down), **bearer) == (503, [])

    @pytest.mark.parametrize("path", ["/app/api/today", "/app", "/app/", "/app/../api/today",
                                      "/app//api/today", "/app/index.html"])
    def test_a_forged_user_header_is_worth_nothing_there(self, path):
        assert self._ask_app(_checker(ME), path, remote_user="sam") == (401, [])

    def test_only_the_api_is_behind_it(self):
        assert self._ask_app(_checker(ME), "/app/app.js", authorization="Bearer " + _token()) == (404, [])


class TestLoggingFood:
    def test_day_carries_what_the_app_needs(self):
        raw = {"nutrients": [], "finished": None, "counts": False,
               "entries": [{"entry_id": 7, "meal": "lunch", "what": "79 g Rice", "kcal": 103, "amounts": {}}]}
        got = core.food_day(lambda *a: raw, "2026-12-20")
        assert (got["finished"], got["counts"], got["entries"][0]["id"]) == (None, False, 7)
        assert (got["entries"][0]["grams"], got["entries"][0]["liquid"]) == (79, False)
        assert core.food_measure("1.5 portion(s) of Chili (batch 2)") == {"portions": 1.5}

    def test_usda_shorthand_is_put_in_words(self):
        raw = {"description": "Blueberries, raw", "per_100g": {"energy_kcal": {"amount": 57}},
               "portions": [{"description": "1.0 RACC", "grams": 140}, {"description": "none", "grams": 0}]}
        got = core.one_food(lambda *a: raw, 5)
        assert got["servings"] == [{"description": "1.0 standard serving", "grams": 140}]
        assert got["kcal_per_100g"] == 57

    def test_own_foods_come_first(self):
        raw = {"own_foods": [{"food_id": -2, "description": "Tea"}], "fdc_foods": [{"food_id": 9, "description": "Tea, black"}]}
        assert [f["food_id"] for f in core.find_foods(lambda *a: raw, "tea")["foods"]] == [-2, 9]


class TestGoalWords:
    PLAN = {"status": "active", "weight_lb": 143.0, "bmi": 17.9, "underweight": True, "healthy_from_lb": 149,
            "calories": 2940, "calories_low": 2380, "calories_high": 3490, "at_floor": False, "burn": 2580,
            "burn_low": 2020, "burn_high": 3140, "burn_from": "an equation", "protein_g": 104.0, "lb_per_week": 0.71,
            "weeks_left": 10, "trend": {"ready": False, "weighins": 1, "weighins_needed": 8}, "progress": None,
            "learning": {"ready": False, "weighins": 1, "weighins_needed": 12, "food_days": 2, "food_days_needed": 14}}
    GOAL = {"kind": "gain", "target_lb": 150.0, "trains": True}

    def say(self, plan=None, goal=None, days=()):
        return core.goal_words({"goal": {**self.GOAL, **(goal or {})}, "plan": {**self.PLAN, **(plan or {})}, "days": list(days)})

    def test_first_estimate(self):
        w = self.say()
        assert w["title"] == "Eat about 2,940 calories a day"
        assert w["lead"] == "To gain about 0.7 lb a week, with at least 104 g of protein."
        assert "first estimate" in w["about"][0] and "150 lb is about 10 weeks away" in w["about"][1]
        assert "tell your doctor" in w["about"][2] and w["learning"]["bars"][0]["have"] == 1

    def test_the_doctor_line_can_be_turned_off(self):
        got = {"goal": self.GOAL, "plan": {**self.PLAN, "underweight": True}, "days": []}
        assert any("tell your doctor" in x for x in core.goal_words(got)["about"])
        lines = core.goal_words({**got, "weight_note": False})["about"]
        assert not any("doctor" in x for x in lines) and any("healthy range" in x for x in lines)

    def test_the_goal_in_kilograms(self):
        w = core.goal_words({"goal": {**self.GOAL, "target_lb": 160}, "plan": {**self.PLAN, "lb_per_week": 0.33, "weeks_left": 9}, "days": [], "units": "metric"})
        assert "gain about 0.15 kg a week" in w["lead"] and any("72.6 kg is about 9 weeks" in x for x in w["about"])
        assert not [x for x in [w["lead"], w["trend"], *w["lines"], *w["about"]] if x and " lb" in x]

    def test_no_goal_and_old_weight(self):
        assert core.goal_words({"goal": None, "plan": None, "days": []})["title"] == "Set a weight goal"
        w = core.goal_words({"goal": self.GOAL, "plan": {"status": "needs_weight"}, "days": [{"date": "2026-07-17", "lb": 140}]})
        assert w["title"] == "Log your weight to start" and "July 17" in w["lead"]

    def test_trend_and_own_numbers(self):
        w = self.say({"burn_from": "your food and weight", "progress": "unclear", "learning": {"ready": True},
                      "trend": {"ready": True, "low": -0.31, "high": 1.2}})
        assert w["trend"].startswith("Each week, probably between 0.3 lb down and 1.2 lb up.") and w["learning"] is None
        assert "your own food and weight" in w["about"][0]

    def test_the_watch_is_named_with_its_doubt(self):
        w = core.goal_words({"goal": self.GOAL, "plan": {**self.PLAN, "burn_from": "your watch"}, "days": [],
                             "watch": {"usual": 2370, "week": 2490}})
        assert "2,370 a day over the last 4 weeks, and 2,490 over the last 7 days" in w["about"][0] and "often off" in w["about"][0]

    def test_missing_food_is_said(self):
        assert "missing from the log" in self.say({"log_short": True})["lines"][0]

    def test_floor_reached_and_stopped(self):
        assert "least this app will suggest" in self.say({"at_floor": True})["lines"][0]
        assert "You've reached 150 lb" in self.say({"status": "reached", "lb_per_week": 0.0})["lines"][0]
        assert "hold your weight instead" in self.say({"status": "stopped", "lb_per_week": -0.0})["lines"][0]


class TestTargets:
    THEIRS = {"resting_kcal": 1500, "gain_kcal": 300, "protein_low_g": 80, "protein_high_g": 95}

    def _targets(self, burned, theirs=None, goal=None):
        def stat(method, path, params, body):
            if burned is None:
                raise core.Upstream(0, "Stat Check didn't answer.")
            return {"points": [{"date": d, "value": v} for d, v in burned.items()]}
        def food(method, path, params, body):
            return (goal or {"goal": None, "plan": None}) if path == "/api/goal" else theirs or self.THEIRS
        return core.targets(stat, food, "2026-12-22")

    USUAL = {f"2026-12-{d:02}": 400 for d in range(14, 22)}

    def test_a_usual_day_stands_in_until_today_passes_it(self):
        got = self._targets({**self.USUAL, "2026-12-22": 40})
        assert (got["kcal"], got["active"], got["usual"]) == (2200, 400, 400)
        assert self._targets({**self.USUAL, "2026-12-22": 900})["kcal"] == 2700

    def test_past_days_use_what_was_burned_that_day(self):
        got = self._targets({**self.USUAL, "2026-12-20": 100, "2026-12-22": 0})
        assert got["by_day"]["2026-12-20"] == 1900

    GOAL = {"goal": {"kind": "gain"}, "plan": {"status": "active", "calories": 2940, "burn": 2580, "extra": 360, "protein_g": 104.0}}

    def test_a_goal_sets_a_usual_day_and_the_watch_adds_only_what_is_beyond_it(self):
        got = self._targets({**self.USUAL, "2026-12-22": 40}, goal=self.GOAL)
        assert got["kcal"] == 2940 and got["resting"] + got["active"] + got["gain"] == 2940
        assert self._targets({**self.USUAL, "2026-12-22": 900}, goal=self.GOAL)["kcal"] == 3440
        assert self._targets({**self.USUAL, "2026-12-20": 10}, goal=self.GOAL)["by_day"]["2026-12-20"] >= 2900  # a lazy day isn't cut
        assert got["protein_low"] == 80  # typed in Settings, so it wins

    def test_a_goal_from_the_watch_compares_with_the_same_four_weeks(self):
        days = [{"date": "2026-12-20", "kcal": 2906, "active": 856}, {"date": "2026-12-21", "kcal": 2147, "active": 97},
                {"date": "2026-12-22", "kcal": 1359, "active": 36}]
        got = self._targets(None, goal={**self.GOAL, "watch": {"ready": True, "usual": 2370, "usual_active": 320, "week": 2490, "days": days}})
        assert got["kcal"] == 2940 and got["by_day"]["2026-12-20"] == 2940 + 536 and got["by_day"]["2026-12-21"] == 2940
        assert got["burned"]["usual"] == 2370

    def test_a_goal_works_without_the_watch_and_waits_for_a_weight(self):
        assert self._targets(None, goal=self.GOAL)["kcal"] == 2940
        old = {"goal": {"kind": "gain"}, "plan": {"status": "needs_weight"}}
        assert self._targets(self.USUAL, goal=old)["kcal"] == 2200

    def test_no_target_until_he_sets_one(self):
        assert self._targets(self.USUAL, {**self.THEIRS, "resting_kcal": None})["kcal"] is None

    def test_no_watch_data_gives_no_number(self):
        assert self._targets(None)["kcal"] is None and self._targets({"2026-12-21": 300})["kcal"] is None
        assert self._targets(None)["protein_low"] == 80

    def test_food_days_come_through_without_the_watch(self):
        def food(method, path, params, body):
            return {"/api/day": {"nutrients": [], "entries": []}, "/api/period": {"days_logged": 0},
                    "/api/settings": self.THEIRS, "/api/supplements": {"supplements": [], "taken": []}, "/api/quests": {"today": []}, "/api/goal": {"goal": None, "plan": None}}[path]

        def stat(*a):
            raise core.Upstream(0, "down")
        got = core.food_screen(food, NOW, stat)
        assert len(got["days"]) == 7 and got["target"]["kcal"] is None


class TestServiceCheck:
    @pytest.mark.parametrize("status,ok,word", [(0, False, "answer"), (401, False, "refused"), (404, True, "answered")])
    def test_what_it_says(self, status, ok, word):
        def stat(*a):
            raise core.Upstream(status, "x")
        got = core.service_check(stat, None, "stat")
        assert got["ok"] is ok and word in got["said"]


class TestHeart:
    def _stat(self, readings=(), week=None):
        def stat(method, path, params, body):
            if path == "/health-metric":
                return {"points": _points([50, 52, 51, 53, 50, 52, 51, 49])}
            if path == "/health-morning-hrv":
                return {"readings": [{"date": "2026-12-22", "mean_hr": 58, "rmssd_ms": None, "pct_beats_corrected": 7.8,
                                      "skipped_reason": "7.8% of beats misread"}],
                        "last_7_days_count": 3 if week else 0, "ln_rmssd_7d_mean": week}
            if path == "/heart-vitals-history":
                return {"readings": list(readings), **{f"rolling_avg_{k}_by_posture": {"sitting": v if readings else None}
                                                       for k, v in (("systolic", 122.0), ("diastolic", 78.0), ("category", None))}}
            if path == "/health-stress":
                return {"now": {"value": 31, "at": "x"}, "points": [1, 2], "daily": [{"date": "2026-12-24", "average": 28.5, "percent": {}}]}
            if path == "/health-active-minutes":
                return {"week": 90, "advised": 150, "daily": [{"date": "2026-12-23", "week": None}, {"date": "2026-12-24", "week": 90}]}
            if path == "/health-workouts":
                self.asked = params
                return {"workouts": [{"date": "2026-12-20", "seconds": 600}, {"date": "2026-12-20", "seconds": 900}, {"date": "2026-01-02", "seconds": 1800},
                                     {"date": "2026-01-01"}]}
            raise core.Upstream(500, "down")
        return stat

    @staticmethod
    def _food(*a):
        return {"body": {"date": "2026-12-25", "parts": [{"key": "bmi", "value": 1}, {"key": "heart_rate_bpm", "value": 73}],
                         "history": {"bmi": [], "heart_rate_bpm": [{"date": "2026-12-25", "value": 73}]}}}

    def test_everything_about_the_heart(self):
        rows = [{"posture": p, "timestamp": t, "systolic": 120, "diastolic": 80, "pulse": 60}
                for p, t in (("sitting", "2026-07-08T00:00:00+00:00"), ("standing", "2026-07-07T00:00:00+00:00"))]
        got = core.heart_screen(self._stat(rows, 3.8335), self._food, NOW)
        assert got["rhr"]["latest"]["value"] == 49 and got["rhr"]["range"]["n"] == 7
        assert got["rhr"]["trend"]["error"]  # one part failing leaves the rest
        assert got["stress"] == {"value": 31, "at": "x", "points": [{"date": "2026-12-24", "value": 28.5}]}
        assert got["active"] == {"week": 90, "advised": 150, "points": [{"date": "2026-12-24", "value": 90}]}
        assert got["breaths"]["points"] and got["oxygen"]["points"]
        assert got["mornings"]["week_ms"] == 46.2 and got["mornings"]["readings"][0]["misread_pct"] == 7.8
        assert got["pressure"]["latest"]["posture"] == "sitting" and got["pressure"]["sitting"] == 1 and got["pressure"]["enough"] is False
        assert [p["key"] for p in got["scale"]["parts"]] == ["heart_rate_bpm"]
        assert list(got["scale"]["history"]) == ["heart_rate_bpm"]

    def test_workouts_are_listed_for_a_month_and_graphed_for_a_year(self):
        got = core.heart_screen(self._stat(), self._food, NOW)
        assert [w["seconds"] for w in got["workouts"]] == [600, 900]
        assert got["workout_days"]["points"] == [{"date": "2026-01-02", "value": 30.0}, {"date": "2026-12-20", "value": 25.0}]

    def test_the_activity_page_leaves_out_strap_readings(self):
        got = core.moving_screen(self._stat(), lambda *a: {"strap_name": "HRV"}, NOW)
        assert len(got["workouts"]) == 4 and self.asked == {"days": 30, "strap_name": "HRV"}

    def test_blood_pressure_is_graphed_by_their_own_day(self):
        rows = [{"timestamp": t, "systolic": s, "diastolic": 70} for t, s in
                (("2026-07-08T02:00:00+00:00", 110), ("2026-07-07T20:00:00+00:00", 121), ("2026-07-08T20:00:00+00:00", 130))]
        assert core._pressure_days(rows, ZoneInfo("America/New_York")) == [
            {"date": "2026-07-07", "systolic": 116, "diastolic": 70}, {"date": "2026-07-08", "systolic": 130, "diastolic": 70}]

    def test_with_nothing_measured_yet(self):
        got = core.heart_screen(self._stat(), lambda *a: {"body": None}, NOW)
        assert got["pressure"]["latest"] is None and got["mornings"]["week_ms"] is None and got["scale"]["parts"] == []


def test_the_breathing_page():
    asked = {}

    def stat(method, path, params, body):
        asked[params["metric"]] = params["days"]
        if params["metric"] == "VO2_max_value":
            raise core.Upstream(404, "none")
        return {"points": _points([12, 13, 12, 13, 12, 13, 12, 16])}
    got = core.breathing_screen(stat, NOW)
    assert got["breaths"]["latest"]["value"] == 16 and got["breaths"]["range"]["n"] == 7 and got["breaths"]["range"]["high"] < 14
    assert got["oxygen"]["points"] and "error" in got["vo2"]
    assert asked == {"averageRespirationValue": 90, "averageSpO2Value": 90, "VO2_max_value": 365}


def test_the_sleep_page_says_how_long_he_sleeps(monkeypatch):
    nights = [{"date": "2026-12-20", "deep": 3600, "rem": 3600, "light": 18000}, {"date": "2026-12-21", "deep": 3600, "rem": 3600, "light": 14400}]
    monkeypatch.setattr(core, "sleep_stages", lambda stat, days, start: nights)
    at = datetime(2026, 12, 22, 8)
    points = _points([25200, 28800])

    def stat(method, path, params, body):
        return {"points": points} if path == "/health-metric" else {}
    assert core.sleep_screen(stat, at)["lately"] == {"nights": 2, "average_seconds": 23400, "enough": 1, "with_naps_seconds": None}
    # A nap on a day whose night wasn't recorded isn't counted, and no night changes.
    naps = [{"day": "2026-12-21", "minutes": 30}, {"day": "2026-12-19", "minutes": 90}]
    got = core.sleep_screen(stat, at, lambda *a: {"naps": naps})
    assert got["lately"] == {"nights": 2, "average_seconds": 23400, "enough": 1, "with_naps_seconds": 24300} and got["naps"]["naps"] == naps

    def down(*a):
        raise core.Upstream(503, "It's down.")
    got = core.sleep_screen(stat, at, down)
    assert "error" in got["naps"] and got["lately"]["with_naps_seconds"] is None
    nights.clear()
    assert core.sleep_screen(stat, at)["lately"]["average_seconds"] is None


def test_the_sleep_page_has_a_year_to_graph():
    def stat(method, path, params, body):
        if path != "/health-metric":
            return {}
        if params["metric"] == "sleepScore":
            raise core.Upstream(404, "none")
        assert params["days"] in (30, 365)
        return {"points": _points([3600, 4000])}
    got = core.sleep_screen(stat, NOW)
    assert got["scores"]["error"] == "no_data" and len(got["asleep"]) == len(got["stages"]) == 2 and got["stages"][0]["deep"] == 3600


def test_hrv_from_a_device_that_measures_the_other_kind():
    import health_app_core as core

    def stat(has, status=404):
        def ask(method, path, params, body):
            if params["metric"] in has:
                return {"points": [{"date": "2026-03-10", "value": 40.0}]}
            raise core.Upstream(status, "none")
        return ask
    assert core.name_of(stat({"avgOvernightHrvSdnn"}), "hrv") == "avgOvernightHrvSdnn"
    assert core.name_of(stat({"avgOvernightHrv", "avgOvernightHrvSdnn"}), "hrv") == "avgOvernightHrv"
    assert core.name_of(stat(set()), "hrv") == core.name_of(stat(set(), 502), "hrv") == "avgOvernightHrv"
    assert core.name_of(stat(set()), "steps") == "totalSteps"


def test_sleep_from_a_device_that_gives_no_score():
    def stat(has):
        def ask(method, path, params, body):
            if path == "/health-metric" and params["metric"] in has:
                return {"points": _points([25200, 28800] * 5 + [27000])}
            raise core.Upstream(404, "none")
        return ask
    timed = stat({"sleepTimeSeconds"})
    got = core.slept(timed, "2026-12-21")
    assert got["by_time"] and got["is_today"] and got["latest"]["value"] == 7.5 and got["range"]["mean"] == 7.5
    trends = core.trends_screen(timed, NOW, "sleep", 28)
    assert trends["by_time"] and trends["points"][-1]["value"] == 7.5 and trends["range"]["mean"] == 7.5
    scored = stat({"sleepTimeSeconds", "sleepScore"})
    assert "by_time" not in core.slept(scored, "2026-12-21") and "by_time" not in core.trends_screen(scored, NOW, "sleep", 28)


def test_patterns_and_the_days_they_come_from():
    asked = []

    def stat(method, path, params, body):
        asked.append((path, params))
        if path == "/health-day-patterns":
            return {"patterns": [{"by": "weekday"}]}
        if path == "/annotations":
            return {"annotations": []}
        if params["metric"] == "sleepScore":
            raise core.Upstream(404, "none")
        return {"points": _points([25200, 28800] * 5 + [27000])}
    got = core.patterns_screen(stat, NOW, 56)
    assert got["patterns"] == [{"by": "weekday"}] and got["notes"] == [] and ("/health-day-patterns", {"days": 56}) in asked
    assert got["sleep"]["by_time"] and got["sleep"]["points"][-1]["value"] == 7.5
    assert not got["steps"]["by_time"] and got["steps"]["points"][-1]["value"] == 27000
    assert got["start"] == "2026-10-27" and all(p["date"] >= got["start"] for p in got["steps"]["points"])


def test_one_part_missing_leaves_the_other_patterns():
    def stat(method, path, params, body):
        raise core.Upstream(404 if path == "/health-day-patterns" else 502, "none")
    got = core.patterns_screen(stat, NOW, 90)
    assert got["patterns"]["error"] == "no_data" and got["steps"]["error"] == "unavailable"


def test_a_recipe_opens_from_its_own_server():
    got = {"id": 14, "name": "Soup", "source_url": "http://not-secure.test", "has_picture": True, "steps": []}
    food = lambda method, path, *_: got if (method, path) == ("GET", "/api/recipe-page/14") else 1 / 0
    d = core.recipe_screen(food, NOW, 14, "https://recipes.test/")
    assert (d["recipe_url"], d["photo"], d["source_url"]) == ("https://recipes.test/recipe/14", "recipe:t14", None)
    assert core.recipe_screen(food, NOW, 14)["recipe_url"] is None


def test_an_ingredient_is_sent_on_the_way_it_came(monkeypatch):
    """An amount of null means "to taste", and one left out means no change, so the two can't be mixed up."""
    from pydantic import ValidationError
    import app_api
    sent = []
    monkeypatch.setattr(app_api, "food", lambda *a: sent.append(a) or {})
    app_api.change_ingredients(app_api.IngredientsIn(seen=[1, 2], changes=[{"ingredient_id": 1, "amount": None}, {"ingredient_id": 2, "position": 0}]), 14)
    assert sent == [("POST", "/api/recipe-page/14/ingredients", None, {
        "seen": [1, 2], "changes": [{"ingredient_id": 1, "amount": None}, {"ingredient_id": 2, "position": 0}]})]
    for bad in ({"amount": -1}, {"amount": float("nan")}, {"food": "x" * 129}, {"original": "x"}):
        with pytest.raises(ValidationError):
            app_api.IngredientChangeIn(**bad)


def test_the_recipe_list_has_pictures_and_a_whole_recipe_is_sent_on(monkeypatch):
    import app_api
    sent = []
    monkeypatch.setattr(app_api, "food", lambda *a: sent.append(a) or {"dishes": [{"tandoor_id": 14, "has_picture": True}, {"tandoor_id": 15}]})
    got = app_api.dishes()
    assert [d["photo"] for d in got["dishes"]] == ["recipe:t14", None] and got["can_add"]
    app_api.change_recipe(app_api.RecipeChangeIn(seen=[1], name="Soup"), 14)
    app_api.delete_recipe(1_000_000_003)
    assert sent[1:] == [("PUT", "/api/recipe-page/14", None, {"seen": [1], "name": "Soup"}), ("DELETE", "/api/recipe-page/1000000003", None, None)]


def test_a_recipe_that_is_gone_says_so_and_is_not_a_crash(monkeypatch):
    from fastapi.testclient import TestClient
    import app_api

    def answers(status):
        def food(*_):
            raise core.Upstream(status, "That isn't in your recipes")
        monkeypatch.setattr(app_api, "food", food)
        # Straight to the pages, past the sign-in.
        monkeypatch.setattr(app_api.app, "user_middleware", [])
        monkeypatch.setattr(app_api.app, "middleware_stack", None)
        r = TestClient(app_api.app, raise_server_exceptions=False).get("/api/recipe/14")
        return r.status_code, r.json()["detail"]
    assert answers(404) == (404, "That isn't in your recipes")
    assert answers(500)[0] == answers(401)[0] == 502


def test_a_missing_recipe_is_not_an_outage():
    import food_api
    from fastapi import HTTPException
    from recipe_book import BookError
    from tandoor_client import TandoorError

    def fails(e):
        def fn():
            raise e
        with pytest.raises(HTTPException) as got:
            food_api.run(fn)
        return got.value.status_code
    assert fails(BookError("gone", 404)) == 404
    # Tandoor's own 404 can also mean its address is wrong.
    assert fails(BookError("no")) == fails(TandoorError("gone", 404)) == 502


def test_what_is_missing_is_judged_on_the_whole_day():
    """Food logged and planned together, so one food with gaps doesn't call a well-known day incomplete."""
    n = [{"key": "carbs_g", "amount": 0.0, "coverage": 0.0}]
    milk = [{"what": "240 g Oat milk", "kcal": 70}]

    def known(eaten, *meals):
        return core.food_day(lambda *a: {"nutrients": n, "entries": eaten, "planned": {"meals": list(meals)}}, "2026-01-01")["nutrients"][0]["coverage"]

    lunch, bar = {"amounts": {"energy_kcal": 630, "carbs_g": 80}}, {"amounts": {"energy_kcal": 630}}
    assert known([]) == known([], bar) == 1.0, "nothing eaten, so nothing left out"
    assert known(milk) == 0.0 and known(milk, lunch) == 0.9 and known(milk, bar) == 0.0
    assert known(milk, {"amounts": None}) == 0.0, "a meal with no numbers says nothing either way"
