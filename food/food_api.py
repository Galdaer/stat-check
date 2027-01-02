"""nutrition-api: meal logging with full micronutrients from USDA FoodData
Central, for Claude (MCP at /mcp) and the LAN (REST under /api).

- Postgres (nutrition db on food-db) holds foods, recipes, batches, log.
- Daily totals are written beside the watch data as NutritionDaily (nutrition_totals.py).
- /api needs `Authorization: Bearer <token>` matching NUTRITION_API_TOKEN.
  With no token configured, it answers 503: the service fails closed.
- /mcp: with NUTRITION_OIDC_CLIENT_ID set, Claude signs in through an OpenID Connect provider
  (OAuth, see nutrition_oidc.py) and /mcp checks that token. Without it,
  /mcp takes the bearer token like /api.

Traefik exposes /mcp and the OAuth routes publicly and keeps /api on the
LAN/VPN; see nutrition-api.conf and README.md.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import time
import threading
from datetime import date
from typing import Annotated, Any, Collection, Literal, Mapping, Optional
from urllib.parse import quote

import requests

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from starlette.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field, SecretStr

import nutrition_butler
import nutrition_lists
import nutrition_logos
import nutrition_checkin
import nutrition_quests as questing
from nutrition_auth import BearerTokenMiddleware
from nutrition_db import PostgresStore
from nutrition_fdc import FdcClient, FdcError
import nutrition_totals as day_totals
from nutrition_keys import Keys
from nutrition_kroger import Kroger, fill_cart
from nutrition_mcp import build_mcp
from nutrition_oidc import build_auth, is_oauth_path
from nutrition_retention import RETENTION_URL
from nutrition_service import LOCAL_TZ, NutritionService
from recipe_book import Book, BookError
from tandoor_copy import using_own
from tandoor_client import Client as TandoorClient
from tandoor_client import TandoorError
from said import Wrong, words

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))
log = logging.getLogger("nutrition-api")


def fetch_retention() -> str:
    """USDA's retention table, from NUTRITION_RETENTION_URL (https) or a file
    path baked into the image. The file is Latin-1 like the other SR files."""
    if RETENTION_URL.startswith(("http://", "https://")):
        r = requests.get(RETENTION_URL, timeout=60)
        r.raise_for_status()
        return r.content.decode("latin-1")
    with open(RETENTION_URL, encoding="latin-1") as f:
        return f.read()


def _try_tandoor(fields: dict[str, str]) -> None:
    try:
        TandoorClient(fields["token"]).list("meal-type/", {"page_size": 1})
    except TandoorError as e:
        raise Wrong("Tandoor refused that token." if e.status_code in (401, 403)
                         else "Tandoor didn't answer. Try again in a minute.") from None


def _kroger_with(fields: dict[str, str]) -> Kroger:
    return Kroger(fields["client_id"], fields["client_secret"], fields["location_id"], LOCAL_TZ)


def _try_usda(fields: dict[str, str]) -> None:
    try:
        FdcClient(fields["api_key"]).search("egg", page_size=1)
    except FdcError as e:
        raise Wrong("USDA refused that key." if "HTTP 40" in e.said
                         else "USDA didn't answer. Try again in a minute.") from None


def _wake_claude(fields: Optional[dict[str, str]] = None) -> str:
    """Trying a new trigger starts one run too: there is no other way to ask."""
    fields = fields or _keys.get("claude")
    return nutrition_butler.call_trigger(fields["address"], fields["token"])


def _copy_checkin(day: date, fields: Optional[dict[str, float]]) -> None:
    # Taken out first: a cleared answer would be kept otherwise.
    day_totals.delete_days([day], LOCAL_TZ, nutrition_checkin.MEASUREMENT)
    if fields:
        day_totals.write([(day_totals.day_timestamp_ns(day, LOCAL_TZ), {}, fields)], nutrition_checkin.MEASUREMENT)


class LiveKroger:
    """Kroger with whichever keys are in use now. Optional: without keys the
    suggestions just have no sales."""

    def __init__(self) -> None:
        self._with: dict[str, str] = {}
        self._it: Optional[Kroger] = None

    def _now(self) -> Optional[Kroger]:
        fields = _keys.get("kroger")
        if fields != self._with:
            self._with, self._it = fields, _kroger_with(fields) if all(fields.values()) else None
        return self._it

    @property
    def ready(self) -> bool:
        return self._now() is not None

    def on_sale(self, diet: Mapping[str, str]) -> Optional[list[dict]]:
        k = self._now()
        return k.on_sale(diet) if k else None

    def off_diet(self, diet: Mapping[str, str]) -> list[dict]:
        k = self._now()
        return k.off_diet(diet) if k else []

    def image(self, upc: str) -> Optional[tuple[bytes, str]]:
        k = self._now()
        return k.image(upc) if k else None

    @property
    def store(self) -> str:
        return (k.location if (k := self._now()) else "") or ""

    def spots(self, names: Collection[str]) -> dict[str, Optional[dict]]:
        k = self._now()
        return k.spots(names) if k else {}

    def found(self, wanted: Mapping[str, Optional[str]]) -> dict[str, list[dict]]:
        k = self._now()
        return k.found(wanted) if k else {}

    def sold(self, name: tuple[str, ...], rules: Collection[str]) -> bool:
        k = self._now()
        return k.sold(name, rules) if k else False

    def numbered(self, upcs: list[str]) -> list[dict]:
        k = self._now()
        return k.numbered(upcs) if k else []


def _tandoor_now() -> Any:
    """Tandoor once it's connected, and the built-in recipe book until then."""
    token = _keys.get("tandoor")["token"]
    return TandoorClient(token) if token and not using_own(_store) else Book(_store)


def _try_claude(fields: dict[str, str]) -> None:
    _wake_claude(fields)  # the only way to test a trigger is to start a run


_store = PostgresStore()
_keys = Keys(_store, {"tandoor": _try_tandoor, "kroger": lambda f: _kroger_with(f).check(), "usda": _try_usda,
                      "claude": _try_claude, "logos": nutrition_logos.try_key},
             changed=lambda _: get_service().forget_tandoor())
_fdc = FdcClient()
_fdc.live_key = lambda: _keys.get("usda")["api_key"]
HA_URL = os.environ.get("HA_URL", "").rstrip("/")
HA_TOKEN = os.environ.get("HA_TOKEN", "")
HA_SAY_SCRIPT = os.environ.get("HA_SAY_SCRIPT", "")


def butler(message: str) -> None:
    """Say it through a Home Assistant script (HA_SAY_SCRIPT), which picks
    the speaker or the phone. In the background: a log entry never waits for it."""
    def work() -> None:
        try:
            requests.post(f"{HA_URL}/api/services/script/{HA_SAY_SCRIPT}", timeout=70,
                          headers={"Authorization": f"Bearer {HA_TOKEN}"},
                          json={"message": message, "topic": "quest", "level": "normal", "limit_min": 0,
                                "title": "Health"}).raise_for_status()
        except Exception as e:  # noqa: BLE001 - the win is saved either way
            log.warning("Butler couldn't announce a quest: %s", type(e).__name__)

    threading.Thread(target=work, name="butler", daemon=True).start()


