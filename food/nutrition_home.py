"""The household side of the health app: drinks, targets, the meal plan with
what it needs, and the shopping list.

The plan and the pantry stay in Tandoor (tandoor_plan). Drinks, the shopping
list and their own settings live in this service's database. What they like and
aims for is only ever a setting there, never in this code.
"""

from __future__ import annotations

import math
import re
import secrets
from datetime import date, timedelta
from typing import Any, Callable, Mapping, Optional

from nutrition_core import NUTRIENT_KEYS
from nutrition_diet import FISH, RULES, SHELLFISH, at, clean_diet
from nutrition_dri import STATUS
from nutrition_log import is_liquid as named_as_a_drink
from nutrition_units import UNITS
from nutrition_diet import ingredient as diet_check
from nutrition_match_names import PIECES
from nutrition_reserve import measure
from nutrition_suggest import covers, ALWAYS_THERE, labels, same_food, words
from said import Missing, Wrong

ML_PER_OZ = 29.5735
# National Academies' adequate intakes of beverages, about 3.0 L a day for men
# and 2.2 L for women. Only for someone who hasn't said enough about
# themselves; the middle when even the sex is missing.
GENERAL_WATER_ML = {"male": 3000, "female": 2200, None: 2600, "pregnant": 2300, "breastfeeding": 3100}
MAX_DRINK_ML = 3000
THAW_DAYS, THAW_MOST = 2, 3  # a frozen pound or two needs a day or two in the fridge. They can ask for 1 to 3
LEFTOVER_DAYS = 3  # how long what's cooked keeps in the fridge
GRAMS = {"lb": 453.592, "lbs": 453.592, "pound": 453.592, "pounds": 453.592, "oz": 28.3495, "ounce": 28.3495, "ounces": 28.3495, "g": 1.0, "kg": 1000.0}
WEIGHT = re.compile(r"(\d+(?:\.\d+)?)\s*(lbs?|pounds?|oz|ounces?|kg|g)\b", re.I)
FISH_THAW_DAYS = 1  # fish thaws overnight, and keeps only a day or two after
PLAN_DAYS = 7
SETTLED_DAYS = 3  # what they ticked or took off isn't added again by the plan

# What the apps can leave out. Turning one off hides it and deletes nothing.
PAGES = ("quests", "food", "water", "supplements", "weight", "weigh_in", "pressure", "strap", "illness", "butler")
# A box hidden on one tab, as the app names it: "water.week". The app decides which boxes
# there are, so a new one needs nothing here.
BOX = re.compile(r"[a-z]{1,20}\.[A-Za-z0-9_-]{1,60}")
MAX_BOXES = 200

MAX_OWN = 40
OWN_AMOUNTS = ("energy_kcal", "protein_g", "sodium_mg")

NUMBERS = {  # key: (lowest, highest)
    "water_goal_ml": (500, 8000), "birth_year": (1900, 2100), "height_in": (48, 90), "resting_kcal": (800, 4000), "gain_kcal": (0, 1500),
    "protein_low_g": (20, 400), "protein_high_g": (20, 400),
    # When a bigger package is worth it: at least this much cheaper for the same amount, and at most this many dollars more.
    "bulk_percent": (5, 90), "bulk_extra": (0, 100), "thaw_days": (1, THAW_MOST)}
DEFAULTS: dict[str, Any] = {"water_goal_ml": None, "sex": None, "status": None, "birth_year": None, "height_in": None,
                            "resting_kcal": None, "gain_kcal": None,
                            "protein_low_g": None, "protein_high_g": None, "never_eat": [], "traces_ok": False,
                            "supplements_daily": False, "quest_announce": False, "low_sodium": False, "strap_name": None, "bulk_percent": 20, "bulk_extra": 5, "thaw_days": THAW_DAYS, "store_brand": False, "dog_name": None, "pets": [], "units": "us", "pages_off": [], "boxes_off": [], "pinned_nutrients": [], "weight_note": True,
                            "places_off": [], "own_places": [],
                            # nutrition_db writes this at the first start: off for a new
                            # install, both strict for one from before the setting. So a
                            # missing row is a fault, and a fault mustn't mean "off".
                            "diet": {"gluten": "strict", "dairy": "strict"}}
# A drink is measured in milliliters. A powder logged as a drink isn't one.
VOLUME = re.compile(r"\b(?:fl\.? ?oz|fluid ounces?|ml|millilit\w+|lit(?:er|re)s?|cups?|cans?|bottles?|glass(?:es)?|"
                    r"mugs?|pints?|pouch(?:es)?|cartons?)\b", re.I)
DRY = re.compile(r"\b(?:powder(?:ed)?|scoops?|mix|dry|instant)\b", re.I)
MADE_UP = re.compile(r"\b(?:prepared|brewed|reconstituted|ready-to-drink)\b", re.I)


# ---------------------------------------------------------------- settings

def settings(store: Any) -> dict:
    return {**DEFAULTS, **{k: v for k, v in store.food_settings().items() if k in DEFAULTS}}


PET_KINDS = ("dog", "cat", "other")
PET_THINGS = re.compile(r"""(?<!hot )(?<!corn )\b(?P<kind>dogs?|pupp(?:y|ies)|cats?|kittens?|kitty|pets?|birds?|fish|hamster|rabbit|guinea pig)(?:'s|\u2019s)?\s+(?:\w+\s+){0,2}?
    (?:food|treats?|chews?|kibble|litter|biscuits?|bones?|toys?|pellets?|seed)\b|\b(?:kibble|milk-?\s?bones?|dentastix|greenies)\b""", re.I | re.X)


