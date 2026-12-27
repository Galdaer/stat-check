"""The built-in login, through the real app and a real PostgreSQL.

Needs APP_DB_HOST, APP_DB_USER and APP_DB_PASSWORD for a server it may make and
drop a database on; skipped without them."""

import base64
import hashlib
import os
import re
import threading
from urllib.parse import parse_qs, urlsplit

import pytest

if not os.environ.get("APP_DB_HOST"):
    pytest.skip("no PostgreSQL given", allow_module_level=True)

import psycopg
from fastapi.testclient import TestClient

import accounts as accounts_mod

NAME, PASSWORD = "Sam", "correct horse battery"
BACK = "statcheck:/signed-in"
VERIFIER = "v" * 60
CHALLENGE = base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest()).rstrip(b"=").decode()
ASK = {"client_id": "stat-check-app", "redirect_uri": BACK, "response_type": "code", "state": "s<1>", "code_challenge": CHALLENGE,
       "code_challenge_method": "S256", "device": "Sam's phone"}


@pytest.fixture(scope="module")
def api():
    db = os.environ["APP_DB_NAME"]
    where = {"host": os.environ["APP_DB_HOST"], "port": os.environ.get("APP_DB_PORT", "5432"), "user": os.environ["APP_DB_USER"],
             "password": os.environ["APP_DB_PASSWORD"], "dbname": "postgres", "autocommit": True}
    with psycopg.connect(**where) as conn:
        conn.execute(f"DROP DATABASE IF EXISTS {db} WITH (FORCE)")
        conn.execute(f"CREATE DATABASE {db}")
    import api as module
    yield module
    with psycopg.connect(**where) as conn:
        conn.execute(f"DROP DATABASE IF EXISTS {db} WITH (FORCE)")


@pytest.fixture
def app(api):
    """A server nobody has set up yet."""
    with api.accounts._connect() as conn:
        conn.execute("TRUNCATE accounts CASCADE")
    api.login.throttle = accounts_mod.Throttle()
    api.login.announce()
    return TestClient(api.app, follow_redirects=False)


@pytest.fixture
def ready(app, api):
    r = app.post("/setup", data={"code": api.login.setup_code, "name": NAME, "password": PASSWORD, "again": PASSWORD})
    assert r.status_code == 200, r.text
    return app


def code_for(app, name=NAME, password=PASSWORD, **over):
    r = app.post("/api/oidc/authorization", data={**ASK, "name": name, "password": password, **over})
    if r.status_code != 303:
        return r
    assert r.headers["location"].startswith(BACK + "?")
    back = parse_qs(urlsplit(r.headers["location"]).query)
    assert back["state"] == ["s<1>"]
    return back["code"][0]


def swap(app, **form):
    return app.post("/api/oidc/token", data={"client_id": "stat-check-app", **form})


def sign_in(app):
    r = swap(app, grant_type="authorization_code", code=code_for(app), redirect_uri=BACK, code_verifier=VERIFIER)
    assert r.status_code == 200, r.text
    return r.json()


def again(app, token):
    return swap(app, grant_type="refresh_token", refresh_token=token)


def ask(app, access, path="/app/api/devices", method="GET", **kw):
    return app.request(method, path, headers={"Authorization": f"Bearer {access}"}, **kw)


