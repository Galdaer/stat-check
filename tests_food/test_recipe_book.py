"""Recipes, the meal plan and the pantry without Tandoor."""
import base64
import io
import json

import pytest
from test_nutrition_api import MemoryStore, FakeFdc

import nutrition_service
import recipe_book as rb
import recipe_page
import tandoor_picture as pictures

SOUP = {"name": "Leek soup", "servings": 4, "ingredients": [{"food": "leeks", "amount": 2}, {"food": "olive oil", "amount": 1, "unit": "tbsp"}, "salt to taste"],
        "steps": ["Soften the leeks in the olive oil.", "Add the salt and simmer."]}


@pytest.fixture
def home():
    store = MemoryStore()
    book = rb.Book(store)
    return nutrition_service.NutritionService(store, FakeFdc(), tandoor=lambda: book)


def _day(n):
    return (nutrition_service.today() + nutrition_service.timedelta(days=n)).isoformat()


def test_a_recipe_is_kept_found_and_edited(home):
    assert home.unmatched() == []  # read before there was anything
    made = home.tandoor_add(SOUP)
    assert [r["name"] for r in home.unmatched()] == ["Leek soup"]
    assert made["created"] and made["id"] >= rb.FIRST_ID
    assert not home.tandoor_add(SOUP)["created"]  # the same name again
    assert [r["name"] for r in home.tandoor_find("LEEK")] == ["Leek soup"] and home.tandoor_find("beef") == []
    got = home.tandoor_get(made["id"])
    assert got["servings"] == 4 and [i["food"] for i in got["ingredients"]] == ["leeks", "olive oil", "salt to taste"]
    assert len(got["steps"]) == 2 and len(set(got["step_ids"])) == 2
    leeks = got["ingredients"][0]["ingredient_id"]
    out = home.tandoor_edit(made["id"], servings=6, ingredients=[{"ingredient_id": leeks, "amount": 3}], add_keywords=["winter"])
    assert "lost" not in out
    now = home.tandoor_get(made["id"])
    assert [i["food"] for i in now["ingredients"]] == ["leeks", "olive oil", "salt to taste"] and now["steps"] == got["steps"]
    assert (now["servings"], now["ingredients"][0]["amount"], now["ingredients"][0]["ingredient_id"]) == (6, 3, leeks) and "winter" in now["keywords"]
    oil = now["ingredients"][1]["ingredient_id"]
    home.tandoor_edit(made["id"], ingredients=[{"ingredient_id": oil, "remove": True}])
    assert [i["food"] for i in home.tandoor_get(made["id"])["ingredients"]] == ["leeks", "salt to taste"]
    with pytest.raises((LookupError, rb.TandoorError)):
        home.tandoor_get(5)


def test_the_plan(home):
    soup = home.tandoor_add(SOUP)["id"]
    [meal] = home.plan_meals([{"date": _day(1), "meal": "dinner", "tandoor_id": soup, "servings": 2}])
    assert meal["result"] == "added" and meal["name"] == "Leek soup" and meal["time"] == "18:00"
    assert home.plan_meals([{"date": _day(1), "meal": "Dinner", "tandoor_id": soup}])[0]["result"] == "unchanged"
    moved = home.change_planned_meal(meal["plan_id"], day=_day(2), meal="Lunch")
    assert (moved["date"], moved["meal"], moved["servings"]) == (_day(2), "Lunch", 2)
    assert [m["name"] for m in home.meal_plan(None, 7)["meals"]] == ["Leek soup"]
    with pytest.raises(LookupError):
        home.plan_meals([{"date": _day(1), "meal": "Dinner", "tandoor_id": 77}])
    with pytest.raises(ValueError, match="Breakfast, Lunch, Snack, Dinner"):
        home.plan_meals([{"date": _day(1), "meal": "Brunch", "title": "Eggs"}])
    assert home.remove_planned_meal(meal["plan_id"])["removed"] and not home.remove_planned_meal(meal["plan_id"])["removed"]


