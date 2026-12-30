"""Unit tests for nutrition-api: FDC parsing, batch/portion math, coverage,
reference-intake flags, the daily totals, the bearer-token check, and the
service flow against an in-memory store (no Postgres, FDC or watch data)."""

import asyncio
import json
import re
import subprocess
import sys
import textwrap
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

import pytest

from conftest import REPO_ROOT, _install_stubs

_install_stubs()  # requests stand-in, so no test can reach the network
SERVICE_DIR = REPO_ROOT / "food"
if str(SERVICE_DIR) not in sys.path:
    sys.path.insert(0, str(SERVICE_DIR))

import nutrition_auth as auth  # noqa: E402
import nutrition_core as core  # noqa: E402
import nutrition_dri as dri  # noqa: E402
import nutrition_totals as day_totals  # noqa: E402
import nutrition_oidc as oidc  # noqa: E402
from nutrition_fdc import FdcError  # noqa: E402
from nutrition_service import NutritionService  # noqa: E402


def full(nid, number, unit, amount):
    """One foodNutrients entry in the FDC API's full-format shape."""
    return {"nutrient": {"id": nid, "number": number, "unitName": unit}, "amount": amount}


CHICKEN = {
    "fdcId": 1001, "dataType": "SR Legacy", "description": "Chicken, thigh, raw",
    "foodNutrients": [full(1008, "208", "kcal", 120), full(1003, "203", "g", 20),
                      full(1103, "317", "UG", 22), full(1098, "312", "mg", 0.07)],
    "foodPortions": [{"gramWeight": 94, "amount": 1, "modifier": "thigh",
                      "measureUnit": {"name": "undetermined"}}],
}
TOMATO = {
    "fdcId": 1002, "dataType": "Foundation", "description": "Tomatoes, crushed",
    "foodNutrients": [full(2047, "957", "kcal", 33), full(2048, "958", "kcal", 32),
                      full(1162, "401", "mg", 9)],
    "foodPortions": [{"gramWeight": 242, "amount": 1, "measureUnit": {"name": "cup"}}],
}
YOGURT = {"fdcId": 1004, "dataType": "SR Legacy", "description": "Yogurt",
          "foodNutrients": [full(1008, "208", "kcal", 60), full(1087, "301", "mg", 120)]}
TAMARI = {"fdcId": 1005, "dataType": "SR Legacy", "description": "Tamari",
          "foodNutrients": [full(1008, "208", "kcal", 60), full(1093, "307", "mg", 5600)]}


class TestFdcParsing:
    def test_full_format_units_and_portions(self):
        food = core.parse_fdc_food(CHICKEN)
        assert food["fdc_id"] == 1001
        assert food["nutrients"]["energy_kcal"] == 120
        assert food["nutrients"]["selenium_ug"] == 22  # "UG" read as micrograms
        assert food["nutrients"]["copper_mg"] == 0.07
        assert food["portions"] == [{"description": "1 thigh", "grams": 94.0}]

    def test_foundation_energy_prefers_atwater_specific(self):
        assert core.parse_fdc_food(TOMATO)["nutrients"]["energy_kcal"] == 32

    def test_a_drinks_serving_in_ml_is_kept(self):
        tea = {"fdcId": 8, "dataType": "Branded", "description": "BLACK TEA", "servingSize": 360, "servingSizeUnit": "MLT", "householdServingFullText": "12 fl oz", "foodNutrients": []}
        assert core.parse_fdc_food(tea)["portions"] == [{"description": "12 fl oz (label serving)", "grams": 360.0}]

    def test_search_hit_shape_and_iu_dropped(self):
        hit = {"fdcId": 7, "dataType": "Branded", "description": "COCONUT MILK",
               "servingSize": 80, "servingSizeUnit": "g", "householdServingFullText": "1/3 cup",
               "foodNutrients": [
                   {"nutrientId": 1004, "nutrientNumber": "204", "unitName": "G", "value": 20},
                   # Vitamin D in IU (1110) is not the tracked ug field: ignored.
                   {"nutrientId": 1110, "nutrientNumber": "324", "unitName": "IU", "value": 40},
               ]}
        food = core.parse_fdc_food(hit)
        assert food["nutrients"] == {"fat_g": 20}
        assert food["portions"] == [{"description": "1/3 cup (label serving)", "grams": 80.0}]

    def test_portal_shape_and_number_fallback(self):
        entries = [
            {"nutrient": {"id": 1114, "number": "328", "nutrientUnit": {"name": "µg"}}, "value": 2.5},
            {"number": "418", "unitName": "UG", "amount": 1.1},  # abridged: no id
        ]
        assert core.extract_nutrients(entries) == {"vit_d_ug": 2.5, "b12_ug": 1.1}

    def test_ala_falls_back_to_total_18_3(self):
        assert core.extract_nutrients([full(1270, "619", "g", 0.4)]) == {"ala_g": 0.4}

    def test_unit_conversion(self):
        assert core.convert_amount(900, "UG", "mg") == pytest.approx(0.9)
        assert core.convert_amount(1, "kJ", "kcal") is None


class TestBatchMath:
    def test_scale_and_adjustments(self):
        ingredients = core.batch_ingredients(
            [(1001, 900), (1002, 400), (1004, 120), (1001, 100)], scale=1.5,
            adjustments=[{"food_id": 1004, "grams": 0}, {"food_id": 1005, "grams": 30}])
        assert ingredients == [(1001, 1500.0), (1002, 600.0), (1005, 30.0)]

    def test_adjustment_replaces_scaled_amount(self):
        assert core.batch_ingredients([(1, 100)], 2, [{"food_id": 1, "grams": 50}]) == [(1, 50.0)]

    @pytest.mark.parametrize("scale,adj", [(0, []), (1, [{"food_id": 1, "grams": -5}])])
    def test_bad_input(self, scale, adj):
        with pytest.raises(ValueError):
            core.batch_ingredients([(1, 100)], scale, adj)

    def test_portion_totals_and_coverage(self):
        foods = {1: {"energy_kcal": 100.0, "iron_mg": 1.0}, 2: {"energy_kcal": 50.0}}
        one = core.portion_totals([(1, 300), (2, 100)], foods, portions=2)
        assert one.grams == 200
        assert one.amounts["energy_kcal"] == pytest.approx(175)  # (300 + 50) / 2
        assert one.coverage("energy_kcal") == 1.0
        assert one.coverage("iron_mg") == pytest.approx(0.75)  # 300 of 400 g report iron
        assert one.coverage("vit_c_mg") == 0.0

    def test_unknown_food_counts_as_no_data(self):
        one = core.portion_totals([(1, 100), (99, 100)], {1: {"energy_kcal": 100.0}}, 1)
        assert one.amounts["energy_kcal"] == 100
        assert one.coverage("energy_kcal") == 0.5

    def test_label_per_serving_to_per_100g(self):
        assert core.per_100g_from_serving({"vit_d_ug": 25}, 1) == {"vit_d_ug": 2500.0}
        with pytest.raises(ValueError, match="unknown nutrient keys"):
            core.per_100g_from_serving({"vitamin_d": 25}, 1)


ME = dri.reference("male", 40)


class TestReferenceIntakes:
    def test_low_needs_coverage_and_judge_low(self):
        assert ME.assess("iron_mg", 4, 0.9, judge_low=True)["flag"] == "low"
        assert ME.assess("iron_mg", 4, 0.5, True)["flag"] == "low_but_incomplete_data"
        assert ME.assess("iron_mg", 4, 0.9, judge_low=False)["flag"] is None
        assert ME.assess("iron_mg", 4, 1, True)["pct_of_target"] == 50

    def test_upper_limit_scope(self):
        assert ME.assess("iron_mg", 50, 1, False)["flag"] == "over_upper_limit"
        # Magnesium's UL covers supplements only; food can't trip it.
        assert ME.assess("magnesium_mg", 600, 1, True)["flag"] is None
        assert ME.assess("magnesium_mg", 600, 1, True)["upper_limit_applies_to"] == "supplements"

    def test_sodium_risk_level_and_no_low_flag(self):
        assert ME.assess("sodium_mg", 2500, 1, False)["flag"] == "over_risk_level"
        assert ME.assess("sodium_mg", 900, 1, True)["flag"] is None

    def test_every_group_is_complete(self):
        assert set(dri.TARGETS) == set(dri.UPPER)
        assert all(len(row) == len(dri.NUTRIENTS) for t in (dri.TARGETS, dri.UPPER) for row in t.values())
        assert all(None not in row for row in dri.TARGETS.values())

    @pytest.mark.parametrize("who,want", [
        (("female", 25), {"iron_mg": 18, "magnesium_mg": 310, "protein_g": 46}),
        (("female", 50), {"iron_mg": 18, "calcium_mg": 1000}),
        (("female", 51), {"iron_mg": 8, "calcium_mg": 1200, "fiber_g": 21}),
        (("male", 71), {"vit_d_ug": 20, "calcium_mg": 1200, "b6_mg": 1.7}),
        (("female", 30, "pregnant"), {"iron_mg": 27, "folate_dfe_ug": 600}),
        (("female", 31, "breastfeeding"), {"vit_a_rae_ug": 1300, "choline_mg": 550}),
        (("male", 40, "pregnant"), {"iron_mg": 8}),  # left over from another choice
        ((None, None), {"iron_mg": 18, "fiber_g": 38}),  # the higher of the two
    ])
    def test_targets_go_by_age_and_sex(self, who, want):
        got = dri.reference(*who)
        assert {k: got.targets[k] for k in want} == want

    def test_limits_go_by_sex_and_age(self):
        assert [dri.reference(s, 40).limits["added_sugars_g"] for s in ("male", "female", None)] == [36, 25, 25]
        assert dri.reference("male", 71).upper["phosphorus_mg"] == 3000

    def test_no_targets_under_18(self):
        kid = dri.reference("male", 17)
        got = kid.assess("iron_mg", 4, 1, True)
        assert got["target"] is None and got["flag"] is None and "under 18" in kid.name
        assert dri.reference("male", 18).targets

    def test_every_dri_key_is_tracked(self):
        assert set(dri.NUTRIENTS) <= set(core.NUTRIENT_KEYS)