def clean_pets(given: list[dict]) -> list[dict]:
    """The whole list: who they are and what they can't have."""
    out: list[dict] = []
    for p in given[:12]:
        name = " ".join(str(p.get("name") or "").split())[:30]
        if not name:
            raise Wrong("a pet needs a name")
        if any(o["name"].casefold() == name.casefold() for o in out):
            raise Wrong(f"{name} is on the list twice")
        avoid = {n.casefold(): n for n in (" ".join(str(a).split())[:40] for a in p.get("avoid") or []) if n}
        out.append({"id": p["id"] if re.fullmatch(r"[0-9a-f]{8}", str(p.get("id") or "")) else secrets.token_hex(4), "name": name,
                    "kind": p.get("kind") if p.get("kind") in PET_KINDS else "other", "avoid": sorted(avoid.values(), key=str.casefold)[:40]})
    return out


def whose(name: str, for_whom: str, his: Mapping[str, Any]) -> dict:
    """Whose rules a line of the list goes by: {"who": "you" | "guest" | "pet", "names", "avoid"}.
    Dog food is for the dog without being told, and goes by what every dog here can't have."""
    if for_whom == "guest":
        return {"who": "guest", "names": [], "avoid": None}
    pets = [p for p in his["pets"] if for_whom == f"pet:{p['id']}"]
    if not pets:
        found = PET_THINGS.search(name)
        if not found:
            return {"who": "you", "names": [], "avoid": None}
        said = (found["kind"] or "pet").casefold()
        kind = "dog" if said.startswith(("dog", "pup")) or not found["kind"] else "cat" if said.startswith(("cat", "kit")) else None if said.startswith("pet") else "other"
        pets = [p for p in his["pets"] if kind in (None, p["kind"])]
    return {"who": "pet", "names": [p["name"] for p in pets], "avoid": sorted({a for p in pets for a in p["avoid"]}, key=str.casefold)}


def set_settings(store: Any, given: dict) -> dict:
    """Only what is given changes; null puts a setting back to its default."""
    clean: dict[str, Any] = {}
    for key, value in given.items():
        if key not in DEFAULTS:
            raise Wrong(f"there is no setting called {key}")
        if key == "own_places":
            raise Wrong("add or remove one order at a time instead")
        if key == "diet":
            clean[key] = clean_diet(value or {})  # the whole diet; {} is "nothing", and is kept
        elif value is None:
            clean[key] = None
        elif key in NUMBERS:
            low, high = NUMBERS[key]
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
                raise Wrong(f"{key} should be from {low} to {high}")
            clean[key] = round(value, 1) if key == "height_in" else round(value)
        elif key == "sex":
            if value not in ("male", "female"):
                raise Wrong("sex should be male or female; the equations have only those two")
            clean[key] = value
        elif key == "pinned_nutrients":
            if not set(value) <= set(NUTRIENT_KEYS):
                raise Wrong("pinned_nutrients should be nutrient keys, such as protein_g")
            clean[key] = list(dict.fromkeys(value))
        elif key == "pages_off":
            if set(value) - set(PAGES):
                raise Wrong(f"pages_off can have: {', '.join(PAGES)}")
            clean[key] = [p for p in PAGES if p in value]
        elif key == "boxes_off":
            if len(value) > MAX_BOXES or not all(isinstance(v, str) and BOX.fullmatch(v) for v in value):
                raise Wrong(f"boxes_off should be at most {MAX_BOXES} names such as water.week")
            clean[key] = sorted(set(value))
        elif key == "units":
            if value not in UNITS:
                raise Wrong("units should be us or metric")
            clean[key] = value
        elif key == "status":
            if value not in STATUS:
                raise Wrong("status should be pregnant or breastfeeding, or null for neither")
            clean[key] = value
        elif key == "supplements_daily":
            clean[key] = value  # the service checks it and keeps the day it was turned on
        elif key in ("traces_ok", "quest_announce", "low_sodium", "weight_note", "store_brand"):
            clean[key] = bool(value)
        elif key == "strap_name":  # "" hides nothing; null goes by the usual names
            clean[key] = " ".join(str(value).split())[:60]
        elif key == "pets":
            clean[key] = clean_pets(value)
        elif key == "dog_name":
            clean[key] = " ".join(str(value).split())[:24] or None
        else:
            names = [" ".join(str(v).split())[:60] for v in value]
            clean[key] = sorted({n.casefold(): n for n in names if n}.values(), key=str.casefold)[:60]
    after = {**settings(store), **{k: DEFAULTS[k] if v is None else v for k, v in clean.items()}}
    if after["protein_low_g"] and after["protein_high_g"] and after["protein_low_g"] > after["protein_high_g"]:
        raise Wrong("the lower protein number is above the higher one")
    for key, value in clean.items():
        store.set_food_setting(key, value)
    return settings(store)


def add_own_place(store: Any, given: dict) -> dict:
    """A restaurant order they have themselves. Sending the same one again changes
    its numbers instead of adding a second."""
    now = settings(store)["own_places"]
    text = {k: " ".join(str(given.get(k) or "").split())[:n] for k, n in (("place", 60), ("order", 200))}
    if not all(text.values()):
        raise Wrong("an order needs the restaurant and what you get there")
    same = next((o for o in now if all(o[k].casefold() == v.casefold() for k, v in text.items())), None)
    if not same and len(now) >= MAX_OWN:
        raise Wrong(f"that's {MAX_OWN} orders already; remove one first")
    one = {"id": same["id"] if same else secrets.token_hex(4), **text,
           "amounts": {k: round(given[k]) for k in OWN_AMOUNTS if given.get(k) is not None}}
    store.set_food_setting("own_places", [one if o is same else o for o in now] + ([] if same else [one]))
    return one


def drop_own_place(store: Any, own_id: str) -> dict:
    now = settings(store)["own_places"]
    left = [o for o in now if o["id"] != own_id]
    if len(left) == len(now):
        raise Missing("That order isn't on your list. It may be gone already.")
    store.set_food_setting("own_places", left)
    return {"id": own_id, "removed": True}


