"""What nutrition-api does, shared by the REST routes and the MCP tools.

NutritionService takes its storage, FDC client and totals writer as
arguments, so tests run it against an in-memory store and fakes.

Every write returns exactly what it recorded, so a wrong amount shows up in
the reply. Writes touch only nutrition records and, through the Tandoor
methods, their Tandoor (recipes and their pictures, nutrients, meal plan,
pantry); Garmin/FitDays data is never written here.
"""

from __future__ import annotations

import base64
import binascii
import logging
import os
import re
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Iterable, Optional
from zoneinfo import ZoneInfo

import nutrition_butler as butler
import nutrition_checkin as checkin
import nutrition_fill as filling
from nutrition_alike import Relatives
import nutrition_home as home
import nutrition_logos as logos
import nutrition_quests as questing
import nutrition_supplements as pills
from nutrition_barcode import ask_off, breaks, every_word, look_up, never_in, warnings
from nutrition_diet import MAIN, RULES, ask_label, at
from nutrition_diet import recipe as diet_check
import recipe_page
from recipe_book import FIRST_ID
from nutrition_body import body
from nutrition_barcode import normalize as normalize_barcode
from nutrition_core import (
    NUTRIENT_KEYS,
    NUTRIENT_LABELS,
    NUTRIENT_UNITS,
    Totals,
    batch_ingredients,
    food_totals,
    parse_fdc_food,
    per_100g_from_serving,
    portion_totals,
    rank_foods,
    search_words,
)
from nutrition_dri import CDRR, MIN_COVERAGE, NUTRIENTS, Reference, reference
import nutrition_stimulants as stimulant
import nutrition_units as units
from nutrition_fdc import FdcError
import weight_goal as goals
from nutrition_log import RECENT_DAYS, day_counts, is_liquid, odd_amount, recent
from nutrition_sugar import with_added_sugar
from nutrition_retention import (
    FOOD_GROUPS,
    cooked_foods,
    effective_codes,
    parse_retention_text,
)
from nutrition_ideas import FOOD_IDS, IDEAS
from nutrition_kroger import for_the_list, full_name, searched, spot, unsuited, zone
from nutrition_places import PLACES
import nutrition_charts as charts
import nutrition_match as matching
import nutrition_pick as picking
import nutrition_receipt as receipts
import nutrition_planner as planner
from nutrition_reserve import holds
from nutrition_suggest import ALWAYS_THERE, CONDIMENT, SNACKS, _label, build, covers, labels, never_match, off_rules, on_hand, same_food
from tandoor_client import TandoorError
from tandoor_client import find as tandoor_find
from tandoor_client import get as tandoor_get
from nutrition_records import Records
from nutrition_voice import (
    left_phrase,
    logged_speech,
    meal_for_hour,
    pick_batch,
    portions_phrase,
    today_speech,
)
from said import Missing, NotReady, Wrong, words

log = logging.getLogger("nutrition-api")

LISTING_DAYS = 30  # how long a package's ingredient list is trusted before asking again
LOCAL_TZ = os.environ.get("NUTRITION_TZ") or os.environ.get("HEALTH_METRICS_TZ") or "UTC"
MAX_PERIOD_DAYS = 92
ML_PER_OZ = home.ML_PER_OZ
# A planned meal that is only a title, like "3 boiled eggs".
EGGS = re.compile(r"(\d{1,2}) (?:large )?(?:hard[- ]?)?(?:boiled )?eggs?", re.I)
BOILED_EGG, EGG_G = 173424, 50
IDEAS_WAIT_S = 1.5  # for a quest's food ideas, the first time only
LABEL_KEYS = {"energy_kcal", "fat_g", "sat_fat_g", "sodium_mg", "carbs_g", "fiber_g", "sugars_g", "added_sugars_g",
              "protein_g"}
READINGS_S = 30  # one page asks for the scale and the watch several times; a new weigh-in should show at once
TANDOOR_CACHE_S = 600  # reading every recipe takes a request each
BOUGHT_DAYS = 120
NOBODY = never_match([])  # for a guest or a pet: nothing is off limits
RECEIPT_DAYS = 120  # a product they chose this lately is the likeliest one on a receipt
STORE_DAYS, STORES_SHOWN = 365, 12  # how long a store is offered after it was last used, and how many
SPOT_DAYS, SPOTS_AT_ONCE = 30, 60  # how long an aisle is believed, and how many are asked about in one go
PLAN_EATEN_DAYS = 60  # what was eaten from the plan is remembered for this long
PLAN_FOODS_DAYS = 120  # how long a past plan keeps what its plain foods were
MAX_PLAN_GRAMS = 5000
PICTURES_S = 14  # to find a page's pictures, well within the time an app waits
PICTURE_SIDE, CHAT_PICTURE_SIDE = 1200, 800  # pixels: saved in Tandoor, shown in chat
NUTRIENTS_NEXT = ("This recipe has no USDA nutrients yet: match its ingredients to USDA "
                  "foods in grams and save them with add_recipe and this tandoor_id.")


def today() -> date:
    return datetime.now(ZoneInfo(LOCAL_TZ)).date()


def parse_day(value: Optional[str]) -> date:
    if not value:
        return today()
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise Wrong(f"'{value}' is not a date; use YYYY-MM-DD") from None


def _hit(food_id: int, food: dict) -> dict:
    return {"food_id": food_id, "description": food["description"],
            "data_type": food["data_type"], "brand": food.get("brand"),
            "tracked_nutrients_reported": len(food["nutrients"])}


def label_fields(values: dict[str, float]) -> list[dict]:
    """What to ask for from a package: the usual lines, plus any other
    nutrient already known. value None means the label doesn't list it."""
    return [{"key": k, "label": "Calories" if k == "energy_kcal" else NUTRIENT_LABELS[k],
             "unit": "" if k == "energy_kcal" else NUTRIENT_UNITS[k], "value": values.get(k)}
            for k in NUTRIENT_KEYS if k in LABEL_KEYS or k in values]


