"""Changing a recipe already in Tandoor, against an in-memory Tandoor (no
network, no real recipes)."""

import importlib
import sys
import types

import pytest

from test_nutrition_api import CHICKEN, svc  # noqa: F401  (svc is a fixture)

import tandoor_client as tc
import tandoor_edit as te


class RecipeBox(tc.Client):
    """Tandoor's recipe and picture endpoints, in memory. It copies what bites,
    read from the source of Tandoor 2.7.9 to 2.7.12 and drf-writable-nested
    0.7.2: a PATCH unlinks every step, ingredient or keyword missing from a list
    it's given; an entry with an id is changed only where it says so; a food
    sent WITH its id is renamed in every recipe; new entries need all their
    fields; and a picture request without a usable picture clears the old one."""

    def __init__(self):
        self.url = "http://tandoor"
        self.writes = []
        self.foods = {1: "flour", 2: "soy sauce", 3: "salt", 4: "Tamari", 5: "sugar"}
        self.units = {1: "g", 2: "tbsp"}
        self.next_id = 100
        self.media = {}
        self.recipes = {50: {
            "id": 50, "name": "Shortbread", "servings": 20, "servings_text": "cookies", "description": "Crisp.",
            "source_url": "https://example.test/s", "working_time": 15, "waiting_time": 30, "image": None,
            "private": False, "properties": [{"id": 9, "property_type": {"id": 4, "name": "Calories", "unit": "kcal"},
                                              "property_amount": "150.0"}],
            "keywords": [{"id": 1, "name": "dessert"}, {"id": 2, "name": "added by claude"}],
            "steps": [
                {"id": 11, "name": "Dough", "instruction": "Mix.", "time": 5, "order": 0, "file": {"id": 3}, "ingredients": [
                    self._row(21, 1, 1, 200, order=0, note="sifted"), self._row(22, 2, 2, 1, order=1),
                    {**self._row(23, None, None, 0, order=2), "is_header": True, "note": "Topping"},
                    {**self._row(24, 3, None, 0, order=3), "no_amount": True}]},
                {"id": 12, "name": "", "instruction": "Bake.", "time": 12, "order": 1, "file": None, "ingredients": [
                    self._row(25, 5, 1, 0.3333, order=0)]},
                {"id": 13, "name": "", "instruction": "Cool.", "time": 0, "order": 2, "file": None, "ingredients": []}],
        }}

    def _row(self, rid, food, unit, amount, order, note=""):
        return {"id": rid, "food": food, "unit": unit, "amount": amount, "note": note, "order": order,
                "is_header": False, "no_amount": False}

    def _id(self):
        self.next_id += 1
        return self.next_id

    def _named(self, table, value):
        if value is None:
            return None
        if "id" in value:
            table[value["id"]] = value["name"]  # a rename, everywhere
            return value["id"]
        for key, name in table.items():
            if name.casefold() == value["name"].strip().casefold():
                return key
        table[self._id()] = value["name"].strip()
        return self.next_id

    def _ingredient(self, sent, known):
        sent = dict(sent)
        if "id" not in sent and not {"food", "unit", "amount"} <= sent.keys():
            raise tc.TandoorError("Tandoor returned 400: This field is required.", 400)
        for key, table in (("food", self.foods), ("unit", self.units)):
            if key in sent:
                sent[key] = self._named(table, sent[key])
        old = known.get(sent.get("id")) or self._row(self._id(), None, None, 0, 0)
        old.update(sent)
        return old

    def _patch(self, r, body):
        body = dict(body)
        rows = {i["id"]: i for s in r["steps"] for i in s["ingredients"]}
        if "keywords" in body:
            body["keywords"] = [k if "id" in k else {"id": self._id(), "name": k["name"]} for k in body["keywords"]]
        if "steps" in body:
            old, steps = {s["id"]: s for s in r["steps"]}, []
            for sent in body["steps"]:
                if "id" not in sent and "ingredients" not in sent:
                    raise tc.TandoorError("Tandoor returned 400: This field is required.", 400)
                step = old.get(sent.get("id")) or {"id": self._id(), "name": "", "time": 0, "file": None}
                step.update({k: v for k, v in sent.items() if k != "ingredients"})
                if "ingredients" in sent:
                    step["ingredients"] = sorted((self._ingredient(i, rows) for i in sent["ingredients"]),
                                                 key=lambda i: (i["order"], i["id"]))
                steps.append(step)
            body["steps"] = sorted(steps, key=lambda s: (s["order"], s["id"]))
        r.update(body)

    def _out(self, r):
        def names(i):
            return {**i, "food": {"id": i["food"], "name": self.foods[i["food"]]} if i["food"] else None,
                    "unit": {"id": i["unit"], "name": self.units[i["unit"]]} if i["unit"] else None}
        return {**r, "steps": [{**s, "ingredients": [names(i) for i in s["ingredients"]]} for s in r["steps"]]}

    def request(self, method, path, **kwargs):
        parts = path.strip("/").split("/")
        assert parts[0] == "recipe"
        if method != "GET":
            self.writes.append((method, path, kwargs.get("json")))
        if len(parts) == 1:
            if method == "GET":
                return [{"id": r["id"], "name": r["name"], "servings": r["servings"]} for r in self.recipes.values()]
            new = {"id": self._id(), "image": None, "steps": [], "properties": []}
            self.recipes[new["id"]] = new
            self._patch(new, kwargs["json"])
            return self._out(new)
        r = self.recipes.get(int(parts[1]))
        if r is None:
            raise tc.TandoorError(f"Tandoor {method} {path} returned 404: Not found", 404)
        if parts[2:] == ["image"]:
            name, data, kind = (kwargs["files"].get("image") or (None, None, None))
            if data and name.endswith(".jpg") and kind == "image/jpeg":
                r["image"] = f"http://tandoor/media/recipes/{self._id()}.jpg"
                self.media[r["image"]] = (data, kind)
            else:
                r["image"] = None
            return {"image": r["image"]}
        if method == "PATCH":
            self._patch(r, kwargs["json"])
        return self._out(r)

    def image(self, address):
        return self.media.get(address)


