"""Restaurant icons: which ones are picked, and what's refused."""

import io
import sys
from pathlib import Path

import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "food"))

import nutrition_logos as logos  # noqa: E402


def _png(size=(180, 180)):
    out = io.BytesIO()
    Image.new("RGB", size, "red").save(out, "PNG")
    return out.getvalue()


class Got:
    def __init__(self, content=b"", text="", data=None):
        self.content, self.text, self._data = content, text, data

    def json(self):
        return self._data


@pytest.fixture(autouse=True)
def _fresh():
    logos._failed.clear()


def test_the_largest_icon_android_can_draw_comes_first():
    page = ('<link rel="icon" sizes="32x32" href="/s.png"><link rel="mask-icon" href="/m.png"><link rel="icon" sizes="512x512" href="/big.svg">'
            '<link rel="apple-touch-icon" href="/apple.png"><link rel="stylesheet" href="/x.css">')
    assert logos.icons(page, "https://a.example/")[:2] == ["https://a.example/apple.png", "https://a.example/s.png"]


class Store:
    def __init__(self):
        self.rows = {}

    def logo(self, slug):
        return self.rows.get(slug)

    def save_logo(self, slug, picture, source, now):
        self.rows[slug] = {"picture": picture, "source": source, "seen_at": now}


class Said:
    def __init__(self, status=200, data=None, content=b""):
        self.status_code, self._data, self.content = status, data, content

    def json(self):
        return {"data": self._data}

    def raise_for_status(self):
        pass


def _logo_dev(monkeypatch, url="https://img.logo.dev/assets/X", status=200):
    asked = []

    def get(where, **k):
        asked.append((where, k))
        return Said(status, {"url": url}) if where.startswith(logos.API) else Said(content=_png())
    monkeypatch.setattr(logos.requests, "get", get)
    return asked


def test_only_known_restaurants_are_looked_up(monkeypatch):
    monkeypatch.setattr(logos, "_get", lambda *a, **k: pytest.fail("asked"))
    assert logos.fetch(Store(), "evil-example") is None and logos.key("Nowhere", {}) is None
    assert logos.key("Chili's", {}) == "place:chili-s" and logos.key("Chili's", {"chili-s": "0a1b2c3d"}) == "place:chili-s.0a1b2c3d"


def test_a_site_that_says_no_is_not_read_and_not_asked_again(monkeypatch):
    asked = []
    monkeypatch.setattr(logos, "_welcome", lambda url, t: asked.append(url))
    monkeypatch.setattr(logos, "_get", lambda *a, **k: pytest.fail("read"))
    assert logos.fetch(Store(), "chipotle") is None and logos.fetch(Store(), "chipotle") is None
    assert len(asked) == 1


def test_logo_dev_is_paid_for_once_and_the_key_goes_only_to_its_api(monkeypatch):
    s, asked = Store(), _logo_dev(monkeypatch)
    monkeypatch.setattr(logos, "_welcome", lambda *a: pytest.fail("asked the site"))
    assert logos.fetch(s, "chili-s", "sk_secret") and logos.fetch(s, "chili-s", "sk_secret")
    assert [a[0] for a in asked] == ["https://api.logo.dev/v2/brands/logo", "https://img.logo.dev/assets/X"]
    assert asked[0][1]["params"] == {"domain": "chilis.com"} and "sk_secret" not in str(asked[1])
    s.rows["chili-s"]["seen_at"] -= logos.REFRESH
    assert logos.fetch(s, "chili-s", "sk_secret") and len(asked) == 4


def test_a_new_key_replaces_the_sites_own_icon(monkeypatch):
    s = Store()
    s.save_logo("subway", b"old", "site", logos.datetime.now(logos.timezone.utc))
    assert logos.fetch(s, "subway")[0] == b"old"
    _logo_dev(monkeypatch)
    assert logos.fetch(s, "subway", "sk_x")[0] != b"old" and s.rows["subway"]["source"] == "logo.dev"
    # Taking the key out again keeps what was paid for.
    assert logos.fetch(s, "subway")[0] == s.rows["subway"]["picture"]


@pytest.mark.parametrize("url,status", [("https://evil.example/a.png", 200), ("", 200), ("https://img.logo.dev/x", 202), ("https://img.logo.dev/x", 402)])
def test_a_reply_it_cannot_use_leaves_the_old_logo(monkeypatch, url, status):
    s, asked = Store(), _logo_dev(monkeypatch, url, status)
    monkeypatch.setattr(logos, "own", lambda w: [])
    s.save_logo("subway", b"old", "site", logos.datetime.now(logos.timezone.utc))
    assert logos.fetch(s, "subway", "sk_x")[0] == b"old" and logos.fetch(s, "subway", "sk_x")[0] == b"old"
    assert len(asked) == 1


@pytest.mark.parametrize("status,said", [(401, "accept"), (500, "problem")])
def test_a_refused_key_is_said_plainly(monkeypatch, status, said):
    _logo_dev(monkeypatch, status=status)
    with pytest.raises(ValueError, match=said):
        logos.try_key({"key": "sk_x"})


@pytest.mark.parametrize("data", [b"<html>not found</html>", _png((4, 4)), _png((3000, 20))])
def test_anything_but_an_icon_is_refused(data):
    with pytest.raises((OSError, ValueError)):
        logos.drawn(data)


def test_a_tiny_icon_gives_way_to_a_clearer_one(monkeypatch):
    wide = {"https://a.example/f.ico": 16, "https://a.example/b.png": 180}
    monkeypatch.setattr(logos, "_get", lambda url, limit, timeout: Got(_png((wide[url], 16))))
    monkeypatch.setattr(logos, "own", lambda w: list(wide))
    assert Image.open(io.BytesIO(logos.fetch(Store(), "subway")[0])).width == 180
    monkeypatch.setattr(logos, "own", lambda w: ["https://a.example/f.ico"])
    assert Image.open(io.BytesIO(logos.fetch(Store(), "subway")[0])).width == 16