class TestDailyTotals:
    def test_local_midnight_and_all_fields(self):
        t = core.food_totals({"energy_kcal": 100.0, "iron_mg": 2.0}, 150)
        ts, tags, parsed = day_totals.build_point(date(2026, 12, 20), t, entries=1, tz="America/New_York")
        assert tags == {}
        assert ts == int(datetime(2026, 12, 20, tzinfo=ZoneInfo("America/New_York"))
                              .timestamp()) * 10**9
        assert all(type(v) is float for v in parsed.values())
        assert parsed["energy_kcal"] == 150 and parsed["iron_mg"] == 3
        assert parsed["vit_c_mg"] == 0 and parsed["vit_c_mg_coverage"] == 0
        assert len(parsed) == 2 + 2 * len(core.NUTRIENT_KEYS)

    def test_a_delete_targets_local_midnight(self, monkeypatch):
        gone = []
        monkeypatch.setenv("INFLUXDB_URL", "http://influx")
        monkeypatch.setattr(day_totals.db, "delete_point", lambda *a: gone.append(a))
        day_totals.delete_days([date(2026, 12, 21), date(2026, 7, 4)], "America/New_York")
        # EDT in July (UTC-4), EST in December (UTC-5).
        assert gone == [("NutritionDaily", int(datetime.fromisoformat(t).timestamp()) * 10**9, {})
                        for t in ("2026-07-04T04:00:00+00:00", "2026-12-21T05:00:00+00:00")]

    def test_with_no_watch_database_nothing_is_asked(self, monkeypatch):
        def never(*_a, **_k):
            raise AssertionError("asked")
        monkeypatch.delenv("INFLUXDB_URL", raising=False)
        for name in ("delete_point", "write_points", "select_rows"):
            monkeypatch.setattr(day_totals.db, name, never)
        day_totals.write([(1, {}, {"grams": 1.0})])
        day_totals.delete_days([date(2026, 12, 21)], "UTC")
        assert day_totals.scale_rows(date(2026, 1, 1)) == [] == day_totals.burn_rows(date(2026, 1, 1), "UTC")

    def test_typed_weights_are_made_to_match(self, monkeypatch):
        wrote, gone = [], []
        at = lambda d: day_totals.day_timestamp_ns(date(2026, 12, d), "America/Chicago")  # noqa: E731
        monkeypatch.setattr(day_totals, "connected", lambda: True)
        monkeypatch.setattr(day_totals.db, "select_rows", lambda *a, **k: [{"time_ns": at(1), "weight_lb": 150.0}, {"time_ns": at(2), "weight_lb": 151.0}])
        monkeypatch.setattr(day_totals.db, "write_points", lambda m, points: wrote.append((m, points)))
        monkeypatch.setattr(day_totals.db, "delete_point", lambda m, ns, tags: gone.append((m, ns)))
        day_totals.share_weights({date(2026, 12, 1): 150.0, date(2026, 12, 3): 149}, date(2026, 1, 1), "America/Chicago")
        assert wrote == [("WeighIns", [(at(3), {}, {"weight_lb": 149.0})])] and gone == [("WeighIns", at(2))]

    def test_stat_check_knows_the_same_body_measurements(self):
        text = (REPO_ROOT / "api/statcheck/data.py").read_text()
        for metric, column in {"weight_lb": "weight", **day_totals.COMPOSITION}.items():
            assert f'"{metric}": ("{column}", ' in text, metric
        assert f'"{day_totals.TYPED_WEIGHTS}"' in text and all(f'"{d}"' in text for d in day_totals.CONNECTED)

    def test_stat_check_knows_every_nutrient(self):
        import food_metrics

        assert set(food_metrics.FOOD_FIELDS) == {*core.NUTRIENT_KEYS, "caffeine_mg", "alcohol_g"}


class TestAuth:
    @pytest.mark.parametrize("header,ok", [
        (b"Bearer s3cret", True), (b"bearer s3cret", True), (b"Bearer wrong", False),
        (b"s3cret", False), (b"Basic s3cret", False), (None, False),
    ])
    def test_token_ok(self, header, ok):
        assert auth.token_ok(header, "s3cret") is ok

    def test_no_configured_token_refuses(self):
        assert auth.token_ok(b"Bearer ", "") is False

    def _call(self, monkeypatch, path, headers, token="s3cret"):
        monkeypatch.setenv("NUTRITION_API_TOKEN", token)
        sent, reached = [], []

        async def app(scope, receive, send):
            reached.append(scope["path"])

        async def send(message):
            sent.append(message)

        mw = auth.BearerTokenMiddleware(app)
        asyncio.run(mw({"type": "http", "path": path, "headers": headers}, None, send))
        return (sent[0]["status"] if sent else None), reached

    def test_middleware(self, monkeypatch):
        assert self._call(monkeypatch, "/mcp", []) == (401, [])
        assert self._call(monkeypatch, "/mcp", [(b"authorization", b"Bearer s3cret")]) == \
            (None, ["/mcp"])
        assert self._call(monkeypatch, "/health", []) == (None, ["/health"])
        assert self._call(monkeypatch, "/api/day", [], token="") == (503, [])

    def test_middleware_skips_paths_another_guard_owns(self, monkeypatch):
        monkeypatch.setenv("NUTRITION_API_TOKEN", "s3cret")
        reached = []

        async def app(scope, receive, send):
            reached.append(scope["path"])

        async def send(message):
            reached.append(message["status"]) if "status" in message else None

        mw = auth.BearerTokenMiddleware(app, skip=oidc.is_oauth_path)
        for path in ("/mcp", "/authorize", "/.well-known/oauth-authorization-server",
                     "/auth/callback", "/api/day"):
            asyncio.run(mw({"type": "http", "path": path, "headers": []}, None, send))
        assert reached == ["/mcp", "/authorize", "/.well-known/oauth-authorization-server",
                           "/auth/callback", 401]


OIDC_ENV = {"NUTRITION_OIDC_CLIENT_ID": "nutrition-api",
            "NUTRITION_OIDC_CLIENT_SECRET": "s" * 64, "NUTRITION_OIDC_JWT_KEY": "k" * 64,
            "NUTRITION_OIDC_CONFIG_URL": "https://auth.example.com/.well-known/openid-configuration",
            "NUTRITION_PUBLIC_URL": "https://food.example.com/"}


class TestOidc:
    def test_off_without_client_id(self):
        assert oidc.oidc_settings({}) is None
        assert oidc.build_auth({}) is None

    def test_half_configured_fails_loudly(self):
        with pytest.raises(RuntimeError, match="NUTRITION_OIDC_JWT_KEY"):
            oidc.oidc_settings({"NUTRITION_OIDC_CLIENT_ID": "x",
                                "NUTRITION_OIDC_CLIENT_SECRET": "y"})

    def test_settings(self):
        s = oidc.oidc_settings(OIDC_ENV)
        assert s["config_url"] == OIDC_ENV["NUTRITION_OIDC_CONFIG_URL"]
        assert s["base_url"] == "https://food.example.com"
        assert s["verify_id_token"] is True
        assert s["forward_resource"] is False
        assert s["allowed_client_redirect_uris"] == oidc.AI_REDIRECTS
        assert all(u.startswith(("https://claude.", "https://chatgpt.com/")) for u in oidc.AI_REDIRECTS)

    def test_another_app_can_be_allowed(self):
        webui = "https://ai.example.com/oauth/clients/mcp:food/callback"
        s = oidc.oidc_settings({**OIDC_ENV, "NUTRITION_OIDC_REDIRECT_URIS": webui})
        assert s["allowed_client_redirect_uris"] == oidc.AI_REDIRECTS + [webui]

    @pytest.mark.parametrize("path,owned", [
        ("/mcp", True), ("/mcp/", True), ("/authorize", True), ("/token", True),
        ("/register", True), ("/consent", True), ("/auth/callback", True),
        ("/.well-known/oauth-protected-resource/mcp", True),
        ("/api/day", False), ("/health", False), ("/docs", False), ("/mcpx", False),
    ])
    def test_oauth_paths(self, path, owned):
        assert oidc.is_oauth_path(path) is owned

    def test_proxy_serves_the_routes_traefik_opens(self, tmp_path):
        # Real fastmcp and pydantic, so run it outside this process's stubs.
        script = textwrap.dedent(f"""
            import json, sys
            sys.path.insert(0, {str(SERVICE_DIR)!r})
            try:
                import fastmcp
                from fastmcp.server.auth import oidc_proxy
            except ImportError:
                print("SKIP"); raise SystemExit
            import nutrition_oidc as oidc
            cfg = oidc_proxy.OIDCConfiguration.model_validate({{
                "issuer": "https://auth.example.com",
                "authorization_endpoint": "https://auth.example.com/api/oidc/authorization",
                "token_endpoint": "https://auth.example.com/api/oidc/token",
                "jwks_uri": "https://auth.example.com/jwks.json",
                "response_types_supported": ["code"], "subject_types_supported": ["public"],
                "id_token_signing_alg_values_supported": ["RS256"]}})
            oidc_proxy.OIDCProxy.get_oidc_configuration = lambda *a, **k: cfg
            server = fastmcp.FastMCP("t", auth=oidc.build_auth({OIDC_ENV!r}))
            app = server.http_app(path="/mcp", stateless_http=True)
            print(json.dumps(sorted(getattr(r, "path", "") for r in app.routes)))
        """)
        out = subprocess.run([sys.executable, "-I", "-c", script], capture_output=True,
                             text=True, env={"FASTMCP_HOME": str(tmp_path), "PATH": "/usr/bin:/bin"},
                             timeout=120)
        assert out.returncode == 0, out.stderr
        if out.stdout.strip() == "SKIP":
            pytest.skip("fastmcp is not installed")
        paths = set(json.loads(out.stdout.strip().splitlines()[-1]))
        assert {"/mcp", "/authorize", "/token", "/register", "/consent", "/auth/callback",
                "/.well-known/oauth-authorization-server",
                "/.well-known/oauth-protected-resource/mcp"} <= paths
        assert all(oidc.is_oauth_path(p) for p in paths)
        proxy = SERVICE_DIR / "nutrition-api.conf"  # one home's reverse proxy, where there is one
        if proxy.exists():
            conf = proxy.read_text()
            for p in ("/authorize", "/token", "/register", "/consent", "/auth/callback"):
                assert f"Path(\\`{p}\\`)" in conf
            assert "PathPrefix(\\`/.well-known/oauth-\\`)" in conf

class FakeFdc:
    FOODS = {f["fdcId"]: f for f in (CHICKEN, TOMATO, YOGURT, TAMARI)}

    def __init__(self):
        self.fetched = []

    def get_food(self, fdc_id):
        self.fetched.append(fdc_id)
        return self.FOODS[fdc_id]

    def by_barcode(self, code):
        return None

    def search(self, query, data_types=None, page_size=10):
        return [f for f in self.FOODS.values() if query.lower() in f["description"].lower()]


