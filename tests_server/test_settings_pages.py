"""Settings in a browser: who gets in, that only their own forms count, and what each page sends."""
import re
import time

import pytest

import accounts as accounts_mod
import alerts
import kept
import wearables
from health_app_core import Upstream
from test_login import NAME, PASSWORD, api, app, ready, sign_in  # noqa: F401  (fixtures)

class Food:
    """The food service's settings and connections, remembering what it is sent."""

    def __init__(self):
        self.sent, self.refuse = [], ""
        self.settings = {"units": "us", "sex": None, "birth_year": 1990, "height_in": 70.5, "status": None, "diet": {"gluten": "strict"},
                         "diet_rules": [{"key": "gluten", "name": "Gluten-free"}, {"key": "egg", "name": "No eggs"}], "traces_ok": False,
                         "low_sodium": True, "never_eat": ["<b>okra</b>"], "pages_off": ["quests"]}
        self.kroger = {"id": "kroger", "name": "Kroger", "what": "Prices", "set": False, "from_app": True, "next": "Now choose your store.", "fields": [
            {"key": "client_id", "label": "Client ID", "set": True, "value": None}, {"key": "location_id", "label": "Store number", "set": False, "value": None}]}

    def __call__(self, method, path, params, body):
        if method != "GET":
            if self.refuse:
                raise Upstream(400, self.refuse)
            self.sent.append((method, path, body))
        if path.endswith("/stores"):
            return {"stores": [{"id": "01234567", "name": "Kroger", "address": "1 Main St"}]}
        if path == "/api/diet-lists":
            return {"lists": [{"key": "fodmap", "name": "Low FODMAP", "about": ["A <b>list</b>."], "foods": [
                {"key": "fodmap.garlic", "name": "Garlic", "start": "strict"}, {"key": "fodmap.okra", "name": "Okra", "start": "prefer"},
                {"key": "fodmap.almond", "name": "Almonds", "start": "off"}]}]}
        if path.endswith("/test"):
            return {"ok": False, "said": "Kroger refused that."}
        return {"connections": [self.kroger], "can_save": True} if path == "/api/connections" else self.settings


@pytest.fixture
def food(api, monkeypatch):  # noqa: F811
    fake = Food()
    monkeypatch.setattr(api.pages, "food", fake)
    monkeypatch.delenv("STAT_CHECK_DEMO", raising=False)
    return fake


@pytest.fixture
def browser(ready, food):  # noqa: F811
    r = ready.post("/settings/sign-in", data={"name": NAME, "password": PASSWORD})
    assert r.status_code == 303
    return ready


def mark(browser, page="/settings"):
    return re.search(r"name=mark value=(\w+)", browser.get(page).text)[1]


def post(browser, page, **data):
    return browser.post(page, data={"mark": mark(browser), **data})


