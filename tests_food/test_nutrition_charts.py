"""Restaurants' allergen charts: reading them, refusing to guess, and fitting
them to any diet. The pages here are made up; no chart is kept in the repo."""
import hashlib
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "food"))

import nutrition_chart_read as reading  # noqa: E402
import nutrition_charts as charts  # noqa: E402

NOW = datetime(2026, 12, 26, tzinfo=timezone.utc)
HEAD = ["Sides", "kliM", "ggE", "yoS", "taehW", "netulG", "hsiF", "stunaeP"]


class Row:
    def __init__(self, y, cells):
        self.cells = cells or [(i * 20, y, i * 20 + 20, y + 10) for i in range(8)]


class Page:
    """rows: (words, "wide" for one box across, circles {column: color})."""
    def __init__(self, rows):
        self.words = [w for w, *_ in rows]
        self.rows, self.curves = [], []
        for n, (_, wide, dots) in enumerate(rows):
            self.rows.append(Row(n * 10, [(0, n * 10, 160, n * 10 + 10)] + [None] * 7 if wide else None))
            for col, color in dots.items():
                x, y = col * 20 + 8, n * 10 + 3
                self.curves.append({"x0": x, "x1": x + 4, "top": y, "bottom": y + 4, "non_stroking_color": color})

    def find_tables(self):
        return [self]

    def extract(self):
        return self.words


class Pdf:
    def __init__(self, *pages):
        self.pages = pages


def _row(name, *marks, wide=False, dots=None):
    return ([name, *marks, *[""] * (7 - len(marks))], wide, dots or {})


HEADS = (HEAD, False, {})


def test_letters_and_sideways_headings():
    got = reading.READERS["x"](Pdf(Page([HEADS, _row("Rice"), _row("Bun", "X", "", "X", "X", "X")])))
    assert got.items["Rice"].has == set() and got.items["Bun"].has == {"dairy", "soy", "wheat", "gluten"}
    assert "peanut" in got.columns


def test_a_word_nobody_expected_counts_as_a_mark():
    got = reading.READERS["x"](Pdf(Page([HEADS, _row("Rub", "may contain")])))
    assert got.items["Rub"].has == {"dairy"}


def test_the_same_name_twice_keeps_every_mark():
    got = reading.READERS["x"](Pdf(Page([HEADS, _row("Sirloin"), _row("Sirloin", "X")])))
    assert got.items["Sirloin"].has == {"dairy"}


def test_a_name_at_the_foot_of_one_page_gets_the_marks_from_the_next():
    got = reading.READERS["y_below"](Pdf(Page([HEADS, _row("Alfredo Sauce", wide=True)]), Page([HEADS, _row("", "Y")])))
    assert got.items["Alfredo Sauce"].has == {"dairy"}
    with pytest.raises(reading.Unreadable):
        reading.READERS["y_below"](Pdf(Page([HEADS, _row("", "Y")])))


def test_circles_and_the_empty_square_that_means_nobody_checked():
    green, red = (0.3, 0.5, 0.1), (0.8, 0.0, 0.0)
    got = reading.READERS["colored"](Pdf(Page([
        HEADS, _row("Beans", dots={i: green for i in range(1, 8)}), _row("Dip", dots={**{i: green for i in range(2, 8)}, 1: red}),
        _row("Mystery", dots={i: green for i in range(2, 8)})])))
    assert got.items["Beans"].has == set() and got.items["Dip"].has == {"dairy"} == got.items["Mystery"].has


def test_drawn_dots_are_seen():
    got = reading.READERS["drawn"](Pdf(Page([HEADS, _row("Curds", dots={1: None}), _row("Patty")])))
    assert got.items["Curds"].has == {"dairy"} and got.items["Patty"].has == set()


def _read(**items):
    return reading.Read({n: reading.Item(n, has=set(h)) for n, h in items.items()}, {"dairy", "egg"})