class MemoryStore:
    """Just enough of PostgresStore, in memory."""

    def _one(self, sql, params=()):  # health records: tests_db has the real thing
        assert "glucose_readings" in sql
        return None

    def __init__(self):
        self.foods, self.recipes, self.batches, self.log = {}, {}, {}, {}
        self.retention, self.marks, self.codes = {}, {}, {}
        self.next_custom = -1
        self.clock = 0  # stands in for created_at ordering
        self.waters, self.his, self.shop, self.sealed = {}, {}, {}, {}
        self.pills, self.swallowed, self.pill_days = {}, {}, set()
        self.questlog, self.rewards = {}, []
        self.said, self.felt, self.charts = [], {}, {}

    def butler_messages(self, limit):
        return [dict(m) for m in self.said if not m["deleted_at"]][-limit:]

    def butler_message(self, message_id):
        return next((dict(m) for m in self.said if m["id"] == message_id and not m["deleted_at"]), None)

    def _say(self, sender, text, key=None, reply_to=None):
        self.said.append({"id": len(self.said) + 1, "sender": sender, "text": text, "client_key": key, "reply_to": reply_to,
                          "run_url": "", "problem": "", "created_at": datetime.now(timezone.utc),
                          "fired_at": None, "read_at": None, "answered_at": None, "deleted_at": None})
        return len(self.said)

    def add_butler_note(self, text, client_key):
        was = next((m["id"] for m in self.said if m["client_key"] == client_key), None)
        return (was, False) if was else (self._say("me", text, client_key), True)

    def butler_fired(self, note_id, run_url, problem):
        self.said[note_id - 1].update(run_url=run_url, problem=problem, fired_at=datetime.now(timezone.utc))

    def butler_read(self, note_ids):
        for i in note_ids:
            self.said[i - 1].update(read_at=self.said[i - 1]["read_at"] or datetime.now(timezone.utc), problem="")

    def answer_butler(self, note_id, text):
        m = self.said[note_id - 1]
        if m["answered_at"] or m["deleted_at"]:
            return None
        m.update(answered_at=datetime.now(timezone.utc), problem="")
        return self._say("claude", text, reply_to=note_id)

    def drop_butler(self, message_id):
        m = self.butler_message(message_id)
        if m:
            self.said[message_id - 1]["deleted_at"] = datetime.now(timezone.utc)
        return bool(m)

    def checkins(self, start, end):
        return [{"day": d, **a} for d, a in sorted(self.felt.items()) if start <= d <= end]

    def set_checkin(self, day, answers):
        self.felt[day] = dict(answers)

    def drop_checkin(self, day):
        self.felt.pop(day, None)

    def quests(self, start, end):
        return [dict(q) for (d, _), q in sorted(self.questlog.items()) if start <= d <= end]

    def add_quests(self, day, quests):
        for slot, q in enumerate(quests):
            self.questlog.setdefault((day, slot), {**q, "day": day, "slot": slot, "status": "open"})

    def judge_quest(self, day, slot, status):
        q = self.questlog[(day, slot)]
        if q["status"] in ("won", status):
            return False
        q["status"] = status
        return True

    def take_back_quest(self, day, slot, status):
        self.questlog[(day, slot)]["status"] = status

    def quest_points(self):
        return sum(q["points"] for q in self.questlog.values() if q["status"] == "won")

    def quest_rewards(self):
        return [dict(r) for r in self.rewards]

    def set_reward(self, name, cost):
        self.rewards = [r for r in self.rewards if r["claimed_at"]]
        self.rewards.append({"id": len(self.rewards) + 1, "name": name, "cost": cost, "claimed_at": None})

    def claim_reward(self, reward_id):
        for r in self.rewards:
            if r["id"] == reward_id:
                r["claimed_at"] = "now"
        return True

    def get_foods(self, ids):
        return {i: self.foods[i] for i in ids if i in self.foods}

    def upsert_fdc_food(self, food):
        self.foods[food["fdc_id"]] = {"id": food["fdc_id"], "description": food["description"],
                                      "data_type": food["data_type"],
                                      "nutrients": food["nutrients"],
                                      "portions": food["portions"]}

    def add_custom_food(self, name, nutrients, portions):
        fid, self.next_custom = self.next_custom, self.next_custom - 1
        self.foods[fid] = {"id": fid, "description": name, "data_type": "Custom",
                           "nutrients": nutrients, "portions": portions, "source": "custom"}
        return fid

    def change_custom_food(self, fid, name, nutrients, portions):
        self.foods[fid].update(description=name, nutrients=nutrients, portions=portions)

    def days_with_food(self, food_id, since):
        return sorted({e["eaten_on"] for e in self.log.values() if not e["deleted"] and e["food_id"] == food_id})

    def search_fdc_foods(self, words, data_types=None):
        return [f for f in self.foods.values()
                if f.get("source", "fdc") == "fdc"
                and all(re.search(rf"\b{w}", f["description"].lower()) for w in words)
                and (not data_types or f["data_type"] in data_types)]

    def generic_foods(self, data_types):
        return self.search_fdc_foods([], list(data_types))

    def search_custom_foods(self, query, limit=10):
        return [f for f in self.foods.values()
                if f["id"] < 0 and query.lower() in f["description"].lower()]

    def add_recipe(self, name, servings, source_url, notes, ingredients, tandoor_id=None):
        rid = len(self.recipes) + 1
        self.recipes[rid] = {"id": rid, "name": name, "servings": servings,
                             "tandoor_id": tandoor_id,
                             "ingredients": [dict(i) for i in ingredients]}
        return rid

    def suggestion_prefs(self):
        return list(getattr(self, "prefs", {}).values())

    def set_suggestion_pref(self, key, name, pref):
        self.prefs = getattr(self, "prefs", {})
        self.prefs.pop(key, None)
        if pref:
            self.prefs[key] = {"key": key, "name": name, "pref": pref}

    def set_recipe_tandoor(self, rid, tandoor_id):
        if rid not in self.recipes:
            return False
        self.recipes[rid]["tandoor_id"] = tandoor_id
        return True

    def linked_recipes(self):
        newest = {r["tandoor_id"]: r for r in self.recipes.values() if r.get("tandoor_id")}
        return [newest[k] for k in sorted(newest)]

    def recipe_outdated(self, tandoor_id):
        for r in self.recipes.values():
            r["outdated"] = r.get("outdated", False) or r.get("tandoor_id") == tandoor_id

    def outdated_recipes(self):
        newest = {r["tandoor_id"]: r for r in self.recipes.values() if r.get("tandoor_id")}
        return {k for k, r in newest.items() if r.get("outdated")}

    def recipes_for_tandoor(self, ids):
        out = {}
        for r in self.recipes.values():
            if r.get("tandoor_id") in ids:
                out.setdefault(r["tandoor_id"], []).append(r["id"])
        return out

    def get_recipe(self, rid):
        return self.recipes.get(rid)

    def find_recipes(self, query, limit=20):
        return [r for r in self.recipes.values() if query.lower() in r["name"].lower()]

    def _logged(self, bid):
        return sum(e["portions"] for e in self.log.values()
                   if e["batch_id"] == bid and not e["deleted"])

    def add_batch(self, recipe_id, cooked_on, scale, portions, adjustments, notes,
                  retention=None, client_key=None):
        same = next((b["id"] for b in self.batches.values() if client_key and b["client_key"] == client_key), None)
        if same:
            return same
        bid = len(self.batches) + 1
        self.batches[bid] = {"id": bid, "recipe_id": recipe_id, "cooked_on": cooked_on,
                             "scale": scale, "portions": portions, "adjustments": adjustments,
                             "finished": False, "client_key": client_key,
                             # jsonb round trip: keys come back as strings
                             "retention": {str(k): v for k, v in (retention or {}).items()}}
        return bid

    def get_batch(self, bid):
        b = self.batches.get(bid)
        if b is None:
            return None
        return {**b, "recipe_name": self.recipes[b["recipe_id"]]["name"],
                "portions_logged": self._logged(bid) + b.get("gone", 0)}

    def list_batches(self, include_finished=False):
        rows = [self.get_batch(b) for b in self.batches]
        return [r for r in rows
                if include_finished or (not r["finished"] and r["portions_logged"] < r["portions"])]

    # The built-in recipe book, through JSON as the database keeps it.
    def book_id(self):
        self.book_next = getattr(self, "book_next", 999_999_999) + 1
        return self.book_next

    def _book(self):
        self.__dict__.setdefault("book", {})
        return self.book

    def book_rows(self, kind):
        return [{**json.loads(d), "id": i} for (k, i), d in sorted(self._book().items()) if k == kind]

    def book_row(self, kind, row_id):
        return next((r for r in self.book_rows(kind) if r["id"] == row_id), None)

    def book_put(self, kind, row_id, data):
        self._book()[(kind, row_id)] = json.dumps({k: v for k, v in data.items() if k != "id"})
        return self.book_row(kind, row_id)

    def book_add(self, kind, data):
        return self.book_put(kind, self.book_id(), data)

    def book_drop(self, kind, row_id):
        self._book().pop((kind, row_id), None)

    def recipe_lines(self):
        return [i for r in self.recipes.values() for i in r["ingredients"] if i.get("original_text")]

    def set_batch_frozen(self, bid, portions):
        self.batches[bid]["frozen"] = portions

    def set_batch_places(self, bid, frozen, room_temp):
        self.batches[bid].update(frozen=frozen, room_temp=room_temp)

    def set_batch_left(self, bid, left, frozen, room_temp):
        b = self.batches[bid]
        b.update(gone=b["portions"] - left - self._logged(bid), frozen=frozen, room_temp=room_temp, finished=left <= 0)

    def set_batch_finished(self, bid, finished):
        self.batches[bid]["finished"] = finished

    def add_intake(self, eaten_on, meal, batch_id, food_id, portions, grams, note,
                   retention_code=None, client_key=None):
        if client_key and self.intake_by_key(client_key):
            return self.intake_by_key(client_key)
        eid = len(self.log) + 1
        self.clock += 1
        self.log[eid] = {"id": eid, "eaten_on": eaten_on, "meal": meal, "batch_id": batch_id,
                         "food_id": food_id, "portions": portions, "grams": grams,
                         "retention_code": retention_code, "deleted": False, "client_key": client_key,
                         "created": self.clock}
        return eid

    def delete_intake(self, eid):
        row = self.log.get(eid)
        if row is None or row["deleted"]:
            return None
        row["deleted"] = True
        return row

    def get_intake(self, eid):
        row = self.log.get(eid)
        return None if row is None or row["deleted"] else dict(row)

    def change_intake(self, eid, amount):
        row = self.log[eid]
        row["portions" if row["batch_id"] else "grams"] = amount
        return row

    def intake_between(self, start, end):
        return [e for e in self.log.values() if not e["deleted"] and start <= e["eaten_on"] <= end]

    def intake_by_key(self, key):
        return next((e["id"] for e in self.log.values() if e["client_key"] == key), None)

    def day_marks(self, start, end):
        return {d: v for d, v in self.marks.items() if start <= d <= end}

    def mark_day(self, day, finished):
        self.marks.pop(day, None)
        if finished is not None:
            self.marks[day] = finished

    def weight_goal(self):
        return getattr(self, "goal", None)

    def set_weight_goal(self, goal):
        self.goal = goal

    def weigh_ins(self, start):
        return [w for w in getattr(self, "weights", []) if w["day"] >= start]

    def add_weigh_in(self, day, weight_lb, client_key):
        self.weights = getattr(self, "weights", [])
        for w in self.weights:
            if client_key and w["key"] == client_key:
                return w["id"]
        self.weights.append({"id": len(self.weights) + 1, "day": day, "weight_lb": weight_lb, "key": client_key})
        return len(self.weights)

    def delete_weigh_in(self, entry_id):
        before = len(getattr(self, "weights", []))
        self.weights = [w for w in getattr(self, "weights", []) if w["id"] != entry_id]
        return len(self.weights) < before

    def add_water(self, day, ml, name, client_key):
        for w in self.waters.values():
            if w["client_key"] == client_key:
                return w["id"]
        wid = len(self.waters) + 1
        self.waters[wid] = {"id": wid, "drunk_on": day, "ml": ml, "name": name, "client_key": client_key,
                            "created_at": datetime(2026, 12, 22, 12, wid), "deleted": False}
        return wid

    def water_between(self, start, end):
        return [w for w in self.waters.values() if not w["deleted"] and start <= w["drunk_on"] <= end]

    def delete_water(self, wid):
        w = self.waters.get(wid)
        if not w or w["deleted"]:
            return False
        w["deleted"] = True
        return True

    def supplements(self):
        return [{k: v for k, v in s.items() if k != "stopped"} for s in self.pills.values() if not s["stopped"]]

    def save_supplement(self, given, sid=None):
        if sid is not None and (sid not in self.pills or self.pills[sid]["stopped"]):
            return None
        sid = sid or len(self.pills) + 1
        since = self.pills[sid]["since"] if sid in self.pills else given["since"]
        self.pills[sid] = {"id": sid, **given, "since": since, "stopped": False}
        return sid

    def stop_supplement(self, sid):
        if sid not in self.pills or self.pills[sid]["stopped"]:
            return False
        self.pills[sid]["stopped"] = True
        return True

    def take_supplement(self, sid, day, servings, amounts):
        if not any(t["supplement_id"] == sid and t["taken_on"] == day for t in self.swallowed.values()):
            n = self.clock = self.clock + 1
            self.pill_days.add((sid, day))
            self.swallowed[n] = {"id": n, "supplement_id": sid, "taken_on": day, "servings": servings, "amounts": amounts}

    def supplement_days(self, since):
        return {(s, d) for s, d in self.pill_days if d >= since}

    def redose_supplement(self, sid, day, servings, amounts):
        for t in self.swallowed.values():
            if t["supplement_id"] == sid and t["taken_on"] == day:
                t.update(servings=servings, amounts=amounts)

    def supplements_taken(self, start, end):
        return [{**t, "name": self.pills[t["supplement_id"]]["name"]} for t in self.swallowed.values()
                if start <= t["taken_on"] <= end]

    def untake_supplement(self, entry_id):
        t = self.swallowed.pop(entry_id, None)
        return t and t["taken_on"]

    def chart(self, chain):
        return self.charts.get(chain)

    def logo_marks(self):
        return {}

    def save_chart(self, chain, url, sha256, items, problem, now):
        self.charts[chain] = dict(chain=chain, url=url, sha256=sha256, items=items, problem=problem, miss=None, seen_at=now, tried_at=now)

    def chart_seen(self, chain, url, now):
        self.charts[chain].update(url=url, miss=None, seen_at=now, tried_at=now)

    def chart_missed(self, chain, why, now):
        self.charts.setdefault(chain, dict(chain=chain, url=None, sha256=None, items=[], problem=None, seen_at=None))
        self.charts[chain].update(miss=why, tried_at=now)

    def food_settings(self):
        return dict(self.his)

    def set_food_setting(self, key, value):
        self.his.pop(key, None)
        if value is not None:
            self.his[key] = value

    def shopping(self):
        rows = [r for r in self.shop.values() if r["removed_at"] is None]
        return sorted(rows, key=lambda r: (r["got_at"] is not None, r["id"]))

    def add_shopping(self, key, name, amount, meals, store="", for_whom=""):
        if any(r["key"] == key and r["got_at"] is None for r in self.shopping()):
            return None
        sid = len(self.shop) + 1
        self.shop[sid] = {"id": sid, "key": key, "name": name, "amount": amount, "meals": meals, "product": None, "store": store, "for_whom": for_whom,
                          "got_at": None, "removed_at": None}
        return sid

    def more_shopping(self, key, amount, meals):
        row = next(r for r in self.shopping() if r["key"] == key and r["got_at"] is None)
        row["amount"], row["meals"] = " + ".join(filter(None, (row["amount"], amount))), ", ".join(filter(None, (row["meals"], meals)))

    def last_product(self, key, for_whom=""):
        return next((r["product"] for r in reversed(self.shop.values()) if r["key"] == key and r["for_whom"] == for_whom and r["product"]), None)

    def chosen_products(self, days, most):
        return list(dict.fromkeys(r["product"]["upc"] for r in reversed(self.shop.values()) if r["product"]))[:most]

    def last_line(self, key):
        return next((r for r in reversed(self.shop.values()) if r["key"] == key), None)

    def shopping_stores(self, days):
        return list(dict.fromkeys(r["store"] for r in reversed(self.shop.values()) if r["store"]))

    def times_bought(self, days):
        out = {}
        for r in self.shop.values() if isinstance(self.shop, dict) else self.shop:
            if r["got_at"] is not None:
                out[r["key"]] = out.get(r["key"], 0) + 1
        return out

    def recently_off_shopping(self, days):
        return {r["key"] for r in self.shop.values() if r["got_at"] or r["removed_at"]}

    def change_shopping(self, sid, got=None, removed=False, product=None, store=None, for_whom=None):
        row = self.shop.get(sid)
        if not row or row["removed_at"]:
            return False
        if got is not None:
            row["got_at"] = datetime(2026, 12, 22) if got else None
        if removed:
            row["removed_at"] = datetime(2026, 12, 22)
        if product is not None:
            row["product"] = product or None
        if store is not None:
            row["store"] = store
        if for_whom is not None:
            row["for_whom"] = for_whom
        return True

    def saved_keys(self):
        return dict(self.sealed)

    def save_key(self, name, sealed):
        self.sealed[name] = sealed

    def drop_key(self, name):
        self.sealed.pop(name, None)

    def barcode_food(self, code):
        return self.codes.get(code)

    def set_barcode(self, code, food_id):
        self.codes[code] = food_id

    def listing(self, code, days):
        return self.__dict__.setdefault("listings", {}).get(code)

    def save_listing(self, code, ingredients, allergens, source):
        old = self.listing(code, 30) or {}
        self.listings[code] = {"pantry_key": None, **old, "ingredients": ingredients, "allergens": allergens, "source": source, "fresh": True}

    def name_listing(self, code, pantry_key):
        if self.listing(code, 30):
            self.listings[code]["pantry_key"] = pantry_key

    def named_listings(self):
        return [r for r in self.__dict__.get("listings", {}).values() if r["pantry_key"] and r["ingredients"]]

    def last_active_intake(self, since_hours=24):
        live = [e for e in self.log.values() if not e["deleted"]]
        if not live:
            return None
        e = max(live, key=lambda r: r["created"])
        extra = {}
        if e["batch_id"] is not None:
            extra["recipe_name"] = self.recipes[self.batches[e["batch_id"]]["recipe_id"]]["name"]
        else:
            extra["food_description"] = self.foods[e["food_id"]]["description"]
        return {**e, **extra}

    def set_ingredient_retention(self, recipe_id, food_id, code):
        n = 0
        for i in self.recipes[recipe_id]["ingredients"]:
            if i["food_id"] == food_id:
                i["retention_code"] = code
                n += 1
        return n

    def retention_count(self):
        return len(self.retention)

    def load_retention(self, rows):
        for r in rows:
            self.retention[r["code"]] = dict(r)
        return len(rows)

    def search_retention(self, query, limit=25):
        words = query.lower().replace(",", " ").split()
        return [r for r in self.retention.values()
                if all(w in r["description"].lower() for w in words)][:limit]

    def get_retention(self, codes):
        return {c: self.retention[c] for c in codes if c in self.retention}


