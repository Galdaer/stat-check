"""Signing in to Garmin from the settings page. Garmin itself is a stand-in."""
import json
import time

import pytest

garminconnect = pytest.importorskip("garminconnect")

from garmin_link import BUSY, DOWN, WRONG, CantSignIn, GarminLink  # noqa: E402
import garmin_key  # noqa: E402
import kept  # noqa: E402
from test_login import NAME, PASSWORD, api, app, ready  # noqa: E402,F401  (fixtures)
from test_settings_pages import food, mark, post  # noqa: E402,F401


class Garmin:
    needs_code, fails = False, None

    def __init__(self, email, password):
        self.email, self.password, self.client = email, password, self

    def login(self):
        if self.fails:
            raise self.fails
        if self.password != "right":
            raise garminconnect.GarminConnectAuthenticationError("401 https://sso.garmin.com/secret")
        return ("needs_mfa", {"cookies": []}) if self.needs_code else (None, None)

    def resume_login(self, state, code):
        if code != "123456":
            raise garminconnect.GarminConnectAuthenticationError("bad code")
        return None, None

    def dump(self, folder):
        from pathlib import Path
        (Path(folder) / "garmin_tokens.json").write_text('{"di_token": "t"}')


@pytest.fixture
def garmin(monkeypatch):
    class Mine(Garmin):
        pass
    return Mine


@pytest.fixture
def link(tmp_path, garmin):
    return GarminLink(str(tmp_path), garmin)


@pytest.fixture
def browser(ready, api, food, link, monkeypatch):  # noqa: F811
    import accounts
    monkeypatch.setattr(api.pages, "garmin", link)
    monkeypatch.setattr(api.pages, "garmin_tries", accounts.Throttle(each=5, overall=5))
    assert ready.post("/settings/sign-in", data={"name": NAME, "password": PASSWORD}).status_code == 303
    return ready


def connect(browser, password="right", **more):
    return post(browser, "/settings/watch", do="on", email="me@example.com", password=password, **more)


def test_connecting_keeps_the_sign_in_and_not_the_password(browser, link):
    assert "Not connected" in browser.get("/settings/watch").text
    assert connect(browser).headers["location"] == "/settings/watch?saved=yes"
    kept = "".join(p.read_text() for p in link.folder.iterdir())
    assert "di_token" in kept and "right" not in kept and "example.com" not in kept
    assert link.status()[0]


def test_a_code_can_be_wrong_once_and_then_right(browser, garmin, link):
    garmin.needs_code = True
    page = connect(browser, first="yes")
    ticket = page.text.split('name=ticket value="')[1].split('"')[0]
    assert "sent you a code" in page.text and not link.status()[0]
    wrong = post(browser, "/settings/watch", do="code", ticket=ticket, code="1")
    assert wrong.status_code == 422 and "accept that code" in wrong.text
    assert post(browser, "/settings/watch", do="code", ticket=ticket, code="123 456", first="yes").headers["location"] == "/settings/watch?first=yes"
    assert link.status()[0]
    assert post(browser, "/settings/watch", do="code", ticket=ticket, code="123456").status_code == 422  # used up


def test_garmins_own_words_are_never_shown(browser, garmin):
    page = connect(browser, password="wrong")
    assert page.status_code == 422 and "Garmin didn&#x27;t accept that email and password." in page.text and "sso.garmin" not in page.text
    for error, said in ((garminconnect.GarminConnectTooManyRequestsError("x"), BUSY), (RuntimeError("/srv/secret"), DOWN),
                        (garminconnect.GarminConnectConnectionError("html"), DOWN), (garminconnect.GarminConnectAuthenticationError(), WRONG)):
        garmin.fails = error
        with pytest.raises(CantSignIn) as e:
            GarminLink("/tmp", garmin).start("a", "b")
        assert e.value.said == said


def test_garmin_isnt_tried_over_and_over(browser):
    assert [connect(browser, password="wrong").status_code for _ in range(5)] == [422] * 5
    page = connect(browser)
    assert "Too many tries" in page.text


def test_disconnecting_forgets_the_sign_in(browser, link):
    connect(browser)
    post(browser, "/settings/watch", do="off")
    assert not (link.folder / "garmin_tokens.json").exists() and not link.status()[0]


def test_what_it_says_about_the_collector(link):
    (link.folder / "signed-in").write_text("a")
    assert "isn't running" in link.status()[1]
    for state, words in (("history", "It has got back to 2026-01-01"), ("collecting", "New data arrives"), ("refused", "Sign in again"), ("again", "every 5 minutes")):
        (link.folder / "status.json").write_text(json.dumps({"state": state, "at": time.time(), "back_to": "2026-01-01"}))
        assert words in link.status()[1]


def test_an_install_without_a_collector_doesnt_offer_it(browser, api, monkeypatch):  # noqa: F811
    monkeypatch.setattr(api.pages, "garmin", None)
    assert "Your watch" not in browser.get("/settings").text
    assert "/settings/keys?first=yes" in browser.get("/settings/pages?first=yes").text
    assert connect(browser).status_code == 422


class TestAKeyFromGarmin:
    @pytest.fixture(autouse=True)
    def garmins(self, monkeypatch, tmp_path):
        monkeypatch.setattr(kept, "folder", lambda: tmp_path)

        def token(self, fresh=False):
            if self.key != "good-key":
                raise garmin_key.CantConnect("Garmin didn't accept that key.")
        monkeypatch.setattr(garmin_key.Garmin, "token", token)

    def test_connecting_with_one(self, browser):
        page = post(browser, "/settings/watch", do="key", key="bad-key")
        assert page.status_code == 422 and "accept that key" in page.text and "bad-key" not in page.text
        assert post(browser, "/settings/watch", do="key", key=" good-key\n").headers["location"] == "/settings/watch?saved=yes"
        page = browser.get("/settings/watch").text
        assert garmin_key.saved() == "good-key" and "good-key" not in page and "Connected with your key" in page

    def test_only_one_way_in_at_a_time(self, browser, link):
        connect(browser)
        post(browser, "/settings/watch", do="key", key="bad-key")
        assert link.status()[0]  # a wrong key doesn't disconnect what works
        post(browser, "/settings/watch", do="key", key="good-key")
        assert garmin_key.saved() and not link.status()[0]
        connect(browser)
        assert not garmin_key.saved() and link.status()[0]

    def test_disconnecting(self, browser):
        post(browser, "/settings/watch", do="key", key="good-key")
        post(browser, "/settings/watch", do="off")
        assert not garmin_key.saved() and "Not connected" in browser.get("/settings/watch").text