# ---------------------------------------------------------------- drinks

def is_liquid(food: dict) -> bool:
    name = f"{food.get('description') or ''} {' '.join(p.get('description') or '' for p in food.get('portions') or [])}"
    return bool(VOLUME.search(name)) and (not DRY.search(name) or bool(MADE_UP.search(name)))


def counts_as_fluid(food: dict, meal: Optional[str]) -> bool:
    """A drink counts whichever meal it was logged with: oat milk as a snack is still a drink."""
    portions = " ".join(p.get("description") or "" for p in food.get("portions") or [])
    return named_as_a_drink(food.get("description") or "", portions) is True or (
        (meal or "").strip().casefold().startswith("drink") and is_liquid(food))


def water_need_ml(sex: str, age: int, kg: float, activity: float) -> int:
    """Drinks a day, from the water a person like this uses: equation 1 of
    Yamada et al. 2022 (Science 378:909, 5,604 people, doi 10.1126/science.abm8668).
    activity: calories burned over calories at rest, which is where height comes in.

    A mild day is assumed (20 C, 50% humidity, sea level), in a country with
    a high development index, and no athlete's training. The equation gives
    all water used. About 85% of that is food and drink (same paper), and
    food is taken as a fifth of it, the National Academies' figure and the
    low end of the surveys, so drinks aren't set too low. It explains 47% of
    the differences between people, so this is a starting point."""
    activity = min(max(activity, 1.2), 2.5)
    used = (1076 * activity + 14.34 * kg + 374.9 * (sex == "male") + 5.823 * 50
            - 0.3529 * age ** 2 + 24.78 * age + 1.865 * 20 ** 2 - 19.66 * 20 - 713.1)
    return max(1000, round(used * 0.85 * 0.8))


def water(store: Any, foods_for: Any, today: date, days: int = PLAN_DAYS) -> dict:
    """Plain water, plus every drink in the food log by its volume. The food
    log's drinks are read, not copied, so removing one there removes it here."""
    if not 1 <= days <= 31:
        raise Wrong("days must be 1 to 31")
    start = today - timedelta(days=days - 1)
    logged = [r for r in store.intake_between(start, today) if r.get("food_id") is not None]
    foods = foods_for(sorted({int(r["food_id"]) for r in logged})) if logged else {}
    all_: list[tuple[date, dict]] = []
    for r in store.water_between(start, today):
        all_.append((r["drunk_on"], {"id": r["id"], "name": r["name"] or "Water", "ml": round(r["ml"]),
                                     "at": r["created_at"], "kind": "water"}))
    for r in logged:
        food = foods.get(int(r["food_id"]))
        if food and counts_as_fluid(food, r.get("meal")):
            all_.append((r["eaten_on"], {"id": r["id"], "name": food["description"], "ml": round(float(r["grams"])),
                                         "at": r.get("created_at"), "kind": "food"}))
    by_day = {start + timedelta(days=i): 0 for i in range(days)}
    for d, drink in all_:
        by_day[d] += drink["ml"]
    mine = [x for d, x in all_ if d == today]
    mine.sort(key=lambda x: (str(x["at"] or ""), x["id"]), reverse=True)  # two in the same moment: the later one first
    for x in mine:
        x["at"] = x["at"].isoformat() if hasattr(x["at"], "isoformat") else None
    return {"date": today.isoformat(), "total_ml": by_day[today],
            "drinks": mine, "days": [{"date": d.isoformat(), "ml": ml} for d, ml in by_day.items()]}


def add_water(store: Any, today: date, key: str, ml: float, name: str = "", day: Optional[date] = None) -> dict:
    if not 1 <= ml <= MAX_DRINK_ML:
        raise Wrong(f"a drink should be from 1 to {MAX_DRINK_ML} mL")
    day = day or today
    if day > today:
        raise Wrong("that day hasn't happened yet")
    return {"id": store.add_water(day, round(ml), " ".join((name or "").split())[:60], key), "ml": round(ml),
            "date": day.isoformat()}


def drop_water(store: Any, water_id: int) -> dict:
    if not store.delete_water(water_id):
        raise Missing("That drink isn't in the log. It may be gone already.")
    return {"id": water_id, "removed": True}


# ---------------------------------------------------------------- plan

def ingredient_names(recipe: dict) -> list[dict]:
    """A Tandoor recipe's ingredients as {"food", "amount" (text)}."""
    out = []
    for i in recipe.get("ingredients") or []:
        if "header" in i or not (i.get("food") or "").strip():
            continue
        amount = i.get("amount")
        number = f"{float(amount):g}" if amount else ""
        out.append({"food": i["food"].strip(), "amount": " ".join(x for x in (number, i.get("unit") or "") if x),
                    "note": i.get("note") or ""})
    return out


def in_freezer(batch: dict) -> float:
    """Portions still in the freezer. Eaten ones come out of the fridge first."""
    return min(float(batch.get("frozen") or 0), max(0.0, float(batch["portions"]) - float(batch["portions_logged"])))


def at_room_temp(batch: dict) -> float:
    """Portions kept out, such as bread or cookies. What's eaten comes from the fridge first, then from these."""
    left = max(0.0, float(batch["portions"]) - float(batch["portions_logged"]))
    return min(float(batch.get("room_temp") or 0), left - in_freezer(batch))