_service = NutritionService(
    _store, _fdc, totals_write=day_totals.write,
    totals_delete=lambda days: day_totals.delete_days(days, LOCAL_TZ),
    retention_fetch=fetch_retention,
    # Tandoor is optional: without a token the built-in recipe book answers.
    tandoor=_tandoor_now, kroger=LiveKroger(), scale=lambda since: day_totals.weigh_ins(since, LOCAL_TZ),
    burned=lambda since: day_totals.burn_rows(since, LOCAL_TZ),
    announce=butler if HA_URL and HA_TOKEN and HA_SAY_SCRIPT else None,
    wake=_wake_claude, awake=lambda: _keys.ready("claude"), logo_key=lambda: _keys.get("logos")["key"], checkin_write=_copy_checkin,
    weights_write=lambda typed, since: day_totals.share_weights(typed, since, LOCAL_TZ),
    sensor=day_totals.has_glucose,
)
if os.environ.get("KROGER_CART_URL") and os.environ.get("KROGER_CART_KEY"):
    _service.cart = lambda items, modality: fill_cart(os.environ["KROGER_CART_URL"], os.environ["KROGER_CART_KEY"], items, modality)


def _load_retention_in_background() -> None:
    """Cooking losses need USDA's table once. Load it after start without
    holding up the server; a failure only means no cooking losses yet."""
    def work() -> None:
        try:
            log.info("cooking-loss table: %s", _service.load_retention())
        except Exception as e:  # noqa: BLE001 - logged, retried via POST /api/retention/load
            log.warning("cooking-loss table not loaded (%s); POST /api/retention/load to retry", e)

    threading.Thread(target=work, name="load-retention", daemon=True).start()


_load_retention_in_background()
threading.Thread(target=_service.warm_up, name="warm-up", daemon=True).start()


def _keep_charts() -> None:
    """Looks twice a day; each chain is only asked once a week, or once a day
    while something is wrong with it."""
    time.sleep(30)
    while True:
        try:
            _service.refresh_charts()
        except Exception as e:  # noqa: BLE001 - tried again next time
            log.warning("restaurant charts not checked: %s", type(e).__name__)
        time.sleep(12 * 3600)


if os.environ.get("RESTAURANT_CHARTS", "on").lower() != "off":
    threading.Thread(target=_keep_charts, name="charts", daemon=True).start()


def get_service() -> NutritionService:
    return _service


# ---------------------------------------------------------------- app

auth = build_auth()
mcp = build_mcp(get_service, auth=auth)
mcp_app = mcp.http_app(path="/mcp", stateless_http=True)

app = FastAPI(title="nutrition-api", lifespan=mcp_app.lifespan)


@app.exception_handler(RequestValidationError)
def not_valid(_request: Request, e: RequestValidationError) -> JSONResponse:
    """FastAPI's own answer repeats what was sent, which may be a key."""
    return JSONResponse({"detail": [{k: x[k] for k in ("type", "loc", "msg")} for x in e.errors()]}, 422)


def run(fn, *args, **kwargs) -> Any:
    try:
        return fn(*args, **kwargs)
    except LookupError as e:
        raise HTTPException(status_code=404, detail=words(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=words(e))
    except FdcError as e:
        raise HTTPException(status_code=e.status_code, detail=words(e))
    except BookError as e:  # the built-in recipes, so a 404 is theirs and not another program's
        raise HTTPException(status_code=e.status_code if e.status_code in (404, 422) else 502, detail=e.said)
    except TandoorError as e:
        raise HTTPException(status_code=502, detail=f"Tandoor: {e.said}")
    except RuntimeError as e:
        raise HTTPException(status_code=503, detail=words(e))


@app.get("/health")
def health() -> dict:
    """Liveness only: no database or network call, so a slow Postgres
    can't hang the container healthcheck."""
    return {"status": "ok"}


@app.get("/api/ready")
def ready() -> dict:
    return {"database": run(_store.ping)}


@app.post("/api/readings/again")
def readings_again() -> dict:
    """New weigh-ins are in, so they're read again."""
    get_service().forget_readings()
    return {}


@app.get("/api/foods/search")
def search_foods(q: str, limit: int = Query(10, ge=1, le=50), on_hand: bool = False) -> dict:
    """on_hand: also what's cooked or in the pantry by that name."""
    if on_hand:
        return {"on_hand": run(get_service().find_on_hand, q), **run(get_service().search_foods, q, None, limit)}
    return run(get_service().search_foods, q, None, limit)


@app.get("/api/foods/{food_id}")
def get_food(food_id: int) -> dict:
    return run(get_service().get_food, food_id)


class CustomFoodIn(BaseModel):
    name: str
    serving_description: str = "1 serving"
    serving_grams: float
    nutrients_per_serving: dict[str, float]


@app.post("/api/foods/custom")
def add_custom_food(body: CustomFoodIn) -> dict:
    return run(get_service().add_custom_food, body.name, body.serving_description,
               body.serving_grams, body.nutrients_per_serving)


class RecipeIn(BaseModel):
    name: str
    servings: float
    ingredients: list[dict]
    source_url: Optional[str] = None
    notes: Optional[str] = None
    tandoor_id: Optional[int] = None


@app.post("/api/recipes")
def add_recipe(body: RecipeIn) -> dict:
    return run(get_service().add_recipe, body.name, body.servings, body.ingredients,
               body.source_url, body.notes, body.tandoor_id)


@app.get("/api/tandoor/recipes")
def tandoor_find(q: str = "", favorites: bool = False, missing_nutrients: bool = False) -> list:
    return run(get_service().tandoor_find, q, favorites, missing_nutrients)


@app.get("/api/tandoor/recipes/{tandoor_id}")
def tandoor_get(tandoor_id: int) -> dict:
    return run(get_service().tandoor_get, tandoor_id)


@app.get("/api/recipe-page/{tandoor_id}")
def recipe_page(tandoor_id: int) -> dict:
    """A recipe to cook from, from Tandoor or the built-in recipes."""
    return run(get_service().recipe_page, tandoor_id)


@app.get("/api/recipe-units")
def recipe_units() -> dict:
    return run(get_service().recipe_units)


class IngredientChangeIn(BaseModel):
    """One ingredient: only what changes about it, or a new one without an id."""
    model_config = ConfigDict(extra="forbid")
    ingredient_id: Optional[int] = None
    step_id: Optional[int] = None
    food: Optional[str] = Field(None, max_length=128)
    amount: Optional[float] = Field(None, ge=0, le=100_000, allow_inf_nan=False)
    unit: Optional[str] = Field(None, max_length=128)
    note: Optional[str] = Field(None, max_length=256)
    header: Optional[str] = Field(None, max_length=256)
    position: Optional[int] = Field(None, ge=0, le=500)
    remove: bool = False


class IngredientsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    seen: list[int] = Field(max_length=500)
    changes: list[IngredientChangeIn] = Field(min_length=1, max_length=200)


@app.post("/api/recipe-page/{tandoor_id}/ingredients")
def change_ingredients(tandoor_id: int, body: IngredientsIn) -> dict:
    # Only what was sent: an amount of null means "to taste", and one left out means no change.
    return run(get_service().change_ingredients, tandoor_id, body.seen, [c.model_dump(exclude_unset=True) for c in body.changes])


class RecipeTextIn(BaseModel):
    """A recipe the way people write one: ingredients and steps as lines of text."""
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=128, pattern=r"\S")
    servings: int = Field(ge=1, le=200)
    ingredients: str = Field(min_length=1, max_length=20_000)
    steps: str = Field("", max_length=60_000)
    description: str = Field("", max_length=512)
    source_url: str = Field("", max_length=1024, pattern=r"^(https?://\S+)?$")
    working_time_min: int = Field(0, ge=0, le=10_000)
    waiting_time_min: int = Field(0, ge=0, le=100_000)


class RecipeLinkIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: str = Field(min_length=8, max_length=1024, pattern=r"^https?://\S+$")
    draft: bool = False  # it can show a recipe to be checked before it is saved


class StepChangeIn(BaseModel):
    """One step: new words for it, or a new one without an id."""
    model_config = ConfigDict(extra="forbid")
    step_id: Optional[int] = None
    text: Optional[str] = Field(None, max_length=20_000)
    remove: bool = False


class RecipeChangeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    seen: list[int] = Field(max_length=200)
    steps: list[StepChangeIn] = Field([], max_length=100)
    name: Optional[str] = Field(None, min_length=1, max_length=128)
    servings: Optional[int] = Field(None, ge=1, le=200)
    description: Optional[str] = Field(None, max_length=512)
    working_time_min: Optional[int] = Field(None, ge=0, le=10_000)
    waiting_time_min: Optional[int] = Field(None, ge=0, le=100_000)
    tags: Optional[list[Annotated[str, Field(min_length=1, max_length=64)]]] = Field(None, max_length=60)


@app.post("/api/recipe-page")
def write_recipe(body: RecipeTextIn) -> dict:
    return run(lambda: get_service().write_recipe(**body.model_dump()))


@app.post("/api/recipe-page/from-link")
def recipe_from_link(body: RecipeLinkIn) -> dict:
    return run(get_service().recipe_from_link, body.url, body.draft)


@app.put("/api/recipe-page/{tandoor_id}")
def change_recipe(tandoor_id: int, body: RecipeChangeIn) -> dict:
    sent = body.model_dump(exclude_unset=True)
    return run(lambda: get_service().change_recipe(tandoor_id, sent.pop("seen"), sent.pop("steps", []), **sent))


class PictureIn(BaseModel):
    """A picture's address, or a photo in base64. With neither, the recipe has none."""
    model_config = ConfigDict(extra="forbid")
    url: Optional[str] = Field(None, min_length=8, max_length=4096, pattern=r"^https?://\S+$")
    photo: Optional[str] = Field(None, min_length=100, max_length=14_000_000)


@app.get("/api/recipe-page/{tandoor_id}/pictures")
def recipe_pictures(tandoor_id: int) -> dict:
    return run(get_service().recipe_pictures, tandoor_id)


@app.put("/api/recipe-page/{tandoor_id}/picture")
def set_recipe_picture(tandoor_id: int, body: PictureIn) -> dict:
    return run(get_service().set_recipe_picture, tandoor_id, body.url, body.photo)


@app.delete("/api/recipe-page/{tandoor_id}")
def delete_recipe(tandoor_id: int) -> dict:
    return run(get_service().delete_recipe, tandoor_id)


class TagIn(BaseModel):
    """A tag on every recipe that has it: another name for it, or none to take it off."""
    model_config = ConfigDict(extra="forbid")
    tag: str = Field(min_length=1, max_length=128)
    to: Optional[str] = Field(None, min_length=1, max_length=64, pattern=r"\S")


@app.put("/api/recipe-tags")
def change_tag(body: TagIn) -> dict:
    return run(get_service().change_tag, body.tag, body.to)


class TandoorUrlIn(BaseModel):
    url: str
    link_recipe_id: Optional[int] = None


@app.post("/api/tandoor/recipes/from-url")
def tandoor_import_url(body: TandoorUrlIn) -> dict:
    return run(get_service().tandoor_import_url, body.url, body.link_recipe_id)


class TandoorRecipeIn(BaseModel):
    recipe: dict
    allow_duplicate: bool = False
    link_recipe_id: Optional[int] = None


@app.post("/api/tandoor/recipes")
def tandoor_add(body: TandoorRecipeIn) -> dict:
    return run(get_service().tandoor_add, body.recipe, body.allow_duplicate,
               body.link_recipe_id)


class TandoorLinkIn(BaseModel):
    tandoor_id: Optional[int] = None


@app.put("/api/recipes/{recipe_id}/tandoor")
def link_tandoor(recipe_id: int, body: TandoorLinkIn) -> dict:
    return run(get_service().link_tandoor, recipe_id, body.tandoor_id)


# Claude changes the plan and pantry over MCP, the health app through these.
Day = Annotated[str, Field(pattern=r"^\d{4}-\d\d-\d\d$")]


@app.get("/api/meal-plan")
def meal_plan(start: Optional[str] = None, days: int = 7) -> dict:
    return run(get_service().meal_plan, start, days)


@app.get("/api/pantry")
def pantry(q: str = "", location: str = "", use_by_days: Optional[int] = None,
           include_used_up: bool = False) -> dict:
    return run(get_service().pantry, q, location, use_by_days, include_used_up)


@app.get("/api/week")
def week(start: Optional[str] = None, days: int = Query(7, ge=1, le=14)) -> dict:
    """The plan with calories, leftovers and what's missing, for the health app."""
    return run(get_service().week, start, days)


@app.get("/api/thaw")
def thaw() -> dict:
    """What to thaw for the next meals, for Home Assistant's reminder."""
    return run(get_service().thaw)


class ThawDoneIn(BaseModel):
    all_of_it: bool = False
    amount: Optional[float] = Field(None, gt=0, lt=1_000_000)


@app.post("/api/thaw/{entry_id}")
def thaw_done(entry_id: int, body: ThawDoneIn) -> dict:
    return run(get_service().thaw_done, entry_id, body.all_of_it, body.amount)


@app.get("/api/dishes")
def dishes() -> dict:
    return {"dishes": run(get_service().dishes)}


class PlanIn(BaseModel):
    date: Day
    meal: str = Field(min_length=1, max_length=64)
    tandoor_id: Optional[int] = None
    title: str = Field("", max_length=64)
    servings: float = Field(1, gt=0, le=50)
    note: Optional[str] = Field(None, max_length=1000)
    food_id: Optional[int] = None  # a plain food, with its grams
    grams: Optional[float] = Field(None, gt=0, le=5000)
    retention_code: Optional[str] = Field(None, max_length=20)


@app.post("/api/meal-plan")
def plan_meal(body: PlanIn) -> dict:
    return run(get_service().plan_meals, [body.model_dump()])[0]


