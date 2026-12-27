"""Recipe pictures: fetching one safely, making it fit, and putting it on a
recipe in an in-memory Tandoor."""
# The fixtures below come from other test files.
# flake8: noqa: F811

import http.server
import io
import threading

import pytest

from test_nutrition_api import svc  # noqa: F401  (a fixture)
from test_nutrition_recipe_edit import box, cook  # noqa: F401  (fixtures)

import tandoor_client as tc
import tandoor_picture as pic
from said import Wrong

Image = pytest.importorskip("PIL.Image")


def picture(size=(40, 30), kind="PNG", mode="RGB", color=(200, 30, 30)):
    out = io.BytesIO()
    Image.new(mode, size, color).save(out, kind)
    return out.getvalue()


def opened(data):
    return Image.open(io.BytesIO(data))


@pytest.fixture
def web(monkeypatch):
    """A web server on this computer that the fetcher is told is public."""
    pages, seen = {}, []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append((self.path, self.headers.get("Host"), self.headers.get("User-Agent")))
            status, headers, body = pages[self.path]
            self.send_response(status)
            for k, v in headers.items():
                self.send_header(k, v)
            self.end_headers()
            try:
                self.wfile.write(body)
            except OSError:
                pass  # the fetcher hung up

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    real = pic.public_address
    monkeypatch.setattr(pic, "public_address", lambda host: "127.0.0.1" if host == "pics.test" else real(host))
    monkeypatch.setattr(pic, "PORTS", (80, 443, server.server_port))
    web.base = f"http://pics.test:{server.server_port}"
    yield pages, seen
    server.shutdown()
    server.server_close()


class TestFetch:
    def test_gets_a_picture_and_follows_a_redirect(self, web):
        pages, seen = web
        pages["/a"] = (302, {"Location": "/b.png"}, b"")
        pages["/b.png"] = (200, {"Content-Type": "image/png"}, b"picture")
        assert pic.fetch(self.base(seen) + "/a") == b"picture"
        assert [s[0] for s in seen] == ["/a", "/b.png"] and seen[0][1].startswith("pics.test")
        assert "nutrition-api" in seen[0][2]  # says what it is, no browser disguise

    @staticmethod
    def base(_seen):
        return web.base

    @pytest.mark.parametrize("answer, says", [
        ((403, {}, b""), "403"), ((404, {}, b""), "404"), ((200, {"Content-Type": "text/html"}, b"<html>"), "web page"),
        ((302, {"Location": "http://192.168.1.20/x"}, b""), "public"), ((302, {"Location": "/loop"}, b""), "redirect"),
        ((302, {"Location": "file:///etc/passwd"}, b""), "http"),
        ((200, {"Content-Type": "image/png"}, b"x" * 3000), "large"),
        ((200, {"Content-Type": "image/png", "Content-Length": "999999999"}, b"x"), "large")])
    def test_says_why_a_picture_did_not_come(self, web, monkeypatch, answer, says):
        monkeypatch.setattr(pic, "MAX_BYTES", 2000)
        web[0]["/loop"] = answer
        with pytest.raises(ValueError, match=says):
            pic.fetch(self.base(web) + "/loop")

    @pytest.mark.parametrize("url", [
        "http://127.0.0.1/a.png", "http://172.16.0.8/media/a.jpg", "http://192.168.1.20/a", "http://10.0.0.5/a",
        "http://169.254.169.254/latest", "http://100.64.0.1/a", "http://0.0.0.0/a", "http://2130706433/a", "http://[::1]/a",
        "http://[::ffff:10.0.0.1]/a", "http://localhost/a", "http://224.0.0.1/a"])
    def test_never_reaches_a_private_address(self, url):
        with pytest.raises(ValueError):
            pic.fetch(url)

    def test_one_private_answer_among_several_is_enough_to_refuse(self, monkeypatch):
        monkeypatch.setattr(pic.socket, "getaddrinfo", lambda *a, **k: [
            (2, 1, 6, "", ("93.184.216.34", 0)), (2, 1, 6, "", ("10.0.0.1", 0))])
        with pytest.raises(ValueError, match="public"):
            pic.public_address("mixed.test")

    @pytest.mark.parametrize("url", ["", "ftp://example.test/a", "file:///etc/passwd", "http://user:pw@example.test/a",
                                     "http://example.test:8080/a", "http:///a", "http://example.test:x/a"])
    def test_refuses_an_address_that_is_not_a_plain_web_one(self, url):
        with pytest.raises(ValueError):
            pic.fetch(url)