def take_logged(logged: list[dict], meal: str, names: list[str], loose: bool = False, here: bool = False) -> Optional[dict]:
    """This planned meal's entry in today's log, taken out of `logged`, or None. Each log entry answers for one
    meal, so leftovers planned for lunch and dinner are two meals. loose: a
    meal without a recipe is also found by its words, in the same meal, so
    "3 boiled eggs" is "Egg, whole, cooked, hard-boiled". here: only in the same meal, for a plain food:
    a banana at breakfast isn't the one planned as a snack."""
    if here:
        found = take_logged([e for e in logged if (e.get("meal") or meal).casefold() == meal.casefold()], meal, names, loose)
        if found:
            logged.remove(found)
        return found
    hits = [e for e in logged if any(n in e["what"] for n in names)]
    if not hits and loose:
        wanted = [set(words(n)) for n in names if words(n)]
        hits = [e for e in logged if (e.get("meal") or "").casefold() == meal.casefold()
                and any(w <= set(words(e["what"])) for w in wanted)]
    hits.sort(key=lambda e: (e.get("meal") or "").casefold() != meal.casefold())
    if not hits:
        return None
    logged.remove(hits[0])
    return hits[0]


def eaten_as(meals: list[dict], logged: list[dict], marks: dict, names: Callable[[dict], list[str]]) -> list[Optional[list[dict]]]:
    """For each planned meal: the log entries that are it, taken out of `logged`, or None when it's still to come.
    An empty list is a meal said to be eaten that nothing in the log was tied to. What was logged for a meal
    (`marks`) goes to that meal first, however it's called; the rest is found by name."""
    tied = {str(m["plan_id"]): mark for m in meals if (mark := marks.get(str(m["plan_id"]))) and mark["day"] == m["date"]}
    ids = {i: plan for plan, mark in tied.items() for i in mark["entries"]}
    mine: dict[str, list[dict]] = {}
    for e in [e for e in logged if e.get("entry_id") in ids]:
        logged.remove(e)
        mine.setdefault(ids[e["entry_id"]], []).append(e)
    out: list[Optional[list[dict]]] = []
    for m in meals:
        plan = str(m["plan_id"])
        if plan in mine or (plan in tied and not tied[plan]["entries"]):
            out.append(mine.get(plan, []))
        elif entry := take_logged(logged, m["meal"], names(m), not m["tandoor_id"], bool(m.get("food_id"))):
            out.append([entry])
        else:
            out.append([] if (m.get("note") or "").casefold().startswith("eaten") else None)
    return out


def count_what_was_eaten(meals: list[dict], logged: list[dict]) -> None:
    """Give each eaten meal the numbers that were logged for it, in place of
    the plan's, so every screen adds up to the same day. Each meal has its own
    entries; whatever else was logged at that meal (`logged`: a banana, the rice)
    goes to the first one. logged_kcal is None when a note says it was eaten
    but the log has nothing."""
    rest = list(logged)
    for m in meals:
        own = m.pop("entries", None) or []
        if not m["eaten"]:
            continue
        slot = m["meal"].casefold()
        mine = own + [e for e in rest if (e.get("meal") or "").casefold() == slot]
        rest = [e for e in rest if (e.get("meal") or "").casefold() != slot]
        m["logged_kcal"] = sum(e["kcal"] for e in mine) if mine else None
        if mine:
            protein = round(sum(e["amounts"].get("protein_g", 0) for e in mine))
            m.update(meal_kcal=m["logged_kcal"], meal_protein_g=protein,
                     kcal=m["logged_kcal"] if m["kcal"] is None else m["kcal"])


PORTIONS = re.compile(r"(?P<of>\bof\b[^.]*?)?\b(?P<n>\d+)\s+(?:\w+\s+)?portions\b", re.I)


def portions(meals: list[dict], makes: dict[int, float], originals: dict[int, float]) -> list[dict]:
    """For each planned meal, how many of their portions they eat, and how many
    the cooking makes. The plan counts servings of the Tandoor original (6),
    while their saved version may split the same pot into 3 big ones; other
    versions are scaled up or down, with servings that mean the same. Only the
    plan tells which: its notes ("3 portions", "1 of Tuesday's 3 portions")
    and the leftovers planned after a cooking."""
    out: list[dict[str, Any]] = []
    for m in meals:
        tid, planned, note = m["tandoor_id"], float(m["servings"] or 1), PORTIONS.search(m.get("note") or "")
        own, orig = makes.get(tid), originals.get(tid)
        each = 1.0  # their portions in one planned serving
        if note and own:
            each = (1.0 if note["of"] else float(note["n"])) / planned
        elif own and orig and own < orig and (planned > own or (planned % 1 and abs(planned * own / orig - 1) < 0.03)):
            each = own / orig
        out.append({"total": planned * each, "split": int(note["n"]) if note and not note["of"] else 0})
    for i, (m, p) in enumerate(zip(meals, out)):
        later = [q["total"] for n, q in zip(meals[i + 1:], out[i + 1:]) if m["tandoor_id"] and n["tandoor_id"] == m["tandoor_id"]]
        eat = p["total"]
        if later and min(later) < eat:
            eat = min(later)
        elif p["split"] > 1:
            eat = p["total"] / p["split"]
        p["eat"] = round(eat, 2)
        p["cooks"] = round(p["total"], 2) if p["total"] > eat + 0.01 else None
    return out


def from_the_pot(meal: dict, share: dict, own: float, orig: Optional[float], batch: dict) -> float:
    """How many portions of what's in the fridge a planned meal is. The pot
    holds what they really cooked, split their way (5.5 bowls), while the plan may
    count servings of the Tandoor original: 1.64 of 4 is 41% of the pot."""
    planned = float(meal["servings"] or 1)
    if planned % 1 and orig and own < orig and not PORTIONS.search(meal.get("note") or ""):
        return planned / orig * float(batch["portions"])
    return share["eat"] * float(batch["portions"]) / (float(batch["scale"]) * own)


QUANTITY = re.compile(r"^[\s\d/.,+¼½¾⅓⅔-]+(?:(?:cups?|tbsp|tsp|tablespoons?|teaspoons?|cans?|oz|ounces?|lbs?|"
                      r"pounds?|cloves?|g|ml)\b\.?)?", re.I)