class TestSetup:
    def test_only_with_the_code_and_only_once(self, app, api):
        form = {"name": NAME, "password": PASSWORD, "again": PASSWORD}
        assert app.get("/setup").status_code == 200
        assert app.get("/api/oidc/authorization", params=ASK).status_code == 409
        assert app.post("/setup", data={**form, "code": "wrong"}).status_code == 403
        code = api.login.setup_code
        assert app.post("/setup", data={**form, "code": code, "again": "different one"}).status_code == 422
        assert app.post("/setup", data={**form, "code": code, "password": "short", "again": "short"}).status_code == 422
        assert app.post("/setup", data={**form, "code": code}).status_code == 200
        assert app.post("/setup", data={**form, "code": code, "name": "Eve"}).status_code == 404
        assert app.get("/setup").status_code == 404
        with pytest.raises(LookupError):
            api.accounts.create_first("Eve", PASSWORD)

    def test_guessing_the_code_is_stopped(self, app, api):
        for _ in range(6):
            assert app.post("/setup", data={"code": "x"}).status_code == 403
        assert app.post("/setup", data={"code": api.login.setup_code, "name": NAME, "password": PASSWORD, "again": PASSWORD}).status_code == 429

    def test_two_at_once_make_one_account(self, app, api):
        done = []

        def make(name):
            try:
                api.accounts.create_first(name, PASSWORD)
                done.append(name)
            except LookupError:
                pass
        threads = [threading.Thread(target=make, args=(f"P{i}",)) for i in range(4)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        assert len(done) == 1


class TestSigningIn:
    def test_the_whole_way(self, ready):
        page = ready.get("/api/oidc/authorization", params=ASK)
        assert page.status_code == 200 and "s&lt;1&gt;" in page.text and "s<1>" not in page.text
        assert page.headers["cache-control"] == "no-store" and page.headers.get_list("content-security-policy") == [
            "default-src 'none'; style-src 'unsafe-inline'; form-action 'self' statcheck:; frame-ancestors 'none'; base-uri 'none'"]
        got = sign_in(ready)
        [device] = ask(ready, got["access_token"]).json()["devices"]
        assert device["name"] == "Sam's phone" and device["this_one"] is True

    def test_wrong_name_or_password_look_the_same(self, ready):
        a, b = code_for(ready, password="not the password"), code_for(ready, name="Eve")
        assert a.status_code == b.status_code == 403
        assert re.sub("<input.*", "", a.text) == re.sub("<input.*", "", b.text)

    def test_guesses_run_out_but_the_signed_in_phone_carries_on(self, ready):
        got = sign_in(ready)
        for _ in range(6):
            assert code_for(ready, password="not the password").status_code == 403
        assert code_for(ready).status_code == 429  # even the right one
        assert ask(ready, got["access_token"]).status_code == 200 and again(ready, got["refresh_token"]).status_code == 200

    @pytest.mark.parametrize("over", [{"client_id": "other"}, {"redirect_uri": "https://evil.example/"}, {"redirect_uri": BACK + "x"},
                                      {"code_challenge_method": "plain"}, {"code_challenge": ""}, {"response_type": "token"}])
    def test_a_strange_request_goes_nowhere(self, ready, over):
        assert ready.get("/api/oidc/authorization", params={**ASK, **over}).status_code == 400
        r = code_for(ready, **over)
        assert r.status_code == 400 and "location" not in r.headers

    def test_a_code_works_once_and_only_for_who_asked(self, ready):
        form = {"grant_type": "authorization_code", "redirect_uri": BACK, "code_verifier": VERIFIER}
        code = code_for(ready)
        assert swap(ready, **{**form, "code_verifier": "w" * 60}, code=code).json() == {"error": "invalid_grant"}
        assert swap(ready, **form, code=code).status_code == 400  # used up by the wrong try
        code = code_for(ready)
        assert swap(ready, **form, code=code).status_code == 200 and swap(ready, **form, code=code).status_code == 400
        assert swap(ready, grant_type="password", username=NAME, password=PASSWORD).status_code == 400
        assert ready.post("/api/oidc/token", data={"client_id": "other"}).status_code == 401
        assert ready.post("/api/oidc/token", content=b"x" * 20000).status_code == 401


class TestStayingSignedIn:
    def test_a_refresh_replaces_both_tokens(self, ready):
        one = sign_in(ready)
        two = again(ready, one["refresh_token"]).json()
        assert ask(ready, one["access_token"]).status_code == 401 and ask(ready, two["access_token"]).status_code == 200

    def test_a_lost_answer_can_be_asked_for_again(self, ready):
        one = sign_in(ready)
        again(ready, one["refresh_token"])  # the phone never got this
        three = again(ready, one["refresh_token"])
        assert three.status_code == 200 and ask(ready, three.json()["access_token"]).status_code == 200

    def test_a_copied_token_ends_the_sign_in(self, ready):
        one = sign_in(ready)
        two = again(ready, one["refresh_token"]).json()
        ask(ready, two["access_token"])
        assert again(ready, one["refresh_token"]).json() == {"error": "invalid_grant"}
        assert ask(ready, two["access_token"]).status_code == 401 and again(ready, two["refresh_token"]).status_code == 400

    def test_old_ones_run_out(self, ready, api):
        got = sign_in(ready)
        with api.accounts._connect() as conn:
            conn.execute("UPDATE sign_ins SET access_until = now() - interval '1 second'")
        assert ask(ready, got["access_token"]).status_code == 401
        with api.accounts._connect() as conn:
            conn.execute("UPDATE sign_ins SET refresh_until = now() - interval '1 second'")
        assert again(ready, got["refresh_token"]).status_code == 400

    def test_nothing_usable_is_kept(self, ready, api):
        got = sign_in(ready)
        with api.accounts._connect() as conn:
            kept = repr(conn.execute("SELECT * FROM accounts").fetchall()) + repr(conn.execute("SELECT * FROM sign_ins").fetchall())
        assert PASSWORD not in kept and got["access_token"] not in kept and got["refresh_token"] not in kept


class TestDevices:
    def test_a_lost_phone_is_removed(self, ready):
        lost, here = sign_in(ready), sign_in(ready)
        which = next(d["id"] for d in ask(ready, here["access_token"]).json()["devices"] if not d["this_one"])
        assert ask(ready, here["access_token"], f"/app/api/devices/{which}", "DELETE").status_code == 200
        assert ask(ready, lost["access_token"]).status_code == 401 and again(ready, lost["refresh_token"]).status_code == 400
        assert ask(ready, here["access_token"], f"/app/api/devices/{which}", "DELETE").status_code == 404

    def test_a_new_password_signs_the_others_out(self, ready):
        other, here = sign_in(ready), sign_in(ready)
        put = lambda **b: ask(ready, here["access_token"], "/app/api/password", "PUT", json=b)  # noqa: E731
        assert put(current="not the password", new="a much better one").status_code == 403
        assert put(current=PASSWORD, new="short").status_code == 422
        assert put(current=PASSWORD, new="a much better one").status_code == 200
        assert ask(ready, here["access_token"]).status_code == 200 and ask(ready, other["access_token"]).status_code == 401
        assert code_for(ready).status_code == 403 and isinstance(code_for(ready, password="a much better one"), str)


class TestGettingInAnyOtherWay:
    @pytest.mark.parametrize("path", ["/api/today", "/api/devices", "/", "/docs", "/openapi.json", "/app/setup", "/app/api/oidc/token", "/app"])
    def test_refused(self, ready, path):
        for headers in ({}, {"Remote-User": NAME}, {"Authorization": "Bearer x"}, {"Authorization": "Basic x"}):
            assert ready.get(path, headers=headers).status_code in (401, 403, 404)

    def test_every_route_needs_a_sign_in(self, ready, api):
        tried = 0
        for route in api.app.routes:
            if getattr(route, "path", "/health") == "/health":  # the login's own pages have no path here
                continue
            path = re.sub(r"{[^}]+}", "1", route.path)
            for method in route.methods - {"HEAD"}:
                tried += 1
                assert ready.request(method, "/app" + path).status_code == 401, route.path
                assert ready.request(method, path).status_code == 403, route.path
        assert tried > 60

    def test_the_database_being_down_lets_nobody_in(self, ready, api, monkeypatch):
        got = sign_in(ready)

        def down():
            raise accounts_mod.Unavailable
        monkeypatch.setattr(api.accounts, "_connect", down)
        assert ask(ready, got["access_token"]).status_code == 503 and again(ready, got["refresh_token"]).status_code == 503
        assert code_for(ready).status_code == 503


def test_an_address_is_only_believed_from_the_proxy(api, monkeypatch):
    class Asked:
        def __init__(self, direct, said):
            self.client, self.headers = type("C", (), {"host": direct}), {"x-forwarded-for": said}
    monkeypatch.setattr(api, "PROXY", "10.0.0.2")
    assert api.came_from(Asked("10.0.0.2", "6.6.6.6, 203.0.113.9")) == "203.0.113.9"
    assert api.came_from(Asked("203.0.113.9", "6.6.6.6")) == "203.0.113.9"


def test_guesses_from_everywhere_run_out_too():
    now = [0.0]
    t = accounts_mod.Throttle(each=2, overall=5, seconds=60, clock=lambda: now[0])
    assert [t.take("a"), t.take("a"), t.take("a")] == [True, True, False]
    assert [t.take(x) for x in "bcde"] == [True, True, True, False]
    now[0] = 61
    assert t.take("a")