class PlansIn(BaseModel):
    meals: list[PlanIn] = Field(min_length=1, max_length=80)


@app.get("/api/plan-ideas")
def plan_ideas(days: int = Query(7, ge=1, le=14), meals: list[str] = Query(["Lunch", "Dinner"], max_length=8),
               use: list[str] = Query([], max_length=8), seed: int = Query(0, ge=0, le=1_000_000), start: Optional[Day] = None,
               drinks: bool = False) -> dict:
    """A proposed week from their own recipes. Reads only."""
    return run(get_service().plan_ideas, days, meals, use, seed, start and str(start), drinks)


@app.post("/api/meal-plan/many")
def plan_many(body: PlansIn) -> dict:
    """Saves the meals and puts what they need on the shopping list."""
    return run(get_service().plan_and_shop, [m.model_dump() for m in body.meals])


@app.get("/api/match")
def unmatched() -> dict:
    return {"recipes": run(get_service().unmatched)}


class GramsIn(BaseModel):
    text: str = Field(max_length=500)
    food_id: int


@app.post("/api/match/grams")
def match_grams(body: GramsIn) -> dict:
    return run(get_service().match_grams, body.text, body.food_id)


@app.get("/api/match/{tandoor_id}")
def match_recipe(tandoor_id: int) -> dict:
    return run(get_service().match_recipe, tandoor_id)


class MatchLineIn(BaseModel):
    text: str = Field(min_length=1, max_length=500)
    food_id: int
    grams: float = Field(gt=0, le=50_000)


class MatchIn(BaseModel):
    servings: float = Field(gt=0, le=200)
    lines: list[MatchLineIn] = Field(min_length=1, max_length=80)


@app.post("/api/match/{tandoor_id}")
def save_match(tandoor_id: int, body: MatchIn) -> dict:
    return run(get_service().save_match, tandoor_id, body.servings, [x.model_dump() for x in body.lines])


class PlanChangeIn(BaseModel):
    date: Optional[Day] = None
    meal: Optional[str] = Field(None, max_length=64)
    tandoor_id: Optional[int] = None
    title: Optional[str] = Field(None, max_length=64)
    servings: Optional[float] = Field(None, gt=0, le=50)
    food_id: Optional[int] = None
    grams: Optional[float] = Field(None, gt=0, le=5000)
    retention_code: Optional[str] = Field(None, max_length=20)


@app.patch("/api/meal-plan/{plan_id}")
def change_plan(plan_id: int, body: PlanChangeIn) -> dict:
    return run(get_service().change_planned_meal, plan_id, day=body.date, meal=body.meal,
               tandoor_id=body.tandoor_id, title=body.title, servings=body.servings,
               food_id=body.food_id, grams=body.grams, retention_code=body.retention_code)


class PlanEatenIn(BaseModel):
    eaten: bool = True
    day: Optional[str] = None


@app.put("/api/meal-plan/{plan_id}/eaten")
def plan_eaten(plan_id: int, body: PlanEatenIn) -> dict:
    return run(get_service().mark_planned, plan_id, body.eaten, body.day)


class EatPlannedIn(BaseModel):
    key: str = Field(min_length=8, max_length=50)
    day: Optional[str] = None


class EatMealIn(EatPlannedIn):
    meal: str = Field(min_length=1, max_length=64)


@app.post("/api/meal-plan/eaten")
def eat_meal(body: EatMealIn) -> dict:
    """Every part of one planned meal at once."""
    return run(get_service().eat_meal, body.key, body.meal, body.day)


@app.post("/api/meal-plan/{plan_id}/eaten")
def eat_planned(plan_id: int, body: EatPlannedIn) -> dict:
    return run(get_service().eat_planned, body.key, plan_id, body.day)


@app.delete("/api/meal-plan/{plan_id}/eaten")
def not_eaten_planned(plan_id: int) -> dict:
    return run(get_service().not_eaten_planned, plan_id)


@app.delete("/api/meal-plan/{plan_id}")
def remove_plan(plan_id: int) -> dict:
    return run(get_service().remove_planned_meal, plan_id)


class StockIn(BaseModel):
    food: str = Field(min_length=1, max_length=128)
    amount: float = Field(gt=0, lt=1_000_000)
    unit: str = Field("", max_length=128)
    location: str = Field(min_length=1, max_length=64)
    use_by: Optional[Day] = None
    code: Optional[str] = Field(None, max_length=20)  # the barcode it was scanned by


@app.post("/api/pantry")
def stock(body: StockIn) -> dict:
    return run(get_service().stock_scanned, body.model_dump(exclude={"code"}), body.code)


class PantryChangeIn(BaseModel):
    entry_id: int
    amount: Optional[float] = Field(None, ge=0, lt=1_000_000)
    location: Optional[str] = Field(None, max_length=64)
    use_by: Optional[str] = Field(None, pattern=r"^(\d{4}-\d\d-\d\d)?$")


class PantryChangesIn(BaseModel):
    changes: list[PantryChangeIn] = Field(min_length=1, max_length=60)


@app.patch("/api/pantry")
def change_pantry(body: PantryChangesIn) -> dict:
    return {"items": run(get_service().update_pantry, [c.model_dump(exclude_none=True) for c in body.changes])}


class CookedIn(BaseModel):
    key: str = Field(min_length=8, max_length=64)
    recipe_id: int
    portions: float = Field(gt=0, le=50)
    scale: float = Field(1, gt=0, le=20)
    cooked_on: Optional[Day] = None
    frozen: float = Field(0, ge=0, le=50)
    room_temp: float = Field(0, ge=0, le=50)


@app.post("/api/cooked")
def cooked(body: CookedIn) -> dict:
    return run(get_service().cooked, body.key, body.recipe_id, body.portions, body.scale, body.cooked_on,
               body.frozen, body.room_temp)


class FinishedIn(BaseModel):
    finished: bool


@app.put("/api/batches/{batch_id}/finished")
def finish_batch(batch_id: int, body: FinishedIn) -> dict:
    return run(get_service().finish_batch, batch_id, body.finished)


class FrozenIn(BaseModel):
    portions: float = Field(ge=0, le=50)


@app.put("/api/batches/{batch_id}/frozen")
def freeze_batch(batch_id: int, body: FrozenIn) -> dict:
    return run(get_service().freeze_batch, batch_id, body.portions)


class LeftIn(BaseModel):
    fridge: float = Field(ge=0, le=50)
    frozen: float = Field(ge=0, le=50)
    room_temp: float = Field(ge=0, le=50)


@app.put("/api/batches/{batch_id}/left")
def batch_left(batch_id: int, body: LeftIn) -> dict:
    return run(get_service().batch_left, batch_id, body.fridge, body.frozen, body.room_temp)


@app.get("/api/water")
def water(days: int = Query(7, ge=1, le=31)) -> dict:
    return run(get_service().water, days)


class WaterIn(BaseModel):
    key: str = Field(min_length=8, max_length=64)
    ml: float = Field(ge=1, le=3000)
    name: str = Field("", max_length=60)
    day: Optional[Day] = None