class NutritionService:
    def __init__(self, store: Any, fdc: Any,
                 totals_write: Optional[Callable[[list[tuple[int, dict, dict]]], None]] = None,
                 totals_delete: Optional[Callable[[list[date]], None]] = None,
                 tz: str = LOCAL_TZ,
                 retention_fetch: Optional[Callable[[], str]] = None,
                 tandoor: Optional[Callable[[], Any]] = None, kroger: Any = None,
                 scale: Optional[Callable[[date], list[dict]]] = None,
                 burned: Optional[Callable[[date], list[dict]]] = None,
                 announce: Optional[Callable[[str], None]] = None,
                 wake: Optional[Callable[[], str]] = None, awake: Callable[[], bool] = lambda: False,
                 logo_key: Callable[[], str] = lambda: "",
                 checkin_write: Optional[Callable[[date, Optional[str]], None]] = None,
                 sensor: Optional[Callable[[date], bool]] = None,
                 weights_write: Optional[Callable[[dict[date, float], date], None]] = None):
        self.store = store
        self.fdc = fdc
        self.totals_write = totals_write
        self.totals_delete = totals_delete
        self.tz = tz
        self.retention_fetch = retention_fetch
        self.tandoor = tandoor  # returns a tandoor_client.Client; None = not set up
        self.cart: Optional[Callable[[list[dict], str], None]] = None  # adds to their real Kroger cart; None = not set up
        self._carting = threading.Lock()
        self.kroger = kroger  # a nutrition_kroger.Kroger; None = not set up
        self.burned = burned  # the watch's calories by day since a day; None = not set up
        self.scale = scale  # the FitDays scale's weigh-ins since a day; None = not set up
        self.announce = announce  # says a sentence through Butler; None = not set up
        self.logo_key = logo_key  # Logo.dev, or empty for the restaurants' own icons
        self.wake, self.awake = wake, awake  # starts a Claude run for a note from the app, and whether that's set up
        self.weights_write = weights_write  # shares the weights typed in here with the analyses; None = not set up
        self.checkin_write = checkin_write  # copies a day's check-in beside the watch data, or takes it out; None = not set up
        self._relatives: Optional[Relatives] = None  # built the first time a food has a gap
        self._alike: dict[int, tuple[int, list[dict]]] = {}  # food -> (its gaps, the USDA foods like it)
        self._cards: dict[bool, tuple[float, list[dict]]] = {}  # for a fresh day or today: (good until, what they could eat)
        self._reading: dict[bool, threading.Thread] = {}
        self._matcher: Optional[matching.Matcher] = None
        self._stocking = threading.Lock()  # one change to what's taken out at a time
        self._packages: dict[str, dict] = {}
        self._diet_edits = 0  # so ideas begun before a change of diet aren't kept
        self.records = Records(store, today)
        self.sensor = sensor  # whether a glucose sensor sent anything since a day; None = not set up
        self._checking = False  # quests are being brought up to date
        self._scale_cache: Optional[tuple[float, list[dict]]] = None  # (good until, rows)
        self._scale_ok = True
        self._burn_cache: tuple[float, list[dict]] = (0.0, [])  # (good until, rows)
        self._filled: Optional[date] = None  # the day supplements were last filled in
        self._tandoor_cache: Optional[tuple[float, list[dict]]] = None
        self._tandoor_lock = threading.Lock()  # one reading of the recipes at a time
        self._tandoor_edits = 0  # so a reading begun before a change isn't kept
        self._photos: dict[str, tuple[bytes, str]] = {}
        self._marking = threading.Lock()

    # cooking losses -------------------------------------------------------
    def load_retention(self, force: bool = False) -> dict:
        """Fill the retention table from USDA's file, once. Safe to call at
        every start: it does nothing when the table already has rows."""
        have = self.store.retention_count()
        if have and not force:
            return {"loaded": False, "methods": have}
        if self.retention_fetch is None:
            raise NotReady("no retention source configured")
        rows = parse_retention_text(self.retention_fetch())
        self.store.load_retention(rows)
        return {"loaded": True, "methods": self.store.retention_count()}

    def find_cooking_methods(self, query: str = "") -> dict:
        if not self.store.retention_count():
            return {"methods": [], "note": "The USDA cooking-loss table isn't loaded yet; "
                    "nutrition-api loads it at start. Log without a cooking method for now."}
        rows = self.store.search_retention(query or "")
        return {"methods": [
            {"retention_code": r["code"], "description": r["description"],
             "food_group": FOOD_GROUPS.get(r["food_group"], r["food_group"])}
            for r in rows
        ]}

    def _retention_table(self, codes: Any) -> dict[str, dict]:
        """Rows for the given codes; raises on a code the table doesn't have."""
        wanted = sorted({str(c) for c in codes if c})
        if not wanted:
            return {}
        table = self.store.get_retention(wanted)
        unknown = [c for c in wanted if c not in table]
        if unknown:
            raise Wrong(f"unknown cooking method code(s): {', '.join(unknown)}; "
                             "use find_cooking_methods")
        return table

    def _cooking_summary(self, codes: dict[int, str], foods: dict[int, dict],
                         table: dict[str, dict]) -> list[dict]:
        return [
            {"food_id": fid, "food": foods.get(fid, {}).get("description", "?"),
             "retention_code": code, "method": table[code]["description"]}
            for fid, code in codes.items() if code in table
        ]

    @staticmethod
    def _losses(raw: Totals, cooked: Totals) -> dict[str, str]:
        out = {}
        for k in NUTRIENT_KEYS:
            r, c = raw.amounts.get(k, 0.0), cooked.amounts.get(k, 0.0)
            if r > 0 and (r - c) / r >= 0.01:
                out[k] = f"{round(100 * (r - c) / r)}% lost"
        return out

    # foods ------------------------------------------------------------
    def search_foods(self, query: str, data_types: Optional[list[str]] = None,
                     limit: int = 10) -> dict:
        query = (query or "").strip()
        if not query:
            raise Wrong("query is empty")
        own = [
            {"food_id": f["id"], "description": f["description"], "data_type": "Custom"}
            for f in self.store.search_custom_foods(query, limit=5)
        ]
        # Saved foods (the imported generic library plus anything looked up
        # before) answer first; FDC is only asked for Branded or on a miss.
        words = search_words(query)
        local = [
            _hit(f["id"], f)
            for f in rank_foods(self.store.search_fdc_foods(words, data_types), words)[:limit]
        ]
        if local and "Branded" not in (data_types or []):
            return {"own_foods": own, "fdc_foods": local}
        try:
            hits = self.fdc.search(query, data_types=data_types, page_size=limit)
        except FdcError as e:
            if not local and not own:
                raise
            return {"own_foods": own, "fdc_foods": local,
                    "note": f"{e.said}. Showing saved foods only; newer or packaged "
                            "products may be missing."}
        fdc = [_hit(p["fdc_id"], p) for p in map(parse_fdc_food, hits)]
        seen = {f["food_id"] for f in fdc}
        fdc += [f for f in local if f["food_id"] not in seen]
        return {"own_foods": own, "fdc_foods": fdc[:limit]}

    def _foods(self, ids: list[int]) -> dict[int, dict]:
        """Stored foods, with added sugar worked out where USDA lists only the
        total, and what a label leaves out estimated from a similar food."""
        foods = with_added_sugar(self.store.get_foods(ids))
        out = {}
        for i, f in foods.items():
            for like in self._like(f) if filling.gaps(f) else ():
                f = filling.fill(f, like)
            out[i] = f
        return out

    def _like(self, food: dict) -> list[dict]:
        """What fills this food's gaps, in order: the USDA food like it, the one
        that fills that one's gaps, then what its other relatives agree on."""
        fid, n = int(food["id"]), len(filling.gaps(food))
        if fid not in self._alike or self._alike[fid][0] != n:
            by_hand = filling.stand_in(food)
            like = self.store.get_foods([by_hand]).get(by_hand) if by_hand else filling.similar(
                food, lambda words: rank_foods(self.store.search_fdc_foods(words), words)
            ) if filling.is_product(food) else None
            more = filling.stand_in(like) if like else None
            found = [x for x in (like, self.store.get_foods([more]).get(more) if more else None) if x]
            left = food
            for x in found:
                left = filling.fill(left, x)
            if filling.gaps(left) and not filling.altered(food):
                if self._relatives is None:
                    self._relatives = Relatives(self.store.generic_foods(filling.GENERIC))
                got, name = self._relatives.guess(food, filling.gaps(left), filling.is_product(food))
                if got:
                    found.append({"description": name, "nutrients": got})
            self._alike[fid] = (n, found)
        return self._alike[fid][1]

    def ensure_foods(self, food_ids: list[int]) -> dict[int, dict]:
        """Food rows for these ids, fetching and caching FDC foods not yet
        stored. A missing custom food (negative id) is an error."""
        ids = sorted({int(i) for i in food_ids})
        have = self._foods(ids)
        for food_id in ids:
            if food_id in have:
                continue
            if food_id <= 0:
                raise Missing(f"No food with id {food_id}")
            parsed = parse_fdc_food(self.fdc.get_food(food_id))
            self.store.upsert_fdc_food(parsed)
        if len(have) < len(ids):
            have = self._foods(ids)
        return have

    def get_food(self, food_id: int) -> dict:
        food = self.ensure_foods([food_id])[int(food_id)]
        return {
            "food_id": food["id"],
            "description": food["description"],
            "data_type": food["data_type"],
            "portions": food["portions"],
            "liquid": is_liquid(food["description"], " ".join(p.get("description") or "" for p in food["portions"])),
            "per_100g": {
                k: {"amount": round(v, 3), "unit": NUTRIENT_UNITS[k]}
                for k, v in food["nutrients"].items()
            },
            "not_reported": [k for k in NUTRIENT_KEYS if k not in food["nutrients"]],
        }

    def add_custom_food(self, name: str, serving_description: str, serving_grams: float,
                        nutrients_per_serving: dict[str, float]) -> dict:
        name = (name or "").strip()
        if not name:
            raise Wrong("name is empty")
        per100 = per_100g_from_serving(nutrients_per_serving, float(serving_grams))
        portions = [{"description": serving_description or "1 serving",
                     "grams": float(serving_grams)}]
        food_id = self.store.add_custom_food(name, per100, portions)
        return {"food_id": food_id, "description": name, "serving": portions[0],
                "nutrients_per_serving": nutrients_per_serving}

    # recipes and batches ------------------------------------------------
    def add_recipe(self, name: str, servings: float, ingredients: list[dict],
                   source_url: Optional[str] = None, notes: Optional[str] = None,
                   tandoor_id: Optional[int] = None) -> dict:
        name = (name or "").strip()
        if not name:
            raise Wrong("name is empty")
        if not ingredients:
            raise Wrong("a recipe needs at least one ingredient")
        if float(servings) <= 0:
            raise Wrong("servings must be greater than 0")
        clean: list[dict[str, Any]] = []
        for ing in ingredients:
            grams = float(ing["grams"])
            if grams <= 0:
                raise Wrong(f"grams must be greater than 0 ({ing.get('original_text') or ing})")
            clean.append({"food_id": int(ing["food_id"]), "grams": grams,
                          "original_text": ing.get("original_text"),
                          "retention_code": ing.get("retention_code") or None})
        table = self._retention_table(i["retention_code"] for i in clean)
        foods = self.ensure_foods([i["food_id"] for i in clean])
        recipe_id = self.store.add_recipe(name, float(servings), source_url, notes, clean,
                                          tandoor_id=int(tandoor_id) if tandoor_id else None)
        codes = effective_codes([(i["food_id"], i["retention_code"]) for i in clean])
        pairs = [(i["food_id"], i["grams"]) for i in clean]
        raw = {fid: f["nutrients"] for fid, f in foods.items()}
        per_serving = portion_totals(pairs, cooked_foods(raw, codes, table), float(servings))
        return {
            "recipe_id": recipe_id,
            "name": name,
            "servings": float(servings),
            "tandoor_id": int(tandoor_id) if tandoor_id else None,
            "ingredients": [
                {**i, "description": foods[i["food_id"]]["description"]} for i in clean
            ],
            "cooking": self._cooking_summary(codes, foods, table),
            "lost_to_cooking": self._losses(portion_totals(pairs, raw, float(servings)),
                                            per_serving),
            "per_serving_as_written": self._summary(per_serving),
            **self._nutrients_to_tandoor(recipe_id),
        }

    # matching a Tandoor recipe's ingredients (nutrition_match) -----------
    def unmatched(self) -> list[dict]:
        """Tandoor recipes whose nutrients aren't worked out yet."""
        rows = self._originals()
        linked = self.store.recipes_for_tandoor([int(o["id"]) for o in rows])
        old = self.store.outdated_recipes()
        return sorted(({"tandoor_id": int(o["id"]), "name": o["name"], "outdated": int(o["id"]) in old}
                       for o in rows if int(o["id"]) in old or not linked.get(int(o["id"]))),
                      key=lambda x: x["name"].casefold())

    def _to_match(self, tandoor_id: int) -> dict:
        recipe = next((o for o in self._originals() if int(o["id"]) == int(tandoor_id)), None)
        if recipe is None:
            raise Missing("That recipe isn't in your recipes.")
        if int(tandoor_id) not in self.store.outdated_recipes() and self.store.recipes_for_tandoor([int(tandoor_id)]).get(int(tandoor_id)):
            raise Wrong(f"{recipe['name']} has its nutrients already")
        return recipe

    def _matching(self) -> matching.Matcher:
        if self._matcher is None:
            self._matcher = matching.Matcher(self.store.generic_foods(("SR Legacy", "Foundation")))
        return self._matcher

    def match_recipe(self, tandoor_id: int) -> dict:
        """A best guess for every ingredient, to confirm. Saves nothing."""
        recipe = self._to_match(tandoor_id)
        texts = [matching.written(i) for i in recipe["ingredients"] if "header" not in i and (i.get("food") or "").strip()]
        return {"tandoor_id": int(tandoor_id), "name": recipe["name"], "servings": recipe.get("servings"),
                "lines": matching.match(texts, self._matching(), matching.learn(self.store.recipe_lines()), self.store.get_foods)}

    def match_grams(self, text: str, food_id: int) -> dict:
        """What a line weighs as another food."""
        food = self.ensure_foods([food_id])[food_id]
        got, _how = matching.grams(matching.read(text), food)
        return {"food_id": food_id, "description": food["description"], "grams": None if got is None else round(got, 1)}

    def save_match(self, tandoor_id: int, servings: float, lines: list[dict]) -> dict:
        """What they confirmed becomes the recipe's nutrients, here and in Tandoor."""
        recipe = self._to_match(tandoor_id)
        got = self.add_recipe(recipe["name"], servings, [{"food_id": x["food_id"], "grams": x["grams"], "original_text": x["text"]} for x in lines],
                              source_url=recipe.get("source_url"), tandoor_id=int(tandoor_id))
        a = self._per_serving(self.store.get_recipe(got["recipe_id"])).amounts
        return {"recipe_id": got["recipe_id"], "name": got["name"], "kcal": round(a.get("energy_kcal", 0)), "protein_g": round(a.get("protein_g", 0))}

    def plan_and_shop(self, meals: list[dict]) -> dict:
        """Saves a proposed week, then puts what it needs on the shopping list."""
        out: dict[str, Any] = {"meals": self.plan_meals(meals), "added": [], "list_failed": False}
        last = max(date.fromisoformat(m["date"]) for m in out["meals"])
        try:
            out["added"] = self.shop_for_plan(min(14, max(1, (last - today()).days + 1)))["added"]
        except Exception as e:  # noqa: BLE001 - the plan is saved either way
            log.warning("the plan was saved, but not its shopping: %s", type(e).__name__)
            out["list_failed"] = True
        return out

    def find_recipes(self, query: str = "") -> list[dict]:
        return self.store.find_recipes(query or "")

    # Tandoor ---------------------------------------------------------------
    def _tandoor(self) -> Any:
        if self.tandoor is None:
            raise NotReady("Tandoor isn't set up for nutrition-api (TANDOOR_API_TOKEN)")
        return self.tandoor()

    def tandoor_find(self, query: str, favorites: bool = False,
                     missing_nutrients: bool = False) -> list[dict]:
        from tandoor_client import find

        hits = find(self._tandoor(), query, favorites)
        linked = self.store.recipes_for_tandoor([int(h["id"]) for h in hits])
        return [{**h, "nutrition_recipe_ids": linked.get(int(h["id"]), [])} for h in hits
                if not (missing_nutrients and linked.get(int(h["id"])))]

    def recipe_page(self, tandoor_id: int) -> dict:
        from tandoor_client import page

        out = page(self._tandoor(), int(tandoor_id))
        ids = self.store.recipes_for_tandoor([int(tandoor_id)]).get(int(tandoor_id))
        recipe = self.store.get_recipe(max(ids)) if ids else None
        # recipe_id is what a cooking of it is recorded under, None until its nutrients are worked out.
        return {**out, "nutrition": self._recipe_nutrition(recipe, out.pop("properties")), "recipe_id": recipe["id"] if recipe else None,
                "nutrients_old": int(tandoor_id) in self.store.outdated_recipes(), "can_delete": int(tandoor_id) >= FIRST_ID, "can_picture": True}

    def _recipe_nutrition(self, recipe: Optional[dict], written: list[dict]) -> list[dict]:
        """One serving, beside their own daily targets. Without a recipe worked
        out here, whatever is written on the recipe, with nothing to compare."""
        if not recipe or not recipe["ingredients"]:
            return [{"label": p["name"], "amount": round(p["amount"], 2), "unit": p["unit"]} for p in written]
        return self._assessed(self._reference(), self._per_serving(recipe), judge_low=False, own=self._own_targets())

    def recipe_units(self) -> dict:
        """What an ingredient can be measured in, spelled the way the recipes already do."""
        from tandoor_client import unit_names

        return unit_names(self._tandoor())

    def change_ingredients(self, tandoor_id: int, seen: list[int], changes: list[dict]) -> dict:
        """Several ingredient changes as one save. seen is every ingredient the
        page showed, so an old page, or a second try of a save that went
        through, is refused and not applied on top."""
        now = [i["id"] for s in self.recipe_page(tandoor_id)["steps"] for i in s["ingredients"]]
        if sorted(now) != sorted(seen):
            raise Wrong("The recipe has changed since you opened it. Go back and open it again to see how it is now.")
        out = self.tandoor_edit(tandoor_id, ingredients=changes)
        lost = [i.get("food") or i.get("header") for i in out.get("lost", {}).get("ingredients", [])]
        return {**self.recipe_page(tandoor_id), "changed": out["changed"], "lost": [x for x in lost if x]}

    def write_recipe(self, name: str, servings: int, ingredients: str, steps: str, **details: Any) -> dict:
        """One typed by hand, the way people write them. Each ingredient goes to the step that names it."""
        items, told = recipe_page.typed(ingredients), recipe_page.typed_steps(steps)
        if not items:
            raise Wrong("Type at least one ingredient")
        if len(items) > 200 or len(told) > 100:
            raise Wrong("That's more than one recipe can hold: 200 ingredients and 100 steps")
        made = self.tandoor_add({"name": name, "servings": servings, "ingredients": items, "steps": told, "by_hand": True, **details})
        return {k: made[k] for k in ("id", "name", "created")}

    def recipe_from_link(self, url: str, draft: bool = False) -> dict:
        """With draft, a page that isn't set up for recipe apps is read by its
        headings instead. That is never saved: it goes back to be checked."""
        from tandoor_client import TandoorError

        try:
            got = self.tandoor_import_url(url)
        except (TandoorError, Wrong):
            read = self._recipe_as_read(url) if draft else None
            if read is None:
                raise
            return {"created": False, "draft": read}
        return {"id": got["id"], "name": got["name"], "created": got["created"], "picture": bool(got.get("image")),
                "pictures": int(got.get("pictures") or 0)}

    def _recipe_as_read(self, url: str) -> Optional[dict]:
        import recipe_page
        import tandoor_picture as pictures

        try:
            page = pictures.fetch(url, page=True, until=time.monotonic() + PICTURES_S).decode("utf-8", "replace")
        except Wrong:
            return None  # what went wrong the first time says more
        found = recipe_page.guess(page)
        return {**found, "source_url": url} if found else None

    def recipe_pictures(self, tandoor_id: int) -> dict:
        """The pictures on the web page a recipe came from, small, to pick one from."""
        import recipe_page
        import tandoor_picture as pictures

        source = self._tandoor().request("GET", f"recipe/{tandoor_id}/").get("source_url")
        if not source:
            raise Missing("This recipe has no web page to look for pictures on")
        until = time.monotonic() + PICTURES_S
        page = pictures.fetch(source, page=True, until=until).decode("utf-8", "replace")
        found = pictures.choices(recipe_page.pictures(page, source), until)
        return {"pictures": [{"url": f["url"], "jpeg": base64.b64encode(f["jpeg"]).decode()} for f in found]}

    def set_recipe_picture(self, tandoor_id: int, url: Optional[str] = None, photo: Optional[str] = None) -> dict:
        """One from the web, one sent along in base64, or with neither, no picture."""
        import tandoor_picture as pictures
        from tandoor_client import remove_picture, upload_picture

        if url and photo:
            raise Wrong("Send an address or a photo, not both")
        client = self._tandoor()
        if not (url or photo):
            remove_picture(client, tandoor_id)
        else:
            try:
                data = pictures.fetch(url) if url else base64.b64decode(photo or "", validate=True)
            except binascii.Error:
                raise Wrong("That isn't a picture I can read (JPEG, PNG, WebP or GIF)") from None
            upload_picture(client, tandoor_id, pictures.as_jpeg(data, PICTURE_SIDE))
        self._photos.pop(f"recipe:t{tandoor_id}", None)
        self.forget_tandoor()
        return {"picture": bool(url or photo)}

    def change_recipe(self, tandoor_id: int, seen: list[int], steps: list[dict], tags: Optional[list[str]] = None, **details: Any) -> dict:
        """Its name, servings, times, tags and steps as one save. seen is every step the page showed; see change_ingredients.
        tags is all it should have."""
        page = self.recipe_page(tandoor_id)
        if tags is not None:
            want = {t.strip().casefold() for t in tags}
            details |= {"add_keywords": [t for t in tags if t.strip()], "remove_keywords": [t for t in page["tags"] if t.casefold() not in want]}
        if sorted(s["id"] for s in page["steps"]) != sorted(seen):
            raise Wrong("The recipe has changed since you opened it. Go back and open it again to see how it is now.")
        out = self.tandoor_edit(tandoor_id, steps=steps or None, **details)
        return {**self.recipe_page(tandoor_id), "changed": out["changed"]}

    def change_tag(self, tag: str, to: Optional[str] = None) -> dict:
        """Take a tag off every recipe, or give it another name. One name for two tags makes them one."""
        from tandoor_edit import edit_recipe

        client, changed = self._tandoor(), 0
        for r in self._read_originals():  # as they are now, not the copy kept for a few minutes
            if tag in r["keywords"]:
                changed += edit_recipe(client, int(r["id"]), remove_keywords=[tag], add_keywords=[to] if to else None)["changed"]
        self.forget_tandoor()
        if not changed:
            raise Missing("No recipe has that tag anymore")
        return {"changed": changed}

    def delete_recipe(self, tandoor_id: int) -> dict:
        if tandoor_id < FIRST_ID:
            raise Wrong("This recipe is in Tandoor, so delete it there")
        self._tandoor().request("DELETE", f"recipe/{tandoor_id}/")
        self.forget_tandoor()
        return {"deleted": tandoor_id}

    def tandoor_get(self, tandoor_id: int) -> dict:
        from tandoor_client import get

        recipe = get(self._tandoor(), int(tandoor_id))
        recipe["nutrition_recipe_ids"] = self.store.recipes_for_tandoor(
            [int(tandoor_id)]).get(int(tandoor_id), [])
        return recipe

    def tandoor_import_url(self, url: str, link_recipe_id: Optional[int] = None) -> dict:
        from tandoor_client import import_url

        result = import_url(self._tandoor(), url)
        self.forget_tandoor()
        return self._link(result, link_recipe_id)

    def tandoor_add(self, recipe: dict, allow_duplicate: bool = False,
                    link_recipe_id: Optional[int] = None, image_url: Optional[str] = None,
                    copy_picture_from: Optional[int] = None) -> dict:
        from tandoor_client import create

        if not (recipe or {}).get("name"):
            raise Wrong("the recipe needs a name")
        result = create(self._tandoor(), recipe, allow_duplicate=allow_duplicate)
        self.forget_tandoor()
        if image_url or copy_picture_from:
            result = {**result, **self._first_picture(result, image_url, copy_picture_from)}
        return self._link(result, link_recipe_id)

    def _first_picture(self, result: dict, image_url: Optional[str], copy_from: Optional[int]) -> dict:
        """The recipe is saved by now, so a picture that fails is reported."""
        if not result["created"]:
            return {"picture_error": "not set: this recipe was already there; use tandoor_set_picture"}
        try:
            return {"picture": self.tandoor_set_picture(int(result["id"]), image_url, copy_from)["picture"]}
        except (ValueError, LookupError, TandoorError) as e:
            return {"picture_error": f"{words(e)}; the recipe is saved without one"}

    def tandoor_edit(self, tandoor_id: int, **changes: Any) -> dict:
        """Change a Tandoor recipe in place; see tandoor_edit.edit_recipe."""
        from tandoor_edit import edit_recipe

        out = edit_recipe(self._tandoor(), int(tandoor_id), **changes)
        self.forget_tandoor()
        recipe = self.tandoor_get(int(tandoor_id))
        # The nutrients saved on it were worked out per serving from grams.
        if out["changed"] and (recipe["nutrition_recipe_ids"] or recipe["nutrients_per_serving"]) and (
                "servings" in out["was"] or self._food_changed(out["was"], changes.get("ingredients"))):
            self.store.recipe_outdated(int(tandoor_id))
            out["next_step"] = ("The nutrients on this recipe are from before this change. Save it again with "
                                "add_recipe and this tandoor_id, with today's grams and servings; the newest wins.")
        return {"tandoor_id": int(tandoor_id), **out, "recipe": recipe}

    @staticmethod
    def _food_changed(was: dict, entries: Optional[list]) -> bool:
        changed = {i["ingredient_id"] for i in was.get("ingredients", []) if "header" not in i}
        for e in entries or []:
            e = {"food": e} if isinstance(e, str) else e
            if e.get("ingredient_id") is None:
                if "header" not in e:
                    return True
            elif int(e["ingredient_id"]) in changed and e.keys() & {"food", "amount", "unit", "remove"}:
                return True
        return False

    def tandoor_set_picture(self, tandoor_id: int, image_url: Optional[str] = None,
                            copy_from: Optional[int] = None) -> dict:
        """Give a recipe a picture from a web address or another recipe. The
        picture is in hand before Tandoor is asked to replace the old one."""
        import tandoor_picture as pictures
        from tandoor_client import upload_picture

        if bool(image_url) == bool(copy_from):
            raise Wrong("give either image_url or copy_from")
        client = self._tandoor()
        data = pictures.fetch(image_url) if image_url else self._picture(int(copy_from or 0))
        upload_picture(client, int(tandoor_id), pictures.as_jpeg(data, PICTURE_SIDE))
        self._photos.pop(f"recipe:t{int(tandoor_id)}", None)
        return {"tandoor_id": int(tandoor_id), "picture": True}

    def _picture(self, tandoor_id: int) -> bytes:
        client = self._tandoor()
        address = client.request("GET", f"recipe/{tandoor_id}/").get("image")
        if not address:
            raise Missing(f"Recipe {tandoor_id} has no picture")
        got = client.image(address)
        if not got:
            raise Missing(f"Recipe {tandoor_id}'s picture can't be read from Tandoor")
        return got[0]

    def tandoor_picture(self, tandoor_id: int) -> bytes:
        """A recipe's picture as a JPEG small enough for a chat."""
        from tandoor_picture import as_jpeg

        return as_jpeg(self._picture(int(tandoor_id)), CHAT_PICTURE_SIDE)

    def link_tandoor(self, recipe_id: int, tandoor_id: Optional[int]) -> dict:
        if not self.store.set_recipe_tandoor(int(recipe_id), int(tandoor_id) if tandoor_id else None):
            raise Missing(f"No recipe with id {recipe_id}")
        return {"recipe_id": int(recipe_id), "tandoor_id": int(tandoor_id) if tandoor_id else None,
                **self._nutrients_to_tandoor(int(recipe_id))}

    def _link(self, result: dict, recipe_id: Optional[int]) -> dict:
        if recipe_id:
            linked = self.link_tandoor(int(recipe_id), int(result["id"]))
            return {**result, "linked_recipe_id": int(recipe_id),
                    "tandoor_nutrients": linked["tandoor_nutrients"]}
        if not self.store.recipes_for_tandoor([int(result["id"])]):
            return {**result, "next_step": NUTRIENTS_NEXT}
        return result

    def _write_nutrients(self, recipe: dict) -> dict:
        """Put a recipe's nutrients per serving, after cooking losses, on its
        Tandoor recipe. A nutrient none of its foods report is left out."""
        from tandoor_nutrients import write_nutrients

        per_serving = self._per_serving(recipe)
        known = {k: per_serving.amounts[k] for k in NUTRIENT_KEYS if per_serving.coverage(k) > 0}
        out = write_nutrients(self._tandoor(), int(recipe["tandoor_id"]), known)
        incomplete = [k for k in known if per_serving.coverage(k) < MIN_COVERAGE]
        if incomplete:
            out["incomplete_data"] = incomplete
        return out

    def _per_serving(self, recipe: dict) -> Totals:
        """One serving of a recipe as written, after cooking losses."""
        ingredients = recipe["ingredients"]
        foods = self.ensure_foods([int(i["food_id"]) for i in ingredients])
        codes = effective_codes([(int(i["food_id"]), i.get("retention_code")) for i in ingredients])
        return portion_totals(
            [(int(i["food_id"]), float(i["grams"])) for i in ingredients],
            cooked_foods({fid: f["nutrients"] for fid, f in foods.items()}, codes,
                         self._retention_table(codes.values())),
            float(recipe["servings"]))

    def _nutrients_to_tandoor(self, recipe_id: int) -> dict:
        """After a change to a linked recipe. The change itself is saved by
        now, so a Tandoor problem is reported, not raised. Only the newest
        recipe linked to a Tandoor recipe is written there."""
        recipe = self.store.get_recipe(recipe_id)
        if not recipe or not recipe.get("tandoor_id"):
            return {}
        tandoor_id = int(recipe["tandoor_id"])
        newest = max(self.store.recipes_for_tandoor([tandoor_id])[tandoor_id])
        if newest != int(recipe_id):
            return {"tandoor_nutrients": {
                "not_written": f"Tandoor shows the newer version, recipe {newest}"}}
        try:
            return {"tandoor_nutrients": self._write_nutrients(recipe)}
        except (TandoorError, RuntimeError) as e:
            log.warning("nutrients of recipe %s not written to Tandoor: %s", recipe_id, e)
            return {"tandoor_nutrients": {"error": f"{words(e)}; run tandoor_sync_nutrients later"}}

    def tandoor_sync_nutrients(self, recipe_id: Optional[int] = None) -> list[dict]:
        """Write nutrients to Tandoor for one linked recipe, or for all."""
        self._tandoor()  # not set up: say so once, not per recipe
        if recipe_id is None:
            ids = [int(r["id"]) for r in self.store.linked_recipes()]
        else:
            recipe = self.store.get_recipe(int(recipe_id))
            if recipe is None:
                raise Missing(f"No recipe with id {recipe_id}")
            if not recipe.get("tandoor_id"):
                raise Wrong(f"recipe {recipe_id} has no Tandoor recipe; use link_tandoor_recipe first")
            ids = [int(recipe_id)]
        return [{"recipe_id": i, **self._nutrients_to_tandoor(i)["tandoor_nutrients"]} for i in ids]

    # Tandoor's meal plan and pantry ------------------------------------------
    def meal_plan(self, start: Optional[str] = None, days: int = 7) -> dict:
        from tandoor_plan import list_meals

        if not 1 <= int(days) <= MAX_PERIOD_DAYS:
            raise Wrong(f"days must be 1 to {MAX_PERIOD_DAYS}")
        first = parse_day(start)
        last = first + timedelta(days=int(days) - 1)
        foods = self._plan_foods()
        return {"start": first.isoformat(), "end": last.isoformat(),
                "meals": [self._with_food(m, foods) for m in list_meals(self._tandoor(), first, last)]}

    # A planned meal can be a plain food: its food and grams are kept here by plan id, and the plan itself has its name.
    def _plan_foods(self) -> dict[str, dict]:
        return self.store.food_settings().get("plan_foods") or {}

    @staticmethod
    def _with_food(meal: dict, foods: dict[str, dict]) -> dict:
        """The planned meal with its food, unless it was made into something else in Tandoor since."""
        f = foods.get(str(meal["plan_id"]))
        if not f or meal["tandoor_id"] or meal["name"] != f["name"]:
            return meal
        return {**meal, **{k: f[k] for k in ("food_id", "grams", "retention_code") if f.get(k) is not None}}

    def _keep_plan_foods(self, changed: dict[int, Optional[dict]]) -> None:
        with self._marking:
            oldest = (today() - timedelta(days=PLAN_FOODS_DAYS)).isoformat()
            foods = {k: f for k, f in self._plan_foods().items() if f["day"] >= oldest}
            for plan_id, food in changed.items():
                foods.pop(str(plan_id), None)
                if food:
                    foods[str(plan_id)] = food
            self.store.set_food_setting("plan_foods", foods or None)

    def _plan_food(self, food_id: Any, grams: Any, retention_code: Optional[str] = None) -> tuple[dict, str]:
        """(what to keep about a planned plain food, what it's called), checked."""
        try:
            grams = round(float(grams), 1)
        except (TypeError, ValueError):
            raise Wrong("a plain food needs its grams") from None
        if not 0 < grams <= MAX_PLAN_GRAMS:
            raise Wrong(f"grams must be more than 0 and at most {MAX_PLAN_GRAMS}")
        food = self.ensure_foods([int(food_id)])[int(food_id)]
        self._retention_table([retention_code])
        return ({"food_id": int(food_id), "grams": grams, **({"retention_code": str(retention_code)} if retention_code else {})},
                food["description"][:64].strip())

    def _plan_food_amounts(self, meals: list[dict]) -> dict[int, tuple[dict[str, float], str]]:
        """{plan id: (nutrients in its grams, the food's own name)}, counted as logging it would."""
        planned = [m for m in meals if m.get("food_id")]
        foods = self._foods(sorted({int(m["food_id"]) for m in planned})) if planned else {}
        table = self._retention_table([m.get("retention_code") for m in planned])
        out = {}
        for m in planned:
            if food := foods.get(int(m["food_id"])):
                code = m.get("retention_code")
                cooked = cooked_foods({1: food["nutrients"]}, {1: code} if code else {}, table)[1]
                out[m["plan_id"]] = food_totals(cooked, m["grams"]).amounts, food["description"]
        return out

    def plan_meals(self, meals: list[dict]) -> list[dict]:
        from tandoor_plan import plan_meals

        wanted, foods = [], []
        for m in meals:
            food = None
            if m.get("food_id") is not None:
                if m.get("tandoor_id"):
                    raise Wrong("give tandoor_id or food_id, not both; plan them as two parts of the meal")
                food, name = self._plan_food(m["food_id"], m.get("grams"), m.get("retention_code"))
                m = {**m, "title": m.get("title") or name}
            elif m.get("grams") is not None or m.get("retention_code"):
                raise Wrong("grams and retention_code go with a food_id")
            wanted.append(m)
            foods.append(food)
        had, out = self._plan_foods(), plan_meals(self._tandoor(), wanted)
        keep: dict[int, Optional[dict]] = {}
        for i, (got, food) in enumerate(zip(out, foods)):
            if food:
                new = {**food, "name": got["name"], "day": got["date"]}
                if got["result"] == "unchanged" and had.get(str(got["plan_id"])) != new:
                    got = {**got, "result": "updated"}
                keep[got["plan_id"]] = new
                out[i] = {**got, **food}
            else:
                out[i] = self._with_food(got, had)
        if keep:
            self._keep_plan_foods(keep)
        return out

    def change_planned_meal(self, plan_id: int, food_id: Optional[int] = None, grams: Optional[float] = None,
                            retention_code: Optional[str] = None, **changes: Any) -> dict:
        from tandoor_plan import change_meal, one_meal

        changes = {k: v for k, v in changes.items() if v is not None}
        food = None
        if food_id is not None:
            if changes.get("tandoor_id"):
                raise Wrong("give tandoor_id or food_id, not both")
            food, name = self._plan_food(food_id, grams, retention_code)
            changes["title"] = changes.get("title") or name
        elif grams is not None or retention_code:
            now = self._with_food(one_meal(self._tandoor(), plan_id), self._plan_foods())
            if not now.get("food_id") or changes.get("tandoor_id"):
                raise Wrong("only a plain food has grams; change servings, or give a food_id with the grams")
            food, _ = self._plan_food(now["food_id"], now["grams"] if grams is None else grams, retention_code or now.get("retention_code"))
        got = change_meal(self._tandoor(), plan_id, **changes) if changes or not food else one_meal(self._tandoor(), plan_id)
        had = self._plan_foods().get(str(int(plan_id)))
        if food:
            self._keep_plan_foods({int(plan_id): {**food, "name": got["name"], "day": got["date"]}})
        elif had and (changes.get("tandoor_id") or changes.get("title")):
            self._keep_plan_foods({int(plan_id): None})  # it's another dish now
        elif had and had["day"] != got["date"]:
            self._keep_plan_foods({int(plan_id): {**had, "day": got["date"]}})
        return self._with_food(got, self._plan_foods())

    def remove_planned_meal(self, plan_id: int) -> dict:
        from tandoor_plan import remove_meal

        got = remove_meal(self._tandoor(), plan_id)
        if str(int(plan_id)) in (foods := self._plan_foods()):
            if got["removed"]:
                got = self._with_food(got, foods)
            self._keep_plan_foods({int(plan_id): None})
        return got

    def pantry(self, query: str = "", location: str = "", use_by_days: Optional[int] = None,
               include_used_up: bool = False) -> dict:
        from tandoor_plan import list_pantry

        return list_pantry(self._tandoor(), today(), query, location, use_by_days, include_used_up)

    def stock_pantry(self, items: list[dict]) -> list[dict]:
        from tandoor_plan import stock_pantry

        return stock_pantry(self._tandoor(), items, today())

    def stock_scanned(self, item: dict, code: Optional[str] = None) -> dict:
        """One item from the app. Its barcode ties the name it's given here to its ingredient list."""
        code = normalize_barcode(code) if code else None
        out = self.stock_pantry([item])[0]
        if code:
            self.store.name_listing(code, home.food_key(item["food"]))
        return out

    def update_pantry(self, changes: list[dict]) -> list[dict]:
        from tandoor_plan import update_pantry

        return update_pantry(self._tandoor(), changes, today())

    # suggestions -----------------------------------------------------------
    def _originals(self) -> list[dict]:
        """Every Tandoor recipe with its ingredients. Reading them takes
        seconds, so nobody waits for it when there's a copy: an old one is
        used once more while a new one is read behind it."""
        kept = self._tandoor_cache
        if kept is None:
            with self._tandoor_lock:  # pages that load together share one reading
                return self._tandoor_cache[1] if self._tandoor_cache else self._read_originals()
        if time.monotonic() - kept[0] >= TANDOOR_CACHE_S and self._tandoor_lock.acquire(blocking=False):
            threading.Thread(target=self._refresh_originals, name="tandoor-recipes", daemon=True).start()
        return kept[1]

    def _read_originals(self) -> list[dict]:
        edits, client = self._tandoor_edits, self._tandoor()
        with ThreadPoolExecutor(max_workers=6) as pool:
            originals = list(pool.map(lambda h: tandoor_get(client, int(h["id"])), tandoor_find(client, "")))
        if edits == self._tandoor_edits:
            self._tandoor_cache = (time.monotonic(), originals)
        return originals

    def _refresh_originals(self) -> None:
        """Holds the lock its caller took."""
        try:
            self._read_originals()
        except Exception as e:  # noqa: BLE001 - the copy stays, and the next page tries again
            log.warning("Tandoor's recipes not refreshed: %s", type(e).__name__)
        finally:
            self._tandoor_lock.release()

    def warm_up(self) -> None:
        """Read the recipes before anyone asks, and what they have for today's
        quests, so the first page after a start isn't missing its hints."""
        self._share_weights()
        try:
            self._originals()
        except Exception as e:  # noqa: BLE001 - Tandoor is optional
            log.info("Tandoor's recipes not read at start: %s", type(e).__name__)
        try:
            self._ideas_for(self.store.quests(today(), today()), False)
        except Exception as e:  # noqa: BLE001 - the page looks for itself
            log.info("no food ideas at start: %s", type(e).__name__)

    def forget_readings(self) -> None:
        """Ask for the weigh-ins and calories burned again, once new ones are in."""
        self._scale_cache = (0.0, self._scale_cache[1]) if self._scale_cache else None
        self._burn_cache = (0.0, self._burn_cache[1])

    def forget_tandoor(self) -> None:
        """Read the recipes again, after a new token or recipe."""
        self._tandoor_edits += 1
        self._tandoor_cache = None

    def _recipe_cards(self) -> list[dict]:
        """Every Tandoor recipe as they'd cook it: a saved nutrition version
        (their swaps, with nutrients) stands in for the Tandoor original, which
        may still list the soy sauce they replaced."""
        originals = self._originals()
        out, linked = [], self.store.recipes_for_tandoor([int(o["id"]) for o in originals])
        for o in originals:
            mine = linked.get(int(o["id"]))
            if mine:
                out.append(self._own_recipe(max(mine)))
            else:
                out.append({"key": f"recipe:t{o['id']}", "name": o["name"], "amounts": None,
                            "ingredients": [(i.get("food") or "", i.get("note") or "")
                                            for i in o["ingredients"] if "header" not in i]})
        return out

    def _own_recipe(self, recipe_id: int) -> dict:
        recipe = self.store.get_recipe(recipe_id)
        return {"key": self._key(recipe), "name": recipe["name"], "ingredients": self._names(recipe["ingredients"]),
                "amounts": self._per_serving(recipe).amounts}

    @staticmethod
    def _key(recipe: dict) -> str:
        """One key for a dish and its leftovers, so hiding it hides both."""
        return f"recipe:t{recipe['tandoor_id']}" if recipe.get("tandoor_id") else f"recipe:{recipe['id']}"

    def _names(self, ingredients: list[dict]) -> list[tuple[str, str]]:
        foods = self._foods([int(i["food_id"]) for i in ingredients])
        return [(i.get("original_text") or foods.get(int(i["food_id"]), {}).get("description") or "",
                 i.get("note") or "") for i in ingredients]

    def _batch_names(self, ingredients: list[dict], adjustments: list[dict]) -> list[tuple[str, str]]:
        """What went into one cooking. A changed amount keeps the recipe's own
        wording, and what they left out (0 g) isn't in it."""
        changed = {int(a["food_id"]): a for a in adjustments}
        mine = {int(i["food_id"]) for i in ingredients}
        return self._names(
            [{**i, "note": ", ".join(n for n in (i.get("note"), changed.get(int(i["food_id"]), {}).get("note")) if n)}
             for i in ingredients if changed.get(int(i["food_id"]), {"grams": 1})["grams"] > 0]
            + [a for fid, a in changed.items() if fid not in mine and a["grams"] > 0])

    def _still_planned(self, d: date, eaten: list[dict]) -> list[dict]:
        """The day's planned meals that aren't logged yet, with what they
        would add. amounts is None when that isn't known. Needs Tandoor."""
        logged, out = list(eaten), []
        week = self.meal_plan(d.isoformat(), home.PLAN_DAYS)["meals"]
        now = [(m, share) for m, share in zip(week, self._portions(week)) if m["date"] == d.isoformat()]
        own_of = {}
        for m, _ in now:
            mine = self.store.recipes_for_tandoor([m["tandoor_id"]]) if m["tandoor_id"] else {}
            own_of[m["plan_id"]] = self._own_recipe(max(mine[m["tandoor_id"]])) if mine else None
        plain = self._plan_food_amounts([m for m, _ in now])
        done = home.eaten_as([m for m, _ in now], logged, self._plan_eaten(),
                             lambda m: [n for n in (m["name"], (own_of[m["plan_id"]] or {}).get("name"), plain.get(m["plan_id"], ({}, ""))[1]) if n])
        for (m, share), had in zip(now, done):
            if had is not None:
                continue
            own = own_of[m["plan_id"]]
            amounts = share.get("amounts") or ({k: v * share["eat"] for k, v in own["amounts"].items()} if own else None)
            if m["plan_id"] in plain:
                amounts = {k: v * share["eat"] for k, v in plain[m["plan_id"]][0].items()}
            elif own is None and not m["tandoor_id"] and (eggs := EGGS.fullmatch(m["name"].strip())):
                food = self._foods([BOILED_EGG]).get(BOILED_EGG)
                amounts = food_totals(food["nutrients"], int(eggs[1]) * EGG_G).amounts if food else None
            out.append({"meal": m["meal"], "name": m["name"], "key": own and own["key"], "amounts": amounts})
        return out

    def _plan_eaten(self) -> dict[str, dict]:
        """{plan id: {"day", "entries"}} for planned meals that were said to be eaten, with what was logged for them."""
        return self.store.food_settings().get("plan_eaten") or {}

    def mark_planned(self, plan_id: int, eaten: bool = True, day: Optional[str] = None, entries: Iterable[int] = (),
                     made: Optional[int] = None) -> dict:
        """Say that a planned meal was eaten, with any log entries that are it, or that it wasn't after all.
        More entries for the same meal are added to it. made is a cooking recorded only for it. Nothing is logged by this."""
        on, new = parse_day(day).isoformat(), {int(e) for e in entries}
        with self._marking:
            oldest = (today() - timedelta(days=PLAN_EATEN_DAYS)).isoformat()
            marks = {k: m for k, m in self._plan_eaten().items() if m["day"] >= oldest}
            old = marks.pop(str(int(plan_id)), None)
            if eaten:
                old = old if old and old["day"] == on else {}
                marks[str(int(plan_id))] = {"day": on, "entries": sorted(new | set(old.get("entries") or ())), "made": made or old.get("made")}
            self.store.set_food_setting("plan_eaten", marks or None)
        return {"plan_id": int(plan_id), "eaten": eaten}

    def eat_planned(self, key: str, plan_id: int, day: Optional[str] = None) -> dict:
        """Log a planned meal as it was planned, at its own meal: from what's in the fridge, or else as a fresh
        cooking of its recipe, with the portions the plan makes beyond this meal left over. key works as in
        log_items. logged is False when only the person can say what it was, or there isn't enough left."""
        on = parse_day(day)
        if on > today():
            raise Wrong("that day hasn't happened yet")
        m = next((m for m in self.week(on.isoformat())["meals"] if m["plan_id"] == int(plan_id) and m["date"] == on.isoformat()), None)
        if m is None:
            raise Missing("That meal isn't on the plan for that day anymore")
        return self._eat(key, m, on)

    def eat_meal(self, key: str, meal: str, day: Optional[str] = None) -> dict:
        """Log every part of a planned meal that isn't eaten yet. A part that can't be logged as it was planned is
        named in not_logged, and doesn't stop the others. key works as in log_items."""
        on = parse_day(day)
        if on > today():
            raise Wrong("that day hasn't happened yet")
        parts = [m for m in self.week(on.isoformat())["meals"]
                 if m["date"] == on.isoformat() and m["meal"].casefold() == meal.strip().casefold()]
        if not parts:
            raise Missing("That meal isn't on the plan for that day anymore")
        out: dict[str, Any] = {"meal": parts[0]["meal"], "eaten_on": on.isoformat(), "logged": [], "not_logged": [], "pantry": {"took": [], "ask": []}}
        for m in parts:
            its = f"{key}:{m['plan_id']}"
            if m["eaten"] and self.store.intake_by_key(f"{its}:0") is None:
                continue
            try:
                got = self._eat(its, m, on)
            except (Wrong, Missing) as e:
                log.warning("a planned part wasn't logged: %s", type(e).__name__)
                got = {"logged": False}
            if got["logged"]:
                out["logged"].append({"plan_id": m["plan_id"], "name": m["name"], "left": got["left"]})
                for k, v in got["pantry"].items():
                    out["pantry"][k] += v
            else:
                out["not_logged"].append({"plan_id": m["plan_id"], "name": m["name"]})
        return out

    # taking what's eaten out of the pantry ------------------------------------
    TAKEN_DAYS = 14  # how long it can be put back
    WORTH_ASKING = 30.0  # grams; a splash of oil doesn't finish a bottle

    def _taken_out(self) -> dict[str, dict]:
        oldest = (today() - timedelta(days=self.TAKEN_DAYS)).isoformat()
        return {k: t for k, t in (self.store.food_settings().get("pantry_taken") or {}).items() if t["day"] >= oldest}

    def _take(self, ref: str, wanted: Callable[[list[dict]], list[tuple[float, list[dict]]]]) -> dict:
        """Take food out of the pantry once for ref, "i12" for a log entry or "b3" for a cooking. wanted gets the
        pantry and says (grams, the entries it could be). What's eaten is logged whether or not this works."""
        out: dict[str, list] = {"took": [], "ask": []}
        try:
            with self._stocking:
                kept = self._taken_out()
                if ref in kept:
                    return out
                stock = [p for p in self.pantry()["items"] if p["amount"] > 0]
                used: dict[int, float] = {}
                for grams, bags in wanted(stock):
                    now = [{**p, "amount": round(p["amount"] - used.get(p["entry_id"], 0.0), 4)} for p in bags]
                    took, vague = home.take_out(grams, [p for p in now if p["amount"] > 0])
                    for p, n in took:
                        used[p["entry_id"]] = round(used.get(p["entry_id"], 0.0) + n, 4)
                    if not took and grams >= self.WORTH_ASKING:
                        out["ask"] += [{k: p[k] for k in ("entry_id", "food", "amount", "unit")} for p in stock if vague and p["entry_id"] == vague[0]["entry_id"]]
                if used:
                    by_id = {p["entry_id"]: p for p in stock}
                    self.update_pantry([{"entry_id": i, "amount": max(0.0, round(by_id[i]["amount"] - n, 2))} for i, n in used.items()])
                    self.store.set_food_setting("pantry_taken", {**kept, ref: {"day": today().isoformat(), "took": [[i, n] for i, n in used.items()]}})
                    out["took"] = [{"entry_id": i, "food": by_id[i]["food"], "amount": n, "unit": by_id[i]["unit"]} for i, n in used.items()]
        except Exception as e:  # noqa: BLE001
            log.warning("eaten, but the pantry wasn't changed: %s", type(e).__name__)
        return out

    def _take_food(self, entry_id: int, food_id: int, grams: float, raw: bool, pantry_id: Optional[int] = None) -> dict:
        """raw: the grams are of the food as it's kept, not once cooked."""
        food = self._foods([int(food_id)]).get(int(food_id)) or {}
        name = food.get("description") or ""

        def wanted(stock: list[dict]) -> list[tuple[float, list[dict]]]:
            known = self.store.food_settings().get("pantry_foods") or {}
            bags = [p for p in stock if p["entry_id"] == pantry_id] or [
                p for p in stock if known.get(home.food_key(p["food"])) == int(food_id) or home.is_it(p["food"], name, self._branded(food))]
            if not raw and home.is_cooked(name, self._branded(food)):  # 200 g of cooked rice isn't 200 g out of the bag
                bags = [p if (got := home.measure(p["amount"], p["unit"])) and got[0] == "count"
                        else {**p, "cooks_to": share} if (share := home.cooks_to(name, p["food"])) else {**p, "unit": "?"} for p in bags]
            return [(float(grams), bags)]
        return self._take(f"i{int(entry_id)}", wanted)

    def _take_recipe(self, batch_id: int, tandoor_id: int, scale: float) -> dict:
        """What one cooking used, where the recipe's weights and the pantry's amounts are both known. The rest isn't asked about."""
        def wanted(stock: list[dict]) -> list[tuple[float, list[dict]]]:
            needs = self._needs({int(tandoor_id)}).get(int(tandoor_id), [])
            return [(n["grams"] * scale, [p for p in stock if covers(p, n["food"]) and home.in_date(p, today().isoformat())])
                    for n in needs if n.get("grams") and home.food_key(n["food"]) not in ALWAYS_THERE]
        return {**self._take(f"b{int(batch_id)}", wanted), "ask": []}

    def put_back(self, ref: str) -> list[dict]:
        """Undo _take. An entry that's gone since is skipped."""
        try:
            with self._stocking:
                kept = self._taken_out()
                mine = kept.pop(ref, None)
                if not mine:
                    return []
                now = {p["entry_id"]: p for p in self.pantry(include_used_up=True)["items"]}
                back = [{"entry_id": i, "amount": round(now[i]["amount"] + n, 2)} for i, n in mine["took"] if i in now]
                if back:
                    self.update_pantry(back)
                self.store.set_food_setting("pantry_taken", kept or None)
                return back
        except Exception as e:  # noqa: BLE001
            log.warning("the pantry wasn't put back: %s", type(e).__name__)
            return []

    @staticmethod
    def _branded(food: dict) -> bool:
        return int(food.get("id") or 0) < 0 or food.get("data_type") in ("Custom", "Branded")

    def _pantry_food(self, name: str, lately: list[dict], known: dict[str, int]) -> Optional[int]:
        """The nutrition entry for something in the pantry: the one they chose before, what they logged last that's
        called this, a label they saved, or USDA's plain food with that very name."""
        if home.food_key(name) in known:
            return known[home.food_key(name)]
        for f in lately:
            if home.is_it(name, f["description"], self._branded(f)):
                return int(f["id"])
        last = (home.words(name) or ("",))[-1]
        mine = [f for f in self.store.search_custom_foods(last, limit=50) if home.is_it(name, f["description"], True)] if last else []
        if mine:
            return max((int(f["id"]) for f in mine), key=abs)
        fid, how, _ = self._matching().food(matching.read(name), {})
        return fid if how == "name" else None

    def _lately(self) -> list[dict]:
        """The foods logged lately, the newest first."""
        rows = self.store.intake_between(today() - timedelta(days=RECENT_DAYS), today())
        ids = list(dict.fromkeys(int(r["food_id"]) for r in reversed(rows) if r.get("food_id") is not None))
        foods = self.store.get_foods(ids)
        return [{**foods[i], "id": i} for i in ids if i in foods]

    def find_on_hand(self, query: str) -> list[dict]:
        """What's cooked or in the pantry by this name, ready to log. food_id is None when its nutrients aren't known
        yet: they choose a food for it once, and it's remembered."""
        asked = re.findall(r"[a-zñ]+", query.casefold())
        if not asked:
            return []
        def named(text: str) -> bool:
            have = re.findall(r"[a-zñ]+", text.casefold())
            return all(any(h.startswith(a) or (len(h) > 2 and a == h + "s") for h in have) for a in asked)
        out = [{"batch_id": int(b["id"]), "name": b["recipe_name"], "left": round(b["portions"] - b["portions_logged"], 2),
                "kcal": round(self.batch_portion(self.store.get_batch(int(b["id"]))).amounts.get("energy_kcal", 0.0))}
               for b in self.store.list_batches(include_finished=False) if b["portions"] - b["portions_logged"] > 0.01 and named(b["recipe_name"])]
        try:
            stock = [p for p in self.pantry()["items"] if p["amount"] > 0 and named(p["food"])][:12]
        except (TandoorError, RuntimeError) as e:
            log.warning("searched without the pantry: %s", type(e).__name__)
            stock = []
        known = (self.store.food_settings().get("pantry_foods") or {}) if stock else {}
        lately = self._lately() if stock else []
        for p in stock:
            out.append({"food_id": self._pantry_food(p["food"], lately, known), "pantry_id": p["entry_id"], "name": p["food"],
                        "amount": p["amount"], "unit": p["unit"], "location": p["location"]})
        return out

    def _eat(self, key: str, m: dict, on: date) -> dict:
        plan_id = m["plan_id"]
        if self.store.intake_by_key(f"{key}:0") is None and m["eaten"] and m["logged_kcal"] is not None:
            raise Wrong("It's in your log already")
        meal, made, cooked = m["meal"].strip().casefold(), None, {"took": [], "ask": []}
        meal = {"snacks": "snack", "supper": "dinner"}.get(meal, meal)
        if meal not in ("breakfast", "lunch", "dinner", "snack", "drink"):
            meal = meal_for_hour(datetime.now(ZoneInfo(self.tz)).hour)
        if m["batch_id"] and m["left"]:
            if m["log_portions"] > m["left"] + 0.05:
                return {"logged": False}
            item = {"batch_id": m["batch_id"], "portions": min(m["log_portions"], m["left"])}
        elif m["recipe_id"]:
            portions = float(m["cooks"] or m["eat"])
            made = self.record_batch(m["recipe_id"], portions, on.isoformat(), portions / float(m["makes"]), client_key=f"{key}:cooked")["batch_id"]
            item = {"batch_id": made, "portions": float(m["eat"])}
            cooked = self._take_recipe(made, m["tandoor_id"], portions / float(m["makes"])) if m.get("tandoor_id") else cooked
        elif m.get("food_id"):
            item = {"food_id": m["food_id"], "grams": round(m["grams"] * float(m["eat"]), 1), "retention_code": m.get("retention_code")}
        elif eggs := EGGS.fullmatch(m["name"].strip()):
            item = {"food_id": BOILED_EGG, "grams": int(eggs[1]) * EGG_G * float(m["servings"] or 1)}
        else:
            return {"logged": False}
        got = self.log_items(key, [item], on.isoformat(), meal, confirmed=True)
        self.mark_planned(plan_id, day=on.isoformat(), entries=got["entry_ids"], made=made)
        pot = self.store.get_batch(int(item["batch_id"])) if "batch_id" in item else None
        return {**got, "name": m["name"], "left": round(pot["portions"] - pot["portions_logged"], 2) if pot else None,
                "pantry": {k: [*cooked[k], *(got.get("pantry") or {}).get(k, [])] for k in cooked}}

    def not_eaten_planned(self, plan_id: int) -> dict:
        """Take back what was logged for a planned meal, and the cooking that was only recorded for it."""
        mark = self._plan_eaten().get(str(int(plan_id))) or {}
        for e in mark.get("entries") or []:
            try:
                self.undo_intake(e)
            except Missing:  # taken out of the log since
                continue
        if mark.get("made") and (pot := self.store.get_batch(int(mark["made"]))) and not pot["portions_logged"]:
            self.finish_batch(int(mark["made"]))
            self.put_back(f"b{int(mark['made'])}")
        return self.mark_planned(plan_id, eaten=False)

    def _planned_today(self, eaten: list[dict]) -> Optional[dict]:
        """What today's meals still to come should add, for the apps' bars.
        None when the plan can't be read: the log is shown without it."""
        try:
            left = self._still_planned(today(), eaten)
        except Exception as e:  # noqa: BLE001
            log.warning("today's plan couldn't be read: %s", e)
            return None
        total: dict[str, float] = {}
        for m in left:
            for k, v in (m["amounts"] or {}).items():
                total[k] = total.get(k, 0.0) + v
        return {"meals": [{"meal": m["meal"], "name": m["name"],
                           "kcal": None if m["amounts"] is None else round(m["amounts"].get("energy_kcal", 0.0)),
                           "amounts": {k: round(v, 2) for k, v in (m["amounts"] or {}).items() if k in NUTRIENT_UNITS}} for m in left],
                "amounts": {k: round(v, 2) for k, v in total.items() if k in NUTRIENT_UNITS}}

    def _idea_cards(self) -> list[dict]:
        foods = self._foods(FOOD_IDS)
        out = []
        for idea in IDEAS:
            total = Totals()
            for _name, food_id, grams, _say in idea["ingredients"]:
                if food_id in foods:
                    total.add(food_totals(foods[food_id]["nutrients"], grams))
            known = all(i[1] is None or i[1] in foods for i in idea["ingredients"])
            out.append({"key": f"recipe:idea-{idea['id']}", "name": idea["name"], "steps": idea["steps"],
                        "ingredients": [(i[0], "") for i in idea["ingredients"]],
                        "measures": [f"{i[0]}: {i[3]}" for i in idea["ingredients"]],
                        "grams": [i[2] for i in idea["ingredients"]],
                        "amounts": total.amounts if known else None})
        return out

    def photo(self, key: str) -> tuple[bytes, str]:
        """The picture for a suggestion, from Tandoor, Kroger or a
        restaurant we know. Only ever reads from those, whatever address their data holds."""
        if key in self._photos:
            return self._photos[key]
        kind, _, ref = key.partition(":")
        if kind == "recipe" and re.fullmatch(r"t\d{1,10}", ref):
            image = self._tandoor().request("GET", f"recipe/{ref[1:]}/").get("image")
            got = self._tandoor().image(image) if image else None
        elif kind == "kroger" and self.kroger:
            got = self.kroger.image(ref)
        elif kind == "place":
            # Kept in the database, so a new key shows without a restart.
            got = logos.fetch(self.store, ref.partition(".")[0], self.logo_key())
            if got:
                return got
        else:
            got = None
        if not got:
            raise Missing("No picture")
        if len(self._photos) >= 150:
            self._photos.pop(next(iter(self._photos)))
        self._photos[key] = got
        return got

    def suggestions(self, everything: bool = False) -> dict:
        out = self._suggestions(everything=everything)
        for group in (out, out.get("others") or {}):
            for part in ("eat_now", "cook", "on_sale", "everyday", "eat_out"):
                for c in group.get(part) or []:
                    c.pop("amounts", None)
        his = home.settings(self.store)
        marks = self.store.logo_marks()
        out["restaurants"] = {"chains": [{"name": n, "on": n not in his["places_off"], "logo": logos.key(n, marks)}
                                         for n in sorted({p["place"] for p in PLACES} | set(charts.BY_CHAIN), key=str.casefold)],
                              "charts": charts.listing(self.store, his["diet"], datetime.now(timezone.utc)),
                              "own": his["own_places"],
                              # Its free plan asks for a credit once anything is sold, so it's always given.
                              "logos_from": "Logo.dev" if self.logo_key() else None}
        return out

    def _places(self, his: dict) -> list[dict]:
        off = his["places_off"]
        try:
            read = charts.places(self.store, his["diet"], off, datetime.now(timezone.utc))
        except Exception as e:  # the written ones still show
            log.warning("restaurant charts: %s", type(e).__name__)
            read = []
        return [p for p in PLACES if p["place"] not in off] + read

    def restaurant(self, chain: str) -> dict:
        return charts.menu(self.store, chain, home.settings(self.store)["diet"], datetime.now(timezone.utc))

    def bring_chart(self, data: bytes) -> dict:
        return charts.bring(self.store, data, datetime.now(timezone.utc))

    def refresh_charts(self) -> dict[str, str]:
        return charts.refresh_due(self.store)

    def add_own_place(self, order: dict) -> dict:
        return home.add_own_place(self.store, order)

    def drop_own_place(self, own_id: str) -> dict:
        return home.drop_own_place(self.store, own_id)

    def _suggestions(self, fresh: bool = False, sales: bool = True, everything: bool = False) -> dict:
        """See nutrition_suggest. Tandoor being down only costs the parts
        that need it. fresh: for a day with nothing eaten yet, so today's
        sodium doesn't hide a dish from tomorrow."""
        d = today()
        # Read while the rest is gathered: it takes about 2 seconds.
        plan: Future[list[dict]] = Future()
        threading.Thread(target=self._read_plan, args=(plan,), daemon=True).start()
        totals, entries = ({}, {}) if fresh else self._day_totals(d, d)
        # A vitamin they took isn't something today is still short of.
        if not fresh:
            totals.setdefault(d, Totals()).add(Totals(amounts=pills.total(self._taken(d, d).get(d, []))))
        eaten = entries.get(d, [])
        batches = []
        for b in self.store.list_batches(include_finished=False):
            full = self.store.get_batch(int(b["id"]))
            recipe = self.store.get_recipe(int(b["recipe_id"]))
            batches.append({
                "key": self._key(recipe), "batch_id": b["id"], "name": b["recipe_name"], "left": round(b["portions"] - b["portions_logged"], 2),
                "frozen": home.in_freezer(b), "room_temp": home.at_room_temp(b), "cooked_on": _as_date(b["cooked_on"]), "amounts": self.batch_portion(full).amounts,
                "ingredients": self._batch_names(recipe["ingredients"], full.get("adjustments") or [])})
        recipes = pantry = None
        planned: list[dict] = []
        saved: dict[str, dict] = {}
        try:
            recipes = self._recipe_cards()
            pantry = self.pantry()["items"]
            planned = [] if fresh else self._still_planned(d, eaten)
            recipes = recipes + self._idea_cards()
            saved = self._saved(d, plan, pantry, batches, recipes)
        except (TandoorError, RuntimeError) as e:
            log.warning("suggestions without Tandoor: %s", e)
        foods = self._foods([s[0] for s in SNACKS.values()])
        snacks = {k: food_totals(foods[fid]["nutrients"], grams).amounts
                  for k, (fid, grams, _) in SNACKS.items() if fid in foods}
        his = self.food_settings()
        offers = self.kroger.on_sale(his["diet"]) if self.kroger and sales else None
        return build(d, totals.get(d, Totals()), bool(eaten), planned, batches, recipes, pantry, snacks,
                     self._places(his),
                     offers, his["own_places"], self.store.suggestion_prefs(),
                     never=his["never_eat"], traces_ok=his["traces_ok"],
                     own={k: v[0] for k, v in self._own_targets().items()},
                     goal=(self.store.weight_goal() or {}).get("kind"), diet=his["diet"], ref=self._reference(), saved=saved,
                     shelf=self._shelf(his["diet"], pantry) if pantry else None, sold=self._sold(his["diet"]), others=everything,
                     off_diet=self.kroger.off_diet(his["diet"]) if everything and self.kroger and offers is not None else ())

    def _read_plan(self, into: "Future[list[dict]]") -> None:
        try:
            into.set_result(self.week()["meals"])
        except Exception as e:  # noqa: BLE001
            into.set_exception(e)

    def _saved(self, d: date, plan: "Future[list[dict]]", pantry: list[dict], batches: list[dict], recipes: list[dict]) -> dict[str, dict]:
        """What to leave for the coming week's meals (nutrition_reserve).
        Suggestions still show without it."""
        try:
            meals = plan.result(timeout=30)
            needs = self._needs({int(m["tandoor_id"]) for m in meals if m["tandoor_id"]})
            return holds(d, meals, needs, pantry, SNACKS, batches, recipes)
        except Exception as e:  # noqa: BLE001
            log.warning("what the plan still needs couldn't be read: %s", type(e).__name__)
            return {}

    # drinks, targets, plan and shopping (nutrition_home) -------------------
    def food_settings(self) -> dict:
        """With who they are from the weight goal, if there is one: the two are
        one set of details, whichever page they were typed on."""
        goal = self.store.weight_goal() or {}
        his = {**home.settings(self.store), **{k: goal[k] for k in self.ABOUT if goal.get(k) is not None}}
        return {**his, "supplements_daily": bool(his["supplements_daily"]), "medicines_daily": self.records.daily(),
                "targets_for": self._reference(his).name,
                "diet_rules": [{"key": k, "name": RULES[k].name} for k in MAIN]}

    ABOUT = ("sex", "birth_year", "height_in")

    def _units(self) -> str:
        return home.settings(self.store)["units"]

    def _say_weight(self, lb: float) -> str:
        return units.weight(lb, self._units())

    NO_GOAL = "Calories for a weight goal aren't worked out for pregnancy or breastfeeding."

    def _reference(self, his: Optional[dict] = None) -> Reference:
        """The nutrient targets for someone of their age and sex. their: their settings, if already read."""
        his = his or self.food_settings()
        age = goals.age_on(today(), his["birth_year"]) if his["birth_year"] else None
        return reference(his["sex"], age, his["status"])

    def set_food_settings(self, changes: dict) -> dict:
        about = {k: v for k, v in changes.items() if k in self.ABOUT}
        goal = self.store.weight_goal()
        if goal and changes.get("status"):
            raise Wrong(self.NO_GOAL + " Remove your weight goal first.")
        if goal and about:
            if None in about.values():
                raise Wrong("the weight goal needs your sex, birth year and height; remove the goal first")
            goal = {**goal, **about}
            days = goals.daily([(r["day"], r["lb"]) for r in self._weights()[0]])
            goals.check(goal, goals.current(days, today()), today(), days[-1][1] if days else None, self._say_weight)
        if changes.get("supplements_daily") is not None:
            if not isinstance(changes["supplements_daily"], bool):
                raise Wrong("supplements_daily is true or false")
            self._fill_supplements()
            self._filled = None
            # The day it was turned on, so it never fills in days before that.
            on = home.settings(self.store)["supplements_daily"] or today().isoformat()
            changes = {**changes, "supplements_daily": on if changes["supplements_daily"] else None}
        if "medicines_daily" in changes:
            on = changes["medicines_daily"]
            if on not in (True, False, None):
                raise Wrong("medicines_daily is true or false")
            changes = {k: v for k, v in changes.items() if k != "medicines_daily"}
            self.records.set_daily(on is not False)
        home.set_settings(self.store, changes)
        if "diet" in changes or "never_eat" in changes:
            self._diet_edits += 1  # nothing worked out under the old rules is used
            self._cards = {}
        if goal and about:
            self.store.set_weight_goal(goal)
        return self.food_settings()

    # supplements --------------------------------------------------------
    def _fill_supplements(self) -> None:
        """With supplements_daily on, enters each one for every day since then
        that says nothing about it. A day they unticked has an entry that was
        taken back, so it stays unticked."""
        on, d = home.settings(self.store)["supplements_daily"], today()
        if not on or self._filled == d:
            return
        mine = [(s, max(_as_date(on), _as_date(s["since"]))) for s in self.store.supplements()]
        if mine:
            had, new = self.store.supplement_days(min(day for _, day in mine)), set()
            for s, first in mine:
                for n in range((d - first).days + 1):
                    day = first + timedelta(days=n)
                    if (s["id"], day) not in had:
                        self.store.take_supplement(s["id"], day, pills.dose(s)[0], pills.day_amounts(s))
                        new.add(day)
            self._filled = d
            if new:
                self.sync_days(sorted(new))
        self._filled = d

    def _taken(self, start: date, end: date) -> dict[date, list[dict]]:
        self._fill_supplements()
        out: dict[date, list[dict]] = {}
        for r in self.store.supplements_taken(start, end):
            out.setdefault(_as_date(r["taken_on"]), []).append({
                "entry_id": r["id"], "supplement_id": r["supplement_id"], "name": r["name"],
                "servings": float(r["servings"]), "amounts": r["amounts"]})
        return out

    def supplements(self, day: Optional[str] = None) -> dict:
        d = parse_day(day)
        taken = self._taken(d, d).get(d, [])
        return {"date": d.isoformat(), "daily": bool(home.settings(self.store)["supplements_daily"]),
                "supplements": [{**s, "since": _iso(s["since"]), "dose": pills.dose(s)[1]} for s in self.store.supplements()],
                "taken": taken, "choices": pills.CHOICES}

    def save_supplement(self, name: str, serving: str, nutrients: dict, also: str = "",
                        supplement_id: Optional[int] = None, take: Optional[float] = None,
                        times: Optional[int] = None) -> dict:
        """take and times: how many they take and how often a day. Left out,
        they stay as they are, or one label serving for a new one."""
        self._fill_supplements()  # days before a correction keep what they had
        mine = self.store.supplements()
        old: dict = next((s for s in mine if s["id"] == supplement_id), {})
        if take is not None and not 0 < take <= 50 or times is not None and not 1 <= times <= 12:
            raise Wrong("check how many you take, and how many times a day")
        given = {**pills.clean(name, serving, nutrients, also), "take": take or old.get("take"),
                 "times": times or old.get("times") or 1, "since": today()}
        if any(s["name"].casefold() == given["name"].casefold() and s["id"] != supplement_id for s in mine):
            raise Wrong(f"{given['name']} is on the list already")
        saved = self.store.save_supplement(given, supplement_id)
        if saved is None:
            raise Missing(f"No supplement with id {supplement_id}")
        self._filled = None
        self.store.redose_supplement(saved, today(), pills.dose(given)[0], pills.day_amounts(given))
        self._fill_supplements()
        self.sync_days([today()])
        return {"id": saved, **given, "since": _iso(given["since"]), "dose": pills.dose(given)[1]}

    def stop_supplement(self, supplement_id: int) -> dict:
        self._fill_supplements()
        if not self.store.stop_supplement(int(supplement_id)):
            raise Missing(f"No supplement with id {supplement_id}")
        return {"id": int(supplement_id), "stopped": True}

    def take_supplements(self, ids: list[int], day: Optional[str] = None) -> dict:
        """The day's whole dose of each, once, however often it is ticked."""
        d = parse_day(day)
        if d > today():
            raise Wrong("that day hasn't happened yet")
        mine = {s["id"]: s for s in self.store.supplements()}
        for i in ids:
            if i not in mine:
                raise Missing(f"No supplement with id {i}")
        for i in ids:
            self.store.take_supplement(i, d, pills.dose(mine[i])[0], pills.day_amounts(mine[i]))
        self.sync_days([d])
        return self.supplements(d.isoformat())

    def untake_supplement(self, entry_id: int) -> dict:
        d = self.store.untake_supplement(int(entry_id))
        if d is None:
            raise Missing(f"No supplement entry with id {entry_id}")
        self.sync_days([_as_date(d)])
        return self.supplements(_as_date(d).isoformat())

    def _water_goal(self) -> dict:
        """Their own number if they typed one, or worked out from who they are."""
        his = self.food_settings()
        days = goals.daily([(r["day"], r["lb"]) for r in self._weights()[0]])
        # An old weight still beats a figure for everyone: 10 lb is 1.5 fl oz.
        lb = goals.current(days, today()) or (days[-1][1] if days else None)
        have = {"sex": his["sex"], "birth_year": his["birth_year"], "height": his["height_in"], "weight": lb}
        missing = [k for k, v in have.items() if v is None]
        worked, by = None, None
        age = goals.age_on(today(), his["birth_year"]) if his["birth_year"] else None
        # The equation's people weren't pregnant or breastfeeding, so those get the general figure.
        expecting = his["status"] if his["sex"] == "female" else None
        if not missing and age is not None and age >= 18 and not expecting:
            worn, goal = self._watch(), self.store.weight_goal() or {}
            rest = his["resting_kcal"] or goals.resting(lb, his["height_in"], age, his["sex"])
            by = "watch" if worn["ready"] else "activity" if goal else "assumed"
            activity = worn["usual"] / rest if worn["ready"] else goals.ACTIVITY[goal.get("activity", "low")]
            worked = home.water_need_ml(his["sex"], age, lb * goals.KG, activity)
        own = his["water_goal_ml"]
        return {"goal_ml": own or worked or home.GENERAL_WATER_ML[expecting or his["sex"]],
                "goal_from": "own" if own else "worked_out" if worked else "general",
                "worked_out_ml": worked, "activity_from": by, "missing": missing, "adult": age is None or age >= 18,
                "status": expecting}

    def water(self, days: int = 7) -> dict:
        return {**home.water(self.store, self._foods, today(), days), **self._water_goal(), "units": self._units(),
                "stimulants": self.stimulants(days)}

    def _stimulants(self, start: date, end: date) -> tuple[dict[date, dict], set[str]]:
        """Caffeine and alcohol for each day, and what has some that can't be worked out."""
        out: dict[date, dict[str, Any]] = {start + timedelta(days=i): {"caffeine_mg": 0.0, "alcohol_g": 0.0, "last": None} for i in range((end - start).days + 1)}
        unsure: set[str] = set()
        rows = self.store.intake_between(start, end)
        foods = self._foods(sorted({int(r["food_id"]) for r in rows if r.get("food_id") is not None}))
        pots: dict[int, float] = {}

        def add(day: date, got: dict, at: Any) -> None:
            out[day]["caffeine_mg"] += got["caffeine_mg"]
            out[day]["alcohol_g"] += got["alcohol_g"]
            when = at.astimezone(ZoneInfo(self.tz)) if isinstance(at, datetime) else None
            # Logged on another day, the time says nothing about when it was drunk.
            if when and when.date() == day and got["caffeine_mg"] >= 5:
                out[day]["last"] = max(out[day]["last"] or when, when)
        for r in rows:
            day, at = _as_date(r["eaten_on"]), r.get("created_at")
            if r.get("batch_id") is not None:
                bid = int(r["batch_id"])
                if bid not in pots:
                    pots[bid] = self._pot_caffeine(bid)
                # Alcohol mostly cooks off, and how much is anyone's guess.
                add(day, {"caffeine_mg": pots[bid] * float(r["portions"]), "alcohol_g": 0.0}, at)
            elif int(r["food_id"]) in foods:
                food = foods[int(r["food_id"])]
                got = stimulant.of(food["description"], food["nutrients"], float(r["grams"]))
                if got["unsure"]:
                    unsure.add(food["description"])
                add(day, got, at)
        for w in self.store.water_between(start, end):
            if w["name"]:
                add(w["drunk_on"], {**stimulant.of(w["name"], {}, float(w["ml"])), "alcohol_g": 0.0}, w.get("created_at"))
        return out, unsure

    def _pot_caffeine(self, batch_id: int) -> float:
        """In one portion of something cooked, such as a mocha or chocolate dish."""
        batch = self.store.get_batch(batch_id)
        recipe = self.store.get_recipe(int(batch["recipe_id"])) if batch else None
        if not batch or not recipe:
            return 0.0
        parts = batch_ingredients([(i["food_id"], i["grams"]) for i in recipe["ingredients"]], float(batch["scale"]), batch.get("adjustments") or [])
        foods = self._foods([f for f, _ in parts])
        return sum(stimulant.of(foods[f]["description"], foods[f]["nutrients"], g)["caffeine_mg"] for f, g in parts if f in foods) / float(batch["portions"])

    def stimulants(self, days: int = 7) -> dict:
        """Caffeine and alcohol by day, from the food log and drinks."""
        if not 1 <= days <= 92:
            raise Wrong("days must be 1 to 92")
        d, his = today(), self.food_settings()
        got, unsure = self._stimulants(d - timedelta(days=days - 1), d)
        status = his["status"] if his["sex"] == "female" else None
        adult = not his["birth_year"] or goals.age_on(d, his["birth_year"]) >= 18
        return {"days": [{"date": k.isoformat(), "caffeine_mg": round(v["caffeine_mg"]), "alcohol_g": round(v["alcohol_g"], 1),
                          "drinks": round(v["alcohol_g"] / stimulant.DRINK_G, 1), "last_caffeine": v["last"] and f"{v['last']:%H:%M}"}
                         for k, v in got.items()],
                "any": any(v["caffeine_mg"] >= 1 or v["alcohol_g"] >= 1 for v in got.values()), "unsure": sorted(unsure),
                "most_caffeine_mg": stimulant.MOST_MG[status] if adult else None}

    def add_water(self, key: str, ml: float, name: str = "", day: Optional[str] = None) -> dict:
        out = home.add_water(self.store, today(), key, ml, name, parse_day(day) if day else None)
        self.check_quests()
        return out

    def drop_water(self, water_id: int) -> dict:
        return home.drop_water(self.store, int(water_id))

    # notes to Claude ------------------------------------------------------
    def butler_chat(self) -> dict:
        return butler.chat(self.store, self.awake())

    def _wake(self) -> str:
        if self.wake is None or not self.awake():
            raise Wrong("Claude isn't connected. Add its trigger in Settings.")
        return self.wake()

    def butler_send(self, key: str, text: str) -> dict:
        return butler.send(self.store, self._wake, key, text)

    def butler_again(self, note_id: int) -> dict:
        return butler.again(self.store, self._wake, note_id)

    def butler_drop(self, message_id: int) -> dict:
        return butler.drop(self.store, message_id)

    def app_notes(self) -> dict:
        return butler.for_claude(self.store)

    def reply_in_app(self, note_id: int, text: str) -> dict:
        return butler.reply(self.store, note_id, text)

    # the morning check-in -------------------------------------------------
    def checkins(self, days: int = 14) -> dict:
        return checkin.recent(self.store, today(), min(max(int(days), 1), 90))

    def set_checkin(self, answers: dict) -> dict:
        """Today's answers, all four at once; nothing answered takes the day out."""
        got, d = checkin.clean(answers), today()
        some = any(v is not None for v in got.values())
        if some:
            self.store.set_checkin(d, got)
        else:
            self.store.drop_checkin(d)
        if self.checkin_write is not None:
            try:
                self.checkin_write(d, checkin.fields(got) if some else None)
            except Exception as e:  # noqa: BLE001 - the answers are saved either way
                log.warning("check-in not copied beside the watch data: %s", type(e).__name__)
        return self.checkins(1)

    @staticmethod
    def _raw_grams(i: dict, food: str) -> Optional[float]:
        """What an ingredient weighed before it was cooked, when its nutrients are of the cooked food."""
        if not home.is_cooked(i.get("description") or "", int(i["food_id"]) < 0):
            return float(i["grams"])
        share = home.cooks_to(i["description"], food)
        return float(i["grams"]) / share if share else None

    def _needs(self, tandoor_ids: set[int]) -> dict[int, list[dict]]:
        """What each recipe takes. The Tandoor original has every ingredient;
        their saved version has their swaps. An original that holds gluten or
        dairy is left out when their version replaced it."""
        out = {}
        linked = self.store.recipes_for_tandoor(sorted(tandoor_ids)) if tandoor_ids else {}
        for o in self._originals():
            rid = int(o["id"])
            if rid not in tandoor_ids:
                continue
            needs = home.ingredient_names(o)
            if linked.get(rid):
                rows = self.store.get_recipe(max(linked[rid]))["ingredients"]
                saved = [n for n, _ in self._names(rows)]
                needs = home.with_swaps(needs, saved, self.food_settings()["diet"])
                # Their version has each ingredient weighed; the original may say "2 cups".
                heads = [(home.HOW_MUCH_LATER.sub("", text), i) for i, text in zip(rows, saved)]
                needs = [{**n, "grams": next((self._raw_grams(i, n["food"]) for text, i in heads
                                              if same_food(text, n["food"]) or same_food(n["food"], text)), None)} for n in needs]
            out[rid] = needs
        return out

    def _portions(self, meals: list[dict]) -> list[dict]:
        ids = {int(m["tandoor_id"]) for m in meals if m["tandoor_id"]}
        linked = self.store.recipes_for_tandoor(sorted(ids)) if ids else {}
        makes = {t: float(self.store.get_recipe(max(r))["servings"]) for t, r in linked.items() if r}
        originals = {int(o["id"]): float(o["servings"]) for o in self._originals()
                     if int(o["id"]) in ids and o.get("servings")}
        out = home.portions(meals, makes, originals)
        pots: dict[int, dict] = {}
        for b in self.store.list_batches(include_finished=False):  # newest first: the oldest is eaten first
            pots[int(b["recipe_id"])] = b
        again: set[int] = set()  # cooked anew from here on, so no longer from the fridge
        for m, p in zip(meals, out):
            tid = m["tandoor_id"]
            pot = next((pots[int(r)] for r in linked.get(tid) or [] if int(r) in pots), None)
            if p["cooks"]:
                again.add(tid)
            if pot is None or tid in again:
                continue
            batch, recipe = self.store.get_batch(int(pot["id"])), self.store.get_recipe(int(pot["recipe_id"]))
            if batch and recipe:
                each = self.batch_portion(batch).amounts
                p["log"] = home.from_the_pot(m, p, float(recipe["servings"]), originals.get(tid), batch)
                p["amounts"] = {k: v * p["log"] for k, v in each.items()}
                p["portion_kcal"] = each.get("energy_kcal", 0.0)
        return out

    # quests ---------------------------------------------------------------
    def _amounts(self, d: date) -> dict[str, float]:
        """What the day has so far: food, supplements and drinks."""
        totals, _ = self._day_totals(d, d)
        t = totals.get(d, Totals())
        t.add(Totals(amounts=pills.total(self._taken(d, d).get(d, []))))
        out = dict(t.amounts)
        out["water"] = sum(x["ml"] for x in home.water(self.store, self._foods, d, 1)["days"]) / ML_PER_OZ
        return out

    def _choose(self, d: date) -> list[dict]:
        """The quests for a day, from the last full day in the three before it."""
        before = d - timedelta(days=3)
        counted = self._counted(before, d - timedelta(days=1))
        full = max((k for k, yes in counted.items() if yes), default=None)
        day = self.get_day(full.isoformat())["nutrients"] if full else None
        goal = self.get_goal()
        plan, kind = goal["plan"] or {}, (goal["goal"] or {}).get("kind")
        recent = [q["key"] for q in self.store.quests(d - timedelta(days=2), d - timedelta(days=1)) if q["kind"] == "reach"]
        return questing.choose(day, plan.get("calories"), kind == "gain", self._water_goal()["goal_ml"] / ML_PER_OZ, recent, self._units(),
                               glucose=self._tracks_glucose(d))

    def _tracks_glucose(self, d: date) -> bool:
        """Then no quest asks for less sugar: that is for them and their care team."""
        if self.records.tracks_glucose():
            return True
        try:
            return self.sensor is not None and self.sensor(d - timedelta(days=30))
        except Exception:  # noqa: BLE001 - not knowing is treated as tracking it
            log.warning("couldn't look for glucose readings")
            return True

    def _judge(self) -> list[dict]:
        """Bring today's quests and the last few days' up to date, wins that no
        longer stand included. Returns the ones just won."""
        d = today()
        start = d - timedelta(days=3)
        rows = self.store.quests(start, d)
        if not any(q["day"] == d for q in rows):
            log_it = {"kind": "log", "key": "log", "title": "Log everything you eat", "goal": 1, "was": None,
                      "floor": None, "points": questing.LOG}
            self.store.add_quests(d, [log_it, *self._choose(d)])
            rows = self.store.quests(start, d)
        counted, marks = self._counted(start, d), self.store.day_marks(start, d)
        amounts: dict[date, dict] = {}
        fresh = []
        for q in rows:
            day = _as_date(q["day"])
            if day not in amounts:
                amounts[day] = self._amounts(day)
            if q["status"] == "won":
                if questing.undone(q, amounts[day]):  # its points, and a level they brought, go with it
                    self.store.take_back_quest(day, q["slot"], "missed" if day < d or marks.get(day) is True else "open")
                continue
            got = questing.won(q, amounts[day], counted.get(day, False), day < d or marks.get(day) is True)
            status = {True: "won", False: "missed", None: "open"}[got]
            if self.store.judge_quest(day, q["slot"], status) and status == "won":
                fresh.append(q)
        return fresh

    def quests(self) -> dict:
        """Today's quests, tomorrow's once today is finished, and what they
        have earned."""
        self.check_quests()
        d = today()
        amounts = self._amounts(d)
        now = self.store.quests(d, d)
        done = self._counted(d, d).get(d, False)
        after = [{**q, "status": "open"} for q in self._choose(d + timedelta(days=1))] if done else []
        cards = {fresh: self._ideas_for(group, fresh) for fresh, group in ((False, now), (True, after))}
        sources = self._sources(d)

        def show(q: dict, so_far: Optional[float], fresh: bool = False) -> dict:
            return {k: q[k] for k in ("kind", "key", "title", "goal", "was", "points", "status")} | {
                "so_far": None if so_far is None else round(so_far, 1),
                "how": " ".join(filter(None, (self._how(q, cards[fresh], sources) if q["status"] == "open" else None,
                                              questing.also_needs(q, None if fresh else amounts)))) or None}

        rewards = self.store.quest_rewards()
        reward = next(({k: r[k] for k in ("id", "name", "cost")} for r in rewards if r["claimed_at"] is None), None)
        spent = sum(r["cost"] for r in rewards if r["claimed_at"] is not None)
        return {"date": d.isoformat(), "today": [show(q, amounts.get(q["key"], 0.0)) for q in now if q["kind"] != "log"],
                "log": next(({"status": q["status"], "points": q["points"]} for q in now if q["kind"] == "log"), None),
                "tomorrow": [show(q, None, True) for q in after],
                "units": self._units(), "dog": self.food_settings()["dog_name"],
                "claimed": [r["name"] for r in rewards if r["claimed_at"] is not None],
                **({"announce": self.food_settings()["quest_announce"]} if self.announce else {}),
                **questing.progress(self.store.quest_points(), reward, spent)}

    def check_quests(self) -> None:
        """Called after every change to the log. A quest going wrong never
        stops food from being saved."""
        if self._checking:  # filling in supplements syncs a day, which asks again
            return
        if "quests" in home.settings(self.store)["pages_off"]:
            return
        self._checking = True
        try:
            before = questing.level(self.store.quest_points())["level"]
            fresh = self._judge()
            if not fresh:
                return
            after = questing.level(self.store.quest_points())["level"]
            real = [q["title"] for q in fresh if q["kind"] != "log"]
            up = after if after > before else None
            here = questing.APP_WINS.get()
            if not (real or up):
                pass
            elif here is not None:
                here.append({"titles": real, "level": up})
            elif self.announce and self.food_settings()["quest_announce"]:
                self.announce(questing.announcement(real, up))
        except Exception:  # noqa: BLE001
            log.exception("quests couldn't be checked")
        finally:
            self._checking = False

    def _ideas_for(self, quests: list[dict], fresh: bool) -> list[dict]:
        """Food they have or can make, that already passed their diet rules."""
        if not any(q["kind"] in ("reach", "build") and q["status"] == "open" for q in quests):
            return []
        kept = self._cards.get(fresh)
        if kept is None or time.monotonic() > kept[0]:
            # Reading the pantry and every recipe takes seconds, so it's done
            # on the side: what was known before is shown until it's back.
            if fresh not in self._reading or not self._reading[fresh].is_alive():
                self._reading[fresh] = threading.Thread(target=self._read_ideas, args=(fresh,), name="quest-ideas", daemon=True)
                self._reading[fresh].start()
            if kept is None:
                self._reading[fresh].join(IDEAS_WAIT_S)
        return self._cards.get(fresh, (0.0, []))[1]

    def _read_ideas(self, fresh: bool) -> None:
        edits = self._diet_edits
        try:
            got = self._suggestions(fresh, sales=False)
        except Exception as e:  # noqa: BLE001 - quests stand without ideas
            log.warning("no food ideas for quests: %s", e)
            return
        if edits != self._diet_edits:
            return
        self._cards[fresh] = (time.monotonic() + 600, [
            c for part in ("eat_now", "cook") for c in got.get(part) or []
            if c.get("amounts") and (part == "eat_now" or c.get("ready"))])

    def _sources(self, d: date) -> list[dict]:
        """What was eaten on the last few days, for saying where sugar came from."""
        _, entries = self._day_totals(d - timedelta(days=2), d)
        return [e for day in entries.values() for e in day]

    @staticmethod
    def _how(q: dict, cards: list[dict], sources: list[dict]) -> Optional[str]:
        key = q["key"]
        if q["kind"] in ("reach", "build"):
            # The same dish can be there twice, as leftovers and as a recipe.
            best = list({c["title"]: c for c in sorted(cards, key=lambda c: c["amounts"].get(key, 0.0))}.values())
            best = sorted(best, key=lambda c: -c["amounts"].get(key, 0.0))[:2]
            unit = "calories" if key == "energy_kcal" else NUTRIENT_UNITS[key].replace("ug", "mcg")
            good = [f"{c['title']} ({questing.say(c['amounts'][key])} {unit})" for c in best
                    if c["amounts"].get(key, 0.0) >= 0.05 * q["goal"]]
            return "You have: " + ", or ".join(good) + "." if good else None
        if q["kind"] == "limit":
            most: dict[str, float] = {}
            for e in sources:
                what = re.sub(r"^[\d.]+ (?:g|portion\(s\) of) | \(batch \d+\)$", "", e["what"])
                most[what] = most.get(what, 0.0) + e["amounts"].get(key, 0.0)
            top = max(most, key=lambda k: most[k], default=None)
            swap = "Swap some for water or something unsweetened" if key == "added_sugars_g" else "Go lighter on it or swap it"
            return f"Most of it lately was {top}. {swap}." if top and most[top] > 0 else None
        return None

    def set_reward(self, name: str, cost: int) -> dict:
        name = " ".join(name.split())
        if not name:
            raise Wrong("give the reward a name")
        self.store.set_reward(name, int(cost))
        return self.quests()

    def claim_reward(self, reward_id: int) -> dict:
        now = self.quests()
        if not now["reward"] or now["reward"]["id"] != reward_id:
            raise Missing("that reward isn't open")
        if not now["reward"]["ready"]:
            raise Wrong("not enough points yet")
        self.store.claim_reward(reward_id)
        return self.quests()

    def _left_over(self, d: date, own: dict[int, dict]) -> set:
        """Which meals from today on come out of an earlier cooking, looking back far enough to see it."""
        meals = self.meal_plan(str(d - timedelta(days=home.LEFTOVER_DAYS)), home.LEFTOVER_DAYS + home.THAW_MOST + 1)["meals"]
        ids = {int(m["tandoor_id"]) for m in meals if m["tandoor_id"]}
        makes = {int(o["id"]): float(o.get("servings") or 0) for o in self._originals() if int(o["id"]) in ids}
        makes |= {t: float(r["servings"]) for t, r in own.items() if r.get("servings")}
        return home.leftovers(meals, makes)

    def week(self, start: Optional[str] = None, days: int = home.PLAN_DAYS, amounts_too: bool = False) -> dict:
        """The meal plan with what each meal gives and still needs. For the app.
        amounts_too: with every nutrient of each meal, for the planner."""
        d = today()
        plan = self.meal_plan(start, days)
        ids = {int(m["tandoor_id"]) for m in plan["meals"] if m["tandoor_id"]}
        needs, linked = self._needs(ids), self.store.recipes_for_tandoor(sorted(ids)) if ids else {}
        stock, buying = self.pantry(), self.store.shopping()
        own = {t: self.store.get_recipe(max(r)) for t, r in linked.items() if r}
        amounts = {t: self._per_serving(r).amounts for t, r in own.items()}
        left: dict[int, float] = {}
        oldest: dict[int, dict] = {}
        batch: dict[int, int] = {}  # the oldest one with portions left, to eat first
        named: dict[str, dict] = {}  # a meal that's only a title can still be something they cooked
        for b in self.store.list_batches(include_finished=False):
            rid = int(b["recipe_id"])
            left[rid] = left.get(rid, 0) + b["portions"] - b["portions_logged"]
            batch[rid] = int(b["id"])
            oldest[rid] = b
            named[b["recipe_name"].casefold()] = b
        totals, entries = self._day_totals(d, d)
        logged, meals, seen = list(entries.get(d, [])), [], set()
        marks, called = self._plan_eaten(), {}
        plain = self._plan_food_amounts(plan["meals"])
        for m, share in zip(plan["meals"], self._portions(plan["meals"])):
            tid = m["tandoor_id"]
            recipe, got, mine = own.get(tid), amounts.get(tid), [int(r) for r in linked.get(tid) or []]
            if tid is None and m["name"].casefold() in named:
                recipe = self.store.get_recipe(int(named[m["name"].casefold()]["recipe_id"]))
                got, mine = self._per_serving(recipe).amounts, [int(recipe["id"])]
            if m.get("food_id"):
                recipe, got, mine = None, plain.get(m["plan_id"], (None, ""))[0], []
            cooked = sum(left.get(r, 0) for r in mine)
            names = [n for n in (m["name"], recipe and recipe["name"], plain.get(m["plan_id"], ({}, ""))[1]) if n]
            takes = [m["name"]] if m.get("food_id") else [n["food"] for n in needs[tid]] if tid in needs else None
            have = None if takes is None else on_hand(takes, stock["items"])
            short = [] if cooked or tid in seen or not have else have["missing"]
            listed = [n for n in short if home.on_the_list(n, buying)]
            b = oldest.get(next((r for r in mine if r in batch), 0))
            # Servings in one portion of what's in the fridge: 12 muffins stored as 6 pairs are 2.
            size = float(b["scale"]) * float(recipe["servings"]) / float(b["portions"]) if b and recipe else 1.0
            called[m["plan_id"]] = names
            adds = share.get("amounts") or (got and {k: v * share["eat"] for k, v in got.items()})
            meals.append({**m, "eat": share["eat"], "cooks": share["cooks"],
                          "meal_kcal": adds and round(adds.get("energy_kcal", 0)),
                          "meal_protein_g": adds and round(adds.get("protein_g", 0)),
                          "log_portions": round(share.get("log", share["eat"] / size), 2),
                          "portion_kcal": round(share["portion_kcal"]) if "portion_kcal" in share
                          else got and round(got.get("energy_kcal", 0) * size),
                          "kcal": got and round(got.get("energy_kcal", 0)),
                          "protein_g": got and round(got.get("protein_g", 0)),
                          "recipe_id": recipe and recipe["id"], "makes": recipe and recipe["servings"],
                          "left": round(cooked, 2) or None,
                          "batch_id": next((batch[r] for r in mine if r in batch), None),
                          "again": tid in seen and not cooked,
                          "missing": None if cooked or tid in seen or not have else labels([n for n in short if n not in listed]), "listed": len(listed),
                          "eaten": False, "marked": (marks.get(str(m["plan_id"])) or {}).get("day") == m["date"], "tied": False})
            if amounts_too:
                meals[-1]["amounts"] = adds or {}
            seen.add(tid)
            seen.discard(None)
        now = [m for m in meals if m["date"] == d.isoformat()]
        for m, had in zip(now, home.eaten_as(now, logged, marks, lambda m: called[m["plan_id"]])):
            m.update(eaten=had is not None, entries=had, tied=bool(had) and m["marked"])
        home.count_what_was_eaten(meals, logged)
        return {"start": plan["start"], "end": plan["end"], "today": d.isoformat(), "meals": meals,
                "eaten_kcal": round(totals.get(d, Totals()).amounts.get("energy_kcal", 0)),
                "thaw": home.thaw(meals, needs, stock["items"], d,
                                  {t for t in linked if sum(left.get(int(r), 0) for r in linked[t])},
                                  self.store.food_settings().get("thaw_done"), self._left_over(d, own), home.settings(self.store)["thaw_days"]),
                "meal_types": self._meal_types()}

    def thaw(self) -> dict:
        """What still needs to come out of the freezer, worded for a reminder."""
        return {"items": [{**i, "text": home.thaw_text(i, today())} for i in self.week(days=home.THAW_MOST + 1)["thaw"]]}

    def thaw_done(self, entry_id: int, all_of_it: bool = False, amount: Optional[float] = None) -> dict:
        """They moved food to the fridge: what the next meal takes, an amount they give (in the bag's
        unit) or everything. The pantry is told, so nothing asks again."""
        item = next((i for i in self.thaw()["items"] if i["entry_id"] == entry_id), None)
        if item is None:
            if all_of_it:
                self.update_pantry([{"entry_id": entry_id, "location": "Fridge"}])
            elif amount is not None:
                raise Missing("that isn't waiting to be thawed any more")
            return self.thaw()
        moved = item["amount"] if all_of_it else amount if amount is not None else item.get("takes")
        if moved is not None:
            # What the meal takes is eaten at it. More than that has some over, which keeps a day or two.
            spare = 1 if home.FISH.search(item["food"].casefold()) or home.SHELLFISH.search(item["food"].casefold()) else 2
            over = all_of_it or (amount is not None and (item.get("takes") is None or amount > item["takes"] + 0.01))
            use_by = (date.fromisoformat(item["on"]) + timedelta(days=spare if over else 0)).isoformat()
            if moved >= item["amount"] - 0.01:
                self.update_pantry([{"entry_id": entry_id, "location": "Fridge", "use_by": use_by}])
            else:
                self._move_part(item, moved, use_by)
        kept = {k: v for k, v in (self.store.food_settings().get("thaw_done") or {}).items() if v >= today().isoformat()}
        self.store.set_food_setting("thaw_done", {**kept, item["food"].casefold(): item["on"]})
        return self.thaw()

    def _move_part(self, item: dict, part: float, use_by: str) -> None:
        from tandoor_plan import stock_pantry

        there = sum(i["amount"] for i in self.pantry()["items"] if i["location"].casefold() == "fridge" and i.get("use_by") == use_by
                    and i["food"].casefold() == item["food"].casefold() and i.get("unit") == item.get("unit"))
        stock_pantry(self._tandoor(), [{"food": item["food"], "unit": item["unit"], "amount": round(there + part, 2), "location": "Fridge", "use_by": use_by}], today())
        self.update_pantry([{"entry_id": item["entry_id"], "amount": round(item["amount"] - part, 2)}])

    def _meal_types(self) -> list[str]:
        from tandoor_plan import meal_types

        return meal_types(self._tandoor())

    def _shelf(self, diet: dict, pantry: Optional[list[dict]] = None) -> Optional[Callable[[str], Optional[set[str]]]]:
        """For a food in the pantry that was scanned, the rules its ingredient list breaks."""
        rows = self.store.named_listings()
        if not rows:
            return None
        if pantry is None:
            try:
                pantry = self.pantry()["items"]
            except (TandoorError, RuntimeError) as e:
                log.warning("diet checked without the pantry: %s", type(e).__name__)
                return None
        have = {home.food_key(p["food"]) for p in pantry if p["amount"] > 0}
        broken: dict[str, set[str]] = {}
        for r in rows:
            if r["pantry_key"] in have:
                broken.setdefault(r["pantry_key"], set()).update(breaks(r["ingredients"], r["allergens"], diet))
        return lambda name: broken.get(home.food_key(name))

    def _sold(self, diet: dict) -> Optional[Callable[[str], bool]]:
        """For a name the diet rules don't know: does everything Kroger sells under it go without what they avoid?"""
        strict, kroger = at(diet, "strict"), self.kroger
        return (lambda name: kroger.sold(home.words(name), strict)) if kroger and kroger.ready and strict else None

    @staticmethod
    def _against(original: dict, diet: dict, shelf: Any = None, sold: Any = None) -> Optional[dict]:
        """What in a recipe breaks their strict rules, or might. None when nothing listed does."""
        got = diet_check([(n["food"], n.get("note")) for n in home.ingredient_names(original)], diet, shelf, sold)
        why = {"no": "contains", "unknown": "unknown", "check": "check"}.get(got["verdict"])
        return {"verdict": got["verdict"], "foods": got[why][:4]} if why else None

    def dishes(self) -> list[dict]:
        """Every recipe they have. One that doesn't fit their diet is there too, and says why."""
        rows = self._originals()
        linked = self.store.recipes_for_tandoor([int(o["id"]) for o in rows])
        chosen = self.food_settings()
        never, diet = never_match(chosen["never_eat"]), chosen["diet"]
        shelf, sold = self._shelf(diet), self._sold(diet)
        out = []
        for o in rows:
            ids = linked.get(int(o["id"]))
            recipe = self.store.get_recipe(max(ids)) if ids else None
            got = self._per_serving(recipe).amounts if recipe else {}
            out.append({"tandoor_id": o["id"], "name": o["name"], "servings": o.get("servings"),
                        "kcal": round(got["energy_kcal"]) if "energy_kcal" in got else None,
                        "never": any(never(n["food"]) for n in home.ingredient_names(o)), "has_picture": bool(o.get("has_picture")),
                        "tags": o.get("keywords") or [],
                        "diet": self._against(o, diet, shelf, sold)})
        return sorted(out, key=lambda x: x["name"].casefold())

    def cooked(self, key: str, recipe_id: int, portions: float, scale: float = 1.0,
               cooked_on: Optional[str] = None, frozen: float = 0.0, room_temp: float = 0.0) -> dict:
        """Record a cooking from the app, once per key, and say which pantry
        items it may have used, so they can lower them. frozen and room_temp
        are portions put there; the rest is in the fridge."""
        if frozen + room_temp > portions + 1e-6:
            raise Wrong(f"only {portions:g} portions were made")
        day = parse_day(cooked_on)
        if day > today():
            raise Wrong("that day hasn't happened yet")
        batch = self.record_batch(recipe_id, portions, day.isoformat(), scale, client_key=key)
        if frozen or room_temp:
            self.store.set_batch_places(batch["batch_id"], frozen, room_temp)
        used: list[dict] = []
        try:
            recipe = self.store.get_recipe(int(recipe_id))
            needs = [n for n, _ in self._names(recipe["ingredients"])]
            if recipe.get("tandoor_id"):
                needs += [n["food"] for n in self._needs({int(recipe["tandoor_id"])}).get(int(recipe["tandoor_id"]), [])]
            used = [p for p in self.pantry()["items"] if any(same_food(p["food"], n) for n in needs)]
        except (TandoorError, RuntimeError) as e:  # the batch is saved either way
            log.warning("cooked without the pantry: %s", type(e).__name__)
        return {"batch_id": batch["batch_id"], "recipe": batch["recipe"], "portions": batch["portions"],
                "cooked_on": batch["cooked_on"], "used": used}

    def shopping(self) -> dict:
        his = self.food_settings()
        never = never_match(his["never_eat"])
        rows, known, kroger = self.store.shopping(), self._spots(), bool(self.kroger and self.kroger.ready)
        def shown(r: dict) -> dict:
            w = home.whose(r["name"], r.get("for_whom") or "", his)
            mine = w["who"] == "you"
            return {**home.show_item(r, never if mine else NOBODY, his["diet"] if mine else {}), "for_whom": r.get("for_whom") or "", "who": w["who"], "for_names": w["names"]}
        items = [{**shown(r), "spot": self._spot(r, known) if kroger and not home.elsewhere(r["store"]) else None} for r in rows]
        priced = [i["product"]["cost"] * (i["product"].get("packages") or 1) for i in items if not i["got"] and i["product"] and i["product"].get("cost")]
        return {"items": items, "label": ask_label(his["diet"]), "total": round(sum(priced), 2) if priced else None, "priced": len(priced),
                "to_buy": sum(not i["got"] for i in items), "prices": kroger, "aisles": kroger,
                "unplaced": sum((i["spot"] is None and r["key"] not in known or self._old_spot(r)) and not i["got"] and not i["elsewhere"]
                                for i, r in zip(items, rows)) if kroger else 0,
                "cart": self.cart is not None, "stores": self.store.shopping_stores(STORE_DAYS)[:STORES_SHOWN],
                "pets": [{"id": p["id"], "name": p["name"]} for p in his["pets"]], "gluten_free": his["diet"].get("gluten") == "strict"}

    def _spots(self) -> dict[str, dict]:
        """What was found out about where things are in the store that's chosen now, by shopping key. Stores move things around."""
        kept = self.store.food_settings().get("shop_spots") or {}
        oldest = (today() - timedelta(days=SPOT_DAYS)).isoformat()
        return {k: v for k, v in (kept.get("at") or {}).items() if v["on"] > oldest and (v["spot"] is None or zone(v["spot"]))} if self.kroger and kept.get("store") == self.kroger.store else {}

    def _spot(self, row: dict, known: dict[str, dict]) -> Optional[dict]:
        """sure: it's the very product they picked, not one like it."""
        product = row.get("product") or {}
        if product.get("spot") and self.kroger and product.get("store") == self.kroger.store:
            return {**product["spot"], "zone": zone(product["spot"]), "sure": True}
        near = (known.get(row["key"]) or {}).get("spot")
        return {**near, "zone": zone(near), "sure": False} if near else None

    def _old_spot(self, row: dict) -> bool:
        """A picked product from before the kind of aisle was kept."""
        product = row.get("product") or {}
        return bool(product.get("spot") and self.kroger and product.get("store") == self.kroger.store and not zone(product["spot"]))

    def find_aisles(self) -> dict:
        """Look up where the things on the list are, for those not known yet."""
        if not self.kroger or not self.kroger.ready:
            raise NotReady("Kroger isn't connected.")
        store, known = self.kroger.store, self._spots()
        ask = {r["name"]: r["key"] for r in self.store.shopping()
               if r["got_at"] is None and not home.elsewhere(r["store"]) and r["key"] not in known and self._spot(r, known) is None}
        old = {r["product"]["upc"]: r for r in self.store.shopping() if r["got_at"] is None and self._old_spot(r) and r["product"].get("upc")}
        try:
            again = self.kroger.numbered(list(old)[:50]) if old else []
        except Exception as e:  # noqa: BLE001 - the rest of the list still gets its aisles
            log.warning("the picked products weren't placed again: %s", type(e).__name__)
            again = []
        for p in again:
            if row := old.get(p["productId"]):
                was = row["product"]["spot"]
                self.store.change_shopping(int(row["id"]), product={**row["product"], "spot": spot(p) or {**was, "zone": zone(was, p)}})
        if ask:
            found = self.kroger.spots(list(ask)[:SPOTS_AT_ONCE])
            with self._carting:
                self.store.set_food_setting("shop_spots", {"store": store, "at": {
                    **self._spots(), **{ask[n]: {"on": today().isoformat(), "spot": s} for n, s in found.items()}}})
        return self.shopping()

    def _to_buy(self, key: str, name: str, amount: str, meals: str, store: Optional[str] = None) -> Optional[int]:
        """A new line on the list, with the store and Kroger product they picked last time."""
        last = self.store.last_line(key) or {}
        # A pet's stays the pet's. Something bought once for a guest is theirs again.
        whom = last.get("for_whom") or ""
        whom = whom if whom in {f"pet:{p['id']}" for p in self.food_settings()["pets"]} else ""
        before = self.store.last_product(key, whom)
        new = self.store.add_shopping(key, name, amount, meals, (last.get("store") or "") if store is None else self._store_named(store), whom)
        if new is not None and before:
            self.store.change_shopping(new, product={**{k: v for k, v in before.items() if k not in ("carted", "packages")}, "again": True})
        return new

    def _rules(self, name: str, for_whom: str) -> tuple[dict[str, str], Callable[[str], bool], Optional[list[str]]]:
        """What a product for this line has to fit: a diet, foods never eaten, and a pet's own list."""
        his = self.food_settings()
        w = home.whose(name, for_whom, his)
        return (his["diet"], never_match(his["never_eat"]), None) if w["who"] == "you" else ({}, NOBODY, w["avoid"])

    def _store_named(self, said: str) -> str:
        """The way they wrote it before, so Costco and costco are one store."""
        name = " ".join(str(said).split())
        if len(name) > 40:
            raise Wrong("a store's name can be 40 letters at most")
        return next((s for s in self.store.shopping_stores(STORE_DAYS) if s.casefold() == name.casefold()), name)

    def add_shopping(self, items: list[dict]) -> dict:
        added = []
        for i in items:
            name = " ".join(str(i.get("name") or "").split())[:120]
            if not name:
                raise Wrong("an item needs a name")
            amount = " ".join(str(i.get("amount") or "").split())[:120]
            new = self._to_buy(home.food_key(name), name, amount, "", i.get("store"))
            if new is None:
                continue
            added.append(name)
            if i.get("upc") and self.kroger and self.kroger.ready:  # the one they saw, not what they bought by this name before
                try:
                    found = next((x for x in self.kroger.numbered([i["upc"]]) if x["productId"] == i["upc"]), None)
                except Exception as e:  # noqa: BLE001 - it's on the list all the same
                    log.warning("the product wasn't looked up: %s", type(e).__name__)
                    found = None
                if found and (product := for_the_list(found)):
                    row = next(r for r in self.store.shopping() if int(r["id"]) == new)
                    diet, _, _ = self._rules(name, row.get("for_whom") or "")
                    why = [w for o in unsuited([{"facts": found}], diet) for w in off_rules(o)]
                    self.change_shopping(new, product={**product, "not_for": why} if why else product, fits=not why)
        return {"added": added, **self.shopping()}

    def plan_ideas(self, days: int = 7, meals: Optional[list[str]] = None, use: Optional[list[str]] = None,
                   seed: int = 0, start: Optional[str] = None, drinks: bool = False) -> dict:
        """A week put together from their own recipes (nutrition_planner), from
        tomorrow unless start says otherwise. drinks adds glasses of what's in the pantry, as plain
        foods, for an app that can show them. Nothing is saved."""
        first = parse_day(start) if start else today() + timedelta(days=1)
        if first < today():
            raise Wrong("start with today or a later day")
        types = {t.casefold(): t for t in self._meal_types()}
        wanted = [types[m.casefold()] for m in meals or ["Lunch", "Dinner"] if m.casefold() in types]
        if not wanted:
            raise Wrong(f"meals can be: {', '.join(types.values())}")
        his, ref = self.food_settings(), self._reference()
        diet, never = his["diet"], never_match(his["never_eat"])
        asked = [" ".join(u.split())[:60] for u in use or [] if u.strip()][:8]
        prefs = {p["key"]: p["pref"] for p in self.store.suggestion_prefs()}
        week, stock = self.week(first.isoformat(), days, amounts_too=True)["meals"], self.pantry()["items"]
        spoken: dict[int, float] = {}
        for m in self.week()["meals"]:
            if m.get("batch_id") and not m["eaten"]:
                spoken[m["batch_id"]] = spoken.get(m["batch_id"], 0.0) + float(m["log_portions"] or 1)
        pots: dict[int, tuple[int, Optional[date], int]] = {}
        for b in self.store.list_batches(include_finished=False):
            frozen = home.in_freezer(b)
            fridge = b["portions"] - b["portions_logged"] - frozen - spoken.get(int(b["id"]), 0.0)
            frozen, fridge = frozen + min(fridge, 0.0), max(fridge, 0.0)  # planned meals take the fridge's first
            until = _as_date(b["cooked_on"]) + timedelta(days=planner.KEEP_DAYS)
            cold, ice = int(fridge + 0.01) if until >= first else 0, int(max(frozen, 0.0) + 0.01)
            if cold or ice:
                pots[int(b["recipe_id"])] = (cold, until, ice)
        originals = self._originals()
        linked = self.store.recipes_for_tandoor([int(o["id"]) for o in originals])
        dishes, no_numbers, off_diet = [], [], 0
        shelf, fresh = self._shelf(diet, stock), [p for p in stock if home.in_date(p, first.isoformat())]
        for o in originals:
            ids = linked.get(int(o["id"]))
            key = f"recipe:t{o['id']}"
            if prefs.get(key) == "hidden":
                continue
            if not ids:
                no_numbers.append(o["name"])
                continue
            recipe = self.store.get_recipe(max(ids))
            names = self._names(recipe["ingredients"])
            verdict = diet_check(names, diet, shelf, self._sold(diet))
            if verdict["verdict"] in ("no", "unknown") or any(never(n) for n, _ in names) or never(recipe["name"]):
                off_diet += 1
                continue
            amounts = self._per_serving(recipe).amounts
            kinds = planner.kinds(o.get("keywords") or [], amounts, bool(CONDIMENT.search(recipe["name"])))
            if not kinds:
                continue
            have = on_hand([n for n, _ in names], fresh)
            pot = pots.get(max(ids))
            dishes.append(planner.Dish(
                int(o["id"]), o["name"], amounts, float(recipe["servings"]), kinds, [n for n, _ in names],
                {home.food_key(n): labels([n])[0].split(",")[0] for n in have["missing"]}, [p["food"] for p in have["use_soon"]],
                {u for u in asked if any(same_food(u, n) or same_food(n, u) or home.food_key(u) in home.food_key(n).split() for n, _ in names)},
                prefs.get(key) == "favorite", pot[0] if pot else 0, pot[1] if pot else None,
                labels(verdict["check"]), pot[2] if pot else 0))
        taken = {(m["date"], m["meal"].casefold()) for m in week}
        order = [t for t in types.values() if t in wanted]
        slots = [(d, t) for d in (first + timedelta(days=i) for i in range(days)) for t in order
                 if (d.isoformat(), t.casefold()) not in taken]
        fixed: dict[date, tuple[dict[str, float], list[str]]] = {}
        for m in week:
            add, names_ = fixed.setdefault(date.fromisoformat(m["date"]), ({}, []))
            if m["meal"] not in names_:
                names_.append(m["meal"])
            for k, v in m["amounts"].items():
                add[k] = add.get(k, 0.0) + v
        own = {k: v[0] for k, v in self._own_targets().items()}
        targets = {k: t for k in NUTRIENTS if k in NUTRIENT_KEYS and k not in ("sodium_mg", "carbs_g", "energy_kcal")
                   and (t := own.get(k) or ref.targets.get(k))}
        kcal = (self.get_goal().get("plan") or {}).get("calories") or ref.targets.get("energy_kcal")
        out = planner.propose(planner.Planner(dishes, slots, fixed, targets, kcal, CDRR["sodium_mg"], asked, seed), _label,
                              self._drinks(fresh, diet, never) if drinks else ())
        return {**out, "start": first.isoformat(), "days_asked": days, "meal_types": list(types.values()), "kept": len(taken),
                "recipes": len(dishes), "no_numbers": sorted(no_numbers, key=str.casefold), "off_diet": off_diet, "seed": seed}

    DRINKS = re.compile(r"\b(?:milk|juice|kefir|smoothie|nectar)\b", re.I)
    NOT_A_GLASS = re.compile(r"\b(?:coconut milk|condensed|evaporated|powder(?:ed)?|dry|buttermilk|lemon|lime|canned|clam)\b", re.I)

    def _drinks(self, stock: list[dict], diet: dict[str, str], never: Callable[[str], bool]) -> list[planner.Drink]:
        """Milks and juices in the pantry that a week's plan can pour a glass of."""
        found = [p for p in stock if self.DRINKS.search(p["food"]) and not self.NOT_A_GLASS.search(p["food"]) and not never(p["food"])
                 and (got := home.measure(p["amount"], p["unit"])) and got[0] == "ml" and got[1] >= planner.GLASS_G]
        if not found:
            return []
        known, lately, out = self.store.food_settings().get("pantry_foods") or {}, self._lately(), []
        for p in found:
            verdict, fid = diet_check([(p["food"], "")], diet, self._shelf(diet, [p])), self._pantry_food(p["food"], lately, known)
            if verdict["verdict"] == "no" or fid is None:
                continue
            food = self._foods([fid])[fid]
            out.append(planner.Drink(fid, p["food"], food_totals(food["nutrients"], planner.GLASS_G).amounts, int(home.measure(p["amount"], p["unit"])[1] / planner.GLASS_G),
                                     date.fromisoformat(p["use_by"]) if p["use_by"] and "freezer" not in p["location"].casefold() else None, labels(verdict["check"])))
        return out

    def recipe_needs(self, tandoor_id: int, times: float = 1) -> dict:
        """What to buy for one recipe, for them to look over first."""
        recipe = next((o for o in self._originals() if int(o["id"]) == int(tandoor_id)), None)
        if recipe is None:
            raise Missing("That recipe isn't in your recipes.")
        listed = {r["key"] for r in self.store.shopping() if r["got_at"] is None}
        got = home.recipe_needs(self._needs({int(tandoor_id)})[int(tandoor_id)], times, self.pantry()["items"], listed)
        if self.food_settings()["low_sodium"]:
            got = [{**g, "name": home.less_salt(g["name"])} for g in got]
        return {"name": recipe["name"], "items": got}

    def shop_for_recipe(self, name: str, items: list[dict]) -> dict:
        """The ones they kept. What's on the list already gets this amount added to it."""
        added, more = [], []
        for i in items:
            what, amount, key = " ".join(i["name"].split()), " ".join(i["amount"].split()), i.get("key") or home.food_key(i["name"])
            if self._to_buy(key, what, amount, name[:200]) is not None:
                added.append(what)
            else:
                self.store.more_shopping(key, amount, name[:200])
                more.append(what)
        return {"added": added, "more": more, **self.shopping()}

    def shop_for_plan(self, days: int = home.PLAN_DAYS) -> dict:
        """Add what the coming meals need and the pantry doesn't have. What
        they bought or took off in the last days isn't put back."""
        meals = [m for m in self.week(None, days)["meals"] if not m["eaten"]]
        needs = self._needs({int(m["tandoor_id"]) for m in meals if m["tandoor_id"]})
        stock = self.pantry()["items"]
        plain = {int(m["food_id"]) for m in meals if m.get("food_id")}
        if plain:  # a planned "oat milk" is the unsweetened one they have
            described, lately, known = self.store.get_foods(sorted(plain)), self._lately(), self.store.food_settings().get("pantry_foods") or {}
            meals = [{**m, "described": described[int(m["food_id"])]["description"]} if m.get("food_id") and int(m["food_id"]) in described else m for m in meals]
            stock = [{**p, "food_id": self._pantry_food(p["food"], lately, known)} if p["amount"] > 0 else p for p in stock]
        buy, have = home.needed(meals, needs, stock, {m["tandoor_id"] for m in meals if m["left"]})
        recent = self.store.recently_off_shopping(home.SETTLED_DAYS)
        if self.food_settings()["low_sodium"]:
            buy = [{**b, "name": home.less_salt(b["name"])} for b in buy]
        added = [b["name"] for b in buy if b["key"] not in recent
                 and self._to_buy(b["key"], b["name"], b["amount"][:200], b["meals"][:200]) is not None]
        return {"added": added, "in_pantry": have, "skipped": [b["name"] for b in buy if b["key"] in recent],
                "no_recipe": sorted({m["name"] for m in meals if not m["tandoor_id"] and m["name"]}), **self.shopping()}

    def change_shopping(self, item_id: int, got: Optional[bool] = None, removed: bool = False,
                        product: Optional[dict] = None, store: Optional[str] = None,
                        for_whom: Optional[str] = None, fits: bool = True) -> dict:
        """fits: the product passed their rules. One that didn't never counts as checked."""
        row = next((r for r in self.store.shopping() if int(r["id"]) == int(item_id)), None)
        if for_whom is not None:
            if for_whom not in ("", "guest", *(f"pet:{p['id']}" for p in self.food_settings()["pets"])):
                raise Wrong("That pet isn't on your list any more.")
            if row and for_whom != (row.get("for_whom") or "") and product is None and not (row.get("product") or {}).get("carted"):
                product = {}  # it was picked by someone else's rules
        if product and self.kroger and row:
            diet, _, avoid = self._rules(row["name"], for_whom if for_whom is not None else row.get("for_whom") or "")
            product = {**product, "store": self.kroger.store, "ok_for": sorted(picking.must(diet, avoid)) if fits else []}
        if not self.store.change_shopping(int(item_id), got, removed, product, None if store is None else self._store_named(store), for_whom):
            raise Missing("That isn't on the list any more.")
        return self.shopping()

    def cart_shopping(self, wanted: list[dict], modality: str) -> dict:
        """Adds the products they picked for these items to their Kroger cart.
        What's in it from here already isn't added again."""
        if self.cart is None:
            raise NotReady("The Kroger cart isn't connected.")
        with self._carting:
            rows = {int(r["id"]): r for r in self.store.shopping() if r["got_at"] is None}
            going = []
            for w in {int(w["id"]): w for w in wanted}.values():
                row = rows.get(int(w["id"]))
                if row is None:
                    raise Wrong("Your list has changed. Check it and try again.")
                if home.elsewhere(row["store"]):
                    raise Wrong(f"{row['name']} is for {row['store']}, not Kroger.")
                if not row.get("product"):
                    raise Wrong(f"Pick a Kroger product for {row['name']} first.")
                if not row["product"].get("carted"):
                    going.append((row, int(w["quantity"])))
            if going:
                count: dict[str, int] = {}
                for row, n in going:
                    count[row["product"]["upc"]] = count.get(row["product"]["upc"], 0) + n
                self.cart([{"upc": u, "quantity": n} for u, n in count.items()], modality)
                for row, n in going:
                    self.store.change_shopping(int(row["id"]), product={**row["product"], "carted": n})
        return {**self.shopping(), "added": [row["name"] for row, _ in going]}

    def _weigher(self) -> Callable[[str], Optional[float]]:
        learned = matching.learn(self.store.recipe_lines())

        def weigh(text: str) -> Optional[float]:
            got = matching.match([text], self._matching(), learned, self.store.get_foods)[0]
            return got["grams"] if got["food_id"] else None
        return weigh

    def search_products(self, item_id: int, q: str) -> dict:
        """Kroger products for one line of the list, searched for in their own words."""
        if not self.kroger or not self.kroger.ready:
            raise NotReady("Kroger isn't connected.")
        row = next((r for r in self.store.shopping() if int(r["id"]) == int(item_id)), None)
        if row is None:
            raise Missing("That isn't on the list any more.")
        q, (diet, never, avoid) = q.strip(), self._rules(row["name"], row.get("for_whom") or "")
        if len(searched(q)) < 3:
            raise Wrong("Type at least 3 letters.")
        found = self.kroger.found({q: None})
        if q not in found:
            raise NotReady("Kroger didn't answer. Try again in a minute.")
        got, left = picking.look(found[q], q, row["amount"] or "", diet, never, self._weigher(), avoid)
        return {"found": got, "left_out": left}

    def pick_products(self) -> dict:
        """What to buy for each line that isn't in the cart, worked out by
        nutrition_pick. Saves nothing. A remembered product is looked up
        again, for today's price and whether it still fits."""
        if not self.kroger or not self.kroger.ready:
            raise NotReady("Kroger isn't connected.")
        his, weigh = self.food_settings(), self._weigher()
        rows = [r for r in self.store.shopping() if r["got_at"] is None and not home.elsewhere(r["store"]) and not (r.get("product") or {}).get("carted")
                and not ((r.get("product") or {}).get("upc") and not r["product"].get("again"))][:SPOTS_AT_ONCE]
        names = {r["key"]: home.less_salt(r["name"]) if his["low_sodium"] and home.whose(r["name"], r.get("for_whom") or "", his)["who"] == "you" else r["name"] for r in rows}
        found = self.kroger.found({names[r["key"]]: (r.get("product") or {}).get("upc") for r in rows}) if rows else {}
        bought = self.store.times_bought(BOUGHT_DAYS)
        out = []
        for r in rows:
            line = {"name": names[r["key"]], "amount": r["amount"] or "", "usual": (r.get("product") or {}).get("upc"),
                    "ok_for": (r.get("product") or {}).get("ok_for"), "bought": bought.get(r["key"], 0)}
            diet, never, avoid = self._rules(r["name"], r.get("for_whom") or "")
            got = picking.choose(line, found[line["name"]], diet, never, weigh, his, avoid) if line["name"] in found else \
                {"status": "none", "product": None, "packages": 1, "why": [], "check": ["Kroger didn't answer for this one."], "number": None, "others": []}
            out.append({"id": r["id"], "name": r["name"], "amount": line["amount"], "meals": r["meals"] or "", **got})
        return {"picks": out, "label": ask_label(his["diet"]),
                "total": round(sum(p["product"]["cost"] * p["packages"] for p in out if p["status"] == "picked"), 2)}

    def receipt_products(self, lines: list[dict], bought: Optional[date] = None) -> dict:
        """Kroger products a receipt's lines could be. Saves nothing."""
        if not self.kroger or not self.kroger.ready:
            raise NotReady("Kroger isn't connected.")
        wanted = {x["name"]: receipts.searches(x["name"], x.get("spelled") or "") for x in lines}
        chosen = self.store.chosen_products(RECEIPT_DAYS, 50)
        theirs = self.kroger.numbered(chosen)
        found = self.kroger.found({q: None for q in dict.fromkeys(q for qs in wanted.values() for q in qs)})
        out = []
        for x in lines:
            got = receipts.match(x["name"], x.get("each"), bought, today(), [*theirs, *(p for q in wanted[x["name"]] for p in found.get(q, []))], set(chosen))
            out.append({"name": x["name"], "sure": got["sure"], "products": [
                {"upc": p["productId"], "name": full_name(p), "size": ((p.get("items") or [{}])[0]).get("size") or ""} for p in got["products"]]})
        return {"lines": out}

    def keep_picks(self, items: list[dict]) -> dict:
        open_now = {int(r["id"]) for r in self.store.shopping() if r["got_at"] is None and not (r.get("product") or {}).get("carted")}
        if not {int(i["id"]) for i in items} <= open_now:
            raise Wrong("Your list has changed. Check it and try again.")
        for i in items:
            self.change_shopping(int(i["id"]), product=i["product"])
        return self.shopping()

    def clear_shopping(self) -> dict:
        """Take what's ticked off the list."""
        for row in self.store.shopping():
            if row["got_at"] is not None:
                self.store.change_shopping(row["id"], removed=True)
        return self.shopping()

    def shopping_prices(self, q: str, for_whom: str = "") -> dict:
        if not self.kroger or not self.kroger.ready:
            raise NotReady("Kroger isn't connected.")
        (diet, never, avoid), out, left = self._rules(q, for_whom), [], 0
        found = self.kroger.found({q: None})
        if q not in found:
            raise NotReady("Kroger didn't answer. Try again in a minute.")
        for p in found[q]:
            if not (shown := for_the_list(p)):
                continue
            ask = None if never(shown["name"]) else picking.check(p, q, diet, avoid)
            if ask is None:
                left += 1
            else:
                out.append({**picking.card(p, diet, ask), "check": ask})
        return {"q": q, "products": out, "left_out": left}

    def set_suggestion_pref(self, key: str, name: str, pref: Optional[str]) -> dict:
        """pref: "hidden", "favorite" or None to clear it."""
        if pref not in (None, "hidden", "favorite"):
            raise Wrong("pref must be hidden, favorite or null")
        self.store.set_suggestion_pref(key, name, pref)
        return {"key": key, "pref": pref}

    def set_recipe_cooking(self, recipe_id: int, cooking: list[dict]) -> dict:
        """Set or clear the cooking method of a recipe's ingredients. Applies
        to batches recorded from now on; recorded batches keep theirs."""
        recipe = self.store.get_recipe(int(recipe_id))
        if recipe is None:
            raise Missing(f"No recipe with id {recipe_id}")
        in_recipe = {int(i["food_id"]) for i in recipe["ingredients"]}
        self._retention_table(c.get("retention_code") for c in cooking)
        for c in cooking:
            fid = int(c["food_id"])
            if fid not in in_recipe:
                raise Wrong(f"food {fid} is not an ingredient of this recipe")
            self.store.set_ingredient_retention(int(recipe_id), fid, c.get("retention_code") or None)
        recipe = self.store.get_recipe(int(recipe_id))
        assert recipe is not None
        table = self._retention_table(i.get("retention_code") for i in recipe["ingredients"])
        foods = self._foods([int(i["food_id"]) for i in recipe["ingredients"]])
        return {"recipe_id": int(recipe_id), "name": recipe["name"], "ingredients": [
            {"food_id": i["food_id"], "grams": i["grams"],
             "food": foods.get(int(i["food_id"]), {}).get("description", "?"),
             "retention_code": i.get("retention_code"),
             "method": table[i["retention_code"]]["description"] if i.get("retention_code") else None}
            for i in recipe["ingredients"]
        ], "note": "Applies to batches recorded from now on.",
            **self._nutrients_to_tandoor(int(recipe_id))}

    def record_batch(self, recipe_id: int, portions: float, cooked_on: Optional[str] = None,
                     scale: float = 1.0, adjustments: Optional[list[dict]] = None,
                     notes: Optional[str] = None, cooking: Optional[list[dict]] = None,
                     client_key: Optional[str] = None) -> dict:
        recipe = self.store.get_recipe(int(recipe_id))
        if recipe is None:
            raise Missing(f"No recipe with id {recipe_id}")
        adjustments = [
            {"food_id": int(a["food_id"]), "grams": float(a["grams"]),
             **({"note": a["note"]} if a.get("note") else {})}
            for a in (adjustments or [])
        ]
        ingredients = batch_ingredients(
            [(i["food_id"], i["grams"]) for i in recipe["ingredients"]],
            float(scale), adjustments,
        )
        foods = self.ensure_foods([f for f, _ in ingredients])
        in_batch = {f for f, _ in ingredients}
        codes = {fid: code for fid, code in effective_codes(
            [(i["food_id"], i.get("retention_code")) for i in recipe["ingredients"]],
            cooking).items() if fid in in_batch}
        table = self._retention_table(codes.values())
        raw = {fid: f["nutrients"] for fid, f in foods.items()}
        per_portion = portion_totals(ingredients, cooked_foods(raw, codes, table), float(portions))
        raw_portion = portion_totals(ingredients, raw, float(portions))
        day = parse_day(cooked_on)
        batch_id = self.store.add_batch(int(recipe_id), day, float(scale), float(portions),
                                        adjustments, notes, retention=codes, client_key=client_key)
        return {
            "batch_id": batch_id,
            "recipe": recipe["name"],
            "cooked_on": day.isoformat(),
            "scale": float(scale),
            "portions": float(portions),
            "adjustments": adjustments,
            "cooking": self._cooking_summary(codes, foods, table),
            "lost_to_cooking": self._losses(raw_portion, per_portion),
            "grams_per_portion": round(per_portion.grams, 1),
            "per_portion": self._summary(per_portion),
        }

    def batch_portion(self, batch: dict) -> Totals:
        recipe = self.store.get_recipe(int(batch["recipe_id"]))
        if recipe is None:
            raise Missing(f"Recipe {batch['recipe_id']} is gone")
        ingredients = batch_ingredients(
            [(i["food_id"], i["grams"]) for i in recipe["ingredients"]],
            float(batch["scale"]), batch.get("adjustments") or [],
        )
        foods = self._foods([f for f, _ in ingredients])
        codes = {int(k): v for k, v in (batch.get("retention") or {}).items() if v}
        table = self.store.get_retention(sorted(set(codes.values()))) if codes else {}
        raw = {fid: f["nutrients"] for fid, f in foods.items()}
        return portion_totals(ingredients, cooked_foods(raw, codes, table),
                              float(batch["portions"]))

    def list_batches(self, include_finished: bool = False) -> list[dict]:
        out = []
        for b in self.store.list_batches(include_finished=include_finished):
            out.append({
                "batch_id": b["id"],
                "recipe": b["recipe_name"],
                "cooked_on": _iso(b["cooked_on"]),
                "portions": b["portions"],
                "portions_left": round(b["portions"] - b["portions_logged"], 2),
                "finished": b["finished"],
                "frozen": round(home.in_freezer(b), 2),
                "room_temp": round(home.at_room_temp(b), 2),
            })
        return out

    def freeze_batch(self, batch_id: int, portions: float) -> dict:
        """How many of a batch's portions are in the freezer now; 0 for none."""
        batch = next((b for b in self.store.list_batches() if int(b["id"]) == int(batch_id)), None)
        if batch is None:
            raise Missing(f"No leftovers with id {batch_id}")
        left = round(batch["portions"] - batch["portions_logged"], 2)
        if not 0 <= float(portions) <= left:
            raise Wrong(f"there are {left:g} portions left, so frozen should be from 0 to {left:g}")
        self.store.set_batch_frozen(int(batch_id), float(portions))
        return {"batch_id": int(batch_id), "frozen": float(portions), "portions_left": left}

    def batch_left(self, batch_id: int, fridge: float, frozen: float, room_temp: float) -> dict:
        """How many of a batch's portions are left in each place now. None
        anywhere takes it off the leftovers. What was logged stays as it is."""
        if not any(int(b["id"]) == int(batch_id) for b in self.store.list_batches()):
            raise Missing(f"No leftovers with id {batch_id}")
        places = [round(float(n), 2) for n in (fridge, frozen, room_temp)]
        left = round(sum(places), 2)
        if min(places) < 0 or left > 50:
            raise Wrong("the portions left should be from 0 to 50")
        self.store.set_batch_left(int(batch_id), left, places[1], places[2])
        return {"batch_id": int(batch_id), "portions_left": left, "fridge": places[0], "frozen": places[1],
                "room_temp": places[2], "finished": left <= 0}

    def finish_batch(self, batch_id: int, finished: bool = True) -> dict:
        if self.store.get_batch(int(batch_id)) is None:
            raise Missing(f"No batch with id {batch_id}")
        self.store.set_batch_finished(int(batch_id), finished)
        return {"batch_id": int(batch_id), "finished": finished}

    # intake -------------------------------------------------------------
    def log_intake(self, eaten_on: Optional[str] = None, meal: Optional[str] = None,
                   batch_id: Optional[int] = None, portions: Optional[float] = None,
                   food_id: Optional[int] = None, grams: Optional[float] = None,
                   servings: Optional[float] = None, note: Optional[str] = None,
                   retention_code: Optional[str] = None, confirmed: bool = False,
                   client_key: Optional[str] = None, plan_id: Optional[int] = None) -> dict:
        """An amount that looks wrong isn't saved: the answer is then
        {"logged": False, "question"}, and confirmed=True saves it as it is."""
        day = parse_day(eaten_on)
        if (batch_id is None) == (food_id is None):
            raise Wrong("give either batch_id (with portions) or food_id (with grams or servings)")
        if batch_id is not None:
            if not portions or float(portions) <= 0:
                raise Wrong("portions must be greater than 0")
            batch = self.store.get_batch(int(batch_id))
            if batch is None:
                raise Missing(f"No batch with id {batch_id}")
            totals = self.batch_portion(batch).scaled(float(portions))
            question = None if confirmed else self._odd(
                ("recipe", int(batch["recipe_id"])), batch["recipe_name"], "portions", float(portions), totals,
                batch["portions"] - batch["portions_logged"])
            if question:
                return {"logged": False, "question": question}
            entry_id = self.store.add_intake(day, meal, int(batch_id), None, float(portions),
                                             None, note, client_key=client_key)
            what = {"batch_id": int(batch_id), "recipe": batch["recipe_name"],
                    "portions": float(portions),
                    "portions_left": round(batch["portions"] - batch["portions_logged"]
                                           - float(portions), 2)}
        else:
            food = self.ensure_foods([int(food_id)])[int(food_id)]  # type: ignore[arg-type]
            if grams is None and servings is not None:
                if not food["portions"]:
                    raise Wrong("this food has no serving size; give grams")
                grams = float(servings) * float(food["portions"][0]["grams"])
            if not grams or float(grams) <= 0:
                raise Wrong("grams must be greater than 0")
            table = self._retention_table([retention_code])
            code = retention_code or None
            nutrients = cooked_foods({int(food["id"]): food["nutrients"]},
                                     {int(food["id"]): code} if code else {}, table)[int(food["id"])]
            totals = food_totals(nutrients, float(grams))
            question = None if confirmed else self._odd(
                ("food", int(food["id"])), food["description"], "g", float(grams), totals)
            if question:
                return {"logged": False, "question": question}
            entry_id = self.store.add_intake(day, meal, None, int(food["id"]), None,
                                             float(grams), note, retention_code=code, client_key=client_key)
            what = {"food_id": food["id"], "food": food["description"],
                    "grams": round(float(grams), 1)}
            if code:
                what["cooking"] = table[code]["description"]
        influx = self.sync_days([day])
        if plan_id is not None:
            self.mark_planned(plan_id, day=day.isoformat(), entries=[entry_id])
        return {"logged": True, "entry_id": entry_id, "eaten_on": day.isoformat(), "meal": meal, **what,
                "this_entry": self._summary(totals), "influx_written": influx}

    def _helpings(self) -> list[dict]:
        """Everything logged lately, oldest first, with what it takes to log
        it again."""
        end = today()
        rows = self.store.intake_between(end - timedelta(days=RECENT_DAYS), end)
        _, entries = self._day_totals(end - timedelta(days=RECENT_DAYS), end)
        amounts = {e["entry_id"]: e["amounts"] for day in entries.values() for e in day}
        foods = self._foods(sorted({int(r["food_id"]) for r in rows if r.get("food_id") is not None}))
        batches: dict[int, dict] = {}
        open_now: dict[int, dict] = {}
        for b in self.store.list_batches():  # newest first
            open_now.setdefault(int(b["recipe_id"]), b)
        out = []
        for r in rows:
            got = amounts.get(r["id"], {})
            more = {"day": _iso(r["eaten_on"]), "meal": r.get("meal"), "kcal": got.get("energy_kcal", 0.0),
                    "protein_g": got.get("protein_g", 0.0)}
            if r.get("batch_id") is not None:
                bid = int(r["batch_id"])
                if bid not in batches:
                    batches[bid] = self.store.get_batch(bid)
                rid, portions = int(batches[bid]["recipe_id"]), float(r["portions"])
                now = open_now.get(rid)
                enough = now is not None and now["portions"] - now["portions_logged"] >= portions - 0.01
                out.append({**more, "ref": ("recipe", rid), "name": batches[bid]["recipe_name"], "amount": portions,
                            "item": {"batch_id": now["id"], "portions": portions} if now and enough else None})
            else:
                fid, grams = int(r["food_id"]), float(r["grams"])
                food = foods.get(fid)
                item: dict = {"food_id": fid, "grams": grams}
                if r.get("retention_code"):
                    item["retention_code"] = r["retention_code"]
                if food and food["portions"]:
                    item["serving"] = food["portions"][0]
                out.append({**more, "ref": ("food", fid), "name": food["description"] if food else "?",
                            "amount": grams, "item": item if food else None})
        return out

    def _odd(self, ref: tuple, name: str, unit: str, amount: float, totals: Totals,
             left: Optional[float] = None) -> Optional[str]:
        lately = self._helpings()
        return odd_amount(name, unit, amount, totals.amounts.get("energy_kcal", 0.0),
                          [h["amount"] for h in lately if h["ref"] == ref],
                          max((h["kcal"] for h in lately), default=0.0), left)

    def recent(self) -> dict:
        return recent(self._helpings())

    def log_items(self, key: str, items: list[dict], eaten_on: Optional[str] = None,
                  meal: Optional[str] = None, confirmed: bool = False, plan_id: Optional[int] = None) -> dict:
        """Log one or more foods as the phone sends them. key is the phone's
        own id for this tap: the same key again changes nothing. plan_id is
        the planned meal that this is."""
        day = parse_day(eaten_on)
        if day > today():
            raise Wrong("that day hasn't happened yet")
        meal = meal or meal_for_hour(datetime.now(ZoneInfo(self.tz)).hour)
        done = [self.store.intake_by_key(f"{key}:{i}") for i in range(len(items))]
        fields = ("batch_id", "portions", "food_id", "grams", "retention_code")
        want = [{k: i.get(k) for k in fields if i.get(k) is not None} for i in items]
        if not confirmed and not any(done):
            # Ask about all of them before saving any.
            asked = [q for q in (self._question(**w) for w in want) if q]
            if asked:
                return {"logged": False, "question": " ".join(asked)}
        ids = [had if had is not None else
               self.log_intake(day.isoformat(), meal, confirmed=True, client_key=f"{key}:{n}", **w)["entry_id"]
               for n, (had, w) in enumerate(zip(done, want))]
        pantry: dict[str, list] = {"took": [], "ask": []}
        for entry, had, w, i in zip(ids, done, want, items):
            if had is None and w.get("food_id") is not None:
                if i.get("pantry_id") is not None:
                    self._remember_food(int(i["pantry_id"]), int(w["food_id"]))
                for k, v in self._take_food(entry, w["food_id"], w["grams"], bool(w.get("retention_code")), i.get("pantry_id")).items():
                    pantry[k] += v
        if plan_id is not None:
            self.mark_planned(plan_id, day=day.isoformat(), entries=ids)
        return {"logged": True, "entry_ids": ids, "eaten_on": day.isoformat(), "meal": meal, "pantry": pantry}

    def _remember_food(self, pantry_id: int, food_id: int) -> None:
        """Which nutrition entry they use for something in their pantry."""
        try:
            name = next((p["food"] for p in self.pantry()["items"] if p["entry_id"] == pantry_id), None)
        except (TandoorError, RuntimeError):
            return
        known = self.store.food_settings().get("pantry_foods") or {}
        if name and known.get(home.food_key(name)) != food_id:
            self.store.set_food_setting("pantry_foods", {**known, home.food_key(name): food_id})

    def _question(self, batch_id: Optional[int] = None, portions: Optional[float] = None,
                  food_id: Optional[int] = None, grams: Optional[float] = None,
                  retention_code: Optional[str] = None) -> Optional[str]:
        if batch_id is not None and portions:
            batch = self.store.get_batch(int(batch_id))
            if batch is None:
                raise Missing(f"No batch with id {batch_id}")
            return self._odd(("recipe", int(batch["recipe_id"])), batch["recipe_name"], "portions", float(portions),
                             self.batch_portion(batch).scaled(float(portions)),
                             batch["portions"] - batch["portions_logged"])
        if food_id is not None and grams:
            food = self.ensure_foods([int(food_id)])[int(food_id)]
            return self._odd(("food", int(food_id)), food["description"], "g", float(grams),
                             food_totals(food["nutrients"], float(grams)))
        raise Wrong("each food needs an amount")

    # days ---------------------------------------------------------------
    def mark_day(self, day: str, finished: Optional[bool]) -> dict:
        d = parse_day(day)
        if d > today():
            raise Wrong("that day hasn't happened yet")
        self.store.mark_day(d, finished)
        return {"date": d.isoformat(), "finished": finished, "counts": self._counted(d, d).get(d, False),
                "influx_written": self.sync_days([d])}

    def _counted(self, start: date, end: date) -> dict[date, bool]:
        """Whether each day with food logged counts toward averages."""
        meals: dict[date, list] = {}
        for r in self.store.intake_between(start, end):
            meals.setdefault(_as_date(r["eaten_on"]), []).append(r.get("meal"))
        marks = self.store.day_marks(start, end)
        return {d: day_counts(m, marks.get(d)) for d, m in meals.items()}

    # weight goal --------------------------------------------------------
    def _weights(self) -> tuple[list[dict], bool]:
        """Every weigh-in of the last year, typed and from the scale, and
        whether the scale's could be read. They are kept 10 minutes."""
        since = today() - timedelta(days=365)
        rows = [{"id": r["id"], "day": _as_date(r["day"]), "lb": float(r["weight_lb"])}
                for r in self.store.weigh_ins(since)]
        if self.scale is not None:
            if self._scale_cache is None or time.monotonic() > self._scale_cache[0]:
                try:
                    self._scale_cache, self._scale_ok = (time.monotonic() + READINGS_S, self.scale(since)), True
                except Exception as e:  # noqa: BLE001 - the typed weights still work
                    log.warning("scale weights unavailable: %s", type(e).__name__)
                    # Asked again in a minute, not on every request.
                    old = self._scale_cache[1] if self._scale_cache else []
                    self._scale_cache, self._scale_ok = (time.monotonic() + 60, old), False
            rows += [{"id": None, "day": r["day"], "lb": r["weight_lb"]}
                     for r in (self._scale_cache[1] if self._scale_cache else [])]
        return sorted(rows, key=lambda r: r["day"]), self._scale_ok

    def _watch(self) -> dict:
        """What the watch says they burn. Kept 10 minutes, or 1 after a failure."""
        if self.burned is not None and time.monotonic() > self._burn_cache[0]:
            try:
                self._burn_cache = (time.monotonic() + READINGS_S, self.burned(today() - timedelta(days=goals.WATCH_DAYS + 1)))
            except Exception as e:  # noqa: BLE001 - the equation still works
                log.warning("watch calories unavailable: %s", type(e).__name__)
                self._burn_cache = (time.monotonic() + 60, self._burn_cache[1])
        return goals.watch(self._burn_cache[1], today())

    def get_goal(self) -> dict:
        goal, d, worn, his = self.store.weight_goal(), today(), self._watch(), self.food_settings()
        rows, scale_ok = self._weights()
        days = goals.daily([(r["day"], r["lb"]) for r in rows])
        plan = None
        if goal is not None:
            start = d - timedelta(days=goals.WINDOW)
            totals, _ = self._day_totals(start, d)
            counted = self._counted(start, d)
            plan = goals.plan(goal, days, {k: t.amounts.get("energy_kcal", 0.0) for k, t in totals.items()
                                           if counted.get(k)}, d, his["resting_kcal"], worn)
            if plan.get("protein_g") is not None:
                plan["protein_g"] = max(plan["protein_g"], self._reference().targets.get("protein_g", 0.0))
        return {
            "goal": goal, "plan": plan, "height_in": his["height_in"] or self._height(),
            "sex": his["sex"], "birth_year": his["birth_year"],
            "units": his["units"], "weight_note": his["weight_note"], "body": body(self._scale_cache[1], his["units"]) if self._scale_cache else None,
            "watch": worn, "scale_read": scale_ok, "rates": goals.RATES,
            "days": [{"date": k.isoformat(), "lb": round(v, 1)} for k, v in days],
            "typed": [{"id": r["id"], "date": r["day"].isoformat(), "lb": r["lb"]}
                      for r in reversed(rows) if r["id"] is not None][:10],
        }

    def _height(self) -> Optional[float]:
        """What the scale was told: its BMI and weight give the height."""
        for r in reversed(self._scale_cache[1] if self._scale_cache else []):
            if r.get("bmi"):
                return round((r["weight_lb"] * goals.KG / r["bmi"]) ** 0.5 / 0.0254)
        return None

    def set_goal(self, goal: Optional[dict]) -> dict:
        if goal is not None:
            if goal["sex"] == "female" and home.settings(self.store)["status"]:
                raise Wrong(self.NO_GOAL)
            days = goals.daily([(r["day"], r["lb"]) for r in self._weights()[0]])
            goals.check(goal, goals.current(days, today()), today(), days[-1][1] if days else None, self._say_weight)
        # Kept as their details too, so they're still known without a goal.
        about = goal or self.store.weight_goal()
        if about:
            home.set_settings(self.store, {k: about[k] for k in self.ABOUT})
        self.store.set_weight_goal(goal)
        return self.get_goal()

    def log_weight(self, weight_lb: float, day: Optional[str] = None, confirmed: bool = False,
                   client_key: Optional[str] = None) -> dict:
        d = parse_day(day)
        if d > today():
            raise Wrong("that day hasn't happened yet")
        if not 60 <= weight_lb <= 700:
            raise Wrong(f"Weight should be from {self._say_weight(60)} to {self._say_weight(700)}.")
        others = self._weights()[0]
        if others and not confirmed:
            last = min(others, key=lambda r: abs((r["day"] - d).days))
            # Months apart, more of a difference is believable.
            if abs(weight_lb - last["lb"]) > (0.08 if abs((last["day"] - d).days) <= 60 else 0.2) * last["lb"]:
                return {"saved": False, "question": f"{self._say_weight(weight_lb)}? You were {self._say_weight(last['lb'])} on "
                                                    f"{last['day']:%b} {last['day'].day}."}
        entry = self.store.add_weigh_in(d, float(weight_lb), client_key)
        self._share_weights()
        return {"saved": True, "id": entry, "date": d.isoformat(), "weight_lb": weight_lb}

    def _share_weights(self) -> None:
        """Typed weights, beside the watch data. Saving one never fails over this: the next one, or a restart, catches up."""
        if self.weights_write is None:
            return
        since = today() - timedelta(days=730)
        try:
            self.weights_write(dict(goals.daily([(_as_date(r["day"]), float(r["weight_lb"])) for r in self.store.weigh_ins(since)])), since)
        except Exception as e:  # noqa: BLE001
            log.warning("typed weights not shared with the analyses: %s", type(e).__name__)

    def undo_weight(self, entry_id: int) -> dict:
        if not self.store.delete_weigh_in(int(entry_id)):
            raise Missing(f"No weight with id {entry_id}")
        self._share_weights()
        return {"removed": int(entry_id)}

    # barcodes -----------------------------------------------------------
    def barcode(self, code: str) -> dict:
        code = normalize_barcode(code)
        known = self.store.barcode_food(code)
        if known is not None:
            kept = self.store.listing(code, LISTING_DAYS)
            if not kept or not kept["fresh"]:  # recipes change
                self._keep_listing(code, *look_up(code, {}, self.fdc.by_barcode)[1:])
            return self._label(known, code)
        diet = self.food_settings()["diet"]
        draft, answered, listing = look_up(code, diet, self.fdc.by_barcode)
        self._keep_listing(code, answered, listing)
        more = {"label": ask_label(diet), "listing": self._listed(code, (draft or {}).get("name") or "")}
        if draft:
            return {"code": code, "status": "found", "draft": draft, **more,
                    "fields": label_fields(draft["nutrients_per_serving"])}
        return {"code": code, "status": "not_found" if answered else "unavailable", **more, "fields": label_fields({})}

    def package(self, code: str) -> dict:
        """How much one package holds, by its label: {"package": {"amount": 52, "unit": "fl oz"}}, or None. Kroger
        is asked first, then USDA and Open Food Facts."""
        code = normalize_barcode(code)
        if code in self._packages:
            return {"code": code, "package": self._packages[code]}
        def kroger() -> str:
            if not self.kroger or not self.kroger.ready:
                return ""
            got = self.kroger.numbered([code[:-1].zfill(13)])  # its number is the barcode without the check digit
            return ((got[0].get("items") or [{}])[0].get("size") or "") if got else ""
        size = None
        for ask in (kroger, lambda: (self.fdc.by_barcode(code) or {}).get("packageWeight") or "", lambda: (ask_off(code) or {}).get("quantity") or ""):
            try:
                size = home.package_size(ask())
            except Exception as e:  # noqa: BLE001 - one source being down leaves the others
                log.warning("a package's size wasn't read: %s", type(e).__name__)
            if size:
                self._packages[code] = size
                break
        return {"code": code, "package": size}

    def _keep_listing(self, code: str, answered: bool, listing: Optional[dict]) -> None:
        """An empty answer never replaces a list, and only counts when everyone answered."""
        kept = self.store.listing(code, LISTING_DAYS)
        if listing and (listing["ingredients"] or not (kept and kept["ingredients"])):
            self.store.save_listing(code, listing["ingredients"], listing["allergens"], listing["source"])
        elif answered and not (kept and kept["ingredients"]):
            self.store.save_listing(code, "", [], "")

    def _listed(self, code: str, name: str = "") -> dict:
        """What the package's listing says is in it, against the diet as it is today."""
        kept = self.store.listing(code, LISTING_DAYS) or {"ingredients": "", "allergens": [], "source": ""}
        his = self.food_settings()
        diet = his["diet"]
        said, words = never_in(kept["ingredients"], name, his["never_eat"], never_match)
        found = breaks(kept["ingredients"], kept["allergens"], diet)
        return {"ingredients": kept["ingredients"], "source": kept["source"], "words": sorted({*every_word(kept["ingredients"], found), *words}),
                "warnings": warnings(kept["ingredients"], kept["allergens"], diet) + said}

    def save_barcode(self, code: str, name: str, serving_description: str, serving_grams: float,
                     nutrients_per_serving: dict[str, float]) -> dict:
        """Save what they checked against the package. Saving again makes a new
        food, so what they already logged keeps the numbers it had."""
        code = normalize_barcode(code)
        food = self.add_custom_food(name, serving_description, serving_grams, nutrients_per_serving)
        self.store.set_barcode(code, food["food_id"])
        return self._label(food["food_id"], code)

    def _label(self, food_id: int, code: Optional[str] = None) -> dict:
        """A saved food, with what its label says. An estimate isn't on the label, so its line is empty."""
        food = self._serving(food_id)
        kept, grams = self.store.get_foods([food_id])[food_id]["nutrients"], food["serving"]["grams"]
        more = {"label": ask_label(self.food_settings()["diet"]), "listing": self._listed(code, food.get("name") or food.get("description") or "")} if code else {}
        return {"code": code, "status": "saved", "food": food, **more,
                "fields": label_fields({k: float(f"{v * grams / 100:.4g}") for k, v in kept.items()})}

    def _own_food(self, food_id: int) -> int:
        food = self.store.get_foods([int(food_id)]).get(int(food_id))
        if food is None:
            raise Missing(f"No food with id {food_id}")
        if int(food_id) > 0:
            raise Wrong("this food's numbers are USDA's, so they can't be changed")
        return int(food_id)

    def food_label(self, food_id: int) -> dict:
        return self._label(self._own_food(food_id))

    def correct_food(self, food_id: int, name: str, serving_description: str, serving_grams: float,
                     nutrients_per_serving: dict[str, float]) -> dict:
        """Put right a food they added. Unlike a new one, this also corrects
        the meals, recipes and plans it's in."""
        fid, name = self._own_food(food_id), (name or "").strip()
        if not name:
            raise Wrong("name is empty")
        self.store.change_custom_food(fid, name, per_100g_from_serving(nutrients_per_serving, float(serving_grams)),
                                      [{"description": serving_description or "1 serving", "grams": float(serving_grams)}])
        self._alike.pop(fid, None)
        d = today()
        self.sync_days(self.store.days_with_food(fid, d - timedelta(days=365)) or [d])
        return self._label(fid)

    def _serving(self, food_id: int) -> dict:
        food = self._foods([food_id])[food_id]
        serving = food["portions"][0] if food["portions"] else {"description": "100 g", "grams": 100.0}
        per = {k: float(f"{v * serving['grams'] / 100:.4g}") for k, v in food["nutrients"].items()}
        return {"food_id": food_id, "name": food["description"], "serving": serving, "per_serving": per,
                "liquid": is_liquid(food["description"], serving["description"])}

    def change_intake(self, entry_id: int, amount: float, confirmed: bool = False) -> dict:
        """Correct how much was eaten: portions of something cooked, or grams of
        a food. The entry stays the same one, so a planned meal it was logged
        for still counts as eaten, and leftovers go up or down with it."""
        row, amount = self.store.get_intake(int(entry_id)), float(amount)
        if row is None:
            raise Missing(f"No active log entry with id {entry_id}")
        if not 0 < amount <= 20000 or (row["batch_id"] is not None and amount > 100):
            raise Wrong("that amount can't be right")
        if not confirmed:
            if row["batch_id"] is not None:
                batch = self.store.get_batch(int(row["batch_id"]))
                # What this entry took is there to eat again.
                left = batch["portions"] - batch["portions_logged"] + float(row["portions"])
                asked = self._odd(("recipe", int(batch["recipe_id"])), batch["recipe_name"], "portions", amount,
                                  self.batch_portion(batch).scaled(amount), left)
            else:
                asked = self._question(food_id=int(row["food_id"]), grams=amount)
            if asked:
                return {"changed": False, "question": asked}
        if self.store.change_intake(int(entry_id), amount) is None:
            raise Missing(f"No active log entry with id {entry_id}")
        took = (self._taken_out().get(f"i{int(entry_id)}") or {}).get("took")
        if took and row["food_id"] is not None and self.put_back(f"i{int(entry_id)}"):
            self._take_food(entry_id, row["food_id"], amount, bool(row.get("retention_code")), took[0][0])
        day = _as_date(row["eaten_on"])
        return {"changed": True, "entry_id": int(entry_id), "eaten_on": day.isoformat(),
                "influx_written": self.sync_days([day])}

    def undo_intake(self, entry_id: int) -> dict:
        row = self.store.delete_intake(int(entry_id))
        if row is None:
            raise Missing(f"No active log entry with id {entry_id}")
        self.put_back(f"i{int(entry_id)}")
        day = _as_date(row["eaten_on"])
        influx = self.sync_days([day])
        return {"entry_id": int(entry_id), "eaten_on": day.isoformat(), "undone": True,
                "influx_written": influx}

    def _day_totals(self, start: date, end: date) -> tuple[dict[date, Totals], dict[date, list]]:
        rows = self.store.intake_between(start, end)
        batch_cache: dict[int, tuple[dict, Totals]] = {}
        food_ids = [r["food_id"] for r in rows if r.get("food_id") is not None]
        foods = self._foods(food_ids) if food_ids else {}
        codes = sorted({r["retention_code"] for r in rows if r.get("retention_code")})
        table = self.store.get_retention(codes) if codes else {}
        totals: dict[date, Totals] = {}
        entries: dict[date, list] = {}
        for r in rows:
            day = _as_date(r["eaten_on"])
            if r.get("batch_id") is not None:
                bid = int(r["batch_id"])
                if bid not in batch_cache:
                    batch = self.store.get_batch(bid)
                    batch_cache[bid] = (batch, self.batch_portion(batch))
                batch, per_portion = batch_cache[bid]
                t = per_portion.scaled(float(r["portions"]))
                label = f"{r['portions']:g} portion(s) of {batch['recipe_name']} (batch {bid})"
                drink = False
            else:
                fid = int(r["food_id"])
                food = foods.get(fid, {"nutrients": {}, "description": "?"})
                code = r.get("retention_code")
                nutrients = cooked_foods({fid: food["nutrients"]}, {fid: code} if code else {},
                                         table)[fid]
                t = food_totals(nutrients, float(r["grams"]))
                label = f"{float(r['grams']):g} g {food['description']}"
                drink = is_liquid(food["description"], " ".join(p.get("description") or "" for p in food.get("portions") or []))
            totals.setdefault(day, Totals()).add(t)
            entries.setdefault(day, []).append({
                "entry_id": r["id"], "meal": r.get("meal"), "what": label,
                "kcal": round(t.amounts.get("energy_kcal", 0.0)),
                "amounts": {k: round(v, 3) for k, v in t.amounts.items()}, "liquid": drink,
            })
        return totals, entries

    # voice ----------------------------------------------------------------
    def voice_log(self, recipe: str, portions: float = 1.0,
                  fraction: Optional[float] = None, of: Optional[str] = None) -> dict:
        """Log portions of the open batch whose recipe best matches a spoken
        name. With fraction (0-1] and of="batch" or "left", the portions are
        that share of the whole batch or of what is left of it. Always
        returns a reply to speak, never raises for a miss."""
        try:
            portions = float(portions)
            fraction = float(fraction) if fraction else None
        except (TypeError, ValueError):
            portions, fraction = 0, None
        if fraction is not None:
            if not 0 < fraction <= 1 or of not in ("batch", "left"):
                return {"ok": False, "speech": "I didn't catch how much of the batch."}
        elif portions <= 0 or portions > 20:
            return {"ok": False, "speech": "I didn't catch how many portions."}
        batches = self.list_batches()
        batch, ties = pick_batch(recipe or "", batches)
        if ties:
            return {"ok": False, "speech": "I have open batches of " + " and ".join(ties)
                    + ". Say the full name of the one you ate."}
        if batch is None:
            names = sorted({b["recipe"] for b in batches})
            if not names:
                return {"ok": False, "speech": "There are no open batches to log from."}
            return {"ok": False, "speech": f"I couldn't match {recipe}. Open batches are "
                    + ", ".join(names) + "."}
        if fraction is not None:
            base = batch["portions"] if of == "batch" else batch["portions_left"]
            portions = round(float(base) * fraction, 2)
            if portions <= 0:
                return {"ok": False, "speech": f"There's none of {batch['recipe']} left."}
        hour = datetime.now(ZoneInfo(self.tz)).hour
        result = self.log_intake(meal=meal_for_hour(hour), batch_id=batch["batch_id"],
                                 portions=portions, note="voice")
        if not result["logged"]:
            return {"ok": False, "speech": f"I didn't log that. {result['question']} "
                    "If that's right, log it in the app."}
        batch_row = self.store.get_batch(int(batch["batch_id"]))
        kcal = self.batch_portion(batch_row).scaled(portions).amounts.get("energy_kcal", 0.0)
        speech = logged_speech({"portions": portions, "recipe": result["recipe"],
                                "kcal": kcal, "portions_left": result["portions_left"],
                                "fraction": fraction, "of": of})
        return {"ok": True, "speech": speech, "entry": result}

    def voice_undo(self) -> dict:
        row = self.store.last_active_intake(since_hours=24)
        if row is None:
            return {"ok": False, "speech": "There's nothing logged in the last day to remove."}
        self.undo_intake(int(row["id"]))
        if row.get("batch_id") is not None:
            what = f"{portions_phrase(row['portions'])} of {row.get('recipe_name') or 'a batch'}"
            batch = self.store.get_batch(int(row["batch_id"]))
            tail = ""
            if batch is not None:
                tail = " " + left_phrase(batch["portions"] - batch["portions_logged"]).capitalize() + "."
        else:
            what = f"{float(row['grams']):g} grams of {row.get('food_description') or 'a food'}"
            tail = ""
        day = _as_date(row["eaten_on"])
        if day != today():
            what += f" from {day.strftime('%B')} {day.day}"
        return {"ok": True, "speech": f"Removed {what}.{tail}", "entry_id": int(row["id"])}

    def voice_today(self) -> dict:
        d = today()
        totals, entries = self._day_totals(d, d)
        t = totals.get(d, Totals())
        n = len(entries.get(d, []))
        return {"ok": True, "speech": today_speech(n, t.amounts.get("energy_kcal", 0.0),
                                                   t.amounts.get("protein_g", 0.0))}

    def get_day(self, day: Optional[str] = None, by_food: bool = False) -> dict:
        """by_food adds each entry's own nutrient amounts, so an app can show
        where a nutrient came from. Off by default: it is long, and Claude's
        get_day tool doesn't need it."""
        d = parse_day(day)
        totals, entries = self._day_totals(d, d)
        if not by_food:
            for e in entries.get(d, []):
                del e["amounts"], e["liquid"]
        out_of = self._taken_out()
        batch_of = {int(r["id"]): r.get("batch_id") for r in self.store.intake_between(d, d)} if out_of else {}
        for e in entries.get(d, []):
            if f"i{e['entry_id']}" in out_of or f"b{batch_of.get(int(e['entry_id']))}" in out_of:
                e["pantry_taken"] = True  # it came out of the pantry by itself
        taken = self._taken(d, d).get(d, [])
        t, ref = totals.get(d, Totals()), self._reference()
        return {
            "date": d.isoformat(),
            "profile": ref.name,
            "entries": entries.get(d, []),
            "supplements": taken,
            "nutrients": self._assessed(ref, t, judge_low=False, own=self._own_targets(), pills_=pills.total(taken)),
            "finished": self.store.day_marks(d, d).get(d),
            "counts": self._counted(d, d).get(d, False),
            "note": "Single days swing a lot; use get_period for 'low' flags.",
            # For the apps only. Not for a day they have finished.
            **({"planned": self._planned_today(entries.get(d, []))}
               if by_food and d == today() and self.store.day_marks(d, d).get(d) is not True else {}),
        }

    def get_period(self, start: Optional[str] = None, end: Optional[str] = None) -> dict:
        end_d = parse_day(end)
        start_d = parse_day(start) if start else end_d - timedelta(days=6)
        if start_d > end_d:
            raise Wrong("start is after end")
        if (end_d - start_d).days >= MAX_PERIOD_DAYS:
            raise Wrong(f"period is longer than {MAX_PERIOD_DAYS} days")
        totals, entries = self._day_totals(start_d, end_d)
        counted = self._counted(start_d, end_d)
        logged = sorted(d for d in totals if counted.get(d))
        avg = Totals()
        for d in logged:
            avg.add(totals[d], 1.0 / len(logged))
        taken = self._taken(start_d, end_d)
        extra = {k: v / len(logged) for k, v in pills.total(t for d in logged for t in taken.get(d, [])).items()}
        ref = self._reference()
        return {
            "start": start_d.isoformat(),
            "end": end_d.isoformat(),
            "profile": ref.name,
            "days_logged": len(logged),
            "days_in_period": (end_d - start_d).days + 1,
            "daily_average": self._assessed(ref, avg, judge_low=bool(logged), own=self._own_targets(), pills_=extra),
            "per_day_kcal": {d.isoformat(): round(totals[d].amounts.get("energy_kcal", 0.0))
                             for d in logged},
            "days_left_out": [d.isoformat() for d in sorted(totals) if not counted.get(d)],
            "note": "Averages cover complete days only: marked finished, or with breakfast, lunch and dinner "
                    "logged. days_left_out have some food logged but look incomplete; if everything they ate "
                    "is there, mark them with finish_day.",
        }

    def nutrient_history(self, days: int = 90) -> dict:
        """Every nutrient on each of the days before today, food and supplements together. A day that
        looks incomplete is in the list, marked, and out of the averages, as in get_period."""
        end = parse_day(None) - timedelta(days=1)
        start = end - timedelta(days=days - 1)
        totals, _ = self._day_totals(start, end)
        counted, taken = self._counted(start, end), self._taken(start, end)
        period = self.get_period(start.isoformat(), end.isoformat())
        out = []
        for d in sorted(totals):
            extra = pills.total(taken.get(d, []))
            out.append({"date": d.isoformat(), "counts": bool(counted.get(d)),
                        "amounts": {k: round(totals[d].amounts.get(k, 0.0) + extra.get(k, 0.0), 3) for k in NUTRIENT_KEYS},
                        "unlisted": [k for k in NUTRIENT_KEYS if totals[d].coverage(k) < 0.8]})
        return {"start": period["start"], "end": period["end"], "days_logged": period["days_logged"],
                "nutrients": period["daily_average"], "days": out}

    # totals -------------------------------------------------------------
    def sync_days(self, days: list[date]) -> bool:
        """Rewrite these days' NutritionDaily points. Only complete days are
        there (see day_counts): a day with nothing or only some of its food
        logged is deleted, so analyses never read it as eating little. A failure is
        logged and reported, never raised: the log entry is already saved."""
        self._cards = {k: (0.0, v[1]) for k, v in self._cards.items()}  # read again, but usable meanwhile
        self.check_quests()
        if self.totals_write is None:
            return False
        from nutrition_totals import build_point

        try:
            points, empty = [], []
            for d in sorted(set(days)):
                totals, entries = self._day_totals(d, d)
                if entries.get(d) and self._counted(d, d).get(d):
                    totals[d].add(Totals(amounts=pills.total(self._taken(d, d).get(d, []))))
                    had = self._stimulants(d, d)[0][d]
                    points.append(build_point(d, totals[d], len(entries[d]), self.tz,
                                              {k: had[k] for k in ("caffeine_mg", "alcohol_g")}))
                else:
                    empty.append(d)
            self.totals_write(points)
            if empty and self.totals_delete is not None:
                self.totals_delete(empty)
            return True
        except Exception as e:  # noqa: BLE001 - reported to the caller, not raised
            log.warning("daily totals not saved beside the watch data: %s", e)
            return False

    def sync_range(self, start: str, end: str) -> dict:
        s, e = parse_day(start), parse_day(end)
        if s > e or (e - s).days >= 366:
            raise Wrong("range must run forward and cover at most a year")
        days = [s + timedelta(days=i) for i in range((e - s).days + 1)]
        return {"days": len(days), "influx_written": self.sync_days(days)}

    # formatting ---------------------------------------------------------
    @staticmethod
    def _summary(t: Totals) -> dict:
        """Compact per-entry view: the amounts only, rounded."""
        return {k: f"{t.amounts[k]:{'.3g' if t.amounts[k] < 999.5 else '.0f'}} {NUTRIENT_UNITS[k]}"
                for k in NUTRIENT_KEYS if k in t.amounts}

    def _own_targets(self) -> dict[str, tuple[float, Optional[float]]]:
        """What they typed in Settings, or else what their weight goal asks for."""
        his = self.food_settings()
        if his["protein_low_g"]:
            return {"protein_g": (his["protein_low_g"], his["protein_high_g"])}
        goal = self.store.weight_goal()
        d, by = today(), goal or his
        height = by["height_in"] or self._height()
        age = goals.age_on(d, by["birth_year"]) if by["birth_year"] else 0
        if not height or (goal is None and (age <= goals.OLDER or his["status"])):
            return {}
        now = goals.current(goals.daily([(r["day"], r["lb"]) for r in self._weights()[0]]), d)
        grams = goals.protein(height, bool(goal and goal["trains"]), age, now)
        return {"protein_g": (grams, None)} if grams and grams > self._reference().targets.get("protein_g", 0.0) else {}

    @staticmethod
    def _assessed(ref: Reference, t: Totals, judge_low: bool, own: dict[str, tuple[float, Optional[float]]],
                  pills_: Optional[dict[str, float]] = None) -> list[dict]:
        """amount is food and supplements together; from_supplements is the part in it."""
        out = []
        for k in NUTRIENT_KEYS:
            extra = (pills_ or {}).get(k, 0.0)
            amount = t.amounts.get(k, 0.0) + extra
            cov = t.coverage(k)
            out.append({
                "key": k,
                "label": NUTRIENT_LABELS[k],
                "amount": round(amount, 2),
                "unit": NUTRIENT_UNITS[k],
                "coverage": round(cov, 2),
                **ref.assess(k, amount, cov, judge_low, own.get(k)),
            })
            if t.guessed.get(k, 0.0) >= 0.05 * amount > 0:
                out[-1]["estimated"] = round(t.guessed[k], 2)
            if extra:
                out[-1]["from_supplements"] = round(extra, 2)
                if pills.over_limit(k, extra, out[-1].get("upper_limit"), out[-1].get("upper_limit_applies_to")):
                    out[-1]["flag"] = "over_upper_limit"
        return out


def _as_date(v: Any) -> date:
    return v if isinstance(v, date) else date.fromisoformat(str(v))


def _iso(v: Any) -> str:
    return v.isoformat() if isinstance(v, date) else str(v)
