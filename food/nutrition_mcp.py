"""MCP tools for Claude, served over Streamable HTTP at /mcp.

Hand-written (not generated from OpenAPI) so each description tells Claude
how to use the tool well. These tools can write: meals and drinks, targets,
the shopping list, the meal plan, the pantry, Tandoor recipes and answers to
notes from the app. Service keys have no tool here on purpose:
only the health app can change them (nutrition_keys.py). Undoing a log entry is a
soft delete; taking a meal off the plan, or an ingredient or step out of a
recipe, is a real one (the edit returns what was there). No tool deletes a
recipe.
"""

from __future__ import annotations

from typing import Callable, Optional

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.utilities.types import Image

from nutrition_fdc import FdcError
from nutrition_service import NutritionService
from recipe_book import BookError
from tandoor_client import TandoorError
from said import words

INSTRUCTIONS = """\
Nutrition log for one person, the user. Food data comes from USDA
FoodData Central (FDC); amounts are per 100 g of the food as bought.
Generic foods are saved locally. Packaged (Branded) products come from
USDA's online API, which is sometimes down; if so, offer add_custom_food
from the package label.

Recipes live in their Tandoor (their recipe box); this service holds
their ingredient grams and nutrients. Before add_recipe, look for the
recipe with tandoor_find_recipes and read it with tandoor_get_recipe; pass
its id as tandoor_id. A recipe they want saved that Tandoor doesn't have
goes in with tandoor_add_from_url (a web page) or tandoor_add_recipe (one
written in chat). Never add to Tandoor a recipe they didn't ask for.
To change a recipe Tandoor already has, use tandoor_edit_recipe rather than
adding a second copy, and change only what they asked for. Pictures:
tandoor_get_picture shows one, tandoor_set_picture puts one on. A photo
attached to the chat can't be sent through these tools: they add that one on
the recipe's edit page in Tandoor.
If Tandoor isn't connected, the same tools use this service's own recipes, meal
plan and pantry. The ids are still called tandoor_id.
Every recipe should carry USDA nutrients: right after adding one,
match its ingredients to USDA foods and save them with add_recipe and its
tandoor_id, which writes all tracked nutrients per serving into Tandoor.
tandoor_find_recipes(missing_nutrients=true) lists the ones still without.

Tandoor also holds their meal plan and their pantry, which their
other services may read too. Meals: list_meal_plan, plan_meals, change_planned_meal,
remove_planned_meal. Pantry: list_pantry, stock_pantry when they buy
something, update_pantry when they use, move or freeze it (amounts are
what's LEFT, never what was used). Look at the list before changing either.
Cooked portions with a batch stay in list_batches, not in the pantry.

They see and change the same plan, pantry, drinks, shopping list and
settings in their health app, so read them fresh before you rely on them.
Foods in get_food_settings()["never_eat"] never go in anything you plan.
Its diet lists what they avoid. "strict": nothing you plan, suggest, shop for
or add may have it, and an ingredient you aren't sure of counts as having it.
"prefer": avoid it where you can, and say so where you can't. Read it fresh,
and never call a food safe. Keys such as "fodmap.garlic" or "histamine.wine"
are single foods from a long list they chose, each with its own level.
With its low_sodium on, plan, shop for and suggest the low-sodium or
no-salt-added version of broth, stock, tamari and canned food (never at the
cost of a strict diet rule), and say when a dish is still salty.

Typical flow:
1. search_foods to find FDC ids (prefer Foundation and SR Legacy foods:
   fullest vitamin and mineral data; raw forms for ingredients).
2. add_recipe once per recipe, ingredient amounts converted to GRAMS
   (get_food lists FDC's portion weights, e.g. 1 cup = 236 g).
3. record_batch each time it's cooked: scale, portions made, swaps.
4. log_intake when they eat: portions from a batch, or grams/servings of a food.
5. finish_day when they say they are done logging a day (or skipped a meal).
6. get_day / get_period to report totals against their reference intakes.
Cooking losses: for an ingredient bought raw and cooked (meat, fish,
vegetables, eggs), give a retention_code from find_cooking_methods in
add_recipe, record_batch(cooking=...) or log_intake. Leave it out for foods
already logged in their cooked form (FDC "cooked" foods), oils, spices and
sauces. Old recipes can get methods with set_recipe_cooking.
Each nutrient has a coverage figure (share of grams eaten from foods that
report it); treat a low amount with low coverage as missing data.
Confirm what you're about to log in your reply, and use undo_intake to fix
a mistake rather than logging a negative amount.
"""