@app.post("/api/water")
def add_water(body: WaterIn) -> dict:
    return run(get_service().add_water, body.key, body.ml, body.name, body.day)


@app.delete("/api/water/{water_id}")
def drop_water(water_id: int) -> dict:
    return run(get_service().drop_water, water_id)


@app.get("/api/supplements")
def supplements(date: Optional[Day] = None) -> dict:
    return run(get_service().supplements, date)


class SupplementIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=80)
    serving: str = Field("", max_length=40)
    nutrients: dict[str, Optional[float]] = Field(default_factory=dict, max_length=60)
    also: str = Field("", max_length=300)
    take: Optional[float] = Field(None, gt=0, le=50)
    times: Optional[int] = Field(None, ge=1, le=12)


@app.post("/api/supplements")
def add_supplement(body: SupplementIn) -> dict:
    return run(get_service().save_supplement, body.name, body.serving, body.nutrients, body.also, None,
               body.take, body.times)


@app.put("/api/supplements/{supplement_id}")
def change_supplement(supplement_id: int, body: SupplementIn) -> dict:
    return run(get_service().save_supplement, body.name, body.serving, body.nutrients, body.also, supplement_id,
               body.take, body.times)


@app.delete("/api/supplements/{supplement_id}")
def stop_supplement(supplement_id: int) -> dict:
    return run(get_service().stop_supplement, supplement_id)


class TakenIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ids: list[int] = Field(min_length=1, max_length=40)
    day: Optional[Day] = None


@app.post("/api/supplements/taken")
def take_supplements(body: TakenIn) -> dict:
    return run(get_service().take_supplements, body.ids, body.day)


@app.delete("/api/supplements/taken/{entry_id}")
def untake_supplement(entry_id: int) -> dict:
    return run(get_service().untake_supplement, entry_id)


@app.get("/api/settings")
def food_settings() -> dict:
    return run(get_service().food_settings)


class PetIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: Optional[str] = Field(None, max_length=8)
    name: str = Field(min_length=1, max_length=60)
    kind: Literal["dog", "cat", "other"] = "other"
    avoid: list[str] = Field([], max_length=40)


class SettingsIn(BaseModel):
    # Only the fields sent change; null puts one back to its default.
    model_config = ConfigDict(extra="forbid")
    water_goal_ml: Optional[float] = None
    sex: Optional[Literal["male", "female"]] = None
    status: Optional[Literal["pregnant", "breastfeeding"]] = None
    birth_year: Optional[int] = None
    height_in: Optional[float] = None
    resting_kcal: Optional[float] = None
    gain_kcal: Optional[float] = None
    protein_low_g: Optional[float] = None
    protein_high_g: Optional[float] = None
    never_eat: Optional[list[str]] = Field(None, max_length=60)
    diet: Optional[dict[str, Literal["strict", "prefer", "off"]]] = None  # the whole diet, not one rule
    traces_ok: Optional[bool] = None
    supplements_daily: Optional[bool] = None
    medicines_daily: Optional[bool] = None
    low_sodium: Optional[bool] = None
    bulk_percent: Optional[float] = None
    bulk_extra: Optional[float] = None
    thaw_days: Optional[float] = None  # how many days before a meal to take meat out of the freezer
    store_brand: Optional[bool] = None
    quest_announce: Optional[bool] = None
    dog_name: Optional[str] = Field(None, max_length=60)
    pets: Optional[list[PetIn]] = Field(None, max_length=12)  # all of them, not one
    strap_name: Optional[str] = Field(None, max_length=60)  # chest strap readings aren't workouts
    units: Optional[Literal["us", "metric"]] = None
    pages_off: Optional[list[str]] = Field(None, max_length=20)
    boxes_off: Optional[list[str]] = Field(None, max_length=200)  # hidden on one tab of the app
    pinned_nutrients: Optional[list[str]] = Field(None, max_length=60)
    weight_note: Optional[bool] = None
    places_off: Optional[list[str]] = Field(None, max_length=200)  # restaurants they don't go to


@app.get("/api/diet-lists")
def diet_lists() -> dict:
    """The diets that are a long list, and where each food on them starts."""
    return {"lists": nutrition_lists.shown()}


@app.put("/api/settings")
def set_food_settings(body: SettingsIn) -> dict:
    return run(get_service().set_food_settings, body.model_dump(exclude_unset=True))


class OwnPlaceIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    place: str = Field(min_length=1, max_length=60)
    order: str = Field(min_length=1, max_length=200)
    energy_kcal: float = Field(ge=0, le=5000)
    protein_g: Optional[float] = Field(None, ge=0, le=500)
    sodium_mg: Optional[float] = Field(None, ge=0, le=20000)


@app.post("/api/places")
def add_own_place(body: OwnPlaceIn) -> dict:
    return run(get_service().add_own_place, body.model_dump())


@app.get("/api/restaurant")
def restaurant(name: str = Query(min_length=1, max_length=60)) -> dict:
    return run(get_service().restaurant, name)