# "salmon fillets, about 8 oz each" is salmon fillets.
HOW_MUCH_LATER = re.compile(r",\s*(?:about|browned|drained|boned|half|divided|cooked|chopped|to taste)\b.*", re.I | re.S)


def with_swaps(needs: list[dict], saved: list[str], diet: Mapping[str, str]) -> list[dict]:
    """The original's ingredients with their swaps: "2 tbsp tamari" comes in,
    the soy sauce it replaces goes out. Only their strict rules put one out."""
    def in_saved(food: str) -> bool:
        return any(same_food(s, food) or same_food(food, s) for s in (HOW_MUCH_LATER.sub("", t) for t in saved))

    out = [n for n in needs if in_saved(n["food"]) or diet_check(n["food"], n["note"], at(diet, "strict"))["verdict"] != "no"]
    for text in (HOW_MUCH_LATER.sub("", t) for t in saved):
        if not any(same_food(text, n["food"]) or same_food(n["food"], text) for n in needs):
            got = QUANTITY.match(text)
            out.append({"food": labels([text])[0], "amount": " ".join(got[0].split()) if got else "", "note": ""})
    return out


# Vegetables and fruit are cooked, or blended, straight from the freezer. Every word has to be one of
# these, so "broccoli soup" and anything unfamiliar are still thawed.
_FROM_FROZEN = frozenset("""asparagus bean berry blackberry blueberry broccoli broccolini brussels sprout butternut squash cabbage carrot
    cauliflower celery cherry chickpea chard collard corn cranberry edamame eggplant green greens kale leek lentil mango mushroom okra onion
    pea peach pepper pineapple potato pumpkin raspberry shallot spinach strawberry turnip vegetable veggie zucchini fry tot""".split())
_HOW_CUT = frozenset("""a and baby bag bell blend chopped cob cubed cut cuts dark diced extra fine floret for frozen garden kernel kroger leaf
    medley mix mixed of organic petite piece plain purple red riced scrap sliced small snap snow spear steam steamable stir stock sugar sweet
    the triple washed white whole wild yellow lima""".split())


def cooks_from_frozen(food: str) -> bool:
    words = [w[:-3] + "y" if w.endswith("ies") else w[:-2] if w.endswith("oes") else w[:-1] if w.endswith("s") and w not in _FROM_FROZEN else w
             for w in re.findall(r"[a-z]+", food.casefold())]
    return any(w in _FROM_FROZEN for w in words) and all(w in _FROM_FROZEN or w in _HOW_CUT for w in words)


def grams_taken(need: dict) -> Optional[float]:
    """What an ingredient weighs, when the recipe says: "1.5 lb", or 2 of "fillets, about 8 oz each"."""
    amount, food = str(need.get("amount") or ""), str(need.get("food") or "")
    said = WEIGHT.search(amount)
    if said:
        return float(said[1]) * GRAMS[said[2].lower()]
    each, count = WEIGHT.search(food), re.match(r"\s*(\d+)\b", amount)
    return float(count[1]) * float(each[1]) * GRAMS[each[2].lower()] if each and count and "each" in food.lower() else None


def takes(grams: float, bag: dict) -> Optional[float]:
    """What a meal takes out of a bag, in the bag's own unit, and never more than it holds."""
    unit = GRAMS.get(str(bag.get("unit") or "").casefold())
    return min(round(grams / unit, 2), bag["amount"]) if unit else None


def leftovers(meals: list[dict], makes: dict[int, float]) -> set:
    """The planned meals eaten from an earlier cooking of the same recipe, by plan_id."""
    have: dict[int, tuple[float, date]] = {}
    out = set()
    for m in sorted(meals, key=lambda m: m["date"]):
        tid, on = m.get("tandoor_id"), date.fromisoformat(m["date"])
        if not tid or not makes.get(tid):
            continue
        eats = float(m.get("servings") or 1)
        left, cooked_on = have.get(tid, (0.0, on))
        if left >= eats - 0.01 and (on - cooked_on).days <= LEFTOVER_DAYS:
            out.add(m["plan_id"])
            have[tid] = (left - eats, cooked_on)
        else:
            have[tid] = (float(makes[tid]) - eats, on)
    return out


def thaw(meals: list[dict], needs: dict[int, list[dict]], pantry: list[dict], today: date,
         cooked: set[int], done: Optional[dict[str, str]] = None, left_over: set = frozenset(), ahead: int = THAW_DAYS) -> list[dict]:
    """What to move from the freezer to the fridge for the next meals. A dish
    that's cooked already needs no raw ingredients thawed. done: by entry, the
    date of the last meal they said it's taken care of for. ahead: how many
    days before the meal to say so; fish is never earlier than the day before."""
    out: dict[int, dict] = {}
    frozen = [p for p in pantry if "freezer" in p["location"].casefold() and p["amount"] > 0 and not cooks_from_frozen(p["food"])]
    for m in meals:
        days = (date.fromisoformat(m["date"]) - today).days
        if not 0 <= days <= ahead or m.get("eaten"):
            continue
        # A meal that is only named, such as "Egg muffins", can itself be what's frozen.
        tid = m.get("tandoor_id")
        raw = [] if tid in cooked or m.get("plan_id") in left_over else needs.get(tid or 0, [])
        for p in frozen:
            fresh = any(q is not p and q["amount"] > 0 and "freezer" not in q["location"].casefold() and same_food(q["food"], p["food"])
                        and (q.get("use_by") or m["date"]) >= m["date"] for q in pantry)
            if days > FISH_THAW_DAYS and (FISH.search(p["food"].casefold()) or SHELLFISH.search(p["food"].casefold())):
                continue
            # Done is about the food and the meal, whichever bag it came out of.
            if m["date"] <= max((done or {}).get(str(p["entry_id"]), ""), (done or {}).get(p["food"].casefold(), "")):
                continue
            used = [n for n in raw if same_food(p["food"], n["food"])]
            # A meal that's only a name can be what's frozen. A recipe's meal only when the bag is that very dish.
            itself = (set(words(p["food"])) == set(words(m["name"]))) if tid else same_food(p["food"], m["name"])
            listed = any(o["food"].casefold() == p["food"].casefold() for o in out.values())
            if p["entry_id"] not in out and not listed and not fresh and (used or itself):
                # The weight can be on another line of the same fish: "fillets salmon, about 8 oz each".
                weights = [g for g in (grams_taken(n) for n in raw if used and set(words(p["food"])) <= set(words(n["food"]))) if g]
                out[p["entry_id"]] = {**p, "for": m["name"], "on": m["date"], "meal": m["meal"], "takes_g": round(max(weights)) if weights else None,
                                      "takes": takes(max(weights), p) if weights else None}
    return list(out.values())