@pytest.fixture
def svc():
    lines, deleted = [], []
    service = NutritionService(MemoryStore(), FakeFdc(), totals_write=lines.extend,
                               totals_delete=deleted.extend, tz="America/New_York")
    service.written = lines  # type: ignore[attr-defined]
    service.deleted = deleted  # type: ignore[attr-defined]
    return service


def _nutrient(report, key):
    return next(n for n in report if n["key"] == key)


class TestServiceFlow:
    def _butter_chicken(self, svc):
        recipe = svc.add_recipe("Butter chicken", 4, [
            {"food_id": 1001, "grams": 900, "original_text": "2 lb thighs"},
            {"food_id": 1002, "grams": 400},
            {"food_id": 1004, "grams": 120, "original_text": "1/2 cup yogurt"},
        ])
        return svc.record_batch(recipe["recipe_id"], portions=6, cooked_on="2026-12-20",
                                scale=1.5, adjustments=[{"food_id": 1004, "grams": 0},
                                                        {"food_id": 1005, "grams": 30}])

    def test_batch_portion_matches_hand_math(self, svc):
        batch = self._butter_chicken(svc)
        # 1350 g chicken + 600 g tomato + 30 g tamari, split 6 ways.
        assert batch["grams_per_portion"] == pytest.approx(330)
        kcal = (1350 * 1.2 + 600 * 0.32 + 30 * 0.6) / 6
        assert batch["per_portion"]["energy_kcal"] == f"{kcal:.3g} kcal"

    def test_foods_fetched_once(self, svc):
        self._butter_chicken(svc)
        svc.get_food(1001)
        assert sorted(svc.fdc.fetched) == [1001, 1002, 1004, 1005]

    def test_changing_how_much_was_eaten(self, svc):
        batch = self._butter_chicken(svc)
        e1 = svc.log_intake("2026-12-20", "dinner", batch_id=batch["batch_id"], portions=2)["entry_id"]
        was = svc.get_day("2026-12-20", by_food=True)["entries"][0]["kcal"]
        assert svc.change_intake(e1, 1)["changed"] is True
        assert svc.list_batches()[0]["portions_left"] == 5
        now = svc.get_day("2026-12-20", by_food=True)["entries"]
        assert [e["entry_id"] for e in now] == [e1] and now[0]["kcal"] == pytest.approx(was / 2, abs=1)
        assert "liquid" not in svc.get_day("2026-12-20")["entries"][0]
        # All six are there to have, counting the one already logged; a seventh isn't.
        assert svc.change_intake(e1, 7)["changed"] is False
        assert svc.list_batches()[0]["portions_left"] == 5
        e2 = svc.log_intake("2026-12-21", food_id=1001, grams=94)["entry_id"]
        assert svc.change_intake(e2, 9000)["changed"] is False
        assert svc.change_intake(e2, 120)["eaten_on"] == "2026-12-21"
        assert svc.store.log[e2]["grams"] == 120
        for wrong in (0, -1, 30000):
            with pytest.raises(ValueError):
                svc.change_intake(e2, wrong)
        with pytest.raises(ValueError):
            svc.change_intake(e1, 101, confirmed=True)
        svc.undo_intake(e2)
        with pytest.raises(LookupError):
            svc.change_intake(e2, 50)

    def test_log_undo_and_portions_left(self, svc):
        batch = self._butter_chicken(svc)
        e1 = svc.log_intake("2026-12-20", "dinner", batch_id=batch["batch_id"], portions=2)
        assert e1["portions_left"] == 4 and e1["influx_written"] is True
        e2 = svc.log_intake("2026-12-21", food_id=1001, servings=1)  # one 94 g thigh
        assert e2["grams"] == 94
        assert svc.list_batches()[0]["portions_left"] == 4
        svc.undo_intake(e1["entry_id"])
        assert svc.list_batches()[0]["portions_left"] == 6
        with pytest.raises(LookupError):
            svc.undo_intake(e1["entry_id"])
        assert svc.get_day("2026-12-20")["entries"] == []
        # The emptied day is deleted, not written as a day of zero intake.
        assert date(2026, 12, 20) in svc.deleted
        assert not any(fields["grams"] == 0 for _, _, fields in svc.written)

    def test_day_and_period(self, svc):
        batch = self._butter_chicken(svc)
        svc.log_intake("2026-12-20", batch_id=batch["batch_id"], portions=1)
        svc.log_intake("2026-12-22", batch_id=batch["batch_id"], portions=3)
        day = svc.get_day("2026-12-20")
        assert len(day["entries"]) == 1
        assert _nutrient(day["nutrients"], "selenium_ug")["flag"] is None  # single day: no lows
        assert "amounts" not in day["entries"][0]  # only on request
        detailed = svc.get_day("2026-12-20", by_food=True)
        assert (detailed["entries"][0]["amounts"]["protein_g"]
                == pytest.approx(_nutrient(day["nutrients"], "protein_g")["amount"], abs=0.01))
        # One food isn't a day's food until they say it is.
        assert svc.get_period("2026-12-20", "2026-12-26")["days_left_out"] == ["2026-12-20", "2026-12-22"]
        svc.mark_day("2026-12-20", True)
        svc.store.mark_day(date(2026, 12, 22), True)
        period = svc.get_period("2026-12-20", "2026-12-26")
        assert period["days_logged"] == 2 and period["days_in_period"] == 7
        protein = _nutrient(period["daily_average"], "protein_g")
        assert protein["amount"] == pytest.approx((1350 * 0.2 / 6) * 2)  # avg of 1 and 3 portions
        assert _nutrient(period["daily_average"], "fiber_g")["flag"] == "low_but_incomplete_data"

    def test_nutrients_day_by_day(self, svc, monkeypatch):
        import nutrition_service
        monkeypatch.setattr(nutrition_service, "today", lambda: date(2026, 12, 23))
        batch = self._butter_chicken(svc)
        for day, portions in (("2026-12-20", 1), ("2026-12-22", 3), ("2026-12-23", 1)):
            svc.log_intake(day, batch_id=batch["batch_id"], portions=portions)
        svc.mark_day("2026-12-20", True)
        got = svc.nutrient_history(28)
        # Today is still being eaten, so it isn't there.
        assert got["end"] == "2026-12-22" and [d["date"] for d in got["days"]] == ["2026-12-20", "2026-12-22"]
        assert [d["counts"] for d in got["days"]] == [True, False] and got["days_logged"] == 1
        first, third = (d["amounts"]["protein_g"] for d in got["days"])
        assert third == pytest.approx(3 * first, rel=0.001)
        assert _nutrient(got["nutrients"], "protein_g")["amount"] == pytest.approx(first, abs=0.01)
        assert "fiber_g" in got["days"][0]["unlisted"]

    def test_custom_supplement(self, svc):
        food = svc.add_custom_food("Vitamin D3", "1 softgel", 1, {"vit_d_ug": 25})
        entry = svc.log_intake("2026-12-20", food_id=food["food_id"], servings=2)
        assert entry["this_entry"]["vit_d_ug"] == "50 ug"
        assert svc.search_foods("vitamin")["own_foods"][0]["food_id"] == food["food_id"]

    def test_influx_failure_does_not_lose_the_entry(self, svc):
        def broken(_lines):
            raise RuntimeError("influx down")
        svc.totals_write = broken
        batch = self._butter_chicken(svc)
        entry = svc.log_intake("2026-12-20", batch_id=batch["batch_id"], portions=1)
        assert entry["influx_written"] is False
        assert len(svc.get_day("2026-12-20")["entries"]) == 1

    @pytest.mark.parametrize("kwargs", [
        {}, {"batch_id": 1}, {"food_id": 1001}, {"batch_id": 1, "portions": 1, "food_id": 1001},
    ])
    def test_log_needs_exactly_one_source(self, svc, kwargs):
        self._butter_chicken(svc)
        with pytest.raises(ValueError):
            svc.log_intake("2026-12-20", **kwargs)

    def test_bad_dates_and_ranges(self, svc):
        with pytest.raises(ValueError):
            svc.get_day("2026-02-30")
        with pytest.raises(ValueError):
            svc.get_period("2026-12-20", "2026-12-01")
        with pytest.raises(ValueError):
            svc.get_period("2026-01-01", "2026-12-31")