class TestPrepare:
    def test_makes_a_jpeg_no_larger_than_asked(self):
        img = opened(pic.as_jpeg(picture((3000, 1500)), 1200))
        assert (img.format, img.size) == ("JPEG", (1200, 600))

    def test_a_small_one_keeps_its_size_and_see_through_turns_white(self):
        img = opened(pic.as_jpeg(picture((40, 30), mode="RGBA", color=(0, 0, 0, 0)), 1200))
        assert img.size == (40, 30) and min(img.getpixel((5, 5))) > 250

    def test_turns_it_upright(self):
        out = io.BytesIO()
        exif = Image.Exif()
        exif[0x0112] = 6
        Image.new("RGB", (40, 20)).save(out, "JPEG", exif=exif)
        img = opened(pic.as_jpeg(out.getvalue(), 1200))
        assert img.size == (20, 40) and not img.getexif()

    @pytest.mark.parametrize("data", [b"", b"<svg></svg>", picture()[:60], picture(kind="TIFF")])
    def test_refuses_what_is_not_a_photo(self, data):
        with pytest.raises(ValueError):
            pic.as_jpeg(data, 1200)

    def test_refuses_a_huge_one_before_decoding_it(self, monkeypatch):
        monkeypatch.setattr(pic, "MAX_PIXELS", 1000)
        with pytest.raises(ValueError, match="large"):
            pic.as_jpeg(picture((40, 30)), 1200)


class TestPictures:
    @pytest.fixture(autouse=True)
    def _web(self, monkeypatch):
        def fetch(url):
            if "bad" in url:
                raise Wrong("example.test answered 403")
            return picture()
        monkeypatch.setattr(pic, "fetch", fetch)

    def test_from_an_address_then_seen(self, cook):
        assert cook.tandoor_set_picture(50, image_url="https://example.test/a.png")["picture"] is True
        assert opened(cook.tandoor_picture(50)).size == (40, 30)
        assert cook.tandoor_get(50)["has_picture"] is True

    def test_copied_from_another_recipe(self, cook, box):
        box.recipes[53] = {**box.recipes[50], "id": 53}
        cook.tandoor_set_picture(50, image_url="https://example.test/a.png")
        cook.tandoor_set_picture(53, copy_from=50)
        assert box.recipes[53]["image"] and box.recipes[53]["image"] != box.recipes[50]["image"]

    def test_a_bad_address_leaves_the_old_picture(self, cook, box):
        cook.tandoor_set_picture(50, image_url="https://example.test/a.png")
        old, box.writes = box.recipes[50]["image"], []
        with pytest.raises(ValueError, match="403"):
            cook.tandoor_set_picture(50, image_url="https://example.test/bad")
        assert box.recipes[50]["image"] == old and box.writes == []

    def test_the_app_shows_the_new_one(self, cook):
        cook._photos["recipe:t50"] = (b"old", "image/jpeg")
        cook.tandoor_set_picture(50, image_url="https://example.test/a.png")
        assert cook.photo("recipe:t50")[0] != b"old"

    def test_needs_one_source_and_a_picture_to_copy_or_show(self, cook):
        for args in ({}, {"image_url": "https://example.test/a", "copy_from": 50}):
            with pytest.raises(ValueError):
                cook.tandoor_set_picture(50, **args)
        with pytest.raises(LookupError, match="no picture"):
            cook.tandoor_set_picture(50, copy_from=50)
        with pytest.raises(LookupError, match="no picture"):
            cook.tandoor_picture(50)

    def test_says_so_if_tandoor_did_not_keep_it(self, cook, box, monkeypatch):
        monkeypatch.setattr(tc, "PICTURE_NAME", "recipe.bin")
        with pytest.raises(tc.TandoorError):
            cook.tandoor_set_picture(50, image_url="https://example.test/a.png")

    def test_a_new_recipe_can_bring_one_and_is_kept_if_it_fails(self, cook, box):
        new = {"name": "Tart", "ingredients": ["salt"], "steps": ["Bake."]}
        assert cook.tandoor_add(new, image_url="https://example.test/a.png")["picture"] is True
        out = cook.tandoor_add({**new, "name": "Pie"}, image_url="https://example.test/bad")
        assert out["created"] and "403" in out["picture_error"] and out["id"] in box.recipes

    def test_a_recipe_that_was_already_there_keeps_its_picture(self, cook, box):
        out = cook.tandoor_add({"name": "shortbread"}, image_url="https://example.test/a.png")
        assert out["created"] is False and box.recipes[50]["image"] is None and "picture_error" in out