@pytest.mark.parametrize("got,why", [
    (_read(Rice=[], Bun=[]), "Bun came out as"),                      # the marks weren't seen
    (_read(Rice=["egg"], Bun=["dairy"]), "Rice came out as"),
    (_read(Rice=[]), "only 1 items"),
    (_read(Rice=[], Roll=["dairy"]), "Bun isn't on it"),
    (reading.Read(_read(Rice=[], Bun=["dairy"]).items, {"dairy"}), "columns changed")])
def test_a_reading_that_cannot_be_trusted_is_refused(got, why):
    with pytest.raises(reading.Unreadable, match=why):
        reading.check(got, {"dairy", "egg"}, 2, {"Rice": set(), "Bun": {"dairy"}})


def test_only_a_pdf_is_read():
    with pytest.raises(reading.Unreadable):
        reading.read(b"<html>Access denied</html>", "x")


# ---- keeping up -------------------------------------------------------------
class Store:
    def __init__(self):
        self.rows = {}

    def chart(self, chain):
        return self.rows.get(chain)

    def save_chart(self, chain, url, sha256, items, problem, now):
        self.rows[chain] = dict(url=url, sha256=sha256, items=items, problem=problem, miss=None, seen_at=now, tried_at=now)

    def chart_seen(self, chain, url, now):
        self.rows[chain].update(miss=None, seen_at=now, tried_at=now)

    def chart_missed(self, chain, why, now):
        self.rows.setdefault(chain, dict(url=None, sha256=None, items=[], problem=None, seen_at=None)).update(miss=why, tried_at=now)


CHILI = charts.BY_CHAIN["Chili's"]
STRICT = {"gluten": "strict", "dairy": "strict"}


def _item(name, *has, section="Sides", fried=False, **amounts):
    return {"name": name, "section": section, "has": sorted(has), "fried": fried, "amounts": amounts}


def _stocked(items, chain="Chili's", when=NOW):
    s = Store()
    s.save_chart(chain, "https://x/chart.pdf", "abc", items, None, when)
    return s


def test_a_changed_chart_that_cannot_be_read_hides_the_chain(monkeypatch):
    s = _stocked([_item("Guiltless Grill Chicken Platter", "meat", "animal")])
    assert [p["place"] for p in charts.places(s, STRICT, [], NOW)] == ["Chili's"]
    monkeypatch.setattr(charts, "fetch", lambda c: ("https://x/new.pdf", b"%PDF new"))
    monkeypatch.setattr(charts, "read", lambda data, reader: reading.Read({}, set()))
    charts.refresh(s, CHILI, NOW)
    assert charts.places(s, STRICT, [], NOW) == []
    assert "couldn't be read" in charts.listing(s, STRICT, NOW)[0]["why"]


def test_a_site_that_is_down_keeps_the_old_reading_until_it_is_too_old(monkeypatch):
    s = _stocked([_item("Guiltless Grill Chicken Platter", "meat", "animal")])

    def down(_chart):
        raise charts.requests.ConnectionError()
    monkeypatch.setattr(charts, "fetch", down)
    charts.refresh(s, CHILI, NOW + timedelta(days=8))
    assert charts.places(s, STRICT, [], NOW + timedelta(days=8))
    assert charts.places(s, STRICT, [], NOW + timedelta(days=46)) == []


def test_the_same_file_is_not_read_again(monkeypatch):
    data = b"%PDF same"
    s = Store()
    s.save_chart("Chili's", "https://x", hashlib.sha256(data).hexdigest(), [_item("a")], None, NOW)
    monkeypatch.setattr(charts, "fetch", lambda c: ("https://x", data))
    monkeypatch.setattr(charts, "read", lambda *a: 1 / 0)
    assert charts.refresh(s, CHILI, NOW + timedelta(days=7)) == "no change"


def test_one_chain_failing_does_not_stop_the_rest_and_each_waits_its_turn(monkeypatch):
    s, asked = Store(), []

    def one(store, chart, now):
        asked.append(chart.chain)
        if chart is CHILI:
            raise RuntimeError
        store.save_chart(chart.chain, "u", "h", [_item("a")], None, now)
        return "read"
    monkeypatch.setattr(charts, "refresh", one)
    charts.refresh_due(s, NOW)
    assert asked == [c.chain for c in charts.CHARTS]
    asked.clear()
    charts.refresh_due(s, NOW + timedelta(days=2))
    assert asked == ["Chili's"]