ServiceFactory = Callable[[], NutritionService]

READ = {"readOnlyHint": True, "openWorldHint": False}
WRITE = {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False}


def build_mcp(service: ServiceFactory, auth=None) -> FastMCP:
    mcp = FastMCP("nutrition", instructions=INSTRUCTIONS, auth=auth)

    def call(fn, *args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except (ValueError, LookupError) as e:
            raise ToolError(words(e)) from e
        except FdcError as e:
            raise ToolError(f"FoodData Central: {e.said}") from e
        except TandoorError as e:
            raise ToolError(e.said if isinstance(e, BookError) else f"Tandoor: {e.said}") from e
        except RuntimeError as e:
            raise ToolError(words(e)) from e

    @mcp.tool(annotations={**READ, "openWorldHint": True})
    def search_foods(query: str, data_types: Optional[list[str]] = None, limit: int = 10) -> dict:
        """Find USDA FoodData Central foods by name, plus their own custom
        foods/supplements. Returns food_id values for the other tools.
        data_types narrows FDC: "Foundation", "SR Legacy", "Survey (FNDDS)",
        "Branded". Saved generic foods answer first; for a packaged product
        pass data_types=["Branded"]. A "note" means USDA's API failed and
        only saved foods are listed."""
        return call(service().search_foods, query, data_types, limit)

    @mcp.tool(annotations={**READ, "openWorldHint": True})
    def get_food(food_id: int) -> dict:
        """One food's tracked nutrients per 100 g, which tracked nutrients it
        doesn't report, and its household portion weights in grams (use them
        to convert cups, tablespoons or pieces to grams)."""
        return call(service().get_food, food_id)

    @mcp.tool(annotations=WRITE)
    def add_custom_food(name: str, serving_description: str, serving_grams: float,
                        nutrients_per_serving: dict[str, float]) -> dict:
        """Add a food that isn't in FDC, such as a supplement, from its label.
        nutrients_per_serving uses the tracked keys, e.g. {"vit_d_ug": 25,
        "magnesium_mg": 200}; units are in the key name. For a capsule use
        serving_description "1 capsule" and serving_grams 1; log it later with
        log_intake(food_id, servings=1). Returns the new (negative) food_id."""
        return call(service().add_custom_food, name, serving_description, serving_grams,
                    nutrients_per_serving)

    @mcp.tool(annotations=READ)
    def find_cooking_methods(query: str = "") -> dict:
        """USDA cooking methods with nutrient retention factors, matched on
        every word of query against USDA's terse descriptions, e.g.
        "chicken simmered", "beef braised", "fish baked", "broccoli boiled".
        Returns retention_code values for add_recipe, record_batch and
        log_intake. Try a broader word ("veg", "beef") if nothing matches."""
        return call(service().find_cooking_methods, query)

    @mcp.tool(annotations={**READ, "openWorldHint": True})
    def tandoor_find_recipes(query: str = "", favorites: bool = False,
                             missing_nutrients: bool = False) -> list[dict]:
        """Recipes in their Tandoor whose name contains query (try a key
        word; names are often page titles; keywords aren't searched; empty
        lists all). favorites=true keeps only their favorites, the recipes in
        their Favorites recipe book; use it when planning meals. Each hit
        lists the nutrition recipe ids already made from it;
        missing_nutrients=true keeps only recipes without one, which have no
        USDA nutrients in Tandoor yet."""
        return call(service().tandoor_find, query, favorites, missing_nutrients)

    @mcp.tool(annotations={**READ, "openWorldHint": True})
    def tandoor_get_recipe(tandoor_id: int) -> dict:
        """One Tandoor recipe: servings, ingredients (amount, unit, food,
        note), steps, source URL and times, whether it has a picture, plus
        linked nutrition recipe ids. ingredient_id and step_ids (same order as
        steps) are for tandoor_edit_recipe. Convert its ingredients to FDC foods in grams for add_recipe."""
        return call(service().tandoor_get, tandoor_id)

    @mcp.tool(annotations={**WRITE, "openWorldHint": True})
    def tandoor_add_from_url(url: str, link_recipe_id: Optional[int] = None) -> dict:
        """Add a recipe to Tandoor from a web page, through Tandoor's own
        importer. A page imported before returns the existing recipe
        (created false). link_recipe_id ties a nutrition recipe to it.
        Ingredients go to the steps that name them; unplaced lists those no
        step names, put on the last one (or left on the first when they are
        most of the recipe). Then
        give it USDA nutrients: tandoor_get_recipe, then add_recipe."""
        return call(service().tandoor_import_url, url, link_recipe_id)

    @mcp.tool(annotations={**WRITE, "openWorldHint": True})
    def tandoor_add_recipe(recipe: dict, allow_duplicate: bool = False,
                           link_recipe_id: Optional[int] = None, image_url: Optional[str] = None,
                           copy_picture_from: Optional[int] = None) -> dict:
        """Add a recipe written in chat to Tandoor. recipe: {"name",
        "servings", "description", "source_url", "keywords": [...],
        "working_time_min", "waiting_time_min", "ingredients": [{"amount",
        "unit", "food", "note", "step"} or "salt to taste"], "steps": ["..."]}.
        "step" is the number, from 1, of the step that uses it; give it, since
        without it the step texts are searched for the food's name. Use
        the amounts and swaps they agreed to. A same-name recipe returns the
        existing one unless allow_duplicate (better: a distinct name).
        Tagged "added by claude". link_recipe_id ties a nutrition recipe.
        Its picture can come from image_url or, for their version of a recipe
        Tandoor has, copy_picture_from (that one's id); see
        tandoor_set_picture. Then give it USDA nutrients with add_recipe."""
        return call(service().tandoor_add, recipe, allow_duplicate, link_recipe_id, image_url,
                    copy_picture_from)

    @mcp.tool(annotations={**WRITE, "destructiveHint": True, "openWorldHint": True})
    def tandoor_edit_recipe(tandoor_id: int, name: Optional[str] = None, servings: Optional[int] = None,
                            servings_text: Optional[str] = None, description: Optional[str] = None,
                            source_url: Optional[str] = None, working_time_min: Optional[int] = None,
                            waiting_time_min: Optional[int] = None,
                            add_keywords: Optional[list[str]] = None,
                            remove_keywords: Optional[list[str]] = None,
                            ingredients: Optional[list[dict | str]] = None,
                            steps: Optional[list[dict | str]] = None) -> dict:
        """Change a recipe in Tandoor in place. Read it first with
        tandoor_get_recipe, and send only what they asked to change; the rest
        stays. "" clears a text.
        ingredients lists only the ones that change: {"ingredient_id": 812,
        "food": "tamari", "amount": 2} (fields you leave out stay; amount null
        means to taste), {"ingredient_id": 813, "remove": true}, or a new one
        {"food", "amount", "unit", "note", "after": 812}. "after" is the
        ingredient it follows, 0 for first; without it, it goes last in
        "step_id" or the first step. {"ingredient_id": 812, "step_id": 6} moves
        one to another step, and "position" puts one at that place in its step,
        0 for first. {"header": "Sauce"} is a heading.
        steps works the same: {"step_id": 5, "text": "..."}, {"step_id": 6,
        "remove": true} (its ingredients stay in the recipe), or new
        {"text": "...", "after": 5}.
        Returns the recipe as it is now, and in "was" the old values, to put
        it back. "lost" means Tandoor dropped something: tell them and add it
        again. Do next_step when it's there: the nutrients are out of date.
        Their planned meals count servings, so check list_meal_plan after
        changing those."""
        return call(service().tandoor_edit, tandoor_id, name=name, servings=servings,
                    servings_text=servings_text, description=description, source_url=source_url,
                    working_time_min=working_time_min, waiting_time_min=waiting_time_min,
                    add_keywords=add_keywords, remove_keywords=remove_keywords,
                    ingredients=ingredients, steps=steps)

    @mcp.tool(annotations={**WRITE, "destructiveHint": True, "openWorldHint": True})
    def tandoor_set_picture(tandoor_id: int, image_url: Optional[str] = None,
                            copy_from: Optional[int] = None) -> dict:
        """Put a picture on a Tandoor recipe, replacing any it has. Either
        image_url, the public address of the picture itself (JPEG, PNG, WebP or
        GIF, not the web page it's on), or copy_from, another Tandoor recipe's
        id. If a site refuses, the old picture stays; tell them, and don't look
        for a way round it. Check the result with tandoor_get_picture."""
        return call(service().tandoor_set_picture, tandoor_id, image_url, copy_from)

    @mcp.tool(annotations={**READ, "openWorldHint": True})
    def tandoor_get_picture(tandoor_id: int) -> Image:
        """See a Tandoor recipe's picture."""
        return Image(data=call(service().tandoor_picture, tandoor_id), format="jpeg")

    @mcp.tool(annotations=WRITE)
    def link_tandoor_recipe(recipe_id: int, tandoor_id: Optional[int] = None) -> dict:
        """Tie a saved nutrition recipe to its Tandoor recipe (or untie it
        with no tandoor_id), e.g. for recipes saved before the link existed.
        Linking writes its nutrients to the Tandoor recipe."""
        return call(service().link_tandoor, recipe_id, tandoor_id)

    @mcp.tool(annotations={**WRITE, "idempotentHint": True, "openWorldHint": True})
    def tandoor_sync_nutrients(recipe_id: Optional[int] = None) -> list[dict]:
        """Write nutrients per serving (all tracked ones, after cooking
        losses) onto the Tandoor recipe of one nutrition recipe, or of every
        linked one if recipe_id is left out. add_recipe, link_tandoor_recipe
        and set_recipe_cooking already do this; use it for recipes linked
        before that, or after an error. Only the newest recipe of a Tandoor
        recipe is written (not_written says so). incomplete_data names nutrients that
        some of the ingredients don't report, so those read low."""
        return call(service().tandoor_sync_nutrients, recipe_id)

    @mcp.tool(annotations={**READ, "openWorldHint": True})
    def list_meal_plan(start: Optional[str] = None, days: int = 7) -> dict:
        """The meals planned in Tandoor for `days` days from start (YYYY-MM-DD,
        default today), with each one's plan_id. Entries with the same date and
        meal are the parts of one meal: the app shows them under one heading
        with a combined total. A part is a recipe (tandoor_id), a plain food
        (food_id and grams) or only a title, which counts no nutrients."""
        return call(service().meal_plan, start, days)

    @mcp.tool(annotations={**WRITE, "idempotentHint": True, "openWorldHint": True})
    def plan_meals(meals: list[dict]) -> list[dict]:
        """Put meals on their Tandoor plan, e.g. a whole week in one call.
        meals: [{"date": "YYYY-MM-DD", "meal": "Dinner", "tandoor_id": 14,
        "servings": 1, "note": "..."}, {"date": "YYYY-MM-DD", "meal": "Dinner",
        "food_id": 169963, "grams": 135, "title": "Green beans"}]. Each part of
        a meal is its own entry with the same date and meal. Plan a side, a
        fruit or a drink as a plain food, never as a recipe made for it:
        food_id from search_foods, grams as eaten (the total, so leave servings
        out), and a short title that names the food as their pantry does,
        without the amount. Its nutrients count, and it goes on the shopping
        list when it's missing. retention_code works as in log_intake: only for
        a raw food they cook, with the raw weight. meal is one of Tandoor's meal names
        (an unknown one lists them). Give tandoor_id when Tandoor has the
        recipe, else a "title" (64 characters at most); both means the
        recipe under that title, e.g. "Butter chicken (leftovers)". Safe to
        repeat: a meal already planned that day is updated, not added twice.
        It doesn't take off what else is planned; use change_planned_meal to
        swap a dish."""
        return call(service().plan_meals, meals)

    @mcp.tool(annotations={**WRITE, "idempotentHint": True, "openWorldHint": True})
    def change_planned_meal(plan_id: int, date: Optional[str] = None, meal: Optional[str] = None,
                            tandoor_id: Optional[int] = None, title: Optional[str] = None,
                            servings: Optional[float] = None, note: Optional[str] = None,
                            food_id: Optional[int] = None, grams: Optional[float] = None,
                            retention_code: Optional[str] = None) -> dict:
        """Change one part of a planned meal: move it (date, meal), swap it
        (tandoor_id, or food_id with grams for a plain food, or a title alone
        for something without either), or change its servings or note. For a
        plain food, grams alone changes how much. Only what you give changes,
        and the meal's other parts stay as they are."""
        return call(service().change_planned_meal, plan_id, day=date, meal=meal,
                    tandoor_id=tandoor_id, title=title, servings=servings, note=note,
                    food_id=food_id, grams=grams, retention_code=retention_code)

    @mcp.tool(annotations={**WRITE, "idempotentHint": True})
    def mark_planned_meal_eaten(plan_id: int, eaten: bool = True, date: Optional[str] = None) -> dict:
        """Mark a planned meal as eaten when its food is in the log already,
        or eaten=false to take that back. date is the day it's planned for,
        default today. It logs no food."""
        return call(service().mark_planned, plan_id, eaten, date)

    @mcp.tool(annotations={**WRITE, "destructiveHint": True, "idempotentHint": True,
                           "openWorldHint": True})
    def remove_planned_meal(plan_id: int) -> dict:
        """Take one meal off their Tandoor plan for good. The recipe stays."""
        return call(service().remove_planned_meal, plan_id)

    @mcp.tool(annotations={**READ, "openWorldHint": True})
    def list_pantry(query: str = "", location: str = "", use_by_days: Optional[int] = None,
                    include_used_up: bool = False) -> dict:
        """What food they have: amount, unit, location, use-by date and days
        left, soonest first. query matches the food's name; use_by_days=3
        keeps what should be used within 3 days (or is past it). Also lists
        the storage locations."""
        return call(service().pantry, query, location, use_by_days, include_used_up)

    @mcp.tool(annotations={**WRITE, "idempotentHint": True, "openWorldHint": True})
    def stock_pantry(items: list[dict]) -> list[dict]:
        """Record food they bought. items: [{"food": "chicken thighs",
        "amount": 3.7, "unit": "lb", "location": "Freezer", "use_by":
        "YYYY-MM-DD", "note": "..."}]; unit defaults to "piece", use_by and
        note are optional. Name foods as their recipes do. Reuse a location
        from list_pantry; a new name makes a new one. amount is how much of
        that item is there NOW, so repeating a call adds nothing. Same food,
        unit, place and use-by date is one entry (for more of it, give the
        new total); another date is its own entry. also_in_stock shows what
        else they have of it."""
        return call(service().stock_pantry, items)

    @mcp.tool(annotations={**WRITE, "idempotentHint": True, "openWorldHint": True})
    def update_pantry(changes: list[dict]) -> list[dict]:
        """Change pantry entries: [{"entry_id": 12, "amount": 1.5}]. amount is
        what's LEFT; 0 means used up (it leaves the list, Tandoor keeps its
        history). What they log in their app comes out by itself (get_day says
        pantry_taken on those entries), so don't lower it again for those.
        Also "location" (moved to the freezer), "use_by" ("" clears
        it) and "note"; only what you give changes. After cooking, send every
        ingredient used in one call."""
        return call(service().update_pantry, changes)

    @mcp.tool(annotations=WRITE)
    def add_recipe(name: str, servings: float, ingredients: list[dict],
                   source_url: Optional[str] = None, notes: Optional[str] = None,
                   tandoor_id: Optional[int] = None) -> dict:
        """Save a recipe as written. ingredients: [{"food_id": int, "grams":
        float, "original_text": "2 tbsp tamari", "retention_code": "0855"}],
        raw weights in grams; retention_code (optional) is how that
        ingredient gets cooked, from find_cooking_methods. servings is the
        recipe's own yield. tandoor_id is the Tandoor recipe it came from;
        its nutrients per serving are written there too.
        Returns recipe_id, nutrients per serving and what cooking removes.
        Swaps for one cooking go in record_batch."""
        return call(service().add_recipe, name, servings, ingredients, source_url, notes,
                    tandoor_id)

    @mcp.tool(annotations=WRITE)
    def set_recipe_cooking(recipe_id: int, cooking: list[dict]) -> dict:
        """Set how a saved recipe's ingredients are cooked: [{"food_id": int,
        "retention_code": "0855"}]; an empty retention_code clears it. Applies
        to batches recorded afterwards; recorded batches keep their numbers."""
        return call(service().set_recipe_cooking, recipe_id, cooking)

    @mcp.tool(annotations=READ)
    def find_recipes(query: str = "") -> list[dict]:
        """Saved recipes whose name contains query (all recent ones if empty)."""
        return call(service().find_recipes, query)

    @mcp.tool(annotations=WRITE)
    def record_batch(recipe_id: int, portions: float, cooked_on: Optional[str] = None,
                     scale: float = 1.0, adjustments: Optional[list[dict]] = None,
                     notes: Optional[str] = None,
                     cooking: Optional[list[dict]] = None) -> dict:
        """Record one cooking of a recipe. scale multiplies every ingredient
        (1.5 for a 1.5x batch); portions is how many portions it was split
        into. adjustments set a food's total grams in THIS batch, after
        scaling: {"food_id": id, "grams": 0} drops it (skipped yogurt), a new
        food_id adds it (swapped-in tamari). cooking overrides the recipe's
        cooking methods for this batch: [{"food_id": id, "retention_code":
        "1305"}], empty code for none. cooked_on is YYYY-MM-DD, default
        today. Returns batch_id, nutrients per portion and cooking losses."""
        return call(service().record_batch, recipe_id, portions, cooked_on, scale,
                    adjustments, notes, cooking)

    @mcp.tool(annotations=READ)
    def list_batches(include_finished: bool = False) -> list[dict]:
        """Batches with portions left (what's in the fridge or freezer), newest
        first. include_finished also lists used-up or finished batches."""
        return call(service().list_batches, include_finished)

    @mcp.tool(annotations=WRITE)
    def finish_batch(batch_id: int, finished: bool = True) -> dict:
        """Mark a batch finished (eaten, binned or given away) so it leaves
        list_batches, or finished=false to bring it back."""
        return call(service().finish_batch, batch_id, finished)

    @mcp.tool(annotations={**WRITE, "idempotentHint": True})
    def freeze_batch(batch_id: int, portions: float) -> dict:
        """Say how many of a batch's portions are in the freezer now (0 for
        none), so they aren't treated as fridge leftovers that go off."""
        return call(service().freeze_batch, batch_id, portions)

    @mcp.tool(annotations=WRITE)
    def log_intake(eaten_on: Optional[str] = None, meal: Optional[str] = None,
                   batch_id: Optional[int] = None, portions: Optional[float] = None,
                   food_id: Optional[int] = None, grams: Optional[float] = None,
                   servings: Optional[float] = None, note: Optional[str] = None,
                   retention_code: Optional[str] = None, confirmed: bool = False,
                   plan_id: Optional[int] = None) -> dict:
        """Log what they ate. Either batch_id + portions (from a recorded
        batch), or food_id + grams, or food_id + servings (uses the food's
        first portion size; right for custom supplements). For a raw food they
        cooked themselves, retention_code applies cooking losses (grams are the
        raw weight). eaten_on is YYYY-MM-DD, default today; meal is free text.
        For a meal on their plan, give its plan_id from list_meal_plan with
        every food in it. Otherwise their app may show it as still to come.
        Returns entry_id (for undo), this entry's nutrients and portions left.
        If "logged" is false, the amount looks wrong and nothing was saved:
        ask them the question, and only if they say it's right call again with
        confirmed=true."""
        return call(service().log_intake, eaten_on, meal, batch_id, portions, food_id, grams,
                    servings, note, retention_code, confirmed, None, plan_id)

    @mcp.tool(annotations={**WRITE, "idempotentHint": True})
    def finish_day(date: str, finished: bool = True) -> dict:
        """Mark a day complete once they say everything they ate is logged, or
        finished=false if food is missing. Only complete days count toward
        averages; a day with breakfast, lunch and dinner counts by itself."""
        return call(service().mark_day, date, finished)

    @mcp.tool(annotations={**WRITE, "idempotentHint": True})
    def undo_intake(entry_id: int) -> dict:
        """Undo a log entry by entry_id (kept in history, left out of totals)."""
        return call(service().undo_intake, entry_id)

    @mcp.tool(annotations=READ)
    def get_weight_goal() -> dict:
        """Their weight goal, today's calorie and protein targets for it, what
        they probably burn (with a likely range), the weight trend, and what
        data is still missing. The goal itself is set in the health app."""
        return call(service().get_goal)

    @mcp.tool(annotations=WRITE)
    def log_weight(weight_lb: float, date: Optional[str] = None, confirmed: bool = False) -> dict:
        """Log a weigh-in in pounds. date is YYYY-MM-DD, default today. If it
        answers with a question, ask them, then send again with confirmed."""
        return call(service().log_weight, weight_lb, date, confirmed)

    @mcp.tool(annotations=READ)
    def get_day(date: Optional[str] = None) -> dict:
        """One day's entries and nutrient totals vs their reference intakes, with
        coverage. Flags only amounts over an upper limit or sodium risk level;
        judge lows with get_period. date is YYYY-MM-DD, default today."""
        return call(service().get_day, date)

    @mcp.tool(annotations=READ)
    def get_period(start: Optional[str] = None, end: Optional[str] = None) -> dict:
        """Daily averages over complete days in a date range (default: the 7
        days ending today), each nutrient vs their RDA/AI with flags: low,
        low_but_incomplete_data, over_upper_limit, over_risk_level."""
        return call(service().get_period, start, end)

    @mcp.tool(annotations=READ)
    def get_food_settings() -> dict:
        """Their own targets and food rules: their sex, birth year and height (nutrient targets go by sex and age), their
        own water goal (null: worked out from those and their weight), resting calories and
        the extra they want on top to gain weight, protein range, foods they
        won't eat (a group such as nuts, pork or shellfish covers its foods),
        and traces_ok, which only hides restaurants' cross-contact notes."""
        return call(service().food_settings)

    @mcp.tool(annotations={**WRITE, "idempotentHint": True})
    def set_food_settings(changes: dict) -> dict:
        """Change their settings, only when they say so. Keys: water_goal_ml
        (null: worked out for them), sex, status ("pregnant", "breastfeeding" or null), birth_year, height_in, resting_kcal, gain_kcal, protein_low_g, protein_high_g, never_eat
        (the whole list), diet (the whole diet, {rule: "strict" or "prefer"}, with the
        rules named in diet_rules; one left out is off, so confirm before dropping one, and keep every fodmap. and histamine. key as it is unless they ask), traces_ok, low_sodium, units ("us" or "metric", what the app shows;
        these tools always use pounds, inches and mL), places_off (the whole list of restaurants they
        doesn't go to), pages_off (the whole list of pages
        the app hides), boxes_off (the whole list of single boxes the app hides on one tab, such as water.week), pinned_nutrients (the whole list of nutrient keys the app always shows), weight_note (the line about telling a doctor of weight lost without trying), supplements_daily (count every supplement
        as taken unless they say not), medicines_daily (the same for medicines). Only what you give changes; null puts one
        back to its default. The app's suggestions and targets use them."""
        return call(service().set_food_settings, changes)

    @mcp.tool(annotations=READ)
    def get_water(days: int = 7) -> dict:
        """What they drank today and each day's total, against their goal. Counts
        plain water and every drink in the food log, whichever meal it is under. stimulants is the
        caffeine and alcohol worked out from everything logged; unsure names what has
        some but can't be worked out."""
        return call(service().water, days)

    @mcp.tool(annotations={**WRITE, "idempotentHint": True})
    def log_water(ml: float, key: str, day: Optional[str] = None) -> dict:
        """Log PLAIN water (a cup is 237 mL). Any other drink goes in
        log_intake with meal="drink", which counts it here too. key is any id
        of 8 or more characters, new for each drink; repeating it logs nothing."""
        return call(service().add_water, key, ml, "", day)

    @mcp.tool(annotations={**WRITE, "idempotentHint": True})
    def undo_water(water_id: int) -> dict:
        """Take a glass of water off the log, by the id from get_water."""
        return call(service().drop_water, water_id)

    @mcp.tool(annotations=READ)
    def list_supplements(date: Optional[str] = None) -> dict:
        """The vitamins and supplements they take, what's in a serving of each,
        and which they took on a day. choices lists the nutrient keys and units."""
        return call(service().supplements, date)

    @mcp.tool(annotations=WRITE)
    def save_supplement(name: str, serving: str, nutrients: dict[str, float], also: str = "",
                        supplement_id: Optional[int] = None, take: Optional[float] = None,
                        times: Optional[int] = None) -> dict:
        """Add a supplement, or correct one by its id, from its label.
        serving: the label's, starting with its number ("5 capsules"). take
        and times: how many they take at once and how often a day (4 and 2);
        left out, one serving a day.
        nutrients: amounts in one LABEL serving by key and unit from
        list_supplements, such as {"vit_d_ug": 25}. also: anything else on the
        label, as text ("Biotin 43 mcg"). Something with calories is a food:
        use add_custom_food. Never guess an amount the label doesn't give."""
        return call(service().save_supplement, name, serving, nutrients, also, supplement_id, take, times)

    @mcp.tool(annotations={**WRITE, "idempotentHint": True})
    def take_supplements(ids: list[int], day: Optional[str] = None) -> dict:
        """Mark supplements as taken on a day (default today). Each counts
        as the day's whole dose, once. With supplements_daily on they are
        marked already, and undo_supplement says they skipped one."""
        return call(service().take_supplements, ids, day)

    @mcp.tool(annotations={**WRITE, "idempotentHint": True})
    def undo_supplement(entry_id: int) -> dict:
        """Take back a "taken", by the entry_id from list_supplements."""
        return call(service().untake_supplement, entry_id)

    @mcp.tool(annotations={**WRITE, "idempotentHint": True})
    def stop_supplement(supplement_id: int) -> dict:
        """Take a supplement off their list. Days they took it still count it."""
        return call(service().stop_supplement, supplement_id)

    @mcp.tool(annotations=READ)
    def list_shopping() -> dict:
        """Their shopping list in the app: what's still to buy, then what they
        ticked off in the last day."""
        return call(service().shopping)

    @mcp.tool(annotations={**WRITE, "idempotentHint": True})
    def add_shopping(items: list[dict]) -> dict:
        """Add to their shopping list: [{"name": "Star anise", "amount": "1
        jar"}], one food to an item. Add "store" ("Costco") only if they said
        where; otherwise it's the store they used for it last time. What's on
        the list already isn't added twice."""
        return call(service().add_shopping, items)

    @mcp.tool(annotations={**WRITE, "idempotentHint": True})
    def shop_for_plan(days: int = 7) -> dict:
        """Add what the coming meals need and the pantry doesn't have. It
        doesn't compare amounts: in_pantry names what they seem to have, so
        check those against the recipes."""
        return call(service().shop_for_plan, days)

    @mcp.tool(annotations={**WRITE, "idempotentHint": True})
    def change_shopping(item_id: int, got: Optional[bool] = None, removed: bool = False, store: Optional[str] = None) -> dict:
        """Tick an item off (got=true), untick it, take it off the list, or say
        which store it's for (store="" for any store)."""
        return call(service().change_shopping, item_id, got, removed, None, store)

    @mcp.tool(annotations={**WRITE, "idempotentHint": True})
    def read_app_notes() -> dict:
        """Notes they typed or spoke into their health app after signing in, still
        to be answered (to_answer), and what was said before (earlier). Marks
        them read, so the app shows you're on it. Answer every one with
        reply_in_app: they see nothing else you write."""
        return call(service().app_notes)

    @mcp.tool(annotations={**WRITE, "idempotentHint": True})
    def reply_in_app(note_id: int, text: str) -> dict:
        """Answer one note from read_app_notes, once, after doing what it
        asked. Plain sentences, no Markdown: they read it on their phone. Say
        what you changed, or ask when the note isn't clear."""
        return call(service().reply_in_app, note_id, text)

    @mcp.tool(annotations=READ)
    def get_checkins(days: int = 14) -> dict:
        """How they felt each morning: tired, stress, sore, stomach, from 1
        (best) to 5 (worst); null wasn't answered. After a bad stomach
        morning, lean towards plain meals they already do well with."""
        return call(service().checkins, days)

    return mcp