def saved(food_id, description, data_type="SR Legacy"):
    return {"id": food_id, "description": description, "data_type": data_type,
            "brand": None, "nutrients": {"protein_g": 1.0}, "portions": []}


class TestSearch:
    def test_plain_food_ranks_above_dishes_and_partial_words(self):
        rows = [saved(1, "Eggplant, raw"), saved(2, "Egg, whole, fried"),
                saved(3, "Egg, whole, raw, fresh"), saved(4, "Bread, egg")]
        order = [r["id"] for r in core.rank_foods(rows, core.search_words("eggs"))]
        assert order[0] == 3 and order[-1] == 1

    def test_raw_grouped_food_beats_dishes(self):
        rows = [saved(1, "Shrimp chips", "Survey (FNDDS)"), saved(2, "Shrimp, NFS", "Survey (FNDDS)"),
                saved(3, "Crustaceans, shrimp, raw")]
        assert [r["id"] for r in core.rank_foods(rows, ["shrimp"])] == [3, 2, 1]

    def test_plurals(self):
        assert core.search_words("Tomatoes, berries, oats, swiss") == \
            ["tomato", "berr", "oat", "swiss"]

    def test_saved_food_needs_no_fdc_call(self, svc, monkeypatch):
        svc.store.foods[50] = saved(50, "Crustaceans, shrimp, raw")
        monkeypatch.setattr(svc.fdc, "search", lambda *a, **k: pytest.fail("called FDC"))
        out = svc.search_foods("shrimp")
        assert [f["food_id"] for f in out["fdc_foods"]] == [50] and "note" not in out

    def test_fdc_down(self, svc, monkeypatch):
        def down(*a, **k):
            raise FdcError("FoodData Central returned HTTP 400")
        monkeypatch.setattr(svc.fdc, "search", down)
        svc.store.foods[50] = saved(50, "Crustaceans, shrimp, raw", "Branded")
        out = svc.search_foods("shrimp", ["Branded"])
        assert out["fdc_foods"][0]["food_id"] == 50 and "HTTP 400" in out["note"]
        with pytest.raises(FdcError):
            svc.search_foods("kumquat")


# ---------------------------------------------------------------- cooking losses

import nutrition_retention as retn  # noqa: E402
import nutrition_voice as voice  # noqa: E402

# Lines in USDA's retn06.txt layout. The first three are copied from the
# real file; the 9xxx codes are test data with made-up factors.
RETENTION_TEXT = "\n".join([
    "~0001~^~01~^~CHEESE,BAKED~^~301~^~Calcium, Ca~^~100~^~09/1975~",
    "~0001~^~01~^~CHEESE,BAKED~^~401~^~Vitamin C, total ascorbic acid~^~65~^~09/1975~",
    "~0001~^~01~^~CHEESE,BAKED~^~392~^~Vitamin A, RE~^~100~^~09/1975~",
    "~9001~^~11~^~VEG,TEST,BOILED~^~401~^~Vitamin C, total ascorbic acid~^~50~^~01/2007~",
    "~9001~^~11~^~VEG,TEST,BOILED~^~417~^~Folate, total~^~70~^~01/2007~",
    "~9002~^~05~^~CHICKEN,TEST,SIMMERED~^~312~^~Copper, Cu~^~80~^~01/2007~",
    "~9002~^~05~^~CHICKEN,TEST,SIMMERED~^~401~^~Vitamin C, total ascorbic acid~^~0~^~01/2007~",
    "~9003~^~11~^~VEG,TEST,ODD~^~401~^~Vitamin C, total ascorbic acid~^~120~^~01/2007~",
    "not a retention line",
    "~9004~^~11~^~VEG,TEST,BAD~^~401~^~Vitamin C~^~n/a~^~01/2007~",
    "",
])


class TestRetentionTable:
    def test_parse_groups_lines_by_code(self):
        rows = {r["code"]: r for r in retn.parse_retention_text(RETENTION_TEXT)}
        assert set(rows) == {"0001", "9001", "9002", "9003"}  # bad value line skipped
        assert rows["0001"]["description"] == "CHEESE,BAKED"
        assert rows["0001"]["food_group"] == "01"
        assert rows["0001"]["factors"] == {"301": 100.0, "401": 65.0, "392": 100.0}

    def test_parse_rejects_a_file_with_no_factors(self):
        with pytest.raises(ValueError):
            retn.parse_retention_text("<html>not found</html>")

    def test_keys_use_closest_columns_and_clamp(self):
        f = retn.factors_for_keys({"392": 90, "417": 70, "401": 120, "999": 10})
        assert f == {"vit_a_rae_ug": 0.9, "folate_dfe_ug": 0.7, "vit_c_mg": 1.0}

    def test_apply_leaves_uncovered_nutrients(self):
        out = retn.apply_retention({"vit_c_mg": 10, "vit_d_ug": 2}, {"vit_c_mg": 0.5})
        assert out == {"vit_c_mg": 5.0, "vit_d_ug": 2}

    def test_effective_codes(self):
        codes = retn.effective_codes([(1, "9002"), (2, None), (1, "9001")],
                                     [{"food_id": 3, "retention_code": "9001"},
                                      {"food_id": 1, "retention_code": ""}])
        assert codes == {3: "9001"}
        assert retn.effective_codes([(1, "9002"), (1, "9001")]) == {1: "9002"}


@pytest.fixture
def csvc(svc):
    svc.retention_fetch = lambda: RETENTION_TEXT
    svc.load_retention()
    return svc


class TestCookingLosses:
    def test_load_once(self, svc):
        assert svc.find_cooking_methods("veg")["methods"] == []
        svc.retention_fetch = lambda: RETENTION_TEXT
        assert svc.load_retention() == {"loaded": True, "methods": 4}
        assert svc.load_retention() == {"loaded": False, "methods": 4}
        found = svc.find_cooking_methods("veg boiled")["methods"]
        assert found == [{"retention_code": "9001", "description": "VEG,TEST,BOILED",
                          "food_group": "Vegetables"}]

    def test_recipe_and_batch_apply_factors(self, csvc):
        recipe = csvc.add_recipe("Stew", 2, [
            {"food_id": 1001, "grams": 200, "retention_code": "9002"},
            {"food_id": 1002, "grams": 200, "retention_code": "9001"},
        ])
        # tomato vit C 9 mg/100 g x 200 g x 50% / 2 servings; chicken Cu x 80%.
        assert recipe["per_serving_as_written"]["vit_c_mg"] == "4.5 mg"
        assert recipe["per_serving_as_written"]["copper_mg"] == f"{0.07 * 2 * 0.8 / 2:.3g} mg"
        assert recipe["lost_to_cooking"]["vit_c_mg"] == "50% lost"
        batch = csvc.record_batch(recipe["recipe_id"], portions=2)
        assert batch["per_portion"]["vit_c_mg"] == "4.5 mg"
        assert {c["retention_code"] for c in batch["cooking"]} == {"9001", "9002"}

    def test_batch_override_and_stored_codes_survive_recipe_changes(self, csvc):
        recipe = csvc.add_recipe("Stew", 2, [
            {"food_id": 1002, "grams": 200, "retention_code": "9001"}])
        raw = csvc.record_batch(recipe["recipe_id"], portions=2,
                                cooking=[{"food_id": 1002, "retention_code": None}])
        assert raw["per_portion"]["vit_c_mg"] == "9 mg" and raw["cooking"] == []
        cooked = csvc.record_batch(recipe["recipe_id"], portions=2)
        csvc.set_recipe_cooking(recipe["recipe_id"], [{"food_id": 1002, "retention_code": ""}])
        e = csvc.log_intake("2026-12-20", batch_id=cooked["batch_id"], portions=1)
        assert e["this_entry"]["vit_c_mg"] == "4.5 mg"  # recorded with 9001, still 9001
        later = csvc.record_batch(recipe["recipe_id"], portions=2)
        assert later["per_portion"]["vit_c_mg"] == "9 mg"

    def test_unknown_code_and_foreign_food_rejected(self, csvc):
        with pytest.raises(ValueError, match="unknown cooking method"):
            csvc.add_recipe("Stew", 1, [{"food_id": 1002, "grams": 100, "retention_code": "7777"}])
        recipe = csvc.add_recipe("Stew", 1, [{"food_id": 1002, "grams": 100}])
        with pytest.raises(ValueError, match="not an ingredient"):
            csvc.set_recipe_cooking(recipe["recipe_id"], [{"food_id": 1001, "retention_code": "9002"}])

    def test_single_food_with_cooking(self, csvc):
        e = csvc.log_intake("2026-12-20", food_id=1002, grams=100, retention_code="9001")
        assert e["this_entry"]["vit_c_mg"] == "4.5 mg" and e["cooking"] == "VEG,TEST,BOILED"
        day = csvc.get_day("2026-12-20")
        assert _nutrient(day["nutrients"], "vit_c_mg")["amount"] == 4.5