class TestWhoGetsIn:
    def test_every_page_asks_a_stranger_to_sign_in(self, ready, api, food):  # noqa: F811
        for path in api.pages.PATHS - {"/settings/sign-in", "/settings/sign-out", "/settings/keys/stores", "/settings/demo", "/settings/data/restore"}:
            r = ready.get(path)
            assert r.status_code == 401 and "Password" in r.text and "okra" not in r.text, path
        for path in api.pages.PATHS - {"/settings/sign-in", "/settings/sign-out", "/settings", "/settings/start", "/settings/done"}:
            assert ready.post(path, data={"do": "start", "mark": "x"}).status_code == 401, path
        assert food.sent == []

    def test_before_there_is_an_account_it_leads_to_setup(self, app, food):  # noqa: F811
        assert app.get("/settings").headers["location"] == "/setup"

    def test_wrong_passwords_are_counted_with_the_apps(self, ready, food):  # noqa: F811
        tries = [ready.post("/settings/sign-in", data={"name": NAME, "password": "nope"}).status_code for _ in range(7)]
        assert tries == [403] * 6 + [429]
        assert ready.post("/settings/sign-in", data={"name": NAME, "password": PASSWORD}).status_code == 429

    def test_the_second_step_is_asked_for_and_works_once(self, ready, api, food):  # noqa: F811
        secret, account = accounts_mod.new_secret(), api.accounts.check_password(NAME, PASSWORD)
        if (left := 30 - time.time() % 30) < 8:  # a code mustn't run out halfway through
            time.sleep(left)
        step = int(time.time() // 30)
        assert api.accounts.turn_on_second(account, secret, accounts_mod.code_at(secret, step - 1))

        def enter(code):
            return ready.post("/settings/sign-in", data={"name": NAME, "password": PASSWORD, "code": code})
        assert "authenticator" in enter("").text and enter("").status_code == 403 and enter("000000").status_code == 403
        good = accounts_mod.code_at(secret, step)
        assert enter(good).status_code == 303 and enter(good).status_code == 403

    def test_the_cookie_is_kept_from_scripts_and_other_sites(self, ready, food):  # noqa: F811
        def cookie(**headers):
            return ready.post("/settings/sign-in", data={"name": NAME, "password": PASSWORD}, headers=headers).headers["set-cookie"].lower()
        plain = cookie()
        assert "httponly" in plain and "samesite=strict" in plain and "path=/settings" in plain and "secure" not in plain
        assert "secure" in cookie(**{"x-forwarded-proto": "https"})

    def test_it_ends_after_an_hour_and_can_be_ended_sooner(self, browser, api):  # noqa: F811
        with api.accounts._connect() as conn:
            row = conn.execute("SELECT refresh_until - now() < interval '61 minutes' AS short FROM sign_ins").fetchone()
        assert row["short"]
        assert post(browser, "/settings/sign-out").status_code == 303
        with api.accounts._connect() as conn:
            assert conn.execute("SELECT count(*) AS n FROM sign_ins").fetchone()["n"] == 0
        assert browser.get("/settings").status_code == 401

    def test_the_apps_own_addresses_dont_take_the_cookie(self, browser):
        browser.cookies.set("stat_check_settings", browser.cookies["stat_check_settings"], path="/")
        assert browser.get("/app/api/settings").status_code == 401


class TestForms:
    def test_a_form_from_somewhere_else_changes_nothing(self, browser, food):
        for path in ("about", "diet", "pages", "keys", "server", "devices", "demo", "keys/stores"):
            for wrong in ({}, {"mark": "0" * 64}, {"mark": "é"}):
                assert browser.post(f"/settings/{path}", data={"do": "start", **wrong}).status_code == 403
        assert food.sent == []

    def test_about_you(self, browser, food):
        page = browser.get("/settings/about").text
        assert 'value="5"' in page and 'value="10.5"' in page
        r = post(browser, "/settings/about", units="metric", was="us", feet="5", inches="6", birth_year="1985", sex="female", status="")
        assert r.headers["location"] == "/settings?saved=yes"
        assert food.sent == [("PUT", "/api/settings", {"units": "metric", "sex": "female", "status": None, "birth_year": 1985, "height_in": 66.0})]

    def test_metric_height_and_nothing_said(self, browser, food):
        food.settings["units"] = "metric"
        assert 'value="179"' in browser.get("/settings/about").text
        post(browser, "/settings/about", units="metric", was="metric", height="170")
        post(browser, "/settings/about", units="metric", was="metric", height="")
        assert [s[2]["height_in"] for s in food.sent] == [66.9, None]

    def test_what_isnt_a_number_is_refused(self, browser, food):
        for bad in ("tall", "nan", "inf", "1e99"):
            assert post(browser, "/settings/about", was="us", feet=bad).status_code == 422
        assert food.sent == []

    def test_the_diet_is_sent_whole(self, browser, food):
        page = browser.get("/settings/diet").text
        assert "&lt;b&gt;okra" in page and "<b>okra" not in page
        assert '<option value="strict" selected>' in page
        post(browser, "/settings/diet", diet_gluten="off", diet_egg="strict", low_sodium="yes", never_eat="okra\r\n\r\n liver ")
        assert food.sent[0][2] == {"diet": {"egg": "strict"}, "traces_ok": False, "low_sodium": True, "never_eat": ["okra", "liver"]}

    def test_a_long_list_starts_with_its_usual_choices_and_keeps_theirs(self, browser, food):
        assert "<b>list" not in browser.get("/settings/diet").text
        post(browser, "/settings/diet", diet_gluten="strict", start_fodmap="yes", **{"diet_fodmap.garlic": "prefer", "diet_fodmap.okra": "off"})
        assert food.sent[0][2]["diet"] == {"gluten": "strict", "fodmap.garlic": "prefer", "fodmap.okra": "prefer"}

    def test_saving_the_page_again_keeps_a_long_list(self, browser, food):
        food.settings["diet"] = {"gluten": "strict", "fodmap.garlic": "strict"}
        page = browser.get("/settings/diet").text
        assert "Low FODMAP (on)" in page and "start_fodmap" not in page
        form = {n: v for n, v in re.findall(r"<select[^>]*name=[\"']?(diet_[^\"' >]+)[\"']?.*?<option value=\"(\w+)\" selected>", page, re.S)}
        post(browser, "/settings/diet", **form)
        assert food.sent[0][2]["diet"] == food.settings["diet"]

    def test_pages(self, browser, food):
        post(browser, "/settings/pages", food="yes", water="yes")
        assert food.sent[0][2] == {"pages_off": ["quests", "supplements", "weight", "weigh_in", "pressure", "strap", "illness", "butler"]}

    def test_keys_are_sent_on_and_never_shown(self, browser, food):
        r = post(browser, "/settings/keys", service="kroger", do="save", kroger_client_id="abc", other_thing="x")
        assert food.sent == [("PUT", "/api/connections/kroger", {"fields": {"client_id": "abc"}})] and "abc" not in r.text + str(r.headers)
        food.refuse = "Kroger refused those. Nothing was changed."
        r = post(browser, "/settings/keys", service="kroger", do="save", kroger_client_id="secret-thing")
        assert r.status_code == 422 and "Kroger refused those" in r.text and "secret-thing" not in r.text

    def test_a_connection_can_be_tested_removed_and_given_a_store(self, browser, food):
        assert "Kroger refused that." in post(browser, "/settings/keys", service="kroger", do="test").text
        post(browser, "/settings/keys", service="kroger", do="clear")
        assert food.sent[-1][:2] == ("DELETE", "/api/connections/kroger")
        assert post(browser, "/settings/keys", service="../settings", do="clear").status_code == 422
        assert "1 Main St" in post(browser, "/settings/keys/stores", zip="12345").text
        assert post(browser, "/settings/keys/stores", zip="1234").status_code == 422

    def test_setup_goes_through_the_pages_in_order(self, browser):
        at, seen = "/settings/about?first=yes", []
        while at.startswith("/settings/") and "done" not in at:
            seen.append(at.split("?")[0].rsplit("/", 1)[-1])
            page = browser.get(at).text
            assert "name=first value=yes" in page
            at = re.search(r"<a href='(/settings/[^']+)'>(?:Skip|Next)", page)[1]
        assert seen == ["about", "diet", "pages", "keys", "server"] and browser.get(at).status_code == 200


    def test_a_refused_page_is_still_part_of_setup(self, browser, food):
        food.refuse = "No."
        r = post(browser, "/settings/keys", service="kroger", do="save", kroger_client_id="x", first="yes")
        assert r.status_code == 422 and "name=first value=yes" in r.text and "/settings/server?first=yes" in r.text


class TestThisServer:
    @pytest.fixture
    def restarted(self, monkeypatch, tmp_path):
        times = []
        monkeypatch.setenv("STAT_CHECK_DATA", str(tmp_path))
        monkeypatch.setattr(kept, "restart", lambda: times.append(1))
        monkeypatch.setenv("HEALTH_METRICS_TZ", "UTC")
        monkeypatch.setenv("DATABASE_BACKEND", "postgres")
        return times

    def test_the_time_zone(self, browser, restarted, monkeypatch):
        assert post(browser, "/settings/server", zone="Mars/Base").status_code == 422
        assert post(browser, "/settings/server", zone="UTC").status_code == 303 and restarted == []
        assert "Starting again" in post(browser, "/settings/server", zone="Europe/Berlin").text
        assert kept.read() == {"timezone": "Europe/Berlin"} and restarted == [1]
        monkeypatch.setenv("STAT_CHECK_TZ_FIXED", "yes")
        assert "can't be changed here" in browser.get("/settings/server").text
        assert post(browser, "/settings/server", zone="Asia/Tokyo").status_code == 422

    def test_made_up_data_on_and_off(self, browser, restarted, monkeypatch):
        assert "made-up data" in browser.get("/settings/start").text
        post(browser, "/settings/demo", do="start")
        assert kept.read()["demo"] is True
        monkeypatch.setenv("STAT_CHECK_DEMO", "yes")
        assert "This is made-up data" in browser.get("/settings").text
        post(browser, "/settings/demo", do="stop")
        assert kept.read()["demo"] is False and restarted == [1, 1]
        monkeypatch.setenv("DATABASE_BACKEND", "influxdb")
        monkeypatch.delenv("STAT_CHECK_DEMO")
        assert "made-up" not in browser.get("/settings/start").text.lower()

    def test_a_lost_phone_can_be_signed_out(self, browser, api):  # noqa: F811
        sign_in(browser)
        page = browser.get("/settings/devices").text
        assert "Sam&#x27;s phone" in page and "(this one)" in page
        phone = next(d["id"] for d in api.accounts.devices(1) + api.accounts.devices(api.accounts.check_password(NAME, PASSWORD)) if "phone" in d["device"])
        post(browser, "/settings/devices", id=str(phone))
        assert "phone" not in browser.get("/settings/devices").text.replace("Lost a phone", "")
        assert post(browser, "/settings/devices", id="nope").status_code == 303


class TestAlerts:
    @pytest.fixture
    def phone(self, monkeypatch, tmp_path):
        monkeypatch.setenv("STAT_CHECK_DATA", str(tmp_path))
        sent = []
        monkeypatch.setattr(alerts, "send", lambda to, title, message: sent.append((to, message)))
        return sent

    def test_a_test_goes_out_before_anything_is_kept(self, browser, phone):
        r = post(browser, "/settings/alerts", how="webhook", to="http://192.0.2.4:8123/api/webhook/secret-part", strap="yes")
        assert r.status_code == 303 and "A test was sent" in browser.get(r.headers["location"]).text
        assert "test" in phone[0][1] and kept.read()["alerts"]["kinds"] == ["strap"]
        assert "secret-part" not in browser.get("/settings/alerts").text  # whoever has it can send too
        assert post(browser, "/settings/alerts", how="webhook", to="", restarts="yes").status_code == 303  # empty keeps it
        assert kept.read()["alerts"] == {"how": "webhook", "kinds": ["restarts"], "to": "http://192.0.2.4:8123/api/webhook/secret-part"}
        post(browser, "/settings/alerts", do="off")
        assert kept.read()["alerts"] is None

    def test_an_address_that_doesnt_work_changes_nothing(self, browser, phone, monkeypatch):
        for given, why in (("", "Fill in"), ("file:///etc/passwd", "full address"), ("https://ntfy.sh", "full address")):
            r = post(browser, "/settings/alerts", how="ntfy", to=given)
            assert r.status_code == 422 and why in r.text, given

        def refuses(*_):
            raise alerts.CantSend("Nothing answered at that address.")
        monkeypatch.setattr(alerts, "send", refuses)
        r = post(browser, "/settings/alerts", how="ntfy", to="https://ntfy.sh/long-topic")
        assert r.status_code == 422 and "Nothing was changed" in r.text and not kept.read().get("alerts")

    def test_another_site_cant_send_them_elsewhere(self, browser, phone):
        assert browser.post("/settings/alerts", data={"to": "https://ntfy.sh/theirs", "mark": "x"}).status_code == 403
        assert not phone and not kept.read().get("alerts")


class TestOtherWatches:
    PEOPLE = [{"id": "11111111-2222-3333-4444-555555555555", "name": "Sam <b>"}, {"id": "21111111-2222-3333-4444-555555555555", "name": "Alex"}]

    @pytest.fixture
    def theirs(self, monkeypatch, tmp_path):
        monkeypatch.setenv("STAT_CHECK_DATA", str(tmp_path))
        asked, people = [], [self.PEOPLE[0]]

        def found(source):
            asked.append((source.to, source.key))
            if source.key == "wrong":
                raise wearables.CantConnect("Open Wearables didn't accept that key.")
            return people
        monkeypatch.setattr(wearables.Source, "people", found)
        return asked, people

    def test_connecting_and_disconnecting(self, browser, theirs):
        r = post(browser, "/settings/wearables", do="on", to="http://192.0.2.4:8000/", key="sk-secret")
        assert r.status_code == 303 and "Connected." in browser.get(r.headers["location"]).text
        assert kept.read()["wearables"] == {"to": "http://192.0.2.4:8000", "key": "sk-secret", "person": self.PEOPLE[0]["id"]}
        page = browser.get("/settings/wearables").text
        assert "sk-secret" not in page and "192.0.2.4" in page and "Disconnect" in page
        post(browser, "/settings/wearables", do="off")
        assert not kept.read()["wearables"]

    def test_a_saved_key_never_goes_to_a_new_address(self, browser, theirs):
        post(browser, "/settings/wearables", do="on", to="http://192.0.2.4:8000", key="sk-secret")
        assert post(browser, "/settings/wearables", do="on", to="http://192.0.2.4:8000", key="").status_code == 303
        r = post(browser, "/settings/wearables", do="on", to="http://192.0.2.99:8000", key="")
        assert r.status_code == 422 and "Type the API key" in r.text and {to for to, _ in theirs[0]} == {"http://192.0.2.4:8000"}

    def test_choosing_who_you_are(self, browser, theirs):
        theirs[1].append(self.PEOPLE[1])
        r = post(browser, "/settings/wearables", do="on", to="http://192.0.2.4:8000", key="sk-secret")
        assert "Choose who you are" in r.text and "Sam &lt;b&gt;" in r.text and "sk-secret" not in r.text and not kept.read().get("wearables")
        post(browser, "/settings/wearables", do="on", to="http://192.0.2.4:8000", key="sk-secret", person=self.PEOPLE[1]["id"])
        assert kept.read()["wearables"]["person"] == self.PEOPLE[1]["id"]

    def test_what_is_refused_changes_nothing(self, browser, theirs, monkeypatch):
        for given, why in (({"to": "nope", "key": "k"}, "full address"), ({"to": "http://192.0.2.4", "key": "wrong"}, "accept that key"), ({"to": "http://192.0.2.4", "key": ""}, "Type the API key")):
            r = post(browser, "/settings/wearables", do="on", **given)
            assert r.status_code == 422 and why in r.text
        assert browser.post("/settings/wearables", data={"to": "http://192.0.2.4", "key": "k", "mark": "x"}).status_code == 403
        monkeypatch.setenv("STAT_CHECK_DEMO", "yes")
        assert post(browser, "/settings/wearables", do="on", to="http://192.0.2.4", key="k").status_code == 422
        assert not kept.read().get("wearables")

    def test_the_steps_give_the_address_a_brand_must_send_you_back_to(self, browser, theirs):
        import brand_steps
        page = browser.get("/settings/wearables").text
        for b in brand_steps.BRANDS:
            assert f"<summary>{b.name}</summary>" in page and f"https://your-address:8443/api/v1/oauth/{b.key}/callback" in page and f"{b.key.upper()}_CLIENT_SECRET=" in page
        assert "{back}" not in page and "{portal}" not in page
        secure = {"x-forwarded-proto": "https"}
        assert "https://mine.example.net:8443/api/v1/oauth/oura/callback" in browser.get("/settings/wearables", headers={**secure, "host": "mine.example.net"}).text
        for odd in ("a.b<script>", "192.0.2.4:8018<b>", "localhost"):
            assert "https://your-address:8443/" in browser.get("/settings/wearables", headers={**secure, "host": odd}).text

    def test_an_ultrahuman_ring(self, browser, theirs, monkeypatch):
        import ultrahuman

        def day(ring, _):
            if ring.key != "good-key":
                raise wearables.CantConnect("Ultrahuman didn't accept that key.")
        monkeypatch.setattr(ultrahuman.Ring, "day", day)
        r = post(browser, "/settings/wearables", do="ring", ring_key="bad-key")
        assert r.status_code == 422 and "accept that key" in r.text and "bad-key" not in r.text and not kept.read().get("wearables")
        assert post(browser, "/settings/wearables", do="ring", ring_key="good-key").status_code == 303
        assert "good-key" not in browser.get("/settings/wearables").text and kept.read()["wearables"]["brand"] == "ultrahuman"
        # Its key is never offered to an Open Wearables address.
        assert post(browser, "/settings/wearables", do="on", to="http://192.0.2.4:8000", key="").status_code == 422
        assert not theirs[0]