@pytest.fixture
def box():
    return RecipeBox()


@pytest.fixture
def cook(svc, box):  # noqa: F811
    svc.tandoor = lambda: box
    return svc


def rows(box, recipe_id=50):
    return [(i.get("ingredient_id"), i.get("header") or i["food"], i.get("amount"), i.get("unit"), i.get("note"))
            for i in tc.get(box, recipe_id)["ingredients"]]


class TestReading:
    def test_a_recipe_shows_the_ids_an_edit_needs_and_whether_it_has_a_picture(self, box):
        r = tc.get(box, 50)
        assert [i["ingredient_id"] for i in r["ingredients"]] == [21, 22, 23, 24, 25]
        assert dict(zip(r["step_ids"], r["steps"])) == {11: "Mix.", 12: "Bake.", 13: "Cool."}
        assert r["has_picture"] is False
        box.recipes[50]["image"] = "/media/a.jpg"
        assert tc.get(box, 50)["has_picture"] is True


class TestEdit:
    def test_details_change_and_everything_else_stays(self, box):
        before = box.request("GET", "recipe/50/")
        out = te.edit_recipe(box, 50, name="Pistachio shortbread", servings=10, working_time_min=20)
        after = box.request("GET", "recipe/50/")
        assert (after["name"], after["servings"], after["working_time"]) == ("Pistachio shortbread", 10, 20)
        assert {k: v for k, v in after.items() if k not in ("name", "servings", "working_time")} == \
            {k: v for k, v in before.items() if k not in ("name", "servings", "working_time")}
        assert out["was"] == {"name": "Shortbread", "servings": 20, "working_time_min": 15}
        assert box.writes == [("PATCH", "recipe/50/", {"name": "Pistachio shortbread", "servings": 10,
                                                       "working_time": 20})]

    def test_one_ingredient_changes_and_the_rest_are_untouched(self, box):
        before = box.request("GET", "recipe/50/")
        out = te.edit_recipe(box, 50, ingredients=[{"ingredient_id": 22, "food": "tamari", "amount": 2}])
        assert rows(box) == [(21, "flour", 200, "g", "sifted"), (22, "Tamari", 2, "tbsp", None),
                             (23, "Topping", None, None, None), (24, "salt", None, None, None),
                             (25, "sugar", 0.3333, "g", None)]
        after = box.request("GET", "recipe/50/")
        assert after["steps"][1:] == before["steps"][1:] and after["steps"][0]["file"] == {"id": 3}
        assert after["properties"] == before["properties"]
        assert out["was"] == {"ingredients": [{"ingredient_id": 22, "amount": 1, "unit": "tbsp", "food": "soy sauce",
                                               "note": None}]}

    def test_a_swap_never_renames_the_food_in_other_recipes(self, box):
        te.edit_recipe(box, 50, ingredients=[{"ingredient_id": 22, "food": "coconut aminos"}])
        assert box.foods[2] == "soy sauce" and "coconut aminos" in box.foods.values()

    def test_add_after_one_and_remove_another(self, box):
        out = te.edit_recipe(box, 50, ingredients=[
            {"food": "xanthan gum", "amount": 0.5, "unit": "tsp", "after": 21}, "pepper to taste",
            {"ingredient_id": 22, "remove": True}])
        assert "lost" not in out
        assert [r[1:4] for r in rows(box)] == [("flour", 200, "g"), ("xanthan gum", 0.5, "tsp"), ("Topping", None, None),
                                               ("salt", None, None), ("pepper to taste", None, None),
                                               ("sugar", 0.3333, "g")]
        assert out["was"]["ingredients"][0]["food"] == "soy sauce"

    def test_one_moves_to_another_step_as_itself(self, box):
        out = te.edit_recipe(box, 50, ingredients=[{"ingredient_id": 22, "step_id": 12, "amount": 2}, {"ingredient_id": 24, "step_id": 11}])
        assert [r[:2] for r in rows(box)] == [(21, "flour"), (23, "Topping"), (24, "salt"), (25, "sugar"), (22, "soy sauce")]
        assert rows(box)[4][2] == 2 and "lost" not in out and [i["step_id"] for i in out["was"]["ingredients"]] == [11]
        te.edit_recipe(box, 50, ingredients=[{k: v for k, v in out["was"]["ingredients"][0].items()}])
        assert [r[0] for r in rows(box)] == [21, 23, 24, 22, 25]

    def test_the_order_in_a_step_can_change(self, box):
        out = te.edit_recipe(box, 50, ingredients=[{"ingredient_id": i, "position": n} for n, i in enumerate((24, 22, 21, 23))])
        assert [r[0] for r in rows(box)] == [24, 22, 21, 23, 25] and rows(box)[2][1:5] == ("flour", 200, "g", "sifted")
        assert out["changed"] and out["was"] == {} and "lost" not in out
        # A new one and one from another step, placed among the rest while another goes away.
        te.edit_recipe(box, 50, ingredients=[{"food": "rum", "step_id": 11, "position": 1}, {"ingredient_id": 25, "step_id": 11, "position": 0},
                                             {"ingredient_id": 22, "remove": True}, {"ingredient_id": 24, "position": 2}])
        assert [r[1] for r in rows(box)] == ["sugar", "rum", "salt", "flour", "Topping"]
        box.writes.clear()
        assert te.edit_recipe(box, 50, ingredients=[{"ingredient_id": 25, "position": 0}])["changed"] is False and not box.writes

    def test_new_ones_keep_their_order_and_can_open_a_step(self, box):
        te.edit_recipe(box, 50, ingredients=[{"header": "Dry", "after": 0}, {"food": "cocoa", "amount": 5, "unit": "g", "after": 25},
                                             {"food": "rum", "amount": 1, "unit": "tbsp", "step_id": 12}])
        assert [r[1] for r in rows(box)] == ["Dry", "flour", "soy sauce", "Topping", "salt", "sugar", "cocoa", "rum"]

    def test_to_taste_clears_the_amount_and_an_amount_brings_it_back(self, box):
        te.edit_recipe(box, 50, ingredients=[{"ingredient_id": 22, "amount": None, "unit": None},
                                             {"ingredient_id": 24, "amount": 3, "unit": "g"},
                                             {"ingredient_id": 23, "header": "Glaze"}])
        assert [r[1:4] for r in rows(box)[1:4]] == [("soy sauce", None, None), ("Glaze", None, None), ("salt", 3, "g")]

    def test_steps_change_go_in_between_and_go_away(self, box):
        out = te.edit_recipe(box, 50, steps=[{"step_id": 12, "text": "Bake at 325 F."}, {"text": "Chill.", "after": 11},
                                             "Eat.", {"step_id": 13, "remove": True}])
        r = tc.get(box, 50)
        assert r["steps"] == ["Mix.", "Chill.", "Bake at 325 F.", "Eat."] and r["step_ids"][0] == 11
        assert box.recipes[50]["steps"][2]["time"] == 12 and len(rows(box)) == 5
        assert out["was"] == {"steps": [{"step_id": 12, "text": "Bake."}, {"step_id": 13, "text": "Cool."}]}

    @pytest.mark.parametrize("gone, order", [
        (11, ["sugar", "flour", "soy sauce", "Topping", "salt"]), (12, ["flour", "soy sauce", "Topping", "salt", "sugar"])])
    def test_taking_out_a_step_keeps_its_ingredients(self, box, gone, order):
        assert "lost" not in te.edit_recipe(box, 50, steps=[{"step_id": gone, "remove": True}])
        assert [r[1] for r in rows(box)] == order

    def test_keywords_come_and_go_by_name(self, box):
        te.edit_recipe(box, 50, add_keywords=["Gluten-free", "DESSERT"], remove_keywords=["Added by Claude"])
        assert tc.get(box, 50)["keywords"] == ["dessert", "Gluten-free"]
        assert box.recipes[50]["keywords"][0]["id"] == 1

    def test_nothing_new_writes_nothing(self, box):
        out = te.edit_recipe(box, 50, name="Shortbread", servings=20, ingredients=[{"ingredient_id": 21, "amount": 200}],
                             steps=[{"step_id": 11, "text": "Mix."}], add_keywords=["dessert"])
        assert out["was"] == {} and out["changed"] is False and box.writes == []

    @pytest.mark.parametrize("change", [
        {}, {"name": " "}, {"name": "x" * 129}, {"servings": 0}, {"servings": 2.5}, {"description": "x" * 513},
        {"working_time_min": -1}, {"ingredients": [{"ingredient_id": 22, "qty": 2}]}, {"ingredients": [{"amount": 2}]},
        {"ingredients": [{"food": "x", "after": 999}]}, {"ingredients": [{"food": "x", "step_id": 999}]},
        {"ingredients": [{"ingredient_id": 22, "food": ""}]}, {"ingredients": [{"ingredient_id": 22, "note": "x" * 257}]},
        {"ingredients": [{"ingredient_id": 22, "header": "Dry"}]}, {"ingredients": [{"ingredient_id": 23, "food": "x"}]},
        {"ingredients": [{"ingredient_id": 22, "amount": "2 cups"}]}, {"ingredients": [{"ingredient_id": 22, "amount": -1}]},
        {"ingredients": [{"ingredient_id": 22, "amount": float("nan")}]},
        {"ingredients": [{"ingredient_id": 22, "amount": 2}, {"ingredient_id": 22, "remove": True}]},
        {"steps": [{"step_id": 11}]}, {"steps": [{"text": ""}]}, {"steps": [{"step_id": i, "remove": True} for i in (11, 12, 13)]},
        {"source_url": "javascript:alert(1)"},
    ])
    def test_a_bad_change_is_refused_before_anything_is_written(self, box, change):
        with pytest.raises(ValueError):
            te.edit_recipe(box, 50, **change)
        assert box.writes == []

    @pytest.mark.parametrize("change", [{"ingredients": [{"ingredient_id": 999, "amount": 1}]},
                                        {"steps": [{"step_id": 999, "text": "x"}]}])
    def test_an_id_from_another_recipe_is_not_found(self, box, change):
        with pytest.raises(LookupError):
            te.edit_recipe(box, 50, **change)
        assert box.writes == []

    def test_says_so_if_tandoor_dropped_something(self, box, monkeypatch):
        # Not seen in Tandoor's source; a safety net for a later version.
        real = box._patch

        def lossy(r, body):
            real(r, body)
            r["steps"][0]["ingredients"].pop(1)
            r["steps"][1]["ingredients"] = []
        monkeypatch.setattr(box, "_patch", lossy)
        out = te.edit_recipe(box, 50, ingredients=[{"ingredient_id": 22, "amount": 2}])
        assert [i["food"] for i in out["lost"]["ingredients"]] == ["soy sauce", "sugar"]