# ---------------------------------------------------------------- voice

def _open(bid, recipe, cooked_on, left=2):
    return {"batch_id": bid, "recipe": recipe, "cooked_on": cooked_on, "portions_left": left}


class TestVoiceMatching:
    def test_loose_names_match(self):
        assert voice.match_score("the butter chicken", "Butter Chicken") > 3
        assert voice.match_score("egg rolls in a bowl", "Egg roll in a bowl") > 3
        assert voice.match_score("chicken", "Butter chicken") > 3
        assert voice.match_score("salmon", "Butter chicken") == 0

    def test_oldest_batch_of_a_recipe_first(self):
        b, ties = voice.pick_batch("butter chicken", [
            _open(5, "Butter chicken", "2026-12-27"), _open(2, "Butter chicken", "2026-12-20"),
            _open(3, "Beef and broccoli", "2026-12-23")])
        assert b["batch_id"] == 2 and ties == []

    def test_two_recipes_tie(self):
        b, ties = voice.pick_batch("chicken", [
            _open(1, "Butter chicken", "2026-12-20"), _open(2, "Chicken tikka", "2026-12-21")])
        assert b is None and ties == ["Butter chicken", "Chicken tikka"]

    def test_empty_batches_ignored(self):
        assert voice.pick_batch("salmon", [_open(1, "Salmon", "2026-12-20", left=0)]) == (None, [])

    def test_phrases(self):
        assert voice.portions_phrase(0.5) == "half a portion"
        assert voice.portions_phrase(2) == "2 portions"
        assert voice.left_phrase(1) == "1 portion left"
        assert voice.left_phrase(0) == "none left"
        assert voice.meal_for_hour(7) == "breakfast" and voice.meal_for_hour(22) == "snack"
        assert voice.fraction_phrase(0.6667, "batch") == "two thirds of the batch"
        assert voice.fraction_phrase(0.2, "left") == "20 percent of what was left"


class TestVoiceService:
    def _batch(self, svc):
        recipe = svc.add_recipe("Butter chicken", 4, [{"food_id": 1001, "grams": 900}])
        return svc.record_batch(recipe["recipe_id"], portions=6, cooked_on="2026-12-20",
                                scale=1.5)

    def test_log_speaks_what_was_recorded(self, svc):
        self._batch(svc)
        r = svc.voice_log("the butter chicken", 1)
        assert r["ok"] is True
        assert r["speech"] == "Logged 1 portion of Butter chicken, about 270 calories. 5 portions left."
        assert r["entry"]["meal"] in {"breakfast", "lunch", "dinner", "snack"}

    def test_misses_say_why(self, svc):
        assert svc.voice_log("salmon")["speech"] == "There are no open batches to log from."
        self._batch(svc)
        r = svc.voice_log("salmon")
        assert r["ok"] is False and "Butter chicken" in r["speech"]
        assert svc.voice_log("butter chicken", 0)["ok"] is False

    def test_undo_last(self, svc):
        assert svc.voice_undo()["ok"] is False
        self._batch(svc)
        svc.voice_log("butter chicken", 2)
        svc.log_intake(food_id=1002, grams=150)
        assert svc.voice_undo()["speech"] == "Removed 150 grams of Tomatoes, crushed."
        assert svc.voice_undo()["speech"] == "Removed 2 portions of Butter chicken. 6 portions left."

    def test_undo_names_an_earlier_day(self, svc):
        self._batch(svc)
        svc.log_intake("2026-12-18", food_id=1002, grams=100)
        assert svc.voice_undo()["speech"] == "Removed 100 grams of Tomatoes, crushed from December 18."

    def test_fraction_of_batch_and_of_what_is_left(self, svc):
        self._batch(svc)
        # HA's list sends a third as a rounded decimal; 6 x 0.3333 -> 2 portions.
        r = svc.voice_log("butter chicken", fraction=0.3333, of="batch")
        assert r["speech"] == ("Logged a third of the batch of Butter chicken, 2 portions, "
                               "about 540 calories. 4 portions left.")
        r = svc.voice_log("butter chicken", fraction=0.5, of="left")
        assert r["speech"] == ("Logged half of what was left of Butter chicken, 2 portions, "
                               "about 540 calories. 2 portions left.")
        r = svc.voice_log("butter chicken", fraction=1, of="left")
        assert r["speech"] == ("Logged the rest of Butter chicken, 2 portions, "
                               "about 540 calories. None left.")

    def test_bad_fraction_is_refused(self, svc):
        self._batch(svc)
        assert svc.voice_log("butter chicken", fraction=1.5, of="left")["ok"] is False
        assert svc.voice_log("butter chicken", fraction=0.5, of="pot")["ok"] is False

    def test_today(self, svc):
        assert svc.voice_today()["speech"] == "Nothing is logged for today yet."
        self._batch(svc)
        svc.voice_log("butter chicken", 1)
        assert svc.voice_today()["speech"] == ("Today so far: about 270 calories and 45 grams "
                                               "of protein, from 1 entry.")
def test_fdc_placeholder_key_counts_as_unset():
    import nutrition_fdc as fdc

    with pytest.raises(fdc.FdcError) as e:
        fdc.FdcClient(api_key="REPLACE_WITH_FDC_API_KEY")._request("GET", "/food/1")
    assert e.value.status_code == 503


# ---------------------------------------------------------------- Tandoor

import tandoor_client as tc  # noqa: E402


class FakeTandoor(tc.Client):
    """tandoor_client.Client with request() answered from a dict, recording calls."""

    def __init__(self, responses):
        self.url = "http://tandoor"
        self.responses = responses
        self.calls = []

    def request(self, method, path, **kwargs):
        self.calls.append((method, path, kwargs.get("json"), kwargs.get("params")))
        answer = self.responses[(method, path)]
        return answer(kwargs) if callable(answer) else answer


TANDOOR_RECIPE = {
    "id": 14, "name": "Butter Chicken", "servings": 4, "source_url": "https://example.test/bc",
    "keywords": [{"name": "indian"}], "working_time": 20, "waiting_time": 30,
    "steps": [{"instruction": "Brown the chicken.", "ingredients": [
        {"amount": 900, "unit": {"name": "g"}, "food": {"name": "chicken thighs"}, "note": ""},
        {"is_header": True, "note": "Sauce"},
        {"no_amount": True, "amount": 0, "unit": None, "food": {"name": "salt"}, "note": ""},
    ]}],
}


class TestTandoorClient:
    def test_token_required(self):
        with pytest.raises(tc.TandoorError):
            tc.Client("")

    def test_a_page_to_cook_from_keeps_each_steps_ingredients(self):
        r = {**TANDOOR_RECIPE, "image": None, "steps": [
            {"instruction": "Serve.", "order": 2, "ingredients": []},
            *({**x, "order": 1} for x in TANDOOR_RECIPE["steps"]),
            {"instruction": " ", "order": 3, "ingredients": []}]}
        r["steps"][1]["ingredients"][0]["unit"] = {"name": "g", "plural_name": None}
        got = tc.page(FakeTandoor({("GET", "recipe/14/"): r}), 14)
        assert [x["text"] for x in got["steps"]] == ["Brown the chicken.", "Serve."]
        assert [{k: v for k, v in i.items() if k != "id"} for i in got["steps"][0]["ingredients"]] == [
            {"amount": 900.0, "unit": "g", "units": "g", "food": "chicken thighs", "note": None},
            {"header": "Sauce"},
            {"amount": None, "unit": None, "units": None, "food": "salt", "note": None}]
        assert (got["servings"], got["has_picture"], got["working_minutes"]) == (4.0, False, 20)

    def test_find_follows_pages(self):
        t = FakeTandoor({
            ("GET", "recipe/"): {"results": [{"id": 1, "name": "A", "servings": 2}],
                                 "next": "http://tandoor/api/recipe/?page=2"},
            ("GET", "http://tandoor/api/recipe/?page=2"): {"results": [{"id": 2, "name": "B"}],
                                                           "next": None},
        })
        assert tc.find(t, "x") == [{"id": 1, "name": "A", "servings": 2},
                                   {"id": 2, "name": "B", "servings": None}]

    def test_find_favorites_uses_favorite_books_only(self):
        t = FakeTandoor({
            ("GET", "recipe-book/"): [{"id": 1, "name": "Favorites from kitshn"},
                                      {"id": 2, "name": "Holiday"}, {"id": 3, "name": "My favorite soups"}],
            ("GET", "recipe/"): lambda kw: [{"id": 5, "name": "A"}] if kw["params"]["books"] == 1
            else [{"id": 5, "name": "A"}, {"id": 6, "name": "B"}],
        })
        assert [r["id"] for r in tc.find(t, "", favorites=True)] == [5, 6]
        assert [c[3]["books"] for c in t.calls if c[1] == "recipe/"] == [1, 3]

    def test_find_favorites_without_a_book_is_an_error(self):
        t = FakeTandoor({("GET", "recipe-book/"): [{"id": 2, "name": "Holiday"}]})
        with pytest.raises(tc.TandoorError):
            tc.find(t, "", favorites=True)

    def test_get_flattens_ingredients(self):
        r = tc.get(FakeTandoor({("GET", "recipe/14/"): TANDOOR_RECIPE}), 14)
        assert r["ingredients"] == [
            {"ingredient_id": None, "amount": 900, "unit": "g", "food": "chicken thighs", "note": None},
            {"ingredient_id": None, "header": "Sauce"},
            {"ingredient_id": None, "amount": None, "unit": None, "food": "salt", "note": None},
        ]
        assert r["steps"] == ["Brown the chicken."] and r["keywords"] == ["indian"]

    def test_create_refuses_same_name_and_tags_new(self):
        t = FakeTandoor({("GET", "recipe/"): [{"id": 14, "name": "Butter chicken "}],
                         ("POST", "recipe/"): lambda kw: {"id": 99, "name": kw["json"]["name"]}})
        assert tc.create(t, {"name": "butter chicken"})["created"] is False
        out = tc.create(t, {"name": "Egg roll in a bowl", "servings": 4,
                            "ingredients": [{"amount": 1, "unit": "lb", "food": "pork"}, "salt"],
                            "steps": ["Brown.", "Toss."]})
        body = t.calls[-1][2]
        assert out == {"id": 99, "name": "Egg roll in a bowl", "created": True, "unplaced": ["pork", "salt"]}
        assert {"name": "added by claude"} in body["keywords"]
        assert len(body["steps"][0]["ingredients"]) == 2 and body["steps"][1]["ingredients"] == []
        assert body["steps"][0]["ingredients"][1]["no_amount"] is True

    def test_import_url_reuses_duplicate(self):
        t = FakeTandoor({("POST", "recipe-from-source/"):
                         {"duplicates": [{"id": 14, "name": "Butter Chicken"}]}})
        assert tc.import_url(t, "https://example.test/bc") == \
            {"id": 14, "name": "Butter Chicken", "created": False}

    def test_import_url_sets_the_image(self):
        # POST recipe/ ignores image_url; Tandoor's own import page sets the
        # picture with a second call, so import_url must too.
        draft = {"name": "Fried rice", "image_url": "https://example.test/fr.jpg",
                 "steps": [{"ingredients": [{"food": {"name": "rice"}}]}], "keywords": []}
        t = FakeTandoor({("POST", "recipe-from-source/"): {"recipe": draft, "images": []},
                         ("POST", "recipe/"): {"id": 42, "name": "Fried rice"},
                         ("PUT", "recipe/42/image/"): {"image": None},
                         ("GET", "recipe/42/"): {"id": 42, "image": "/media/fr.jpg"}})
        assert tc.import_url(t, "https://example.test/fr") == \
            {"id": 42, "name": "Fried rice", "created": True, "image": True}
        assert ("PUT", "recipe/42/image/", None, None) in t.calls

    def test_import_url_backfills_a_duplicate_without_an_image(self):
        found = {"recipe": {"image_url": ""}, "images": ["https://example.test/a.jpg"],
                 "duplicates": [{"id": 14, "name": "Butter Chicken"}]}
        t = FakeTandoor({("POST", "recipe-from-source/"): found,
                         ("GET", "recipe/14/"): lambda kw: {"id": 14, "image": t.image},
                         ("PUT", "recipe/14/image/"): lambda kw: setattr(t, "image", "/m/a.jpg")})
        t.image = None
        out = tc.import_url(t, "https://example.test/bc")
        assert out == {"id": 14, "name": "Butter Chicken", "created": False, "image": True}
        # Already has one: no second download.
        tc.import_url(t, "https://example.test/bc")
        assert [c[:2] for c in t.calls].count(("PUT", "recipe/14/image/")) == 1