def test_the_link_is_found_in_the_page_and_only_on_the_right_host(monkeypatch):
    page = '<a href="//assets.ctfassets.net/a/b/Arbys_Nutritional_and_Allergen_NOV_2026.pdf">'
    assert charts.linked(charts.BY_CHAIN["Arby's"], page) == "https://assets.ctfassets.net/a/b/Arbys_Nutritional_and_Allergen_NOV_2026.pdf"
    monkeypatch.setattr(charts, "address", lambda c: "https://evil.test/chart.pdf")
    with pytest.raises(reading.Unreadable, match="unexpected"):
        charts.fetch(CHILI)


def test_a_page_that_does_not_answer_falls_back_to_the_known_file(monkeypatch):
    def slow(url):
        raise charts.requests.ReadTimeout()
    monkeypatch.setattr(charts, "_welcome", slow)
    assert charts.address(charts.BY_CHAIN["Olive Garden"]).endswith("/allergen_guide.pdf")
    with pytest.raises(charts.requests.ReadTimeout):
        charts.address(CHILI)


def test_a_site_that_says_no_is_left_alone(monkeypatch):
    s = Store()
    s.chart_missed("Chili's", charts.NOT_WELCOME, NOW)
    assert "not programs" in charts.listing(s, {}, NOW)[0]["why"]
    monkeypatch.setattr(charts, "_welcome", lambda url: False)
    monkeypatch.setattr(charts, "_get", lambda *a: 1 / 0)
    with pytest.raises(reading.Unreadable):
        charts.fetch(CHILI)


# ---- any diet ---------------------------------------------------------------
ITEMS = [_item("Rice"), _item("Chicken", "soy", "meat", "animal"), _item("Mashed Potatoes", "dairy", "animal"), _item("Carnitas", "meat", "animal")]


@pytest.mark.parametrize("diet,names", [
    ({}, ["Rice", "Chicken", "Mashed Potatoes", "Carnitas"]),
    ({"dairy": "strict"}, ["Rice", "Chicken", "Carnitas"]),
    ({"soy": "strict"}, ["Rice", "Mashed Potatoes", "Carnitas"]),
    ({"vegetarian": "strict"}, ["Rice", "Mashed Potatoes"]),
    ({"vegan": "strict"}, ["Rice"])])
def test_each_diet_gets_its_own_list(diet, names):
    assert [i["name"] for i in charts.fits(ITEMS, CHILI, diet)] == names


def test_a_chart_without_an_allergens_column_clears_nothing_and_guesses_nothing():
    arbys = charts.BY_CHAIN["Arby's"]
    no_soy = charts.Chart("X", "x", "", columns=frozenset(charts.NINE - {"soy", "gluten"}), at_least=1, known={}, contact="")
    assert charts.sort_out(ITEMS, no_soy, {"soy": "strict"}) == ([], [])
    assert charts.sort_out(ITEMS, no_soy, {"soy": "strict", "gluten": "strict"}) == ([], [])
    assert charts.fits(ITEMS, arbys, {"wheat": "strict"})


def test_no_wheat_is_something_to_ask_about_and_never_said_to_fit():
    items = [_item("Roll", "wheat"), _item("Shake", "dairy"), _item("Beans"), _item("Beer Batter Mix")]
    s = _stocked(items, "Arby's")
    row = next(c for c in charts.listing(s, STRICT, NOW) if c["name"] == "Arby's")
    got = charts.menu(s, "Arby's", STRICT, NOW)
    asked = [i["name"] for g in got["ask_first"] for i in g["items"]]
    assert row["fits"] == 0 and row["why"] is None and got["groups"] == []
    assert "Beans" in asked and not {"Roll", "Shake"} & set(asked)
    assert "barley" in got["ask"] and "vegan" not in got["ask"]
    assert charts.fits(items, charts.BY_CHAIN["Arby's"], STRICT) == []
    every = {i["name"]: i for g in got["all"] for i in g["items"]}
    assert every["Beans"]["ask"] and every["Roll"]["no"] == "Has wheat" and not every["Roll"]["ask"]