# ---------------------------------------------------------------- shopping

def thaw_text(item: dict, today: date) -> str:
    """One item of thaw() for a notification."""
    on = date.fromisoformat(item["on"])
    when = {0: "today", 1: "tomorrow"}.get((on - today).days, on.strftime("on %A"))
    amount = f"{item['amount']:g} {item.get('unit') or ''}".strip()
    return f"For {item['for']}, {item['meal'].lower()} {when}. The freezer has {amount}."


def food_key(name: str) -> str:
    return " ".join(words(name)) or name.casefold().strip()


def times_as_much(amount: str, times: float) -> str:
    """"1 1/2 cups" for twice the recipe is "3 cups". One that doesn't start with a plain number stays."""
    got = re.match(r"\s*(\d+\s+\d+/\d+|\d+/\d+|\d*\.?\d+)(?=\s|$)", amount)
    if times == 1 or not got:
        return amount
    n = sum(float(p.split("/")[0]) / (float(p.split("/")[1]) or 1) if "/" in p else float(p) for p in got[1].split())
    return f"{round(n * times, 2):g}{amount[got.end():]}"


def on_the_list(food: str, rows: list[dict]) -> bool:
    """Is it on the shopping list, or just bought? The list may ask for the low-sodium one."""
    return any(r["key"] == food_key(food) or same_food(r["name"], food) for r in rows)


def recipe_needs(needs: list[dict], times: float, pantry: list[dict], listed: set[str]) -> list[dict]:
    """One recipe's ingredients to put on the shopping list, each once.
    pantry: they seem to have it, for them to judge. listed: it's on the list already."""
    out: dict[str, dict] = {}
    for n in needs:
        key = food_key(n["food"])
        if key in ("water", "ice", "ice water"):
            continue
        row = out.setdefault(key, {"key": key, "name": labels([n["food"]])[0], "amounts": [], "listed": key in listed,
                                   "pantry": key in ALWAYS_THERE or any(p["amount"] > 0 and covers(p, n["food"]) for p in pantry)})
        if n["amount"]:
            row["amounts"].append(times_as_much(n["amount"], times))
    return [{"key": r["key"], "name": r["name"], "amount": " + ".join(r["amounts"])[:200], "pantry": r["pantry"], "listed": r["listed"]} for r in out.values()]


# ---------------------------------------------------------------- what's in a pantry entry, and taking some out

CONTAINERS = re.compile(r"(?:containers?|packages?|cartons?|bottles?|jars?|boxe?s?|bags?|tubs?)", re.I)
SIZE = re.compile(r"(?:(\d{1,3})\s*((?!fl\b|oz\b|ounce|lb|pound|g\b|kg\b|ml\b|l\b|pt\b|qt\b|pint|quart|gal)[a-z]+)\s*[x/]?\s*)?(\d+(?:\.\d+)?)\s*"
                  r"(fl\.?\s*oz|fluid ounces?|oz|ounces?|lbs?|pounds?|ct|count|pt|pints?|qt|quarts?|gal|gallons?|kg|g|ml|l)\b(\s*each)?", re.I)
SIZES = {"fl": ("fl oz", 1), "ou": ("oz", 1), "oz": ("oz", 1), "lb": ("lb", 1), "po": ("lb", 1), "ct": ("piece", 1), "co": ("piece", 1),
         "pt": ("fl oz", 16), "pi": ("fl oz", 16), "qt": ("fl oz", 32), "qu": ("fl oz", 32), "ga": ("fl oz", 128), "kg": ("kg", 1), "g": ("g", 1), "ml": ("ml", 1), "l": ("l", 1)}


def package_size(said: str) -> Optional[dict]:
    """"52 fl oz", "12 ct / 12 fl oz" or "0.5 gal" as an amount and a unit the pantry uses."""
    got = SIZE.search(said or "")
    if not got or float(got[3]) <= 0:
        return None
    n, (unit, times), count = float(got[3]), SIZES[got[4].casefold()[:2]], int(got[1] or 1)
    # "12 ct / 12 fl oz" is the size of each can, but "10 ct / 12.3 oz" is the whole box of waffles.
    each = unit in ("fl oz", "ml", "l") or got[5] or (got[2] or "").casefold() in ("x", "pk", "pack") or (unit == "oz" and n < 2)
    return {"amount": round(n * times * (count if each else 1), 2), "unit": unit}


def piece_grams(food: str) -> Optional[float]:
    """What one of it weighs, for something counted."""
    have = set(words(food))
    fits = [n for n in PIECES if set(words(n)) <= have and words(n) and words(n)[-1] == (words(food) or ("",))[-1]]
    said = food.casefold()  # "eggs" aren't "egg yolk", though both are kept as egg
    return PIECES[max(fits, key=lambda n: (len(words(n)), len(n) if n in said else 0, -len(n)))][1] if fits else None