class TestTandoorService:
    def test_not_set_up(self, svc):
        with pytest.raises(RuntimeError, match="TANDOOR_API_TOKEN"):
            svc.tandoor_find("chicken")

    def test_find_get_and_link(self, svc):
        t = FakeTandoor({("GET", "recipe/"): [{"id": 14, "name": "Butter Chicken", "servings": 4}],
                         ("GET", "recipe/14/"): TANDOOR_RECIPE,
                         ("POST", "recipe-from-source/"): {"recipe_id": 15},
                         # Nutrients are covered in TestTandoorNutrients.
                         ("GET", "recipe/15/"): {"id": 15}, ("GET", "property-type/"): [],
                         ("POST", "property-type/"): lambda kw: {"id": 1, **kw["json"]},
                         ("PATCH", "recipe/14/"): {}, ("PATCH", "recipe/15/"): {}})
        svc.tandoor = lambda: t
        assert svc.tandoor_find("butter")[0]["nutrition_recipe_ids"] == []
        r = svc.add_recipe("Butter chicken", 4, [{"food_id": 1001, "grams": 900}], tandoor_id=14)
        assert r["tandoor_id"] == 14
        assert svc.tandoor_get(14)["nutrition_recipe_ids"] == [r["recipe_id"]]
        other = svc.add_recipe("Pot roast", 6, [{"food_id": 1001, "grams": 500}])
        out = svc.tandoor_import_url("https://example.test/pr", link_recipe_id=other["recipe_id"])
        assert out["linked_recipe_id"] == other["recipe_id"]
        assert svc.store.recipes[other["recipe_id"]]["tandoor_id"] == 15
        with pytest.raises(LookupError):
            svc.link_tandoor(999, 14)
        with pytest.raises(ValueError):
            svc.tandoor_add({"servings": 2})


# ------------------------------------- Tandoor meal plan, pantry, nutrients

import tandoor_plan as tp  # noqa: E402

TODAY = date(2026, 3, 2)


class TandoorServer(tc.Client):
    """The parts of Tandoor 2.7.9 these tools use, in memory. It copies the
    behavior that bites, read from Tandoor's source: an unknown recipe id is
    dropped without an error, an inventory entry needs a unit, a location
    needs a household, entries at 0 are hidden, an update of a meal plan
    needs servings, and decimals come back as strings."""

    def __init__(self, household=True):
        self.url = "http://tandoor"
        self.writes = []
        self.recipes = {14: {"id": 14, "name": "Lentil soup", "servings": 4, "properties": []},
                        15: {"id": 15, "name": "Fish tacos", "servings": 2, "properties": []}}
        self.meal_types = [{"id": 1, "name": "Lunch", "order": 1, "time": None},
                           {"id": 2, "name": "Dinner", "order": 2, "time": "18:30:00"}]
        self.plan, self.entries, self.locations = {}, {}, {}
        self.types = [{"id": 3, "name": "Kohlenhydrate", "unit": "g", "order": 3,
                       "open_data_slug": "property-carbohydrates", "fdc_id": None},
                      {"id": 4, "name": "Calories", "unit": "kcal", "order": 0,
                       "open_data_slug": None, "fdc_id": None},
                      {"id": 5, "name": "Price", "unit": "$", "order": 9,
                       "open_data_slug": None, "fdc_id": None}]
        self.households = [{"id": 7, "name": "Home"}] if household else []
        self.space = {"id": 9, "active": True, "household": self.households[0] if household else None}
        self.next_id = 100

    def _id(self):
        self.next_id += 1
        return self.next_id

    def request(self, method, path, **kwargs):
        body, params = kwargs.get("json"), kwargs.get("params") or {}
        if method != "GET":
            self.writes.append((method, path, body))
        kind, _, rest = path.strip("/").partition("/")
        if kind == "user-space":
            if method == "PUT":
                self.space["household"] = next(h for h in self.households if h["id"] == body["household"])
                return {}
            return [self.space]
        table = {"recipe": self.recipes, "meal-plan": self.plan, "inventory-entry": self.entries,
                 "inventory-location": self.locations}.get(kind)
        if rest:
            assert table is not None
            if int(rest) not in table:
                raise tc.TandoorError(f"Tandoor {method} {path} returned 404: Not found", 404)
            if method == "DELETE":
                del table[int(rest)]
                return None
            if method == "PATCH":
                if kind == "meal-plan" and "servings" not in body:
                    raise tc.TandoorError("Tandoor returned 500: KeyError servings", 500)
                table[int(rest)].update(self._nested(kind, body))
            return dict(table[int(rest)])
        if method == "GET":
            if kind == "meal-plan":
                return [dict(e) for e in self.plan.values()
                        if params["from_date"] <= e["to_date"][:10] <= params["to_date"]]
            if kind == "inventory-entry":
                return [dict(e) for e in self.entries.values()
                        if e["inventory_location"]["id"] == params["inventory_location_id"]
                        and ("empty" in params or float(e["amount"]) > 0)]
            return {"meal-type": self.meal_types, "property-type": self.types,
                    "household": self.households, "inventory-location": list(self.locations.values())}[kind]
        row = {"id": self._id(), **self._nested(kind, body)}
        if kind in ("household", "property-type"):
            {"household": self.households, "property-type": self.types}[kind].append(row)
        else:
            assert table is not None
            table[row["id"]] = row
        return dict(row)

    def _nested(self, kind, body):
        row = dict(body)
        if kind == "meal-plan":
            if "recipe" in row:
                row["recipe"] = self.recipes.get(row["recipe"])
            if "meal_type" in row:
                row["meal_type"] = next(t for t in self.meal_types if t["id"] == row["meal_type"])
            for key in ("from_date", "to_date"):
                if key in row:
                    row[key] += "-05:00"
            row["servings"] = str(row["servings"])
        if kind == "inventory-location":
            assert row["household_id"], "Tandoor answers 500 without a household"
        if kind == "inventory-entry":
            if "inventory_location" in row:
                row["inventory_location"] = self.locations[row["inventory_location"]]
            if "amount" in row:
                row["amount"] = f"{row['amount']:.16f}"
        if kind == "recipe":
            row["properties"] = [{**p, "id": p.get("id") or self._id(),
                                  "property_amount": str(p["property_amount"])} for p in row["properties"]]
        return row


@pytest.fixture
def server():
    return TandoorServer()


SOUP = {"date": "2026-03-03", "meal": "dinner", "tandoor_id": 14}


class TestMealPlan:
    def test_a_week_and_the_same_call_again(self, server):
        week = [SOUP, {"date": "2026-03-04", "meal": "Lunch", "title": "Leftover soup", "servings": 2}]
        assert [m["result"] for m in tp.plan_meals(server, week)] == ["added", "added"]
        writes = len(server.writes)
        assert [m["result"] for m in tp.plan_meals(server, week)] == ["unchanged", "unchanged"]
        assert len(server.writes) == writes
        meals = tp.list_meals(server, date(2026, 3, 2), date(2026, 3, 8))
        assert [(m["date"], m["time"], m["meal"], m["name"], m["tandoor_id"], m["servings"]) for m in meals] == [
            ("2026-03-03", "18:30", "Dinner", "Lentil soup", 14, 1.0),
            ("2026-03-04", "12:00", "Lunch", "Leftover soup", None, 2.0)]

    def test_replanning_updates_servings_and_note_only_when_given(self, server):
        tp.plan_meals(server, [{**SOUP, "servings": 2, "note": "thaw first"}])
        assert tp.plan_meals(server, [SOUP])[0]["result"] == "unchanged"
        again = tp.plan_meals(server, [{**SOUP, "servings": 3, "note": ""}])[0]
        assert (again["result"], again["servings"], again["note"]) == ("updated", 3.0, None)
        assert len(server.plan) == 1

    @pytest.mark.parametrize("bad, error", [
        ({"tandoor_id": 99}, LookupError), ({"meal": "Brunch"}, ValueError), ({"date": "Tuesday"}, ValueError),
        ({"date": None}, ValueError), ({"tandoor_id": None}, ValueError), ({"servings": -1}, ValueError),
        ({"title": "x" * 65}, ValueError)])
    def test_one_bad_meal_writes_nothing(self, server, bad, error):
        with pytest.raises(error):
            tp.plan_meals(server, [SOUP, {**SOUP, "date": "2026-03-05", **bad}])
        assert server.writes == []

    def test_move_keeps_the_time_unless_the_meal_changes(self, server):
        plan_id = tp.plan_meals(server, [SOUP])[0]["plan_id"]
        server.plan[plan_id].update(from_date="2026-03-03T19:15:00-05:00", to_date="2026-03-04T19:15:00-05:00")
        moved = tp.change_meal(server, plan_id, day="2026-03-06")
        assert (moved["date"], moved["time"], moved["until"]) == ("2026-03-06", "19:15", "2026-03-07")
        lunch = tp.change_meal(server, plan_id, meal="Lunch")
        assert (lunch["date"], lunch["time"], lunch["meal"]) == ("2026-03-06", "12:00", "Lunch")

    def test_swap_the_dish(self, server):
        plan_id = tp.plan_meals(server, [{**SOUP, "title": "Soup night"}])[0]["plan_id"]
        assert tp.change_meal(server, plan_id, tandoor_id=15)["name"] == "Fish tacos"
        eating_out = tp.change_meal(server, plan_id, title="Eating out")
        assert (eating_out["name"], eating_out["tandoor_id"]) == ("Eating out", None)
        with pytest.raises(LookupError):
            tp.change_meal(server, plan_id, tandoor_id=99)
        with pytest.raises(ValueError):
            tp.change_meal(server, plan_id)

    def test_remove_twice(self, server):
        plan_id = tp.plan_meals(server, [SOUP])[0]["plan_id"]
        assert tp.remove_meal(server, plan_id)["removed"] is True
        assert tp.remove_meal(server, plan_id)["removed"] is False


RICE = {"food": "rice", "amount": 2, "unit": "lb", "location": "Pantry", "use_by": "2026-09-01"}