@pytest.mark.parametrize("chain,diet,names", [
    ("Olive Garden", {"pork": "strict"}, ["Rice", "Chicken", "Mashed Potatoes"]),
    ("Bob Evans", {"vegetarian": "strict"}, ["Rice", "Mashed Potatoes", "Loaded Fries"]),
    ("Bob Evans", {"vegan": "strict"}, ["Rice", "Loaded Fries"])])                      # its dairy mark counts too
def test_what_only_a_name_says_is_something_to_ask_about(chain, diet, names):
    items = [*ITEMS, _item("Loaded Fries"), _item("House Special", "fish")]
    if "pork" in diet:
        items = ITEMS
    good, maybe = charts.sort_out(items, charts.BY_CHAIN[chain], diet)
    assert good == [] and [i["name"] for i in maybe] == names


def test_a_guess_is_never_suggested():
    s = _stocked([_item("Gluten-Free Rotini", "egg"), _item("Meat Sauce", "soy"), _item("Grilled Chicken")], "Olive Garden")
    assert charts.places(s, {}, [], NOW)
    assert charts.places(s, {"pork": "strict"}, [], NOW) == []


def test_something_they_would_rather_avoid_is_shown_with_a_note():
    got = charts.fits(ITEMS, CHILI, {"soy": "prefer"})
    assert [i["avoid"] for i in got] == [[], ["soy"], [], []]


def test_a_menu_keeps_what_fits_apart_from_what_to_ask():
    s = _stocked(ITEMS)
    got = charts.menu(s, "Chili's", {"dairy": "strict"}, NOW)
    assert [i["name"] for g in got["groups"] for i in g["items"]] == ["Rice", "Chicken", "Carnitas"]
    assert got["ask_first"] == [] and got["ask"] is None and (got["fits"], got["maybe"]) == (3, 0)
    got = charts.menu(s, "Chili's", {"dairy": "strict", "pork": "strict"}, NOW)
    # Marked as having no meat, so there's no pork to ask about.
    assert [i["name"] for g in got["groups"] for i in g["items"]] == ["Rice"]
    assert [i["name"] for g in got["ask_first"] for i in g["items"]] == ["Chicken"]
    assert "doesn't mark pork" in got["ask"] and (got["fits"], got["maybe"]) == (1, 1)
    with pytest.raises(LookupError):
        charts.menu(Store(), "Nowhere", {}, NOW)


@pytest.mark.parametrize("section,short", [
    ("Appetizers Appetizers served with side dipping sauce unless", "Appetizers"), ("Party Platters Party Platters serve 6-8.", "Party Platters"),
    ("Kids Menu Choice of Entree, side", "Kids Menu"), ("Soup & Side", "Soup & Side"), ("Arby\u2019S Cheesesteaks", "Arby\u2019s Cheesesteaks"), ("", "Menu")])
def test_headings_leave_out_the_small_print(section, short):
    assert charts.heading(section) == short


# ---- a chart someone shares -------------------------------------------------
def _brought(monkeypatch, chain="Chili's", made=NOW):
    def read(data, reader):
        if reader != charts.BY_CHAIN[chain].reader:
            raise reading.Unreadable("not this one")
        return reading.Read({"Rice": reading.Item("Rice"), "Bun": reading.Item("Bun", has={"dairy"})}, set())
    monkeypatch.setattr(charts, "about", lambda data: (made, ""))
    monkeypatch.setattr(charts, "read", read)
    monkeypatch.setattr(charts, "check", lambda *a: None)


