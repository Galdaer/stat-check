"""Recipe pages with no data for recipe apps, read by their headings. The pages here are made up."""

import pytest
import recipe_page
import tandoor_picture
from said import Said

PAGE = """<!doctype html><html><head><title>Leek broth | A Blog</title><script>var x = "<h3>Ingredients</h3>";</script></head><body>
<nav><ul><li>Ingredients</li><li>Soups</li><li>Breads</li></ul></nav><h1>Leek &amp; onion broth</h1>
<div class="servings"><span>Servings:</span> {makes}</div><a href="#">Print</a>
<div class="about">I like leeks. Preparation is easy.</div>
<h3>INGREDIENTS</h3><ul>
<li itemprop="ingredients"><span><span>3 </span><span>pounds </span></span><span></span> <span>leeks, chopped</span></li>
<li><p>1/2 head of garlic</p></li><!-- <li>an old one</li> --></ul><h4>For the top</h4><ul><li>4 or 5 sprigs of thyme</li></ul>
<h3>Instructions</h3><p>Put it all in a pot<span> with water.</span></p><p>Simmer for an hour.</p>
<div><a href="/more">Basic preparations</a></div><h2>Related recipes</h2><ul><li>Something else entirely</li></ul></body></html>"""


def read(makes="3&nbsp;quarts", page=PAGE):
    return recipe_page.guess(page.replace("{makes}", makes))


def test_a_page_is_read_the_way_a_person_would():
    got = read()
    assert got["name"] == "Leek & onion broth"
    assert got["ingredients"].split("\n") == ["3 pounds leeks, chopped", "1/2 head of garlic", "For the top:", "4 or 5 sprigs of thyme"]
    assert got["steps"].split("\n") == ["Put it all in a pot with water.", "Simmer for an hour."]


@pytest.mark.parametrize("said, servings, makes", [("3&nbsp;quarts", None, "3 quarts"), ("4", 4, None), ("6 people", 6, None), ("4 to 6 servings", 4, None),
                                                   ("12 tamales, serving 6 as a snack", None, "12 tamales, serving 6 as a snack"), ("plenty", None, None)])
def test_only_a_number_of_servings_is_one(said, servings, makes):
    got = read(said)
    assert (got["servings"], got["makes"]) == (servings, makes)


@pytest.mark.parametrize("page", ["", "<p>Ingredients</p>", "<h1>Soup</h1><p>Soup has many ingredients.</p>", "<h1>A</h1><h2>Ingredients</h2><p>Buy good ones.</p><h2>Method</h2>",
                                  "<h2>Ingredients</h2><ul><li>rice</li><li>salt</li></ul>", "<h1>A</h1><h2>Ingredients</h2><ul><li>12</li><li>--</li></ul>", "<![bad <h1", "<div>" * 5000])
def test_what_isnt_a_recipe(page):
    assert recipe_page.guess(page) is None


def test_steps_can_be_missing():
    got = recipe_page.guess("<h1>Rub</h1><h2>Ingredients</h2><ul><li>1 tbsp salt</li><li>1 tbsp paprika</li></ul>")
    assert (got["name"], got["steps"]) == ("Rub", "")


def test_either_amount_stays_with_the_note():
    got = recipe_page.ingredient("4 or 5 sprigs of thyme", 0)
    assert (got["amount"], got["unit"], got["food"], got["note"]) == (4, {"name": "sprigs"}, {"name": "thyme"}, "4 or 5")


class TestTheDraft:
    @pytest.fixture
    def svc(self, monkeypatch):
        from nutrition_service import NutritionService

        svc = NutritionService.__new__(NutritionService)

        import tandoor_client
        monkeypatch.setattr(svc, "tandoor_import_url", lambda url: (_ for _ in ()).throw(tandoor_client.TandoorError("That page doesn't list its recipe", 422)))
        self.page = PAGE.replace("{makes}", "4")
        monkeypatch.setattr(tandoor_picture, "fetch", lambda url, page=False, until=None: self.page.encode())
        return svc

    def test_it_comes_back_unsaved(self, svc):
        got = svc.recipe_from_link("https://example.com/broth", draft=True)
        assert got["created"] is False and "id" not in got
        assert got["draft"]["source_url"] == "https://example.com/broth" and got["draft"]["servings"] == 4

    def test_an_app_that_cant_show_one_hears_why(self, svc):
        with pytest.raises(Said):
            svc.recipe_from_link("https://example.com/broth")

    def test_so_does_one_whose_page_has_none(self, svc):
        self.page = "<h1>Hello</h1>"
        with pytest.raises(Said, match="doesn't list"):
            svc.recipe_from_link("https://example.com/broth", draft=True)