class TestPantry:
    def test_stock_twice_is_one_entry(self, server):
        assert tp.stock_pantry(server, [RICE], TODAY)[0]["result"] == "added"
        assert tp.stock_pantry(server, [{**RICE, "food": "Rice"}], TODAY)[0]["result"] == "unchanged"
        more = tp.stock_pantry(server, [{**RICE, "amount": 5}], TODAY)[0]
        assert (more["result"], more["amount"], len(server.entries)) == ("updated", 5.0, 1)

    def test_other_date_is_its_own_entry_and_is_pointed_out(self, server):
        tp.stock_pantry(server, [RICE], TODAY)
        new = tp.stock_pantry(server, [{**RICE, "use_by": "2026-12-01"}], TODAY)[0]
        assert new["result"] == "added"
        assert [i["use_by"] for i in new["also_in_stock"]] == ["2026-09-01"]

    def test_unit_defaults_because_tandoor_needs_one(self, server):
        item = tp.stock_pantry(server, [{"food": "eggs", "amount": 6, "location": "Fridge"}], TODAY)[0]
        assert (item["unit"], item["use_by"], item["days_left"]) == ("piece", None, None)

    def test_new_freezer_is_marked_as_one(self, server):
        tp.stock_pantry(server, [{**RICE, "location": "Chest freezer"}, RICE], TODAY)
        assert {loc["name"]: loc["is_freezer"] for loc in server.locations.values()} == \
            {"Chest freezer": True, "Pantry": False}

    def test_first_location_sets_up_the_household_tandoor_needs(self):
        server = TandoorServer(household=False)
        tp.stock_pantry(server, [RICE], TODAY)
        assert server.space["household"]["name"] == "Home"
        tp.stock_pantry(server, [{**RICE, "location": "Fridge"}], TODAY)
        assert len(server.households) == 1

    def test_use_up_and_restock(self, server):
        entry_id = tp.stock_pantry(server, [RICE], TODAY)[0]["entry_id"]
        for expected in ("updated", "unchanged"):
            assert tp.update_pantry(server, [{"entry_id": entry_id, "amount": 0}], TODAY)[0]["result"] == expected
        assert tp.list_pantry(server, TODAY)["items"] == []
        assert len(tp.list_pantry(server, TODAY, include_used_up=True)["items"]) == 1
        again = tp.stock_pantry(server, [RICE], TODAY)[0]
        assert (again["result"], len(tp.list_pantry(server, TODAY)["items"])) == ("added", 1)

    def test_move_and_clear_the_date(self, server):
        entry_id = tp.stock_pantry(server, [RICE], TODAY)[0]["entry_id"]
        out = tp.update_pantry(server, [{"entry_id": entry_id, "location": "Freezer", "use_by": ""}], TODAY)[0]
        assert (out["location"], out["use_by"], out["amount"]) == ("Freezer", None, 2.0)

    def test_list_filters_and_order(self, server):
        tp.stock_pantry(server, [RICE, {"food": "salt", "amount": 1, "location": "Pantry"},
                                 {"food": "spinach", "amount": 1, "unit": "bag", "location": "Fridge",
                                  "use_by": "2026-03-01"}], TODAY)
        listed = tp.list_pantry(server, TODAY)
        assert [(i["food"], i["days_left"]) for i in listed["items"]] == \
            [("spinach", -1), ("rice", 183), ("salt", None)]
        assert listed["locations"] == ["Pantry", "Fridge"]
        assert [i["food"] for i in tp.list_pantry(server, TODAY, use_by_days=3)["items"]] == ["spinach"]
        assert [i["food"] for i in tp.list_pantry(server, TODAY, "RI", "pantry")["items"]] == ["rice"]

    @pytest.mark.parametrize("bad", [
        {"amount": None}, {"amount": -1}, {"amount": 0}, {"amount": "some"}, {"location": ""}, {"food": " "},
        {"use_by": "soon"}, {"note": "x" * 257}, {}])  # {}: the same item twice in one call
    def test_one_bad_item_writes_nothing(self, server, bad):
        with pytest.raises(ValueError):
            tp.stock_pantry(server, [RICE, {**RICE, **bad}], TODAY)
        assert server.writes == []

    def test_update_checks_every_entry_first(self, server):
        entry_id = tp.stock_pantry(server, [RICE], TODAY)[0]["entry_id"]
        writes = len(server.writes)
        for bad in ({"entry_id": 999, "amount": 1}, {"entry_id": entry_id}, {"amount": 1}):
            with pytest.raises((LookupError, ValueError)):
                tp.update_pantry(server, [{"entry_id": entry_id, "amount": 1}, bad], TODAY)
        assert len(server.writes) == writes


class TestTandoorNutrients:
    INGREDIENTS = [{"food_id": 1001, "grams": 400}, {"food_id": 1002, "grams": 400}]

    def _amounts(self, server, recipe_id=14):
        return {p["property_type"]["name"]: float(p["property_amount"])
                for p in server.recipes[recipe_id]["properties"]}

    def test_a_linked_recipe_gets_every_known_nutrient_per_serving(self, svc, server):
        svc.tandoor = lambda: server
        out = svc.add_recipe("Soup", 4, self.INGREDIENTS, tandoor_id=14)["tandoor_nutrients"]
        # 400 g each of CHICKEN (120 kcal) and TOMATO (32 kcal) in 4 servings
        assert self._amounts(server) == {"Calories": 152.0, "Proteins": 20.0, "Selenium": 22.0,
                                         "Copper": 0.07, "Vitamin C": 9.0, "Added sugar": 0.0}
        assert out["nutrients"] == out["changed"] == 6
        assert out["incomplete_data"] == ["protein_g", "selenium_ug", "copper_mg", "vit_c_mg"]
        assert tc.get(server, 14)["nutrients_per_serving"][0]["name"] == "Calories"

    def test_repeat_writes_nothing_and_other_properties_stay(self, svc, server):
        svc.tandoor = lambda: server
        server.recipes[14]["properties"] = [
            {"id": 50, "property_type": server.types[2], "property_amount": "3.5"},   # Price
            {"id": 51, "property_type": server.types[1], "property_amount": "900"}]   # the website's Calories
        recipe_id = svc.add_recipe("Soup", 4, self.INGREDIENTS, tandoor_id=14)["recipe_id"]
        amounts = self._amounts(server)
        assert (amounts["Price"], amounts["Calories"], len(amounts)) == (3.5, 152.0, 7)
        assert {p["id"] for p in server.recipes[14]["properties"]} >= {50, 51}
        writes = len(server.writes)
        assert svc.tandoor_sync_nutrients(recipe_id)[0]["changed"] == 0
        assert len(server.writes) == writes

    def test_types_are_reused_by_slug_and_units_converted(self, server):
        from tandoor_nutrients import write_nutrients
        server.types += [{"id": 60, "name": "Salz", "unit": "g", "order": 1, "fdc_id": 1093},
                         {"id": 61, "name": "Vitamin D", "unit": "IU", "order": 1, "fdc_id": None}]
        out = write_nutrients(server, 14, {"carbs_g": 10, "sodium_mg": 500, "vit_d_ug": 5})
        assert self._amounts(server) == {"Kohlenhydrate": 10.0, "Salz": 0.5}
        assert out["skipped"] == ["Vitamin D (Tandoor has it in IU)"]
        assert not [w for w in server.writes if w[1] == "property-type/"]

    def test_tandoor_trouble_does_not_lose_the_recipe(self, svc, server):
        svc.tandoor = lambda: server
        out = svc.add_recipe("Soup", 4, self.INGREDIENTS, tandoor_id=99)
        assert "404" in out["tandoor_nutrients"]["error"] and out["recipe_id"] in svc.store.recipes
        svc.tandoor = None
        assert "TANDOOR_API_TOKEN" in svc.link_tandoor(out["recipe_id"], 14)["tandoor_nutrients"]["error"]
        with pytest.raises(RuntimeError):
            svc.tandoor_sync_nutrients()

    def test_sync_all_uses_the_newest_recipe_of_each(self, svc, server):
        svc.add_recipe("Old soup", 1, self.INGREDIENTS, tandoor_id=14)
        new = svc.add_recipe("New soup", 4, self.INGREDIENTS, tandoor_id=14)["recipe_id"]
        svc.add_recipe("Not linked", 4, self.INGREDIENTS)
        svc.tandoor = lambda: server
        assert [r["recipe_id"] for r in svc.tandoor_sync_nutrients()] == [new]
        assert self._amounts(server)["Calories"] == 152.0

    def test_an_older_version_never_overwrites_the_newest(self, svc, server):
        svc.tandoor = lambda: server
        old = svc.add_recipe("Old soup", 1, self.INGREDIENTS, tandoor_id=14)["recipe_id"]
        new = svc.add_recipe("New soup", 4, self.INGREDIENTS, tandoor_id=14)["recipe_id"]
        writes = len(server.writes)
        for out in (svc.set_recipe_cooking(old, [{"food_id": 1001, "retention_code": None}]),
                    svc.link_tandoor(old, 14)):
            assert f"recipe {new}" in out["tandoor_nutrients"]["not_written"]
        assert "not_written" in svc.tandoor_sync_nutrients(old)[0]
        assert len(server.writes) == writes and self._amounts(server)["Calories"] == 152.0

    def test_a_nutrient_the_new_version_lacks_is_cleared(self, svc, server):
        svc.tandoor = lambda: server
        server.recipes[14]["properties"] = [
            {"id": 50, "property_type": server.types[2], "property_amount": "3.5"}]  # Price
        svc.add_recipe("Soup", 4, self.INGREDIENTS, tandoor_id=14)
        assert "Vitamin C" in self._amounts(server)
        chicken = [self.INGREDIENTS[0]]
        out = svc.add_recipe("Soup v2", 4, chicken, tandoor_id=14)
        amounts = self._amounts(server)
        assert "Vitamin C" not in amounts and amounts["Price"] == 3.5
        assert "Vitamin C" in out["tandoor_nutrients"]["cleared"]
        writes = len(server.writes)
        assert "cleared" not in svc.tandoor_sync_nutrients(out["recipe_id"])[0]
        assert len(server.writes) == writes

    def test_recipes_without_nutrients_can_be_found(self, svc):
        t = FakeTandoor({("GET", "recipe/"): [{"id": 14, "name": "A"}, {"id": 15, "name": "B"}]})
        svc.store.add_recipe("A", 1, None, None, [], tandoor_id=14)
        svc.tandoor = lambda: t
        assert [r["id"] for r in svc.tandoor_find("", missing_nutrients=True)] == [15]
        t.responses[("POST", "recipe-from-source/")] = {"recipe_id": 16}
        assert "add_recipe" in svc.tandoor_import_url("https://example.test/new")["next_step"]


class TestPlanService:
    def test_days_and_routes(self, svc, server):
        svc.tandoor = lambda: server
        svc.plan_meals([SOUP])
        plan = svc.meal_plan("2026-03-01", 3)
        assert (plan["start"], plan["end"], len(plan["meals"])) == ("2026-03-01", "2026-03-03", 1)
        assert svc.meal_plan("2026-03-01", 2)["meals"] == []
        with pytest.raises(ValueError):
            svc.meal_plan(days=0)
        svc.stock_pantry([RICE])
        assert svc.pantry()["items"][0]["food"] == "rice"


def test_the_usda_key_is_never_in_the_address(monkeypatch):
    import nutrition_fdc as fdc

    asked = []

    class Got:
        status_code = 200

        def json(self):
            return {"foods": []}
    monkeypatch.setattr(fdc.requests, "request", lambda *a, **k: asked.append((a, k)) or Got())
    fdc.FdcClient(api_key="made-up-key").search("egg")
    (method, url), given = asked[0]
    assert "made-up-key" not in url and "params" not in given and given["headers"] == {"X-Api-Key": "made-up-key"}