def holds_grams(p: dict) -> Optional[float]:
    """What a pantry entry weighs, or will weigh once cooked when "cooks_to" is set. A drink counts as water. None when its unit says nothing, like a bunch."""
    got = measure(float(p["amount"]), p.get("unit"))
    if got is None:
        return None
    each = piece_grams(p["food"]) if got[0] == "count" else 1.0
    return got[1] * each * p.get("cooks_to", 1.0) if each else None


def in_date(p: dict, day: str) -> bool:
    return "freezer" in str(p.get("location") or "").casefold() or not p.get("use_by") or p["use_by"] >= day


def take_out(grams: float, bags: list[dict]) -> tuple[list[tuple[dict, float]], list[dict]]:
    """([(entry, how much of it in its own unit)], the entries that can't be measured). The fridge goes first,
    then the soonest use-by date, and the freezer last. A last sliver isn't left behind, nor chased into the next one."""
    def order(p: dict) -> tuple:
        place = str(p.get("location") or "").casefold()
        return 2 if "freezer" in place else 0 if "fridge" in place or "refrigerator" in place else 1, p.get("use_by") or "9999"

    out: list[tuple[dict, float]] = []
    vague, left = [], grams
    for p in sorted(bags, key=order):
        has = holds_grams(p)
        if not has:
            vague.append(p)
        elif left > 0.05 * grams:
            share = 1.0 if left >= 0.95 * has else left / has
            out.append((p, p["amount"] if share == 1.0 else round(p["amount"] * share, 2)))
            left -= has * share
    return [(p, n) for p, n in out if n > 0], vague


# USDA files these under a kind first: "Fish, salmon", "Nuts, almonds".
_KINDS_FIRST = {"fish", "spice", "soup", "beverage", "nut", "seed", "cheese", "crustacean", "mollusk", "sauce"}
# What raw or dry food weighs once cooked, as a share of what it weighed: USDA Agriculture Handbook 102, "Food Yields
# Summarized by Different Stages of Preparation" (1975), table 1, by item number. The first that fits.
YIELDS: list[tuple[str, str, float]] = [  # (in the nutrition entry, in the pantry's name, yield)
    (r"\brice\b.*\b(?:brown|wild)\b|\b(?:brown|wild)\b.*\brice\b", "", 3.35),  # 2196
    (r"\brice\b", "", 3.08),  # 2198
    (r"\bquinoa\b", "", 3.0),  # not in the handbook: USDA's dry entry has 3 times the carbohydrate of its cooked one
    (r"\b(?:pasta|macaroni|spaghetti|noodles?)\b", "", 2.73),  # 1469
    (r"\blentils?\b", "", 2.89),  # 1418
    (r"\bchicken\b.*\bthigh", r"\bbone[ -]?in\b", 0.43),  # 641 x 745: 67% once cooked, and 64% of that is meat
    (r"\bchicken\b.*\bthigh", "", 0.67),  # 641
    (r"\bchicken\b.*\bbreast", r"^(?!.*\bbone[ -]?in\b)", 0.69),  # 614
    (r"\bbeef\b.*\bground\b", "", 0.73),  # 265
    (r"\bpork\b.*\bchops?\b", "", 0.75),  # 1944
    (r"\bsalmon\b", "", 0.85),  # 2239
    (r"\bfish\b", "", 0.80),  # 160
    (r"\bpotato(?:es)?\b.*\bbaked\b", "", 0.81),  # 2041
    (r"\bbroccoli\b", "", 0.94),  # 421
    (r"\bbeans?, snap\b|\bgreen beans?\b", "", 0.90),  # 214
]


def cooks_to(described: str, pantry: str) -> Optional[float]:
    for entry, name, share in YIELDS:
        if re.search(entry, described, re.I) and re.search(name, pantry, re.I):
            return share
    return None


SOLD_ROASTED = re.compile(r"\b(?:nuts?|seeds?|peanuts?|almonds?|cashews?|pecans?|pepitas|coffee)\b", re.I)


def is_cooked(described: str, made_by: bool = False) -> bool:
    """Was it weighed after cooking, so its weight isn't what left the pantry? Nuts and products are sold that way."""
    return bool(COOKED.search(described)) and not made_by and not SOLD_ROASTED.search(described)


COOKED = re.compile(r"\b(?:cooked|boiled|roasted|baked|grilled|braised|steamed|fried|poached|dry heat|moist heat)\b", re.I)


WHOLE_RICE = re.compile(r"\b(?:brown|wild|black|red)\b", re.I)


def is_it(pantry: str, described: str, made_by: bool = False) -> bool:
    """Is this pantry food what a nutrition entry describes? made_by: a brand's product, whose name ends in what it is."""
    want = words(pantry)
    plain = re.split(r"[,(]|\bwith\b", described) if made_by else described.split(",")
    parts = [w for w in (words(x) for x in plain) if w]
    have = {w for part in parts for w in part}
    if re.search(r"\brice\b", described, re.I) and bool(WHOLE_RICE.search(described)) != bool(WHOLE_RICE.search(pantry)):
        return False  # brown rice doesn't come out of the basmati
    if not want or not parts or not set(want) <= have:
        return False
    if made_by:
        return parts[0][-1] == want[-1]
    return parts[0][-1] == want[-1] or parts[0][0] in want or (parts[0][0] in _KINDS_FIRST and len(parts) > 1 and parts[1][-1] == want[-1])


def grams_said(meal: dict) -> str:
    """What a planned plain food takes: "135 g"."""
    return f"{round(meal['grams'] * float(meal.get('servings') or 1), 1):g} g"


