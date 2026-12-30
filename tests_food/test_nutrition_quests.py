"""Quests, levels, the reward, and nutrients estimated for packaged foods."""

import os
import sys
from datetime import date, timedelta

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "../food"))

import nutrition_fill as filling  # noqa: E402
import nutrition_quests as q  # noqa: E402
import nutrition_service as service_module  # noqa: E402
import pytest  # noqa: E402
from nutrition_core import NUTRIENT_KEYS  # noqa: E402
from nutrition_alike import Relatives  # noqa: E402
from nutrition_dri import reference  # noqa: E402
from test_nutrition_api import FakeFdc, MemoryStore, svc  # noqa: E402, F401

ME = reference("male", 40)
MON, TUE, WED = date(2026, 12, 21), date(2026, 12, 22), date(2026, 12, 23)


def n(key, amount, coverage=1.0, target=None):
    return {**ME.assess(key, amount, coverage, True), "key": key, "amount": amount, "coverage": coverage,
            "target": target or ME.targets.get(key)}


DAY = [n("energy_kcal", 2150), n("added_sugars_g", 47), n("sodium_mg", 1980), n("fiber_g", 20),
       n("potassium_mg", 2500), n("ala_g", 0.6, 0.5), n("calcium_mg", 1100)]


class TestChoosing:
    def test_a_gaining_day_low_on_fiber(self):
        got = q.choose(DAY, 2700, True, 73)
        assert [(x["kind"], x["key"]) for x in got] == [("build", "energy_kcal"), ("limit", "added_sugars_g"), ("reach", "fiber_g")]
        assert got[0]["goal"] == 2450 and got[1]["goal"] == 36 and 20 < got[2]["goal"] < 38

    def test_missing_data_is_never_a_quest(self):
        assert "ala_g" not in [x["key"] for x in q.choose([n("ala_g", 0.6, 0.5)], None, False, 73)]

    def test_far_over_a_limit_is_stepped_down(self):
        got = q.choose([n("energy_kcal", 2000), n("added_sugars_g", 100)], None, False, None)
        assert got[0]["goal"] == 75

    def test_the_sugar_limit_is_her_own(self):
        her = {**reference("female", 40).assess("added_sugars_g", 30, 1, True), "key": "added_sugars_g", "amount": 30, "coverage": 1}
        assert q.choose([her], None, False, None)[0]["goal"] == 25
        assert q.choose([n("added_sugars_g", 30)], None, False, None)[0]["goal"] == 36

    def test_a_new_nutrient_goes_before_a_repeat(self):
        day = [n("fiber_g", 10), n("potassium_mg", 2500)]
        assert [x["key"] for x in q.choose(day, None, False, None, ["fiber_g"])] == ["potassium_mg", "fiber_g"]

    def test_nothing_logged_yet(self):
        assert [x["key"] for x in q.choose(None, 2700, True, 73)] == ["water"]

    def test_never_more_than_three(self):
        assert len(q.choose([n(k, 0.1) for k in NUTRIENT_KEYS], 2700, True, 73)) == 3