def test_the_pantry(home):
    assert home.pantry() == {**home.pantry(), "items": [], "locations": ["Fridge", "Freezer", "Pantry"]}
    [rice] = home.stock_pantry([{"food": "rice", "amount": 2, "unit": "lb", "location": "pantry"}])
    assert rice["result"] == "added" and home.stock_pantry([{"food": "Rice", "amount": 2, "unit": "lb", "location": "Pantry"}])[0]["result"] == "unchanged"
    home.stock_pantry([{"food": "milk", "amount": 1, "location": "Garage fridge", "use_by": _day(1)}])
    assert [i["food"] for i in home.pantry()["items"]] == ["milk", "rice"] and "Garage fridge" in home.pantry()["locations"]
    home.update_pantry([{"entry_id": rice["entry_id"], "amount": 0}])
    assert [i["food"] for i in home.pantry()["items"]] == ["milk"]
    with pytest.raises(LookupError):
        home.update_pantry([{"entry_id": 9, "amount": 1}])


def test_a_picture_is_shown_and_replaced(home):
    from PIL import Image

    def jpeg(color):
        out = io.BytesIO()
        Image.new("RGB", (40, 30), color).save(out, "JPEG")
        return out.getvalue()
    book, soup = home.tandoor(), home.tandoor_add(SOUP)["id"]
    seen = []
    for color in ("red", "blue"):
        book.request("PUT", f"recipe/{soup}/image/", files={"image": ("x.jpg", jpeg(color), "image/jpeg")})
        address = book.request("GET", f"recipe/{soup}/")["image"]
        assert book.image(address)[1] == "image/jpeg"
        seen.append(address)
    assert seen[0] != seen[1] and len(home.store.book_rows("picture")) == 1
    assert book.image("/media/other.jpg") is None


PAGE = """<html><script type="application/ld+json">{"@context":"https://schema.org","@graph":[{"@type":"WebPage"},{"@type":["Recipe"],
"name":"Oat &amp; seed bars","recipeYield":["8","8 bars"],"prepTime":"PT15M","cookTime":"PT1H5M","image":[{"url":"https://example.com/a.jpg"}],
"recipeIngredient":["1 \u00bd cups (150 g) rolled oats, toasted","2-3 tbsp honey","1 egg","2 cloves garlic","Pinch of salt","3 large eggs"],
"recipeInstructions":[{"@type":"HowToSection","itemListElement":[{"@type":"HowToStep","text":"Mix the <b>oats</b>."},{"@type":"HowToStep","text":"Bake."}]}]}]}</script></html>"""


def test_a_web_page_is_read():
    got = recipe_page.read(PAGE, "https://example.com/bars")
    assert (got["name"], got["servings"], got["working_time"], got["waiting_time"]) == ("Oat & seed bars", 8, 15, 65)
    assert [s["instruction"] for s in got["steps"]] == ["Mix the oats.", "Bake."]
    rows = [(i["amount"], (i["unit"] or {}).get("name"), i["food"]["name"], i["note"]) for i in got["steps"][0]["ingredients"]]
    assert rows == [(1.5, "cups", "rolled oats", "(150 g), toasted"), (2, "tbsp", "honey", "2-3"), (1, None, "egg", ""), (2, "cloves", "garlic", ""),
                    (0, None, "Pinch of salt", ""), (3, None, "large eggs", "")]
    for page in ("<p>No recipe</p>", '<script type="application/ld+json">{oops</script>', '<script type="application/ld+json">{"@type":"Recipe","name":"x"}</script>'):
        assert recipe_page.read(page, "u") is None