class TestEditService:
    def test_an_edit_answers_with_the_recipe_as_it_is_now(self, cook):
        out = cook.tandoor_edit(50, name="Cookies")
        assert out["recipe"]["name"] == "Cookies" and out["was"] == {"name": "Shortbread"}
        assert "next_step" not in out

    @pytest.mark.parametrize("change, stale", [
        ({"ingredients": [{"ingredient_id": 22, "food": "tamari"}]}, True), ({"servings": 10}, True),
        ({"ingredients": [{"ingredient_id": 25, "remove": True}]}, True), ({"ingredients": ["pepper"]}, True),
        ({"ingredients": [{"ingredient_id": 22, "note": "low sodium"}]}, False), ({"steps": ["Eat."]}, False)])
    def test_flags_nutrients_that_no_longer_fit(self, cook, change, stale):
        cook.store.add_recipe("Shortbread", 20, None, None, [{"food_id": CHICKEN["fdcId"], "grams": 1}], tandoor_id=50)
        assert ("add_recipe" in cook.tandoor_edit(50, **change).get("next_step", "")) is stale

    def test_changing_it_in_the_app(self, cook, box):
        cook.store.add_recipe("Shortbread", 20, None, None, [{"food_id": CHICKEN["fdcId"], "grams": 1}], tandoor_id=50)
        seen = [21, 22, 23, 24, 25]
        moved = cook.change_ingredients(50, seen, [{"ingredient_id": 21, "step_id": 12}])
        assert [[i.get("food") or i["header"] for i in s["ingredients"]] for s in moved["steps"]] == [
            ["soy sauce", "Topping", "salt"], ["sugar", "flour"], []]
        assert moved["nutrients_old"] is False and moved["lost"] == []  # the same food, so the same nutrients
        changed = cook.change_ingredients(50, seen, [
            {"ingredient_id": 22, "amount": 0.5}, {"food": "soy sauce", "amount": 0.5, "unit": "tbsp", "note": "", "step_id": 13}])
        assert changed["nutrients_old"] is True and changed["steps"][2]["ingredients"][0]["amount"] == 0.5
        # The first answer was lost and the phone sends it again: nothing is added twice.
        with pytest.raises(ValueError, match="changed since you opened it"):
            cook.change_ingredients(50, seen, [{"food": "soy sauce", "amount": 0.5, "unit": "tbsp", "note": "", "step_id": 13}])
        cook.store.add_recipe("Shortbread", 20, None, None, [{"food_id": CHICKEN["fdcId"], "grams": 2}], tandoor_id=50)
        assert cook.recipe_page(50)["nutrients_old"] is False

    def test_a_page_ends_with_one_servings_nutrition(self, cook):
        assert cook.recipe_page(50)["nutrition"] == [{"label": "Calories", "amount": 150.0, "unit": "kcal"}]  # what Tandoor says
        for grams in (999, 200):  # the newest counts
            cook.store.add_recipe("Shortbread", 20, None, None, [{"food_id": CHICKEN["fdcId"], "grams": grams}], tandoor_id=50)
        got = {n["key"]: n for n in cook.recipe_page(50)["nutrition"]}
        newest = max(cook.store.recipes_for_tandoor([50])[50])
        protein = cook._per_serving(cook.store.get_recipe(newest)).amounts["protein_g"]
        assert protein > 0 and got["protein_g"]["amount"] == pytest.approx(protein, abs=.01)
        assert got["protein_g"]["target"] and got["sodium_mg"]["risk_reduction_level"] and "low" not in str([n["flag"] for n in got.values()])

    def test_suggestions_read_the_recipe_again(self, cook):
        cook._tandoor_cache = (1e12, [])
        cook.tandoor_edit(50, name="Cookies")
        assert cook._tandoor_cache is None