class TestWinning:
    LIMIT = {"kind": "limit", "key": "added_sugars_g", "goal": 36, "floor": 1900}

    def test_skipping_food_never_wins(self):
        assert q.won(self.LIMIT, {"added_sugars_g": 5, "energy_kcal": 900}, True, True) is False
        assert q.won(self.LIMIT, {"added_sugars_g": 30, "energy_kcal": 2000}, True, True) is True

    def test_what_undoes_a_win(self):
        water, reach = ({"kind": k, "key": k2, "goal": 25, "floor": None} for k, k2 in (("water", "water"), ("reach", "fiber_g")))
        assert q.undone(water, {"water": 24.9}) and not q.undone(water, {"water": 25}) and q.undone(reach, {})
        assert not q.undone(self.LIMIT, {"added_sugars_g": 90, "energy_kcal": 1900}), "a snack logged later never costs points"
        assert q.undone(self.LIMIT, {"added_sugars_g": 5, "energy_kcal": 1899})
        assert not q.undone({"kind": "log", "key": "log", "goal": 1, "floor": None}, {})

    def test_a_limit_waits_for_the_day_to_end(self):
        assert q.won(self.LIMIT, {"added_sugars_g": 5, "energy_kcal": 2500}, True, False) is None

    def test_a_limit_says_the_calories_it_needs(self):
        def say(status, sugar, kcal):
            return q.also_needs({**self.LIMIT, "status": status}, {"added_sugars_g": sugar, "energy_kcal": kcal})
        assert say("open", 8, 1200) == "It also needs at least 1,900 calories that day: 1,200 so far."
        assert q.also_needs({**self.LIMIT, "status": "open"}, None).endswith("1,900 calories that day.")
        assert "stayed under" in say("missed", 8, 1886) and "Today has 1,886" in say("missed", 8, 1886)
        assert say("missed", 40, 1200) == say("won", 8, 2000) == ""  # over the limit, or done
        assert q.also_needs({"kind": "reach", "key": "fiber_g", "goal": 5, "floor": None, "status": "open"}, {}) == ""

    def test_a_day_with_meals_missing_wins_no_limit(self):
        assert q.won(self.LIMIT, {"added_sugars_g": 5, "energy_kcal": 2500}, False, True) is False

    def test_reaching_counts_at_once(self):
        reach = {"kind": "reach", "key": "fiber_g", "goal": 25, "floor": None}
        assert q.won(reach, {"fiber_g": 25}, False, False) is True
        assert q.won(reach, {"fiber_g": 24}, False, False) is None


class TestLevels:
    def test_forty_weeks_at_a_usual_pace(self):
        assert q.level(0)["level"] == 1 and q.level(25)["level"] == 2
        assert 38 * 7 <= q.threshold(40) / 22 <= 42 * 7

    def test_later_levels_take_longer(self):
        gaps = [q.threshold(i + 1) - q.threshold(i) for i in range(1, 40)]
        assert gaps == sorted(gaps) and q.level(10 ** 6) == {"level": 40, "levels": 40, "from": q.threshold(40), "next": None}

    def test_butler_says_no_amounts(self):
        said = q.announcement(["Get 25 g of fiber"], 3)
        assert said == "Quest complete. Your castle has reached level 3."


TEA = {"id": 9, "description": "Tea, iced, bottled, black", "data_type": "Survey (FNDDS)",
       "nutrients": {**{k: 0.5 for k in filling.KEYS}, "energy_kcal": 45, "protein_g": 0, "fat_g": 0, "sugars_g": 11}}
MINE = {"id": -2, "description": "Gold Peak Slightly Sweet Iced Tea", "data_type": "Custom",
        "nutrients": {"energy_kcal": 16.7, "protein_g": 0, "fat_g": 0, "sugars_g": 4.4, "sodium_mg": 1.4}}