def test_adding_from_an_address(home, monkeypatch):
    def fetch(url, page=False, until=None):
        if not page:
            raise ValueError("no picture")
        return PAGE.encode()
    monkeypatch.setattr(pictures, "fetch", fetch)
    got = home.tandoor_import_url("https://example.com/bars")
    assert got["created"] and got["name"] == "Oat & seed bars" and got["image"] is False
    assert not home.tandoor_import_url("https://example.com/bars/")["created"]
    monkeypatch.setattr(pictures, "fetch", lambda url, page=False: b"<p>hi</p>")
    with pytest.raises(rb.BookError, match="by hand"):
        home.tandoor_import_url("https://example.com/other")


def test_everything_kept_is_plain_json(home):
    home.tandoor_add(SOUP)
    assert json.loads(json.dumps(home.store.book_rows("recipe")))


def test_ingredients_change_from_the_app(home):
    made = home.tandoor_add(SOUP)["id"]
    page = home.recipe_page(made)
    ids = {i["food"]: i["id"] for s in page["steps"] for i in s["ingredients"]}
    second = page["steps"][1]["id"]
    now = home.change_ingredients(made, list(ids.values()), [
        {"ingredient_id": ids["olive oil"], "step_id": second}, {"ingredient_id": ids["leeks"], "amount": 1},
        {"food": "leeks", "amount": 1, "unit": None, "note": "", "step_id": second}])
    assert [i["food"] for i in now["steps"][1]["ingredients"]][-2:] == ["olive oil", "leeks"]
    assert sum(i["amount"] or 0 for s in now["steps"] for i in s["ingredients"] if i["food"] == "leeks") == 2
    assert home.recipe_units()["volume"][1] == "tbsp"


TYPED = dict(name="Leek pasta", servings=4, ingredients="""\u2022 1 \u00bd lb leeks, sliced
- 2 tbsp olive oil

For the topping:
\u00bd cup breadcrumbs
salt""", steps="""1. Soften the leeks in the olive oil.
2) Toast the breadcrumbs and scatter them over.""", description="", working_time_min=20, waiting_time_min=0)


def test_a_price_is_not_a_note():
    got = recipe_page.ingredient("2 Tbsp butter (softened) ($0.20)", 0)
    assert (got["food"]["name"], got["note"]) == ("butter", "(softened)")


def test_one_typed_as_text_becomes_a_recipe_to_cook_from(home):
    made = home.write_recipe(**TYPED)
    assert made["created"] and home.write_recipe(**TYPED) == {**made, "created": False}  # the same tap twice
    page = home.recipe_page(made["id"])
    assert [s["text"] for s in page["steps"]] == ["Soften the leeks in the olive oil.", "Toast the breadcrumbs and scatter them over."]
    one, two = ([(i["amount"], i["unit"], i["food"], i["note"]) for i in s["ingredients"]] for s in page["steps"])
    assert one == [(1.5, "lb", "leeks", "sliced"), (2, "tbsp", "olive oil", None)]
    assert two == [(0.5, "cup", "breadcrumbs", "for the topping"), (None, None, "salt", "for the topping")]
    assert (page["servings"], page["working_minutes"], page["can_delete"]) == (4, 20, True)
    assert "added by claude" not in home.tandoor_get(made["id"])["keywords"]
    with pytest.raises(ValueError, match="at least one ingredient"):
        home.write_recipe(**{**TYPED, "name": "Air", "ingredients": "\n For the sauce:\n"})
    assert recipe_page.typed_steps("Step 1\nBoil 2 eggs.\nPeel.\n\nStep 2: Mash them.") == ["Boil 2 eggs.\nPeel.", "Mash them."]
    assert recipe_page.typed_steps("1.\nBoil\n12 eggs go in") == ["Boil", "12 eggs go in"]