class ChartIn(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    pdf: str = Field(min_length=8, max_length=7_000_000)


@app.post("/api/restaurant/chart")
def bring_chart(body: ChartIn) -> dict:
    try:
        data = base64.b64decode(body.pdf, validate=True)
    except ValueError:
        raise HTTPException(status_code=400, detail="That file didn't arrive whole. Try again.") from None
    return run(get_service().bring_chart, data)


@app.delete("/api/places/{own_id}")
def drop_own_place(own_id: str) -> dict:
    return run(get_service().drop_own_place, own_id)


@app.get("/api/quests")
def quests() -> dict:
    return run(get_service().quests)


class RewardIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    cost: int = Field(ge=10, le=20000)


@app.put("/api/quests/reward")
def set_reward(body: RewardIn) -> dict:
    return run(get_service().set_reward, body.name, body.cost)


@app.post("/api/quests/reward/{reward_id}/claim")
def claim_reward(reward_id: int) -> dict:
    return run(get_service().claim_reward, reward_id)


@app.get("/api/shopping")
def shopping() -> dict:
    return run(get_service().shopping)


class ShopIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    amount: str = Field("", max_length=120)
    store: Optional[str] = Field(None, max_length=40)  # none said: the one it was for last time
    upc: Optional[str] = Field(None, pattern=r"^\d{8,14}$")  # the very Kroger product


@app.post("/api/shopping")
def add_shopping(body: ShopIn) -> dict:
    return run(get_service().add_shopping, [body.model_dump()])


@app.post("/api/shopping/from-plan")
def shop_for_plan(days: int = Query(7, ge=1, le=14)) -> dict:
    return run(get_service().shop_for_plan, days)


@app.get("/api/recipe-page/{tandoor_id}/needs")
def recipe_needs(tandoor_id: int, times: float = Query(1, gt=0, le=50)) -> dict:
    return run(get_service().recipe_needs, tandoor_id, times)


class NeedIn(BaseModel):
    key: Optional[str] = Field(None, min_length=1, max_length=200)  # as recipe_needs gave it, so the plan knows it's the same thing
    name: str = Field(min_length=1, max_length=120, pattern=r"\S")
    amount: str = Field("", max_length=200)


class RecipeShopIn(BaseModel):
    recipe: str = Field(min_length=1, max_length=200)
    items: list[NeedIn] = Field(min_length=1, max_length=100)


@app.post("/api/shopping/recipe")
def shop_for_recipe(body: RecipeShopIn) -> dict:
    return run(get_service().shop_for_recipe, body.recipe, [i.model_dump() for i in body.items])


@app.post("/api/shopping/clear")
def clear_shopping() -> dict:
    return run(get_service().clear_shopping)


class CartItemIn(BaseModel):
    id: int
    quantity: int = Field(1, ge=1, le=20)


class CartIn(BaseModel):
    items: list[CartItemIn] = Field(min_length=1, max_length=100)
    modality: Literal["PICKUP", "DELIVERY"]


@app.post("/api/shopping/cart")
def cart_shopping(body: CartIn) -> dict:
    return run(get_service().cart_shopping, [i.model_dump() for i in body.items], body.modality)


@app.get("/api/shopping/prices")
def shopping_prices(q: str = Query(min_length=1, max_length=120), for_whom: str = Query("", pattern=r"^(?:|guest|pet:[0-9a-f]{8})$")) -> dict:
    return run(get_service().shopping_prices, q, for_whom)


class SpotIn(BaseModel):
    aisle: Optional[int] = Field(None, ge=0, le=999)
    name: str = Field(min_length=1, max_length=60)
    bay: Optional[int] = Field(None, ge=0, le=9999)
    zone: Optional[Literal["aisle", "produce", "meat", "dairy", "chilled", "freezer", "other"]] = None


@app.post("/api/shopping/aisles")
def find_aisles() -> dict:
    """Asks Kroger where the things on the list are, and gives the list again."""
    return run(get_service().find_aisles)


class ProductIn(BaseModel):
    upc: str = Field(pattern=r"^\d{8,14}$")
    name: str = Field(max_length=200)
    size: str = Field("", max_length=60)
    price: float = Field(gt=0, lt=10000)
    regular: float = Field(gt=0, lt=10000)
    by_weight: bool = False
    about_lb: Optional[float] = Field(None, gt=0, lt=1000)
    cost: Optional[float] = Field(None, gt=0, lt=10000)
    unit_price: Optional[str] = Field(None, max_length=60)
    spot: Optional[SpotIn] = None
    packages: Optional[int] = Field(None, ge=1, le=20)


class ReceiptLineIn(BaseModel):
    name: str = Field(min_length=3, max_length=60)
    spelled: str = Field("", max_length=128)
    each: Optional[float] = Field(None, gt=0, le=1000)


class ReceiptIn(BaseModel):
    lines: list[ReceiptLineIn] = Field(min_length=1, max_length=60)
    bought: Optional[date] = None


@app.post("/api/receipt/products")
def receipt_products(body: ReceiptIn) -> dict:
    """Kroger products the names on a Kroger receipt could stand for. Saves nothing."""
    return run(get_service().receipt_products, [x.model_dump() for x in body.lines], body.bought)


@app.post("/api/shopping/pick")
def pick_products() -> dict:
    """A Kroger product and a number of packages for each line with none yet. Saves nothing."""
    return run(get_service().pick_products)


@app.get("/api/shopping/{item_id}/search")
def search_products(item_id: int, q: str = Query(min_length=1, max_length=120)) -> dict:
    """Kroger products for one line, found by their own words. What breaks a strict diet is left out and counted."""
    return run(get_service().search_products, item_id, q)


class PickedIn(BaseModel):
    id: int
    product: ProductIn


class PicksIn(BaseModel):
    items: list[PickedIn] = Field(min_length=1, max_length=100)


@app.post("/api/shopping/picked")
def keep_picks(body: PicksIn) -> dict:
    """Puts the ones they agreed to on their lines. The cart is a step of its own."""
    return run(get_service().keep_picks, [i.model_dump(exclude_none=True) for i in body.items])


class ShopChangeIn(BaseModel):
    got: Optional[bool] = None
    removed: bool = False
    product: Optional[ProductIn] = None
    store: Optional[str] = Field(None, max_length=40)  # empty for any store
    for_whom: Optional[str] = Field(None, pattern=r"^(?:|guest|pet:[0-9a-f]{8})$")


@app.patch("/api/shopping/{item_id}")
def change_shopping(item_id: int, body: ShopChangeIn) -> dict:
    return run(get_service().change_shopping, item_id, body.got, body.removed,
               body.product.model_dump() if body.product else None, body.store, body.for_whom)


class NoteIn(BaseModel):
    key: str = Field(min_length=8, max_length=80)
    text: str = Field(min_length=1, max_length=nutrition_butler.LONGEST_NOTE)


@app.get("/api/butler")
def butler_chat() -> dict:
    return run(get_service().butler_chat)


@app.post("/api/butler")
def butler_send(body: NoteIn) -> dict:
    return run(get_service().butler_send, body.key, body.text)


@app.post("/api/butler/{note_id}/again")
def butler_again(note_id: int) -> dict:
    return run(get_service().butler_again, note_id)


@app.delete("/api/butler/{message_id}")
def butler_drop(message_id: int) -> dict:
    return run(get_service().butler_drop, message_id)


Felt = Optional[Annotated[int, Field(ge=1, le=5)]]


class CheckinIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tired: Felt = None
    stress: Felt = None
    sore: Felt = None
    stomach: Felt = None


@app.get("/api/checkin")
def checkins(days: int = Query(14, ge=1, le=90)) -> dict:
    return run(get_service().checkins, days)


@app.put("/api/checkin")
def set_checkin(body: CheckinIn) -> dict:
    return run(get_service().set_checkin, body.model_dump())

# Health records: a record only, see nutrition_records.py --------------------
class MedicineIn(BaseModel):
    name: str = Field(max_length=200)
    how: str = Field("", max_length=400)
    since: Optional[str] = Field(None, max_length=10)
    as_needed: bool = False


class TookIn(BaseModel):
    taken: bool
    day: Optional[str] = Field(None, max_length=10)


class StoppedIn(BaseModel):
    stopped: bool


class SymptomIn(BaseModel):
    what: str = Field(max_length=200)
    how_bad: int
    day: Optional[str] = Field(None, max_length=10)
    note: str = Field("", max_length=600)
    key: str = Field(min_length=8, max_length=64)


class LabIn(BaseModel):
    test: str = Field(max_length=200)
    value: float
    unit: str = Field("", max_length=60)
    low: Optional[float] = None
    high: Optional[float] = None
    day: Optional[str] = Field(None, max_length=10)
    key: str = Field(min_length=8, max_length=64)


class GlucoseIn(BaseModel):
    value: float
    mmol: bool = False
    at: Optional[str] = Field(None, max_length=40)
    moment: str = Field("other", max_length=10)
    key: str = Field(min_length=8, max_length=64)


class RangeIn(BaseModel):
    low: Optional[float] = None
    high: Optional[float] = None
    mmol: bool = False


@app.put("/api/records/range")
def set_glucose_range(body: RangeIn) -> dict:
    return run(get_service().records.set_range, body.low, body.high, body.mmol)


@app.get("/api/records")
def records() -> dict:
    return run(get_service().records.all)


@app.post("/api/records/medicines")
def add_medicine(body: MedicineIn) -> dict:
    return run(get_service().records.save_medicine, body.name, body.how, body.since, None, body.as_needed)


@app.put("/api/records/medicines/{medicine_id}")
def change_medicine(medicine_id: int, body: MedicineIn) -> dict:
    return run(get_service().records.save_medicine, body.name, body.how, body.since, medicine_id, body.as_needed)


@app.put("/api/records/medicines/{medicine_id}/taken")
def took_medicine(medicine_id: int, body: TookIn) -> dict:
    return run(get_service().records.took, medicine_id, body.taken, body.day)


@app.put("/api/records/medicines/{medicine_id}/stopped")
def stop_medicine(medicine_id: int, body: StoppedIn) -> dict:
    return run(get_service().records.stop_medicine, medicine_id, not body.stopped)


@app.post("/api/records/symptoms")
def add_symptom(body: SymptomIn) -> dict:
    return run(get_service().records.add_symptom, body.what, body.how_bad, body.day, body.note, body.key)


@app.post("/api/records/labs")
def add_lab(body: LabIn) -> dict:
    return run(get_service().records.add_lab, body.test, body.value, body.unit, body.low, body.high, body.day, body.key)


@app.post("/api/records/glucose")
def add_glucose(body: GlucoseIn) -> dict:
    return run(get_service().records.add_glucose, body.value, body.mmol, body.at, body.moment, body.key)


class NapIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    minutes: int = Field(ge=5, le=300)
    ended_at: str = Field(min_length=10, max_length=40)
    key: str = Field(min_length=8, max_length=80)


@app.post("/api/records/naps")
def add_nap(body: NapIn) -> dict:
    return run(get_service().records.save_nap, body.minutes, body.ended_at, body.key)


@app.put("/api/records/naps/{nap_id}")
def change_nap(nap_id: int, body: NapIn) -> dict:
    return run(get_service().records.save_nap, body.minutes, body.ended_at, None, nap_id)


@app.get("/api/naps")
def naps(days: int = Query(30, ge=1, le=366)) -> dict:
    return run(get_service().records.naps, days)


@app.delete("/api/records/{kind}/{entry_id}")
def drop_record(kind: str, entry_id: int) -> dict:
    return run(get_service().records.drop, kind, entry_id)


@app.post("/api/records/{kind}/{entry_id}/back")
def bring_back_record(kind: str, entry_id: int) -> dict:
    return run(get_service().records.drop, kind, entry_id, True)


# Keys for Tandoor, Kroger, USDA and Claude. Never returned, only whether each is set.
Service = Literal["tandoor", "kroger", "usda", "claude", "logos"]


@app.get("/api/connections")
def connections() -> dict:
    return run(_keys.status)


class KeysIn(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    fields: dict[str, SecretStr] = Field(min_length=1, max_length=4)


@app.put("/api/connections/{service}")
def save_connection(service: Service, body: KeysIn) -> dict:
    return run(_keys.save, service, {k: v.get_secret_value() for k, v in body.fields.items()})


@app.post("/api/connections/{service}/test")
def test_connection(service: Service) -> dict:
    return run(_keys.check, service)


class NearIn(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    zip: str = Field(pattern=r"^\d{5}$")


def _kroger_stores(zip_code: str) -> dict:
    fields = _keys.get("kroger")
    if not (fields["client_id"] and fields["client_secret"]):
        raise Wrong("Save your Kroger client ID and secret first.")
    return {"stores": _kroger_with(fields).stores(zip_code)}


@app.post("/api/connections/kroger/stores")
def kroger_stores(body: NearIn) -> dict:
    """In the body, so the ZIP code stays out of the logs. It isn't kept."""
    return run(_kroger_stores, body.zip)


@app.delete("/api/connections/{service}")
def clear_connection(service: Service) -> dict:
    return run(_keys.clear, service)


@app.get("/api/suggestions")
def suggestions(everything: bool = False) -> dict:
    """What to eat next, for the health app, by their diet. everything: with what doesn't fit too, apart, under "others"."""
    return run(get_service().suggestions, everything)


@app.get("/api/photo/{key}")
def photo(key: str) -> Response:
    """A suggestion's picture, from Tandoor or Kroger."""
    data, kind = run(get_service().photo, key)
    return Response(data, media_type=kind)


class SuggestionPrefIn(BaseModel):
    key: str = Field(min_length=3, max_length=80, pattern=r"^(recipe|snack|place|kroger):")
    name: str = Field(min_length=1, max_length=200)
    pref: Optional[Literal["hidden", "favorite"]] = None


@app.post("/api/suggestions/pref")
def suggestion_pref(body: SuggestionPrefIn) -> dict:
    return run(get_service().set_suggestion_pref, body.key, body.name, body.pref)


@app.get("/api/recipes")
def find_recipes(q: str = "") -> list:
    return run(get_service().find_recipes, q)


class CookingIn(BaseModel):
    cooking: list[dict]


@app.put("/api/recipes/{recipe_id}/cooking")
def set_recipe_cooking(recipe_id: int, body: CookingIn) -> dict:
    return run(get_service().set_recipe_cooking, recipe_id, body.cooking)


@app.get("/api/cooking-methods")
def find_cooking_methods(q: str = "") -> dict:
    return run(get_service().find_cooking_methods, q)


@app.post("/api/retention/load")
def load_retention(force: bool = False) -> dict:
    """Load (or with force=true, reload) USDA's cooking-loss table."""
    try:
        return get_service().load_retention(force=force)
    except (requests.RequestException, OSError, ValueError, RuntimeError) as e:
        raise HTTPException(status_code=502, detail=f"USDA's table wasn't loaded. {words(e)}") from None


class BatchIn(BaseModel):
    recipe_id: int
    portions: float
    cooked_on: Optional[str] = None
    scale: float = 1.0
    adjustments: list[dict] = []
    notes: Optional[str] = None
    cooking: Optional[list[dict]] = None


@app.post("/api/batches")
def record_batch(body: BatchIn) -> dict:
    return run(get_service().record_batch, body.recipe_id, body.portions, body.cooked_on,
               body.scale, body.adjustments, body.notes, body.cooking)


@app.get("/api/batches")
def list_batches(include_finished: bool = False) -> list:
    return run(get_service().list_batches, include_finished)


class IntakeIn(BaseModel):
    eaten_on: Optional[str] = None
    meal: Optional[str] = None
    batch_id: Optional[int] = None
    portions: Optional[float] = None
    food_id: Optional[int] = None
    grams: Optional[float] = None
    servings: Optional[float] = None
    note: Optional[str] = None
    retention_code: Optional[str] = None
    confirmed: bool = False


@app.post("/api/intake")
def log_intake(body: IntakeIn) -> dict:
    return run(get_service().log_intake, body.eaten_on, body.meal, body.batch_id,
               body.portions, body.food_id, body.grams, body.servings, body.note,
               body.retention_code, body.confirmed)


class ItemIn(BaseModel):
    batch_id: Optional[int] = None
    portions: Optional[float] = Field(None, gt=0, le=100)
    food_id: Optional[int] = None
    grams: Optional[float] = Field(None, gt=0, le=20000)
    retention_code: Optional[str] = None
    pantry_id: Optional[int] = None  # the pantry entry it came out of


class ItemsIn(BaseModel):
    # The phone's own id for this tap; sending it again logs nothing twice.
    key: str = Field(min_length=8, max_length=64)
    items: list[ItemIn] = Field(min_length=1, max_length=30)
    eaten_on: Optional[str] = None
    meal: Optional[Literal["breakfast", "lunch", "dinner", "snack", "drink"]] = None
    confirmed: bool = False
    plan_id: Optional[int] = None  # the planned meal that this is


@app.post("/api/intake/items")
def log_items(body: ItemsIn) -> dict:
    """Log foods from the app. {"logged": false, "question"} means an amount
    looks wrong and nothing was saved; send it again with confirmed=true."""
    return run(get_service().log_items, body.key, [i.model_dump() for i in body.items],
               body.eaten_on, body.meal, body.confirmed, body.plan_id)


@app.delete("/api/intake/{entry_id}/pantry")
def put_back(entry_id: int) -> dict:
    """What logging this took out of the pantry goes back in. It stays logged."""
    return {"back": run(get_service().put_back, f"i{entry_id}")}


@app.get("/api/recent")
def recent() -> dict:
    return run(get_service().recent)


class DayMarkIn(BaseModel):
    finished: Optional[bool] = None


@app.put("/api/day/{day}/finished")
def mark_day(day: str, body: DayMarkIn) -> dict:
    return run(get_service().mark_day, day, body.finished)


@app.get("/api/barcode/{code}")
def barcode(code: str) -> dict:
    return run(get_service().barcode, code)


@app.get("/api/barcode/{code}/package")
def package(code: str) -> dict:
    return run(get_service().package, code)


class BarcodeIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    serving_description: str = Field("1 serving", max_length=60)
    serving_grams: float = Field(gt=0, le=5000)
    nutrients_per_serving: dict[str, float]


@app.get("/api/foods/{food_id}/label")
def food_label(food_id: int) -> dict:
    return run(get_service().food_label, food_id)


@app.put("/api/foods/{food_id}/label")
def correct_food(food_id: int, body: BarcodeIn) -> dict:
    return run(get_service().correct_food, food_id, body.name, body.serving_description, body.serving_grams,
               body.nutrients_per_serving)


@app.put("/api/barcode/{code}")
def save_barcode(code: str, body: BarcodeIn) -> dict:
    return run(get_service().save_barcode, code, body.name, body.serving_description,
               body.serving_grams, body.nutrients_per_serving)


class AmountIn(BaseModel):
    amount: float = Field(gt=0, le=20000)
    confirmed: bool = False


@app.patch("/api/intake/{entry_id}")
def change_intake(entry_id: int, body: AmountIn) -> dict:
    """Portions of something cooked, or grams. {"changed": false, "question"}
    means it looks wrong and nothing changed; send it again with confirmed=true."""
    return run(get_service().change_intake, entry_id, body.amount, body.confirmed)


@app.delete("/api/intake/{entry_id}")
def undo_intake(entry_id: int) -> dict:
    return run(get_service().undo_intake, entry_id)


class GoalIn(BaseModel):
    kind: Literal["gain", "maintain", "lose"]
    rate: float
    target_lb: Optional[float] = None
    sex: Literal["male", "female"]
    birth_year: int
    height_in: float
    activity: Literal["low", "active", "very"]
    trains: bool


@app.get("/api/goal")
def get_goal() -> dict:
    return run(get_service().get_goal)


@app.put("/api/goal")
def set_goal(body: GoalIn) -> dict:
    return run(get_service().set_goal, body.model_dump())


@app.delete("/api/goal")
def clear_goal() -> dict:
    return run(get_service().set_goal, None)


class WeightIn(BaseModel):
    weight_lb: float
    date: Optional[str] = None
    confirmed: bool = False
    key: Optional[str] = Field(None, min_length=8, max_length=64)


@app.post("/api/weight")
def log_weight(body: WeightIn) -> dict:
    return run(get_service().log_weight, body.weight_lb, body.date, body.confirmed, body.key)


@app.delete("/api/weight/{entry_id}")
def undo_weight(entry_id: int) -> dict:
    return run(get_service().undo_weight, entry_id)


@app.get("/api/day")
def get_day(date: Optional[str] = None, by_food: bool = False) -> dict:
    return run(get_service().get_day, date, by_food)


@app.get("/api/period")
def get_period(start: Optional[str] = None, end: Optional[str] = None) -> dict:
    return run(get_service().get_period, start, end)


@app.get("/api/nutrient-history")
def nutrient_history(days: int = Query(90, ge=1, le=92)) -> dict:
    return run(get_service().nutrient_history, days)


# Voice (Home Assistant). Always HTTP 200 with {"ok", "speech"}, so an Assist
# intent can speak the reply whatever happened; a server error is still 500.
class VoiceLogIn(BaseModel):
    recipe: str
    portions: float = 1.0
    # A share of the batch instead of a portion count: "a third of what I
    # made" is fraction 0.333 of "batch", "half of what's left" 0.5 of "left".
    fraction: Optional[float] = None
    of: Optional[str] = None


@app.post("/api/voice/log")
def voice_log(body: VoiceLogIn) -> dict:
    return get_service().voice_log(body.recipe, body.portions, body.fraction, body.of)


@app.post("/api/voice/undo")
def voice_undo() -> dict:
    return get_service().voice_undo()


@app.get("/api/voice/today")
def voice_today() -> dict:
    return get_service().voice_today()


@app.post("/api/influx/sync")
def sync_influx(start: str, end: str) -> dict:
    """Rewrite NutritionDaily for a date range (after a restore, or after
    editing the database by hand)."""
    return run(get_service().sync_range, start, end)


# MCP last: FastAPI's own routes match first, the MCP app serves /mcp.
app.mount("/", mcp_app)


class AppWins:
    """What the phone app logs is celebrated in the app, not through Butler:
    quests won by a request from health-app go back in its response."""

    def __init__(self, inner):
        self.inner = inner

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or (b"x-from-app", b"1") not in scope["headers"]:
            return await self.inner(scope, receive, send)
        won: list[dict] = []
        token = questing.APP_WINS.set(won)

        async def with_wins(message):
            if won and message["type"] == "http.response.start":
                said = {"titles": [t for w in won for t in w["titles"]], "level": max((w["level"] or 0 for w in won)) or None}
                message = {**message, "headers": [*message["headers"], (b"x-quests-won", quote(json.dumps(said)).encode())]}
            await send(message)

        try:
            await self.inner(scope, receive, with_wins)
        finally:
            questing.APP_WINS.reset(token)


app.add_middleware(AppWins)
app.add_middleware(BearerTokenMiddleware,
                   skip=is_oauth_path if auth is not None else None)