class TestFilling:
    @staticmethod
    def find(words):
        return [TEA] if set(words) <= {"iced", "tea"} else []

    def test_tea_is_filled_and_marked(self):
        got = filling.fill(MINE, filling.similar(MINE, self.find))["nutrients"]
        assert got["potassium_mg"] == 0.5 and "potassium_mg" in got.guessed
        assert got["energy_kcal"] == 16.7 and got["sodium_mg"] == 1.4 and "sodium_mg" not in got.guessed

    def test_a_different_food_with_the_same_name_is_not_used(self):
        milky = {**MINE, "nutrients": {**MINE["nutrients"], "protein_g": 4, "fat_g": 3}}
        assert filling.similar(milky, self.find) is None

    def test_a_fortified_product_is_left_unknown(self):
        assert filling.similar({**MINE, "description": "Ka'Chava Vanilla Shake Iced Tea"}, self.find) is None

    def test_diet_tea_is_not_a_match(self):
        diet = {**TEA, "description": "Tea, iced, bottled, black, diet"}
        assert filling.similar(MINE, lambda w: [diet]) is None

    def test_dairy_free_never_borrows_from_dairy(self):
        mine = {"id": -8, "description": "Brand dairy-free Greek yogurt", "data_type": "Custom",
                "nutrients": {"energy_kcal": 90, "protein_g": 9, "fat_g": 4}}
        dairy, almond = ({"id": i, "description": d, "data_type": "SR Legacy", "nutrients": dict(mine["nutrients"])}
                         for i, d in ((1, "Yogurt, Greek, whole milk"), (2, "Yogurt, almond milk")))
        assert filling.similar(mine, lambda w: [dairy]) is None
        assert filling.similar(mine, lambda w: [dairy, almond]) is almond
        assert filling.stand_in(mine) == 2707570

    def test_usda_gaps_are_filled_by_hand_picked_foods_and_marks_add_up(self):
        tea = {"id": 2710517, "description": "Tea, iced", "data_type": "Survey (FNDDS)", "nutrients": {"iron_mg": 0.1}}
        assert filling.stand_in(tea) == 173227 and filling.stand_in({**tea, "id": 5}) is None
        once = filling.fill(tea, {"description": "A", "nutrients": {"iron_mg": 9, "zinc_mg": 1}})
        twice = filling.fill(once, {"description": "B", "nutrients": {"zinc_mg": 9, "manganese_mg": 2}})["nutrients"]
        assert twice == {"iron_mg": 0.1, "zinc_mg": 1, "manganese_mg": 2}
        assert twice.guessed == {"zinc_mg", "manganese_mg"} and twice.like == "A"


def usda(fid, name, kcal=52, protein=0.3, fat=0.2, **more):
    return {"id": fid, "description": name, "data_type": "SR Legacy", "source": "fdc", "portions": [],
            "nutrients": {"energy_kcal": kcal, "protein_g": protein, "fat_g": fat, "fiber_g": 2, **more}}


class TestAlike:
    """Gaps nobody has to look after."""
    @staticmethod
    def guess(food, others, missing=("vit_k_ug", "zinc_mg"), product=False):
        filler = [usda(1000 + i, f"Filler {chr(97 + i)}{chr(98 + i)}", 300, 20, 20) for i in range(20)]
        return Relatives(others + filler).guess(food, missing, product)

    def test_the_middle_of_relatives_that_agree(self):
        others = [usda(i, f"Apples, raw, {k}, with skin", vit_k_ug=v) for i, k, v in ((2, "fuji", 2), (3, "red", 3), (4, "green", 4))]
        got, like = self.guess(usda(1, "Apples, raw, gala, with skin"), others)
        assert got == {"vit_k_ug": 3} and like.startswith("Apples")

    def test_relatives_that_disagree_leave_it_unknown(self):
        others = [usda(2, "Apples, raw, fuji", vit_k_ug=2), usda(3, "Apples, raw, red", vit_k_ug=90)]
        assert self.guess(usda(1, "Apples, raw, gala"), others)[0] == {}

    def test_dried_juiced_and_enriched_are_other_things(self):
        for name in ("Apples, dried", "Apple juice", "Apples, raw, fortified", "Apples, babyfood"):
            assert self.guess(usda(1, "Apples, raw, gala"), [usda(2, name, vit_k_ug=2)])[0] == {}, name

    def test_another_make_up_is_another_food(self):
        assert self.guess(usda(1, "Apples, raw, gala"), [usda(2, "Apples, raw", 250, 8, 20, vit_k_ug=2)])[0] == {}

    def test_a_product_is_matched_past_its_brand_but_not_on_what_is_added(self):
        cream = usda(1, "Kroger Chocolate Ice Cream", 200, 4, 10)
        assert self.guess(cream, [usda(2, "Ice creams, chocolate", 205, 4, 11, zinc_mg=.5)], product=True)[0] == {"zinc_mg": .5}
        butter = usda(1, "Brand Plant Butter with Avocado Oil", 700, 0, 78)
        assert self.guess(butter, [usda(2, "Oil, avocado", 700, 0, 78, vit_k_ug=1)], product=True)[0] == {}

    def test_dairy_free_never_borrows_from_dairy(self):
        mine = usda(1, "Brand dairy-free yogurt", 90, 4, 4)
        assert self.guess(mine, [usda(2, "Yogurt", 90, 4, 4, zinc_mg=1)], product=True)[0] == {}

    def test_the_service_does_it_by_itself_and_marks_it(self):
        store = MemoryStore()
        for f in [usda(1, "Pears, raw, bosc", zinc_mg=.1), usda(2, "Pears, raw, green", zinc_mg=.1, vit_k_ug=4)]:
            store.foods[f["id"]] = f
        got = service_module.NutritionService(store, FakeFdc())._foods([1])[1]["nutrients"]
        assert got["vit_k_ug"] == 4 and "vit_k_ug" in got.guessed and "zinc_mg" not in got.guessed

    def test_a_fortified_product_waits_for_its_label(self):
        assert filling.altered({"description": "Ka'Chava Vanilla Shake", "data_type": "Custom"})
        assert not filling.altered({"description": "Shake", "data_type": "SR Legacy"})