def test_everything_about_one_is_changed_in_one_save(home):
    rid = home.write_recipe(**TYPED)["id"]
    a, b = [s["id"] for s in home.recipe_page(rid)["steps"]]
    now = home.change_recipe(rid, [a, b], [{"step_id": a, "text": "Fry the leeks."}, {"step_id": b, "remove": True}, {"text": "Serve."}], name="Leeks", servings=2)
    assert (now["name"], now["servings"], [s["text"] for s in now["steps"]]) == ("Leeks", 2, ["Fry the leeks.", "Serve."])
    assert sorted(i["food"] for s in now["steps"] for i in s["ingredients"]) == ["breadcrumbs", "leeks", "olive oil", "salt"]  # none lost with its step
    with pytest.raises(ValueError, match="changed since you opened it"):
        home.change_recipe(rid, [a, b], [], name="Old page")


def test_deleting_one_leaves_its_meals_on_the_plan(home):
    rid = home.write_recipe(**TYPED)["id"]
    home.plan_meals([{"date": _day(1), "meal": "Dinner", "tandoor_id": rid, "servings": 2}])
    assert home.delete_recipe(rid) == {"deleted": rid} and home.dishes() == []
    assert [m["name"] for m in home.meal_plan(None, 7)["meals"]] == ["Leek pasta"]
    with pytest.raises(rb.TandoorError) as e:
        home.recipe_page(rid)
    assert e.value.status_code == 404
    with pytest.raises(ValueError, match="in Tandoor"):
        home.delete_recipe(14)


def test_the_list_has_every_recipe_and_says_what_does_not_fit(home):
    home.write_recipe(**TYPED)
    home.tandoor_add(SOUP)
    home.set_food_settings({"diet": {"gluten": "strict"}, "never_eat": ["leeks"]})
    pasta, soup = home.dishes()
    assert pasta["diet"] == {"verdict": "no", "foods": ["breadcrumbs"]} and pasta["never"] and not pasta["has_picture"]
    assert soup["name"] == "Leek soup" and (soup["diet"] or {}).get("verdict") != "no"


def test_tags_are_set_on_one_recipe_and_changed_on_all(home):
    a, b = home.write_recipe(**TYPED)["id"], home.tandoor_add({**SOUP, "keywords": ["Soups", "www.example.test"]})["id"]
    seen = [s["id"] for s in home.recipe_page(a)["steps"]]
    assert home.change_recipe(a, seen, [], tags=["quick", "soup"])["tags"] == ["quick", "soup"]
    assert home.change_recipe(a, seen, [], tags=["Quick", "winter"])["tags"] == ["quick", "winter"]  # the same tag in other letters stays
    assert {d["name"]: d["tags"] for d in home.dishes()}["Leek pasta"] == ["quick", "winter"]
    assert home.change_tag("www.example.test") == {"changed": 1} and "www.example.test" not in home.recipe_page(b)["tags"]
    home.change_recipe(a, seen, [], tags=["quick", "soup"])
    assert home.change_tag("Soups", "soup") == {"changed": 1} and "soup" in home.recipe_page(b)["tags"]
    assert home.change_tag("soup", "Soup") == {"changed": 2} and "Soup" in home.recipe_page(a)["tags"]
    assert home.change_recipe(a, seen, [], tags=[])["tags"] == []
    with pytest.raises(LookupError, match="No recipe has that tag"):
        home.change_tag("soups")


GALLERY = """<meta property="og:image" content="/up/bars.jpg"><meta name="twitter:image" content="https://example.com/up/bars-1200x800.jpg">
<script type="application/ld+json">{"@type":"Recipe","image":["https://example.com/up/bars-225x225.jpg","https://example.com/up/bars-1200x800.jpg"]}</script>
<img src="/theme/logo.png"><img src="data:image/gif;base64,xx" data-src='/up/mixing.jpg?w=300' width="600"><img src="/up/tiny.jpg" width=80>
<img alt="a > b" srcset="/up/tray-300x200.jpg 300w, /up/tray-900x600.jpg 900w" src="/up/tray-300x200.jpg"><img src="/cdn?id=7"><img src="/cdn?id=8"><img src="/x.svg">
<noscript><img src="/up/mixing.jpg"></noscript><img src="https://secure.gravatar.com/a.jpg"><img src="//img.example.net/pan.webp"><img>"""