def test_a_shared_chart_is_read_and_ages_like_any_other(monkeypatch):
    _brought(monkeypatch)
    s = Store()
    s.chart_missed("Chili's", charts.NOT_WELCOME, NOW)
    assert charts.bring(s, b"%PDF", NOW) == {"chain": "Chili's", "items": 2, "made": "2026-12-26"}
    first = charts.listing(s, {}, NOW)[0]
    assert (first["fits"], first["bring"], first["why"]) == (2, True, None)
    late = charts.listing(s, {}, NOW + timedelta(days=46))[0]
    assert late["fits"] == 0 and late["bring"] and "too old" in late["why"]


@pytest.mark.parametrize("data,why", [(b"<html>", "isn't a PDF"), (b"%PDF" + b"x" * charts.MAX_BROUGHT, "too big"), (b"%PDF junk", "isn't a chart")])
def test_a_file_that_is_no_chart_changes_nothing(monkeypatch, data, why):
    _brought(monkeypatch)
    if b"junk" in data:
        def no(*_):
            raise reading.Unreadable("")
        monkeypatch.setattr(charts, "read", no)
    s = Store()
    with pytest.raises(ValueError, match=why):
        charts.bring(s, data, NOW)
    assert s.rows == {}


def test_an_old_file_and_a_chart_the_server_already_keeps_are_refused(monkeypatch):
    _brought(monkeypatch, made=NOW - timedelta(days=900))
    with pytest.raises(ValueError, match="too old"):
        charts.bring(Store(), b"%PDF", NOW)
    _brought(monkeypatch, "Olive Garden")
    s = _stocked([_item("a")], "Olive Garden")
    with pytest.raises(ValueError, match="already keeps"):
        charts.bring(s, b"%PDF", NOW)
    assert s.rows["Olive Garden"]["items"] == [_item("a")]


def test_an_order_goes_when_one_part_of_it_does():
    rotini = [_item("Gluten-Free Rotini", "egg"), _item("Meat Sauce", "soy"), _item("Grilled Chicken")]
    s = _stocked(rotini, "Olive Garden")
    [o] = charts.places(s, STRICT, [], NOW)
    assert o["has"] == "The chart marks egg and soy in this." and o["amounts"]["energy_kcal"] == 810
    assert charts.places(s, {**STRICT, "egg": "strict"}, [], NOW) == [] == charts.places(s, STRICT, ["Olive Garden"], NOW)


def test_every_order_is_from_a_chart_and_never_calls_food_safe():
    ids = [o["id"] for o in charts.ORDERS]
    assert len(ids) == len(set(ids)) and all(o["chain"] in charts.BY_CHAIN for o in charts.ORDERS)
    assert "safe" not in repr(charts.ORDERS + charts.CHARTS).casefold()
    for c in charts.CHARTS:
        assert c.hosts and (c.page or c.file) and len(c.known) >= 2
        assert any(c.known.values()) and any(not v or v != c.columns for v in c.known.values())


def test_the_whole_menu_says_why_something_does_not_fit():
    s = _stocked(ITEMS)
    got = charts.menu(s, "Chili's", {"dairy": "strict"}, NOW)
    every = {i["name"]: i for g in got["all"] for i in g["items"]}
    assert len(every) == len(ITEMS) and got["menu"]
    fits = {i["name"] for g in got["groups"] for i in g["items"]}
    assert {n for n, i in every.items() if i["no"] is None} == fits
    assert {i["no"] for n, i in every.items() if n not in fits} == {"Has dairy"}


def test_a_chart_without_your_allergen_still_shows_its_menu():
    s = _stocked(ITEMS, "Arby's")
    got = charts.menu(s, "Arby's", {"gluten": "strict"}, NOW)
    assert got["groups"] == [] and "gluten" in got["ask"] and got["all"]
    # Not covered isn't the same as free of it, and nothing here claims either.
    assert all(i["no"] is None or "gluten" not in i["no"] for g in got["all"] for i in g["items"])
    s = _stocked([_item("Roll", "wheat"), _item("Tea")], "Arby's")
    got = charts.menu(s, "Arby's", {"gluten": "strict"}, NOW)
    assert [i["no"] for g in got["all"] for i in g["items"]] == ["Has wheat", None]