class TestService:
    def at(self, monkeypatch, day):
        monkeypatch.setattr(service_module, "today", lambda: day)

    def food(self, svc, **amounts):  # noqa: F811
        return svc.store.add_custom_food("Stew protein", {"energy_kcal": 100, "protein_g": 5, "fat_g": 3, "fiber_g": 1,
                                                          "sodium_mg": 50, "added_sugars_g": 1, **amounts}, [])

    def eat(self, svc, food, grams, day, meals=("breakfast", "lunch", "dinner")):  # noqa: F811
        for m in meals:
            svc.log_intake(food_id=food, grams=grams, meal=m, eaten_on=day.isoformat(), confirmed=True)

    def test_a_day_from_offer_to_win(self, svc, monkeypatch):  # noqa: F811
        said = []
        svc.announce = said.append
        svc.store.set_food_setting("quest_announce", True)
        self.at(monkeypatch, MON)
        food = self.food(svc)
        self.eat(svc, food, 700, MON)
        self.at(monkeypatch, TUE)
        got = svc.quests()
        fiber = next(x for x in got["today"] if x["key"] == "fiber_g")
        assert fiber["status"] == "open" and got["tomorrow"] == []
        before = got["points"]
        self.eat(svc, food, 1200, TUE)
        after = svc.quests()
        assert next(x for x in after["today"] if x["key"] == "fiber_g")["status"] == "won"
        assert after["points"] > before and after["tomorrow"] and any("Quest" in s or "quests" in s for s in said)
        heard = len(said)
        svc.quests()
        assert len(said) == heard  # once only

    def test_a_win_from_the_app_stays_in_the_app(self, svc, monkeypatch):  # noqa: F811
        said, won = [], []
        svc.announce = said.append
        svc.store.set_food_setting("quest_announce", True)
        self.at(monkeypatch, MON)
        food = self.food(svc)
        self.eat(svc, food, 700, MON)
        self.at(monkeypatch, TUE)
        svc.quests()
        said.clear()
        token = q.APP_WINS.set(won)
        try:
            self.eat(svc, food, 1200, TUE)
        finally:
            q.APP_WINS.reset(token)
        assert said == [] and any("fiber" in t for w in won for t in w["titles"])

    def test_the_dog_has_a_name(self, svc):  # noqa: F811
        assert svc.quests()["dog"] is None
        svc.set_food_settings({"dog_name": "  Good   boy "})
        assert svc.quests()["dog"] == "Good boy"
        svc.set_food_settings({"dog_name": " "})
        assert svc.quests()["dog"] is None

    def test_a_correction_takes_a_win_back(self, svc, monkeypatch):  # noqa: F811
        self.at(monkeypatch, MON)
        food = self.food(svc)
        self.eat(svc, food, 700, MON)
        self.at(monkeypatch, TUE)
        svc.quests()
        self.eat(svc, food, 1200, TUE)
        won = svc.quests()
        eaten = max(svc.store.log)
        svc.undo_intake(eaten)
        less = svc.quests()
        fiber = next(x for x in less["today"] if x["key"] == "fiber_g")
        assert fiber["status"] == "open" and less["points"] < won["points"]
        self.eat(svc, food, 1200, TUE, ("dinner",))
        assert svc.quests()["points"] == won["points"], "won again once it's really reached"

    def test_a_drink_logged_twice(self, svc, monkeypatch):  # noqa: F811
        said = []
        svc.announce = said.append
        svc.store.set_food_setting("quest_announce", True)
        self.at(monkeypatch, TUE)
        svc.store.add_quests(TUE, [{"kind": "log", "key": "log", "title": "Log", "goal": 1, "was": None, "floor": None, "points": 5},
                                   q._quest("water", "water", 40, None), {**q._quest("water", "water", 20, None), "points": 25}])
        oz = [0.0]
        monkeypatch.setattr(svc, "_amounts", lambda d: {"water": oz[0]})
        oz[0] = 48
        up = svc.quests()
        assert (up["points"], up["level"]) == (35, 2) and "level 2" in said[-1]
        oz[0] = 24
        down = svc.quests()
        assert [x["status"] for x in down["today"]] == ["open", "won"] and down["points"] == 25
        oz[0] = 12
        assert (svc.quests()["level"], svc.quests()["points"]) == (1, 0), "the level goes back too"
        assert len(said) == 1, "nothing is said aloud about it"
        self.at(monkeypatch, WED)
        assert {x["status"] for x in svc.store.quests(TUE, TUE) if x["kind"] == "water"} == {"open"}
        svc.quests()
        assert {x["status"] for x in svc.store.quests(TUE, TUE) if x["kind"] == "water"} == {"missed"}

    def test_quiet_unless_turned_on(self, svc, monkeypatch):  # noqa: F811
        said = []
        svc.announce = said.append
        self.at(monkeypatch, MON)
        food = self.food(svc)
        self.eat(svc, food, 700, MON)
        self.at(monkeypatch, MON + timedelta(days=1))
        svc.quests()
        self.eat(svc, food, 1200, TUE)
        assert said == []

    def test_the_reward(self, svc, monkeypatch):  # noqa: F811
        import pytest
        self.at(monkeypatch, MON)
        got = svc.set_reward("  New  paints ", 10)
        assert got["reward"]["name"] == "New paints" and got["reward"]["ready"] is False
        with pytest.raises(ValueError):
            svc.claim_reward(got["reward"]["id"])
        svc.store.add_quests(MON - timedelta(days=9), [{**q.choose(None, None, False, 70)[0], "points": 30}])
        svc.store.judge_quest(MON - timedelta(days=9), 0, "won")
        after = svc.claim_reward(got["reward"]["id"])
        assert after["claimed"] == ["New paints"] and after["purse"] == after["points"] - 10 and after["level"] >= 2

    def test_a_failure_never_stops_logging(self, svc, monkeypatch):  # noqa: F811
        self.at(monkeypatch, MON)
        monkeypatch.setattr(svc.store, "quests", lambda *a: 1 / 0)
        self.eat(svc, self.food(svc), 100, MON)
        assert len(svc.get_day(MON.isoformat())["entries"]) == 3