def needed(meals: list[dict], needs: dict[int, list[dict]], pantry: list[dict],
           cooked: set[int]) -> tuple[list[dict], list[str]]:
    """(what to buy, what the pantry seems to cover), meal by meal in date order.
    What's past its use-by date on the day isn't counted, and what one meal
    takes isn't there for the next. Amounts are compared when both are known,
    and only the rest is bought; otherwise having some counts as having it.
    A dish planned twice from one cooking counts once."""
    buy: dict[str, dict] = {}
    have: dict[str, str] = {}
    seen: set[int] = set()
    left = {id(p): holds_grams(p) for p in pantry}
    portions_of: dict[int, float] = {}  # what all its meals eat, or one cooking meant to last for several
    for rid in {m.get("tandoor_id") for m in meals if m.get("tandoor_id")}:
        its = [m for m in meals if m.get("tandoor_id") == rid]
        portions_of[rid] = max(sum(float(m.get("eat") or 1) for m in its), *(float(m.get("cooks") or 0) for m in its))
    for m in sorted(meals, key=lambda m: m.get("date") or ""):
        rid = m.get("tandoor_id")
        if m.get("food_id"):  # a plain food is its own only ingredient, each time it's planned
            takes = [{"food": m["name"], "amount": grams_said(m), "grams": m["grams"] * float(m.get("servings") or 1)}]
        elif not rid or rid in seen or rid in cooked:
            continue
        else:
            seen.add(rid)
            # More portions than the recipe makes take more of everything. Fewer still count as the whole recipe.
            times = max(1.0, portions_of[rid] / float(m.get("makes") or float("inf")))
            takes = [{**n, "amount": times_as_much(n["amount"], times), "grams": n["grams"] * times if n.get("grams") else None}
                     for n in needs.get(rid, [])] if times > 1.05 else needs.get(rid, [])
        for n in takes:
            key = food_key(n["food"])
            if key in ALWAYS_THERE:
                continue
            amount, grams = n["amount"], n.get("grams") or grams_taken(n)
            bags = [p for p in pantry if p["amount"] > 0 and in_date(p, m.get("date") or "")
                    and (covers(p, n["food"]) or (m.get("food_id") and p.get("food_id") == m["food_id"]))]
            if bags and grams is not None and m.get("food_id") and is_cooked(m.get("described") or n["food"]):
                share = cooks_to(m.get("described") or n["food"], bags[0]["food"])
                grams = grams / share if share else None
            if bags:
                known = [left[id(p)] for p in bags]
                there = sum(g for g in known if g is not None)
                if grams is None or None in known or there >= 0.9 * grams:
                    have.setdefault(key, labels([n["food"]])[0])
                    short = 0.0
                else:
                    short = grams - there
                if grams is not None and None not in known:
                    want = grams
                    for p in bags:
                        used = min(want, left[id(p)] or 0.0)
                        left[id(p)] = (left[id(p)] or 0.0) - used
                        want -= used
                if not short:
                    continue
                if there > 0.05 * (grams or 0):
                    amount = more_of(short, bags[0])
            row = buy.setdefault(key, {"key": key, "name": labels([n["food"]])[0], "amounts": [], "meals": []})
            if amount:
                row["amounts"].append(amount)
            if m["name"] not in row["meals"]:
                row["meals"].append(m["name"])
    return ([{"key": b["key"], "name": b["name"], "amount": " + ".join(b["amounts"]), "meals": ", ".join(b["meals"])}
             for b in buy.values()], sorted((v for k, v in have.items() if k not in buy), key=str.casefold))


def more_of(grams: float, p: dict) -> str:
    """"1.5 lb more", in the unit their pantry has it in."""
    n = float(p["amount"]) * grams / (holds_grams(p) or grams)
    unit = p.get("unit") or ""
    return f"{math.ceil(n):g} more" if unit.casefold() in ("", "piece") else f"{math.ceil(n * 10) / 10:g} {unit} more"


SALTY = re.compile(r"\b(?:broth|stock|bouillon|tamari|soy sauce)\b", re.I)
CANNED = re.compile(r"\bcanned\b|\bcans? of\b", re.I)
LESS_SALT = re.compile(r"\b(?:low|lower|less|reduced|no|without|free)\b[\s-]*(?:added[\s-]*)?(?:sodium|salt)|\bunsalted\b|\bsalt[\s-]free\b", re.I)


def less_salt(name: str) -> str:
    """The version of a salty staple to buy: "low-sodium chicken broth"."""
    if LESS_SALT.search(name):
        return name
    if SALTY.search(name):
        return f"low-sodium {name}"
    return f"no-salt-added {name}" if CANNED.search(name) else name


# The names Kroger's own stores go by. What's to be bought anywhere else isn't looked up or priced at Kroger.
KROGERS = {"kroger", "krogers", "kroger marketplace", "bakers", "city market", "dillons", "food 4 less", "foods co", "fred meyer", "frys", "gerbes", "harris teeter",
           "jay c", "king soopers", "marianos", "metro market", "pay less", "pick n save", "qfc", "ralphs", "smiths"}


def elsewhere(store: str) -> bool:
    """Is it for a store that isn't Kroger's?"""
    return bool(store) and " ".join(re.sub(r"[^\w\s]", "", store.casefold()).split()) not in KROGERS


def show_item(row: dict, never: Callable[[str], bool], diet: Mapping[str, str]) -> dict:
    strict, prefer = (next(iter(diet_check(row["name"], "", at(diet, level))["has"]), None) for level in ("strict", "prefer"))
    picked = (row.get("product") or {}).get("not_for") if at(diet, "strict") else None
    warn = "On your never-eat list" if never(row["name"]) else \
        f"{'. '.join(picked)}, so it doesn't fit you" if picked else \
        f"Usually has {RULES[strict].noun}, so pick a version without" if strict else \
        f"Usually has {RULES[prefer].noun}, which you'd rather avoid" if prefer else None
    store = row.get("store") or ""
    away = elsewhere(store)
    return {"warn": warn, "store": store, "elsewhere": away,
            "id": row["id"], "name": row["name"], "amount": row["amount"] or "", "meals": row["meals"] or "",
            "got": row["got_at"] is not None, "product": None if away else row.get("product"),
            "carted": (row.get("product") or {}).get("carted")}