class TestTools:
    """The MCP wrappers, with a stand-in for FastMCP (not installed here)."""

    @pytest.fixture
    def tools(self, cook, monkeypatch):
        found = {}

        class FastMCP:
            def __init__(self, *args, **kwargs):
                pass

            def tool(self, **kwargs):
                return lambda fn: found.setdefault(fn.__name__, fn)
        parts = {"fastmcp": {"FastMCP": FastMCP}, "fastmcp.exceptions": {"ToolError": type("ToolError", (Exception,), {})},
                 "fastmcp.utilities": {}, "fastmcp.utilities.types": {"Image": dict}}
        for name, attrs in parts.items():
            module = types.ModuleType(name)
            vars(module).update(attrs)
            monkeypatch.setitem(sys.modules, name, module)
        monkeypatch.delitem(sys.modules, "nutrition_mcp", raising=False)
        module = importlib.import_module("nutrition_mcp")
        module.build_mcp(lambda: cook)
        yield found, module.ToolError
        sys.modules.pop("nutrition_mcp", None)

    def test_an_edit_and_a_mistake(self, tools):
        found, tool_error = tools
        out = found["tandoor_edit_recipe"](50, name="Cookies", ingredients=[{"ingredient_id": 21, "amount": 250}])
        assert out["recipe"]["name"] == "Cookies" and out["recipe"]["ingredients"][0]["amount"] == 250
        with pytest.raises(tool_error, match="nothing to change"):
            found["tandoor_edit_recipe"](50)

    def test_pictures(self, tools, cook, monkeypatch):
        found, _ = tools
        monkeypatch.setattr(cook, "tandoor_set_picture", lambda *args: args)
        monkeypatch.setattr(cook, "tandoor_picture", lambda tandoor_id: b"jpeg")
        assert found["tandoor_set_picture"](50, copy_from=52) == (50, None, 52)
        assert found["tandoor_get_picture"](50) == {"data": b"jpeg", "format": "jpeg"}


def test_units_go_by_the_name_the_recipes_use():
    box = types.SimpleNamespace(list=lambda path: [{"name": "Teaspoon"}, {"name": "cup"}, {"name": "kosher"}])
    got = tc.unit_names(box)
    assert got["volume"][:3] == ["Teaspoon", "tbsp", "cup"] and "kosher" not in str(got) and set(got) == {"count", "weight", "volume"}