class TestPlanned:
    """What today's meals still to come should add."""

    def plan(self, svc, monkeypatch, *meals):  # noqa: F811
        monkeypatch.setattr(service_module, "today", lambda: TUE)
        monkeypatch.setattr(svc, "meal_plan", lambda *a: {"start": TUE.isoformat(), "end": TUE.isoformat(), "meals": [
            {"plan_id": n, "date": TUE.isoformat(), "meal": m, "name": name, "tandoor_id": None, "servings": 1, "note": note}
            for n, (m, name, note) in enumerate(((*m, "")[:3] for m in meals), 1)]})
        monkeypatch.setattr(svc, "_originals", lambda: [])
        monkeypatch.setattr(svc, "pantry", lambda *a: {"items": []})
        svc.store.foods[service_module.BOILED_EGG] = {
            "id": service_module.BOILED_EGG, "description": "Egg, whole, cooked, hard-boiled", "data_type": "SR Legacy",
            "nutrients": {"energy_kcal": 155, "protein_g": 12.6}, "portions": []}

    def test_eggs_are_counted_until_they_are_logged(self, svc, monkeypatch):  # noqa: F811
        self.plan(svc, monkeypatch, ("Lunch", "3 boiled eggs"), ("Dinner", "Pizza night"))
        got = svc.get_day(TUE.isoformat(), by_food=True)["planned"]
        assert [(m["name"], m["kcal"]) for m in got["meals"]] == [("3 boiled eggs", 232), ("Pizza night", None)]
        assert got["amounts"]["protein_g"] == 18.9
        assert [m["amounts"].get("protein_g") for m in got["meals"]] == [18.9, None]
        svc.log_intake(TUE.isoformat(), "lunch", food_id=service_module.BOILED_EGG, grams=150)
        got = svc.get_day(TUE.isoformat(), by_food=True)["planned"]
        assert [m["name"] for m in got["meals"]] == ["Pizza night"] and got["amounts"] == {}

    def coming(self, svc):  # noqa: F811
        """Still to come on the Nutrition page, and not eaten on the Plan page. They have to agree."""
        from test_nutrition_home import Tandoor
        svc.tandoor = Tandoor
        left = [m["name"] for m in svc.get_day(TUE.isoformat(), by_food=True)["planned"]["meals"]]
        week = {m["name"]: m for m in svc.week(TUE.isoformat(), 1)["meals"]}
        assert left == [n for n, m in week.items() if not m["eaten"]]
        return left, week

    def test_a_dinner_logged_as_its_parts_is_eaten(self, svc, monkeypatch):  # noqa: F811
        self.plan(svc, monkeypatch, ("Dinner", "Honey garlic salmon"), ("Dinner", "Brownie"))
        egg = service_module.BOILED_EGG
        svc.log_items("tap-00001", [{"food_id": egg, "grams": 100}, {"food_id": egg, "grams": 50}], TUE.isoformat(), "dinner", plan_id=1)
        left, week = self.coming(svc)
        assert left == ["Brownie"] and week["Honey garlic salmon"]["logged_kcal"] == 233
        last = svc.log_intake(TUE.isoformat(), "dinner", food_id=egg, grams=100, plan_id=1)["entry_id"]
        assert self.coming(svc)[1]["Honey garlic salmon"]["logged_kcal"] == 388
        for e in (last, *(e["entry_id"] for e in svc.get_day(TUE.isoformat())["entries"] if e["entry_id"] != last)):
            svc.undo_intake(e)
        assert self.coming(svc)[0] == ["Honey garlic salmon", "Brownie"], "nothing logged for it is left"

    def test_one_logged_before_can_be_marked(self, svc, monkeypatch):  # noqa: F811
        self.plan(svc, monkeypatch, ("Dinner", "Honey garlic salmon"), ("Lunch", "3 boiled eggs", "Eaten Tuesday."))
        assert self.coming(svc)[0] == ["Honey garlic salmon"], "a note that says it was eaten counts on both pages"
        svc.log_intake(TUE.isoformat(), "dinner", food_id=service_module.BOILED_EGG, grams=100)
        assert self.coming(svc)[0] == ["Honey garlic salmon"]
        svc.mark_planned(1, day=TUE.isoformat())
        left, week = self.coming(svc)
        assert left == [] and week["Honey garlic salmon"]["marked"] and week["Honey garlic salmon"]["logged_kcal"] == 155
        svc.mark_planned(1, eaten=False)
        assert self.coming(svc)[0] == ["Honey garlic salmon"] and "plan_eaten" not in svc.store.food_settings()
        svc.mark_planned(1, day=MON.isoformat())
        assert self.coming(svc)[0] == ["Honey garlic salmon"], "it was moved to another day since"

    def test_what_is_logged_for_one_meal_is_not_taken_by_another(self, svc, monkeypatch):  # noqa: F811
        self.plan(svc, monkeypatch, ("Lunch", "3 boiled eggs"), ("Dinner", "Egg salad"))
        svc.log_items("tap-00002", [{"food_id": service_module.BOILED_EGG, "grams": 100}], TUE.isoformat(), "lunch", plan_id=2)
        assert self.coming(svc)[0] == ["3 boiled eggs"]

    def test_planned_eggs_are_logged_with_one_tap(self, svc, monkeypatch):  # noqa: F811
        self.plan(svc, monkeypatch, ("Supper", "3 boiled eggs"))
        assert self.coming(svc)[0] == ["3 boiled eggs"]
        assert svc.eat_planned("ate-000001", 1)["meal"] == "dinner" and self.coming(svc)[0] == []
        svc.not_eaten_planned(1)
        assert self.coming(svc)[0] == ["3 boiled eggs"] and svc.get_day(TUE.isoformat())["entries"] == []

    def test_nutrients_can_be_pinned(self, svc):  # noqa: F811
        assert svc.food_settings()["pinned_nutrients"] == []
        assert svc.set_food_settings({"pinned_nutrients": ["iron_mg", "fiber_g", "iron_mg"]})["pinned_nutrients"] == ["iron_mg", "fiber_g"]
        with pytest.raises(ValueError, match="nutrient keys"):
            svc.set_food_settings({"pinned_nutrients": ["gold"]})

    def test_only_for_today_and_never_for_chat(self, svc, monkeypatch):  # noqa: F811
        self.plan(svc, monkeypatch, ("Lunch", "3 boiled eggs"))
        assert "planned" not in svc.get_day(MON.isoformat(), by_food=True) and "planned" not in svc.get_day(TUE.isoformat())
        svc.store.mark_day(TUE, True)
        assert "planned" not in svc.get_day(TUE.isoformat(), by_food=True)

    def test_a_plan_that_cannot_be_read_hides_nothing_else(self, svc, monkeypatch):  # noqa: F811
        monkeypatch.setattr(service_module, "today", lambda: TUE)
        monkeypatch.setattr(svc, "meal_plan", lambda *a: 1 / 0)
        got = svc.get_day(TUE.isoformat(), by_food=True)
        assert got["planned"] is None and got["entries"] == []

    def test_snacks_fill_what_the_plan_leaves(self):
        from nutrition_suggest import build
        from nutrition_core import Totals
        pantry = [{"food": f, "days_left": None, "use_by": None} for f in ("banana", "carrots")]
        snacks = {"banana": {"potassium_mg": 1500, "fiber_g": 1}, "carrot": {"fiber_g": 12, "potassium_mg": 10}}

        def first(planned):
            got = build(TUE, Totals(), False, [{"meal": "Dinner", "name": "Stew", "key": None, "amounts": planned}],
                        [], [], pantry, snacks, [], diet={}, ref=ME)
            return got["eat_now"][0]["title"], [x["key"] for x in got["still_short"]]
        everything = {k: 1e6 for k in NUTRIENT_KEYS if k not in ("sodium_mg", "fiber_g", "potassium_mg")}
        assert first({**everything, "potassium_mg": 1e6}) == ("1 carrot", ["fiber_g"])
        assert first({**everything, "fiber_g": 1e6}) == ("1 banana", ["potassium_mg"])


def test_a_dish_is_named_once_even_when_its_there_twice():
    from nutrition_service import NutritionService
    cards = [{"title": t, "amounts": {"iron_mg": n}} for t, n in (("Lentil soup", 5.0), ("Lentil soup", 6.0), ("Oats", 4.0))]
    said = NutritionService._how({"key": "iron_mg", "kind": "reach", "goal": 15}, cards, [])
    assert said.count("Lentil soup") == 1 and "6 mg" in said and "Oats" in said