def test_the_pictures_on_a_page_are_found_once_each():
    assert recipe_page.pictures(GALLERY, "https://example.com/bars/") == [
        "https://example.com/up/bars.jpg", "https://example.com/up/mixing.jpg?w=300", "https://example.com/up/tray-900x600.jpg",
        "https://example.com/cdn?id=7", "https://example.com/cdn?id=8", "https://img.example.net/pan.webp"]
    legacy = "https://example.com/legacy-id-12_8-ad36e3b.jpg"
    assert recipe_page.pictures(f'<img src="{legacy}?resize=440,400"><img srcset="/a.jpg?r=9,8 279w,https://example.com/b.jpg?r=1,2 600w"><img src="/BigLogoWhite.png"><img src="/x/ad-1.jpg">'
                                '<img srcset="/c.jpg">', "https://example.com/r/") == [
        legacy + "?resize=440,400", "https://example.com/b.jpg?r=1,2", "https://example.com/c.jpg"]
    assert recipe_page.pictures("<img src='http://[bad'><p>", "https://example.com/") == []


def test_a_picture_is_picked_from_the_page_sent_or_taken_off(home, monkeypatch):
    from PIL import Image

    def png(color, side=600):
        out = io.BytesIO()
        img = Image.new("RGB", (side, side), color)
        img.paste(Image.effect_noise((side // 2, side // 2), 60), (side // 2, side // 2))  # a plain one is taken for a blank
        img.save(out, "PNG")
        return out.getvalue()
    red = png("red")
    there = {"https://example.com/up/bars.jpg": red, "https://example.com/up/mixing.jpg?w=300": red,
             "https://example.com/up/tray-900x600.jpg": png("blue"), "https://example.com/cdn?id=7": png("green", 100)}

    def fetch(url, page=False, until=None):
        if page:
            return (PAGE + GALLERY).encode()
        if url not in there:
            raise ValueError("gone")
        return there[url]
    monkeypatch.setattr(pictures, "fetch", fetch)
    got = home.recipe_from_link("https://example.com/bars")
    assert got["created"] and got["pictures"] == 7  # with the one its recipe data names
    n = got["id"]
    offered = home.recipe_pictures(n)["pictures"]
    assert [p["url"] for p in offered] == ["https://example.com/up/bars.jpg", "https://example.com/up/tray-900x600.jpg"], "no copies, tiny ones or missing ones"
    assert home.set_recipe_picture(n, url=offered[1]["url"]) == {"picture": True}
    blue = home.photo(f"recipe:t{n}")
    assert Image.open(io.BytesIO(blue[0])).getpixel((5, 5))[2] > 200
    home.set_recipe_picture(n, photo=base64.b64encode(there["https://example.com/up/bars.jpg"]).decode())
    assert Image.open(io.BytesIO(home.photo(f"recipe:t{n}")[0])).getpixel((5, 5))[0] > 200
    for wrong in ({"photo": "not base64!"}, {"photo": base64.b64encode(b"text").decode()}, {"url": "https://example.com/gone.jpg"}, {"url": "https://a.test/b", "photo": "x"}):
        with pytest.raises(ValueError):
            home.set_recipe_picture(n, **wrong)
    assert home.recipe_page(n)["has_picture"], "a wrong one leaves the old one"
    assert home.set_recipe_picture(n) == {"picture": False} and not home.recipe_page(n)["has_picture"]
    assert home.set_recipe_picture(n) == {"picture": False} and not home.store.book_rows("picture")
    with pytest.raises(LookupError):
        home.photo(f"recipe:t{n}")
    with pytest.raises(LookupError, match="no web page"):
        home.recipe_pictures(home.write_recipe(**TYPED)["id"])
