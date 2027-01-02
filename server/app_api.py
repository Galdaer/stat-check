"""What a phone app talks to: screens built from Stat Check and the food service.

It analyzes nothing, and stores only the built-in login. It holds both API
keys, so a phone never sees them. See docs/APP_SERVER.md.
"""

from __future__ import annotations

import base64
import logging
import os
import re
from datetime import datetime
from pathlib import Path as FilePath
from typing import Annotated, Literal, Optional
from zoneinfo import ZoneInfo

import requests
from fastapi import FastAPI, HTTPException, Path, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, SecretStr

import health_app_core as core
import notices
import report as reports
import phone_health
import scale
from accounts import Accounts, Refused, Unavailable, new_secret
from garmin_link import GarminLink
from health_app_guard import Guard
from health_app_token import SignInUnavailable, TokenCheck
from settings_pages import SettingsPages
from sign_in import SignIn, otpauth

logger = logging.getLogger("stat-check-app")
# Web pages of your own to serve, if any. None come with this.
STATIC = os.environ.get("HEALTH_APP_STATIC", "")
TZ = ZoneInfo(os.environ.get("HEALTH_APP_TZ") or os.environ.get("HEALTH_METRICS_TZ") or "UTC")


def client(name: str, url_env: str, headers: dict):
    base = os.environ.get(url_env, "").rstrip("/")

    def call(method: str, path: str, params: Optional[dict], body: Optional[dict]):
        try:
            r = requests.request(method, base + path, params=params, json=body,
                                 headers=headers, timeout=20)
        except requests.RequestException:
            raise core.Upstream(0, f"{name} didn't answer.") from None
        if not r.ok:
            try:
                detail = r.json().get("detail")
            except ValueError:
                detail = None
            raise core.Upstream(r.status_code, detail if isinstance(detail, str)
                                else f"{name} returned an error ({r.status_code}).")
        won, wins = r.headers.get("X-Quests-Won"), core.WINS.get()
        if won and wins is not None:
            wins.append(won)
        return r.json()

    return call


stat = client("Stat Check", "HEALTH_API_URL", {"X-API-Key": os.environ.get("HEALTH_API_KEY", "")})
food = client("The nutrition service", "NUTRITION_API_URL",
              {"Authorization": f"Bearer {os.environ.get('NUTRITION_API_TOKEN', '')}", "X-From-App": "1"})

app = FastAPI(title="health-app", docs_url=None, redoc_url=None, openapi_url=None)


def now() -> datetime:
    return datetime.now(TZ)


def passed_on(e: core.Upstream) -> HTTPException:
    """Its 4xx explains what was wrong with the entry; anything else is a
    failure between the services."""
    return HTTPException(e.status if 400 <= e.status < 500 and e.status not in (401, 403) else 502, e.detail)


def change(fn, *args):
    try:
        return fn(*args)
    except core.Upstream as e:
        raise passed_on(e) from None


@app.exception_handler(core.Upstream)
def not_answered(_request: Request, e: core.Upstream) -> JSONResponse:
    """For a page that is nothing without this one answer, such as a recipe."""
    said = passed_on(e)
    return JSONResponse({"detail": said.detail}, said.status_code)


@app.exception_handler(RequestValidationError)
def not_valid(_request: Request, e: RequestValidationError) -> JSONResponse:
    """FastAPI's own answer repeats what was sent, which may be a key."""
    return JSONResponse({"detail": [{k: x[k] for k in ("type", "loc", "msg")} for x in e.errors()]}, 422)


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.get("/api/today")
def today() -> dict:
    return core.today_screen(stat, food, now())


@app.get("/api/sleep")
def sleep() -> dict:
    return core.sleep_screen(stat, now(), food)


@app.get("/api/readiness")
def readiness() -> dict:
    return core.readiness_screen(stat, now())


@app.get("/api/battery")
def battery() -> dict:
    return core.battery_screen(stat, now())


@app.get("/api/stress")
def stress() -> dict:
    return core.stress_screen(stat, now())


@app.get("/api/moving")
def moving() -> dict:
    return core.moving_screen(stat, food, now())


@app.get("/api/effects")
def effects() -> dict:
    return core.effects_screen(stat, now())


@app.get("/api/workout/{activity}/recovery")
def recovery(activity: str = Path(pattern=r"^\d{1,20}$")) -> dict:
    """How far heart rate fell in the minute after a workout's highest."""
    return change(stat, "GET", "/health-heart-rate-recovery", {"activity_id": activity}, None)


@app.get("/api/report")
def doctor_report(days: int = 90) -> dict:
    """What to bring to an appointment. The app draws the pages."""
    if days not in reports.LENGTHS:
        raise HTTPException(422, "days must be 30, 90, 180 or 365")
    return reports.report(stat, food, now(), days)


@app.get("/api/breathing")
def breathing() -> dict:
    return core.breathing_screen(stat, now())


@app.get("/api/trends")
def trends(metric: Literal["hrv", "rhr", "sleep", "steps"] = "hrv", period: int = 28) -> dict:
    if period not in core.PERIODS:
        raise HTTPException(422, "period must be 28, 56 or 90")
    return core.trends_screen(stat, now(), metric, period)


@app.get("/api/patterns")
def patterns(period: int = 90) -> dict:
    if period not in core.PERIODS:
        raise HTTPException(422, "period must be 28, 56 or 90")
    return core.patterns_screen(stat, now(), period)


@app.get("/api/food")
def food_days() -> dict:
    return core.food_screen(food, now(), stat)


@app.get("/api/nutrients")
def nutrients() -> dict:
    return core.nutrients_screen(food, now())


@app.get("/api/heart")
def heart() -> dict:
    return core.heart_screen(stat, food, now())


@app.get("/api/log")
def log() -> dict:
    return core.log_screen(stat, food, now())


@app.get("/api/morning")
def morning() -> dict:
    return core.morning(stat, food, now())

@app.get("/api/widget")
def widget(stats: str = Query("", max_length=200), also: str = Query("", max_length=40)) -> dict:
    return core.widget_screen(stat, food, now(), stats.split(","), also.split(","))


@app.get("/api/alerts")
def phone_alerts(kinds: str = Query("", max_length=100)) -> dict:
    return notices.notices(stat, food, now(), kinds.split(","))

@app.get("/api/records")
def records() -> dict:
    return core.records_screen(stat, food, now())


# The food service checks what is in each of these.
@app.post("/api/records/{kind}")
def add_record(kind: Literal["medicines", "symptoms", "labs", "glucose", "naps"], body: dict) -> dict:
    return change(food, "POST", f"/api/records/{kind}", None, body)


@app.put("/api/records/range")
def set_glucose_range(body: dict) -> dict:
    return change(food, "PUT", "/api/records/range", None, body)


@app.put("/api/records/naps/{nap_id}")
def change_nap(nap_id: int, body: dict) -> dict:
    return change(food, "PUT", f"/api/records/naps/{nap_id}", None, body)


@app.put("/api/records/medicines/{medicine_id}")
def change_medicine(medicine_id: int, body: dict) -> dict:
    return change(food, "PUT", f"/api/records/medicines/{medicine_id}", None, body)


@app.put("/api/records/medicines/{medicine_id}/{what}")
def mark_medicine(medicine_id: int, what: Literal["taken", "stopped"], body: dict) -> dict:
    return change(food, "PUT", f"/api/records/medicines/{medicine_id}/{what}", None, body)


@app.delete("/api/records/{kind}/{entry_id}")
def drop_record(kind: Literal["symptoms", "labs", "glucose", "naps"], entry_id: int) -> dict:
    return change(food, "DELETE", f"/api/records/{kind}/{entry_id}", None, None)


@app.post("/api/records/{kind}/{entry_id}/back")
def bring_back_record(kind: Literal["symptoms", "labs", "glucose", "naps"], entry_id: int) -> dict:
    return change(food, "POST", f"/api/records/{kind}/{entry_id}/back", None, None)


class NoteToClaudeIn(BaseModel):
    key: str = Field(min_length=8, max_length=80)
    text: str = Field(min_length=1, max_length=2000)


@app.get("/api/butler")
def butler() -> dict:
    return dated(change(food, "GET", "/api/butler", None, None))


@app.post("/api/butler")
def butler_send(body: NoteToClaudeIn) -> dict:
    return change(food, "POST", "/api/butler", None, body.model_dump())


@app.post("/api/butler/{note_id}/again")
def butler_again(note_id: int) -> dict:
    return change(food, "POST", f"/api/butler/{note_id}/again", None, None)


@app.delete("/api/butler/{message_id}")
def butler_drop(message_id: int) -> dict:
    return change(food, "DELETE", f"/api/butler/{message_id}", None, None)


Felt = Optional[Annotated[int, Field(ge=1, le=5)]]


class CheckinIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tired: Felt = None
    stress: Felt = None
    sore: Felt = None
    stomach: Felt = None


@app.put("/api/checkin")
def checkin(body: CheckinIn) -> dict:
    return change(food, "PUT", "/api/checkin", None, body.model_dump())


@app.get("/api/suggestions")
def suggestions(everything: bool = False) -> dict:
    return core.suggestions_screen(food, now(), os.environ.get("HEALTH_APP_TANDOOR_URL", ""), everything)


class PrefIn(BaseModel):
    key: str = Field(min_length=3, max_length=80)
    name: str = Field(min_length=1, max_length=200)
    pref: Optional[Literal["hidden", "favorite"]] = None


PICTURES = {"image/jpeg", "image/png", "image/webp"}


@app.get("/api/photo/{key}")
def photo(key: str = Path(pattern=r"^(recipe:t\d{1,10}|kroger:\d{1,14}|place:[a-z0-9-]{1,40}(\.[0-9a-f]{8})?)$")) -> Response:
    """A suggestion's picture, so the phone only ever talks to this server."""
    try:
        r = requests.get(f"{os.environ.get('NUTRITION_API_URL', '').rstrip('/')}/api/photo/{key}", timeout=20,
                         headers={"Authorization": f"Bearer {os.environ.get('NUTRITION_API_TOKEN', '')}"})
    except requests.RequestException:
        raise HTTPException(502, "The nutrition service didn't answer.") from None
    kind = r.headers.get("Content-Type", "").split(";")[0]
    if not r.ok or kind not in PICTURES:
        raise HTTPException(404, "No picture")
    return Response(r.content, media_type=kind, headers={"Cache-Control": "private, max-age=604800",
                                                         "X-Content-Type-Options": "nosniff"})


class OwnPlaceIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    place: str = Field(min_length=1, max_length=60)
    order: str = Field(min_length=1, max_length=200)
    energy_kcal: float = Field(ge=0, le=5000)
    protein_g: Optional[float] = Field(None, ge=0, le=500)
    sodium_mg: Optional[float] = Field(None, ge=0, le=20000)


@app.post("/api/places")
def add_own_place(body: OwnPlaceIn) -> dict:
    return change(food, "POST", "/api/places", None, body.model_dump())


@app.get("/api/restaurant")
def restaurant(name: str = Query(min_length=1, max_length=60)) -> dict:
    return change(food, "GET", "/api/restaurant", {"name": name}, None)


class ChartIn(BaseModel):
    pdf: str = Field(min_length=8, max_length=7_000_000)


@app.post("/api/restaurant/chart")
def bring_chart(body: ChartIn) -> dict:
    return change(food, "POST", "/api/restaurant/chart", None, body.model_dump())


@app.delete("/api/places/{own_id}")
def drop_own_place(own_id: str = Path(pattern=r"^[0-9a-f]{8}$")) -> dict:
    return change(food, "DELETE", f"/api/places/{own_id}", None, None)


@app.post("/api/suggestions/pref")
def suggestion_pref(body: PrefIn) -> dict:
    return change(food, "POST", "/api/suggestions/pref", None, body.model_dump())


@app.get("/api/recent")
def recent() -> dict:
    return change(core.recent_foods, food, now())


@app.get("/api/foods")
def foods(q: str = Query(min_length=2, max_length=80)) -> dict:
    return change(core.find_foods, food, q)


@app.get("/api/foods/{food_id}")
def one_food(food_id: int) -> dict:
    return change(core.one_food, food, food_id)


class ItemIn(BaseModel):
    batch_id: Optional[int] = None
    portions: Optional[float] = Field(None, gt=0, le=100)
    food_id: Optional[int] = None
    grams: Optional[float] = Field(None, gt=0, le=20000)
    retention_code: Optional[str] = Field(None, max_length=10)
    pantry_id: Optional[int] = Field(None, ge=1)  # the pantry entry it came out of


class EatenIn(BaseModel):
    key: str = Field(min_length=8, max_length=64)
    items: list[ItemIn] = Field(min_length=1, max_length=30)
    eaten_on: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    meal: Optional[Literal["breakfast", "lunch", "dinner", "snack", "drink"]] = None
    confirmed: bool = False
    plan_id: Optional[int] = Field(None, ge=1)  # the planned meal that this is


@app.post("/api/eaten")
def eaten(body: EatenIn) -> dict:
    return change(food, "POST", "/api/intake/items", None, body.model_dump(exclude_none=True))


class AteIn(BaseModel):
    amount: float = Field(gt=0, le=20000)  # portions of something cooked, or grams
    confirmed: bool = False


@app.patch("/api/eaten/{entry_id}")
def ate_instead(entry_id: int, body: AteIn) -> dict:
    return change(food, "PATCH", f"/api/intake/{entry_id}", None, body.model_dump())


@app.delete("/api/eaten/{entry_id}")
def not_eaten(entry_id: int) -> dict:
    return change(food, "DELETE", f"/api/intake/{entry_id}", None, None)


@app.delete("/api/eaten/{entry_id}/pantry")
def put_back(entry_id: int) -> dict:
    return change(food, "DELETE", f"/api/intake/{entry_id}/pantry", None, None)


class FinishedIn(BaseModel):
    finished: Optional[bool] = None


@app.post("/api/days/{day}/finished")
def finish_day(body: FinishedIn, day: str = Path(pattern=r"^\d{4}-\d{2}-\d{2}$")) -> dict:
    return change(food, "PUT", f"/api/day/{day}/finished", None, body.model_dump())


@app.get("/api/goal")
def goal() -> dict:
    return core.goal_screen(food, now())


class GoalIn(BaseModel):
    kind: Literal["gain", "maintain", "lose"]
    rate: float = Field(ge=0, le=1)
    target_lb: Optional[float] = Field(None, ge=60, le=700)
    sex: Literal["male", "female"]
    birth_year: int = Field(ge=1900, le=2100)
    height_in: float = Field(gt=0, le=120)
    activity: Literal["low", "active", "very"]
    trains: bool


@app.post("/api/goal")
def set_goal(body: GoalIn) -> dict:
    return change(food, "PUT", "/api/goal", None, body.model_dump())


@app.delete("/api/goal")
def clear_goal() -> dict:
    return change(food, "DELETE", "/api/goal", None, None)


class WeightIn(BaseModel):
    key: str = Field(min_length=8, max_length=64)
    weight_lb: float = Field(ge=60, le=700)
    date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    confirmed: bool = False


@app.post("/api/weight")
def add_weight(body: WeightIn) -> dict:
    return change(food, "POST", "/api/weight", None, body.model_dump())


@app.delete("/api/weight/{entry_id}")
def remove_weight(entry_id: int) -> dict:
    return change(food, "DELETE", f"/api/weight/{entry_id}", None, None)


Barcode = Path(pattern=r"^\d{8,14}$")


@app.get("/api/barcode/{code}")
def barcode(code: str = Barcode) -> dict:
    return change(food, "GET", f"/api/barcode/{code}", None, None)


@app.get("/api/barcode/{code}/package")
def package(code: str = Barcode) -> dict:
    return change(food, "GET", f"/api/barcode/{code}/package", None, None)


class LabelIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    serving_description: str = Field("1 serving", max_length=60)
    serving_grams: float = Field(gt=0, le=5000)
    nutrients_per_serving: dict[str, float]


@app.get("/api/foods/{food_id}/label")
def food_label(food_id: int) -> dict:
    """What a food they added says on its label, to check or correct."""
    return change(food, "GET", f"/api/foods/{food_id}/label", None, None)


@app.put("/api/foods/{food_id}/label")
def correct_food(food_id: int, body: LabelIn) -> dict:
    return change(food, "PUT", f"/api/foods/{food_id}/label", None, body.model_dump())


@app.post("/api/barcode/{code}")
def save_barcode(body: LabelIn, code: str = Barcode) -> dict:
    return change(food, "PUT", f"/api/barcode/{code}", None, body.model_dump())


class ReadingIn(BaseModel):
    posture: Literal["sitting", "standing"]
    systolic: int = Field(ge=60, le=260)
    diastolic: int = Field(ge=30, le=160)
    pulse: int = Field(ge=30, le=220)
    # Set by the phone, so sending the same reading again after a lost
    # connection overwrites it instead of logging it twice.
    timestamp: AwareDatetime


@app.post("/api/strap")
def add_strap_reading(body: dict) -> dict:
    """A chest strap reading the phone took over Bluetooth. Stat Check checks what's in it."""
    return change(stat, "POST", "/health-strap-reading", None, body)


@app.post("/api/readings")
def add_reading(body: ReadingIn) -> dict:
    if body.diastolic >= body.systolic:
        raise HTTPException(422, "Diastolic must be lower than systolic.")
    return change(stat, "POST", "/heart-vitals", None, body.model_dump(mode="json"))


@app.delete("/api/readings/{posture}")
def delete_reading(posture: Literal["sitting", "standing"], timestamp: str) -> dict:
    return change(core.delete_reading, stat, posture, timestamp)


class NoteIn(BaseModel):
    text: str = Field(min_length=1, max_length=500)
    date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    end_date: Optional[str] = Field(None, pattern=r"^\d{4}-\d{2}-\d{2}$")


NoteId = Path(pattern=r"^\d{1,20}$")


@app.post("/api/notes")
def add_note(body: NoteIn) -> dict:
    return change(stat, "POST", "/annotation", None, body.model_dump())


@app.patch("/api/notes/{note_id}")
def edit_note(body: NoteIn, note_id: str = NoteId) -> dict:
    return change(stat, "PATCH", f"/annotation/{note_id}", None, body.model_dump())


@app.delete("/api/notes/{note_id}")
def delete_note(note_id: str = NoteId) -> dict:
    return change(stat, "DELETE", f"/annotation/{note_id}", None, None)


# Drinks, the meal plan, pantry, shopping and settings are the food service's; these
# check the shape of what the phone sends and pass it on.
Day = Annotated[str, Field(pattern=r"^\d{4}-\d{2}-\d{2}$")]
Key = Annotated[str, Field(min_length=8, max_length=64)]


def dated(got: dict) -> dict:
    return {**got, "today": now().date().isoformat(), "loaded_at": now().isoformat()}


@app.get("/api/water")
def water() -> dict:
    return dated(change(food, "GET", "/api/water", {"days": 7}, None))


class WaterIn(BaseModel):
    key: Key
    ml: float = Field(ge=1, le=3000)
    day: Optional[Day] = None


@app.post("/api/water")
def add_water(body: WaterIn) -> dict:
    return change(food, "POST", "/api/water", None, body.model_dump(exclude_none=True))


@app.delete("/api/water/{water_id}")
def drop_water(water_id: int) -> dict:
    return change(food, "DELETE", f"/api/water/{water_id}", None, None)


@app.get("/api/quests")
def quests() -> dict:
    return dated(change(food, "GET", "/api/quests", None, None))


class RewardIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    cost: int = Field(ge=10, le=20000)


@app.put("/api/quests/reward")
def set_reward(body: RewardIn) -> dict:
    return change(food, "PUT", "/api/quests/reward", None, body.model_dump())


@app.post("/api/quests/reward/{reward_id}/claim")
def claim_reward(reward_id: int) -> dict:
    return change(food, "POST", f"/api/quests/reward/{reward_id}/claim", None, None)


@app.get("/api/supplements")
def supplements() -> dict:
    return dated(change(food, "GET", "/api/supplements", None, None))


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
    return change(food, "POST", "/api/supplements", None, body.model_dump())


@app.put("/api/supplements/{supplement_id}")
def change_supplement(supplement_id: int, body: SupplementIn) -> dict:
    return change(food, "PUT", f"/api/supplements/{supplement_id}", None, body.model_dump())


@app.delete("/api/supplements/{supplement_id}")
def stop_supplement(supplement_id: int) -> dict:
    return change(food, "DELETE", f"/api/supplements/{supplement_id}", None, None)


class TakenIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ids: list[int] = Field(min_length=1, max_length=40)
    day: Optional[Day] = None


@app.post("/api/supplements/taken")
def take_supplements(body: TakenIn) -> dict:
    return change(food, "POST", "/api/supplements/taken", None, body.model_dump(exclude_none=True))


@app.delete("/api/supplements/taken/{entry_id}")
def untake_supplement(entry_id: int) -> dict:
    return change(food, "DELETE", f"/api/supplements/taken/{entry_id}", None, None)


@app.get("/api/plan")
def plan(days: int = Query(7, ge=1, le=14)) -> dict:
    return core.with_recipe_urls(dated(change(food, "GET", "/api/week", {"days": days}, None)), os.environ.get("HEALTH_APP_TANDOOR_URL", ""))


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


@app.get("/api/recipe-units")
def recipe_units() -> dict:
    return change(food, "GET", "/api/recipe-units", None, None)


@app.post("/api/recipe/{tandoor_id}/ingredients")
def change_ingredients(body: IngredientsIn, tandoor_id: int = Path(ge=1, le=9_999_999_999)) -> dict:
    return change(food, "POST", f"/api/recipe-page/{tandoor_id}/ingredients", None, body.model_dump(exclude_unset=True))


@app.get("/api/recipe/{tandoor_id}")
def recipe(tandoor_id: int = Path(ge=1, le=9_999_999_999)) -> dict:
    return core.recipe_screen(food, now(), tandoor_id, os.environ.get("HEALTH_APP_TANDOOR_URL", ""))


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


@app.post("/api/recipe")
def write_recipe(body: RecipeTextIn) -> dict:
    return change(food, "POST", "/api/recipe-page", None, body.model_dump())


@app.post("/api/recipe/from-link")
def recipe_from_link(body: RecipeLinkIn) -> dict:
    return change(food, "POST", "/api/recipe-page/from-link", None, body.model_dump())


@app.put("/api/recipe/{tandoor_id}")
def change_recipe(body: RecipeChangeIn, tandoor_id: int = Path(ge=1, le=9_999_999_999)) -> dict:
    return change(food, "PUT", f"/api/recipe-page/{tandoor_id}", None, body.model_dump(exclude_unset=True))


class PictureIn(BaseModel):
    """A picture's address, or a photo in base64. With neither, the recipe has none."""
    model_config = ConfigDict(extra="forbid")
    url: Optional[str] = Field(None, min_length=8, max_length=4096, pattern=r"^https?://\S+$")
    photo: Optional[str] = Field(None, min_length=100, max_length=14_000_000)


@app.get("/api/recipe/{tandoor_id}/needs")
def recipe_needs(tandoor_id: int = Path(ge=1, le=9_999_999_999), times: float = Query(1, gt=0, le=50)) -> dict:
    return change(food, "GET", f"/api/recipe-page/{tandoor_id}/needs", {"times": times}, None)


@app.get("/api/recipe/{tandoor_id}/pictures")
def recipe_pictures(tandoor_id: int = Path(ge=1, le=9_999_999_999)) -> dict:
    return change(food, "GET", f"/api/recipe-page/{tandoor_id}/pictures", None, None)


@app.put("/api/recipe/{tandoor_id}/picture")
def set_recipe_picture(body: PictureIn, tandoor_id: int = Path(ge=1, le=9_999_999_999)) -> dict:
    return change(food, "PUT", f"/api/recipe-page/{tandoor_id}/picture", None, body.model_dump())


@app.delete("/api/recipe/{tandoor_id}")
def delete_recipe(tandoor_id: int = Path(ge=1, le=9_999_999_999)) -> dict:
    return change(food, "DELETE", f"/api/recipe-page/{tandoor_id}", None, None)


class TagIn(BaseModel):
    """A tag on every recipe that has it: another name for it, or none to take it off."""
    model_config = ConfigDict(extra="forbid")
    tag: str = Field(min_length=1, max_length=128)
    to: Optional[str] = Field(None, min_length=1, max_length=64, pattern=r"\S")


@app.put("/api/recipe-tags")
def change_tag(body: TagIn) -> dict:
    return change(food, "PUT", "/api/recipe-tags", None, body.model_dump())


@app.get("/api/plan-ideas")
def plan_ideas(days: int = Query(7, ge=1, le=14), meals: list[str] = Query(["Lunch", "Dinner"], max_length=8),
               use: list[str] = Query([], max_length=8), seed: int = Query(0, ge=0, le=1_000_000), drinks: bool = False) -> dict:
    """drinks: the app can show a glass of something, which has no recipe. Before 1.59 it couldn't."""
    return change(food, "GET", "/api/plan-ideas", {"days": days, "meals": meals, "use": use, "seed": seed, "drinks": drinks}, None)


@app.get("/api/match")
def unmatched() -> dict:
    return change(food, "GET", "/api/match", None, None)


class GramsIn(BaseModel):
    text: str = Field(max_length=500)
    food_id: int


@app.post("/api/match/grams")
def match_grams(body: GramsIn) -> dict:
    return change(food, "POST", "/api/match/grams", None, body.model_dump())


@app.get("/api/match/{tandoor_id}")
def match_recipe(tandoor_id: int) -> dict:
    return change(food, "GET", f"/api/match/{tandoor_id}", None, None)


class MatchLineIn(BaseModel):
    text: str = Field(min_length=1, max_length=500)
    food_id: int
    grams: float = Field(gt=0, le=50_000)


class MatchIn(BaseModel):
    servings: float = Field(gt=0, le=200)
    lines: list[MatchLineIn] = Field(min_length=1, max_length=80)


@app.post("/api/match/{tandoor_id}")
def save_match(tandoor_id: int, body: MatchIn) -> dict:
    return change(food, "POST", f"/api/match/{tandoor_id}", None, body.model_dump())


@app.get("/api/dishes")
def dishes() -> dict:
    got = change(food, "GET", "/api/dishes", None, None)
    for d in got["dishes"]:
        d["photo"] = f"recipe:t{d['tandoor_id']}" if d.get("has_picture") else None
    return {**got, "can_add": True}


class PlanIn(BaseModel):
    date: Day
    meal: str = Field(min_length=1, max_length=64)
    tandoor_id: Optional[int] = None
    title: str = Field("", max_length=64)
    servings: float = Field(1, gt=0, le=50)
    note: Optional[str] = Field(None, max_length=1000)
    food_id: Optional[int] = None
    grams: Optional[float] = Field(None, gt=0, le=5000)
    retention_code: Optional[str] = Field(None, max_length=20)


@app.post("/api/plan")
def plan_meal(body: PlanIn) -> dict:
    return change(food, "POST", "/api/meal-plan", None, body.model_dump())


class PlanChangeIn(BaseModel):
    date: Optional[Day] = None
    meal: Optional[str] = Field(None, max_length=64)
    tandoor_id: Optional[int] = None
    title: Optional[str] = Field(None, max_length=64)
    servings: Optional[float] = Field(None, gt=0, le=50)
    food_id: Optional[int] = None
    grams: Optional[float] = Field(None, gt=0, le=5000)
    retention_code: Optional[str] = Field(None, max_length=20)


class PlansIn(BaseModel):
    meals: list[PlanIn] = Field(min_length=1, max_length=80)


@app.post("/api/plan/many")
def plan_many(body: PlansIn) -> dict:
    return change(food, "POST", "/api/meal-plan/many", None, body.model_dump())


@app.patch("/api/plan/{plan_id}")
def change_plan(plan_id: int, body: PlanChangeIn) -> dict:
    return change(food, "PATCH", f"/api/meal-plan/{plan_id}", None, body.model_dump(exclude_none=True))


class PlanEatenIn(BaseModel):
    """That a planned meal was eaten, when what it was is in the log already."""
    eaten: bool = True
    day: Optional[Day] = None


@app.put("/api/plan/{plan_id}/eaten")
def plan_eaten(plan_id: int, body: PlanEatenIn) -> dict:
    return change(food, "PUT", f"/api/meal-plan/{plan_id}/eaten", None, body.model_dump())


class EatPlannedIn(BaseModel):
    key: str = Field(min_length=8, max_length=50)
    day: Optional[Day] = None


class EatMealIn(EatPlannedIn):
    meal: str = Field(min_length=1, max_length=64)


@app.post("/api/plan/eaten")
def eat_meal(body: EatMealIn) -> dict:
    """Logs every part of a planned meal. Parts only the person can put into words are in not_logged."""
    return change(food, "POST", "/api/meal-plan/eaten", None, body.model_dump())


@app.post("/api/plan/{plan_id}/eaten")
def eat_planned(plan_id: int, body: EatPlannedIn) -> dict:
    """Logs it as planned, at its own meal. {"logged": false} when only the person can say what it was."""
    return change(food, "POST", f"/api/meal-plan/{plan_id}/eaten", None, body.model_dump())


@app.delete("/api/plan/{plan_id}/eaten")
def not_eaten_planned(plan_id: int) -> dict:
    return change(food, "DELETE", f"/api/meal-plan/{plan_id}/eaten", None, None)


@app.delete("/api/plan/{plan_id}")
def remove_plan(plan_id: int) -> dict:
    return change(food, "DELETE", f"/api/meal-plan/{plan_id}", None, None)


class CookedIn(BaseModel):
    key: Key
    recipe_id: int
    portions: float = Field(gt=0, le=50)
    scale: float = Field(1, gt=0, le=20)
    cooked_on: Optional[Day] = None
    frozen: float = Field(0, ge=0, le=50)
    room_temp: float = Field(0, ge=0, le=50)


@app.post("/api/cooked")
def cooked(body: CookedIn) -> dict:
    return change(food, "POST", "/api/cooked", None, body.model_dump(exclude_none=True))


@app.get("/api/leftovers")
def leftovers() -> dict:
    return dated({"batches": change(food, "GET", "/api/batches", None, None)})


class LeftoverIn(BaseModel):
    finished: bool


@app.post("/api/leftovers/{batch_id}")
def finish_leftover(batch_id: int, body: LeftoverIn) -> dict:
    return change(food, "PUT", f"/api/batches/{batch_id}/finished", None, body.model_dump())


class FrozenIn(BaseModel):
    portions: float = Field(ge=0, le=50)


@app.put("/api/leftovers/{batch_id}/frozen")
def freeze_leftover(batch_id: int, body: FrozenIn) -> dict:
    return change(food, "PUT", f"/api/batches/{batch_id}/frozen", None, body.model_dump())


class LeftIn(BaseModel):
    fridge: float = Field(ge=0, le=50)
    frozen: float = Field(ge=0, le=50)
    room_temp: float = Field(ge=0, le=50)


@app.put("/api/leftovers/{batch_id}/left")
def leftover_left(batch_id: int, body: LeftIn) -> dict:
    return change(food, "PUT", f"/api/batches/{batch_id}/left", None, body.model_dump())


@app.get("/api/pantry")
def pantry() -> dict:
    return dated(change(food, "GET", "/api/pantry", None, None))


class StockIn(BaseModel):
    food: str = Field(min_length=1, max_length=128)
    amount: float = Field(gt=0, lt=1_000_000)
    unit: str = Field("", max_length=128)
    location: str = Field(min_length=1, max_length=64)
    use_by: Optional[Day] = None
    code: Optional[str] = Field(None, pattern=r"^\d{8,14}$")


@app.post("/api/pantry")
def stock(body: StockIn) -> dict:
    return change(food, "POST", "/api/pantry", None, body.model_dump(exclude_none=True))


class ThawIn(BaseModel):
    all_of_it: bool = False
    amount: Optional[float] = Field(None, gt=0, lt=1_000_000)  # in the bag's own unit


@app.post("/api/thaw/{entry_id}")
def thawed(entry_id: int, body: ThawIn) -> dict:
    return change(food, "POST", f"/api/thaw/{entry_id}", None, body.model_dump(exclude_none=True))


class PantryChangeIn(BaseModel):
    entry_id: int
    amount: Optional[float] = Field(None, ge=0, lt=1_000_000)
    location: Optional[str] = Field(None, max_length=64)
    use_by: Optional[str] = Field(None, pattern=r"^(\d{4}-\d\d-\d\d)?$")


class PantryChangesIn(BaseModel):
    changes: list[PantryChangeIn] = Field(min_length=1, max_length=60)


@app.patch("/api/pantry")
def change_pantry(body: PantryChangesIn) -> dict:
    return change(food, "PATCH", "/api/pantry", None, body.model_dump(exclude_none=True))


@app.get("/api/shopping")
def shopping() -> dict:
    return dated(change(food, "GET", "/api/shopping", None, None))


class ShopIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    amount: str = Field("", max_length=120)
    store: Optional[str] = Field(None, max_length=40)
    upc: Optional[str] = Field(None, pattern=r"^\d{8,14}$")


@app.post("/api/shopping")
def add_shopping(body: ShopIn) -> dict:
    return dated(change(food, "POST", "/api/shopping", None, body.model_dump()))


@app.post("/api/shopping/from-plan")
def shop_for_plan() -> dict:
    return dated(change(food, "POST", "/api/shopping/from-plan", {"days": 7}, None))


@app.post("/api/shopping/aisles")
def find_aisles() -> dict:
    return dated(change(food, "POST", "/api/shopping/aisles", None, None))


class ReceiptIn(BaseModel):
    lines: list[dict] = Field(min_length=1, max_length=60)  # checked by the food service
    bought: Optional[str] = Field(None, max_length=10)


@app.post("/api/receipt/products")
def receipt_products(body: ReceiptIn) -> dict:
    return change(food, "POST", "/api/receipt/products", None, {"lines": body.lines, "bought": body.bought})


@app.post("/api/shopping/pick")
def pick_products() -> dict:
    return change(food, "POST", "/api/shopping/pick", None, None)


@app.get("/api/shopping/{item_id}/search")
def search_products(item_id: int, q: str = Query(min_length=1, max_length=120)) -> dict:
    return change(food, "GET", f"/api/shopping/{item_id}/search", {"q": q}, None)


class PicksIn(BaseModel):
    items: list[dict] = Field(min_length=1, max_length=100)  # checked by the food service


@app.post("/api/shopping/picked")
def keep_picks(body: PicksIn) -> dict:
    return dated(change(food, "POST", "/api/shopping/picked", None, body.model_dump()))


class RecipeShopIn(BaseModel):
    recipe: str = Field(min_length=1, max_length=200)
    items: list[dict] = Field(min_length=1, max_length=100)  # checked by the food service


@app.post("/api/shopping/recipe")
def shop_for_recipe(body: RecipeShopIn) -> dict:
    return dated(change(food, "POST", "/api/shopping/recipe", None, body.model_dump()))


@app.post("/api/shopping/clear")
def clear_shopping() -> dict:
    return dated(change(food, "POST", "/api/shopping/clear", None, None))


class CartItemIn(BaseModel):
    id: int
    quantity: int = Field(1, ge=1, le=20)


class CartIn(BaseModel):
    items: list[CartItemIn] = Field(min_length=1, max_length=100)
    modality: Literal["PICKUP", "DELIVERY"]


@app.post("/api/shopping/cart")
def cart_shopping(body: CartIn) -> dict:
    return dated(change(food, "POST", "/api/shopping/cart", None, body.model_dump()))


@app.get("/api/shopping/prices")
def shopping_prices(q: str = Query(min_length=1, max_length=120), for_whom: str = Query("", max_length=12)) -> dict:
    return change(food, "GET", "/api/shopping/prices", {"q": q, "for_whom": for_whom}, None)


class ShopChangeIn(BaseModel):
    got: Optional[bool] = None
    removed: bool = False
    product: Optional[dict] = None  # one of the prices, checked by the food service
    store: Optional[str] = Field(None, max_length=40)
    for_whom: Optional[str] = Field(None, pattern=r"^(?:|guest|pet:[0-9a-f]{8})$")


@app.patch("/api/shopping/{item_id}")
def change_shopping(item_id: int, body: ShopChangeIn) -> dict:
    return dated(change(food, "PATCH", f"/api/shopping/{item_id}", None, body.model_dump(exclude_none=True)))


@app.get("/api/settings")
def settings(request: Request) -> dict:
    return {**core.settings_screen(stat, food, now(), getattr(request.state, "account", "")), **phone_state()}


def phone_state() -> dict:
    """Left out where a phone's own data can't be taken, so the app doesn't offer it."""
    if os.environ.get("STAT_CHECK_DEMO"):
        return {}
    try:
        return {"phone_health": phone_health.state(now().date())}
    except Exception as e:  # noqa: BLE001 - the rest of the settings don't need it
        logger.warning("phone data isn't available (%s)", type(e).__name__)
        return {}


def phone(fn, *args):
    if os.environ.get("STAT_CHECK_DEMO"):
        raise HTTPException(409, "Your server is showing made-up data. Stop that first.")
    try:
        return fn(*args)
    except (phone_health.Refused, scale.Refused) as e:
        raise HTTPException(409, e.said) from None
    except OSError:
        raise HTTPException(500, "Your server has nowhere to keep that. Give it a data volume.") from None
    except Exception as e:  # noqa: BLE001 - its database, whose own words stay in the log
        logger.warning("phone data failed (%s)", type(e).__name__)
        raise HTTPException(503, "Your server's database didn't answer. Try again soon.") from None


@app.get("/api/phone-health")
def phone_health_state() -> dict:
    return phone(phone_health.state, now().date())


class OnIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    on: bool


@app.put("/api/phone-health")
def turn_phone_health(body: OnIn) -> dict:
    phone(phone_health.turn, body.on)
    return phone_health_state()


class ExportIn(BaseModel):
    """The file FitDays exports, in base64."""
    model_config = ConfigDict(extra="forbid")
    file: str = Field(min_length=100, max_length=14_000_000)


@app.post("/api/scale/export")
def read_scale_export(body: ExportIn) -> dict:
    """What's in it. Nothing is saved until they say so."""
    try:
        data = base64.b64decode(body.file, validate=True)
    except ValueError:
        raise HTTPException(422, scale.NOT_ONE) from None
    return {"rows": phone(scale.read_export, data)}


@app.post("/api/scale")
def save_weigh_ins(body: scale.WeighInsIn) -> dict:
    got = phone(scale.save, body, now())
    try:  # or they'd show up to half a minute later
        food("POST", "/api/readings/again", None, None)
    except core.Upstream as e:
        logger.warning("the food service wasn't told of a weigh-in (%s)", type(e).__name__)
    return got


@app.post("/api/phone-health")
def take_phone_health(body: phone_health.SentIn) -> dict:
    return {"stored": phone(phone_health.take, body, TZ)}


@app.put("/api/settings")
def set_settings(body: dict) -> dict:
    return change(food, "PUT", "/api/settings", None, body)


Service = Literal["tandoor", "kroger", "usda", "claude", "logos"]


class KeysIn(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    fields: dict[str, SecretStr] = Field(min_length=1, max_length=4)


@app.put("/api/connections/{service}")
def save_connection(service: Service, body: KeysIn) -> dict:
    return change(food, "PUT", f"/api/connections/{service}", None,
                  {"fields": {k: v.get_secret_value() for k, v in body.fields.items()}})


@app.post("/api/connections/{service}/test")
def test_connection(service: Literal["tandoor", "kroger", "usda", "claude", "logos", "stat", "food"]) -> dict:
    if service in ("stat", "food"):
        return core.service_check(stat, food, service)
    return change(food, "POST", f"/api/connections/{service}/test", None, None)


class NearIn(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    zip: str = Field(pattern=r"^\d{5}$")


@app.post("/api/connections/kroger/stores")
def kroger_stores(body: NearIn) -> dict:
    return change(food, "POST", "/api/connections/kroger/stores", None, body.model_dump())


@app.delete("/api/connections/{service}")
def clear_connection(service: Service) -> dict:
    return change(food, "DELETE", f"/api/connections/{service}", None, None)


USERS = os.environ.get("HEALTH_APP_ALLOWED_USERS", "")
ISSUER = os.environ.get("HEALTH_APP_OIDC_ISSUER", "")
PROXY = os.environ.get("HEALTH_APP_PROXY_IP", "")
# Your own sign-in service if one is named, otherwise the built-in login.
accounts = None if ISSUER else Accounts()


def came_from(request: Request) -> str:
    """The address guesses are counted for. X-Forwarded-For can be made up, so
    only the proxy's own addition to it counts."""
    direct = request.client.host if request.client else ""
    if PROXY and direct == PROXY:
        return request.headers.get("x-forwarded-for", "").split(",")[-1].strip() or direct
    return direct


class BuiltIn:
    """The built-in login, as the guard asks for it."""

    def user(self, token: str):
        try:
            got = accounts.who(token) if accounts and token else None
        except Unavailable:
            raise SignInUnavailable from None
        return got and (got[0], {"account_id": got[1], "sign_in": got[2]})

    def allowed(self, _name: str) -> bool:
        return True  # it only knows people who have an account


CLIENT_ID = os.environ.get("HEALTH_APP_CLIENT_ID") or "stat-check-app"


@app.get("/.well-known/stat-check")
def about() -> dict:
    """What an app needs before anybody has signed in: that this is the right
    kind of server, and where signing in happens. Empty means here."""
    return {"stat_check": 1, "sign_in": ISSUER.rstrip("/"), "client_id": CLIENT_ID}


login = None
if accounts:
    login = SignIn(accounts, CLIENT_ID,
                   (os.environ.get("HEALTH_APP_REDIRECT_URIS") or "statcheck:/signed-in").split(), came_from)
    app.include_router(login.router)
    pages = SettingsPages(login, food, GarminLink(os.environ["GARMIN_FOLDER"]) if os.environ.get("GARMIN_FOLDER") else None)
    app.include_router(pages.router)
    login.announce()


def _mine(request: Request) -> tuple[int, int]:
    if accounts is None or not hasattr(request.state, "sign_in"):
        raise HTTPException(404, "Your own sign-in service looks after this.")
    return request.state.account_id, request.state.sign_in


@app.get("/api/devices")
def devices(request: Request) -> dict:
    account, this = _mine(request)
    return {"devices": [{"id": d["id"], "name": d["device"], "this_one": d["id"] == this, "signed_in": d["created_at"].isoformat(),
                         "last_seen": d["seen_at"].isoformat()} for d in accounts.devices(account)],
            "second_step": accounts.has_second(account), "second_step_possible": accounts.can_second}


@app.delete("/api/devices/{sign_in_id}")
def remove_device(sign_in_id: int, request: Request) -> dict:
    """A lost phone, or this one: that is signing out."""
    if not accounts.remove_device(_mine(request)[0], sign_in_id):
        raise HTTPException(404, "That device isn't signed in.")
    return {"removed": True}


class PasswordIn(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    current: SecretStr
    new: SecretStr


def _really_them(request: Request, password: SecretStr) -> tuple[int, int]:
    """A phone left unlocked mustn't be enough to change how signing in works."""
    account, this = _mine(request)
    address = came_from(request)
    if not login.throttle.take(address):
        raise HTTPException(429, SignIn.BUSY)
    if accounts.check_password(request.state.account, password.get_secret_value()) != account:
        raise HTTPException(403, "That isn't your current password.")
    login.throttle.right(address)
    return account, this


class SecondStepIn(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    password: SecretStr
    secret: Optional[SecretStr] = None
    code: str = Field("", max_length=10)


@app.post("/api/second-step/new")
def new_second_step(request: Request) -> dict:
    """A secret for the authenticator app. Nothing changes until it is sent
    back with a code."""
    _mine(request)
    secret = new_secret()
    return {"secret": secret, "link": otpauth(request.state.account, secret)}


@app.put("/api/second-step")
def turn_on_second_step(body: SecondStepIn, request: Request) -> dict:
    account, _ = _really_them(request, body.password)
    secret = body.secret.get_secret_value() if body.secret else ""
    if not accounts.can_second:
        raise HTTPException(409, "The server needs APP_SECRET_KEY first.")
    if accounts.has_second(account):
        raise HTTPException(409, "Turn the second step off first, with a code from the authenticator you have now.")
    if not re.fullmatch(r"[A-Z2-7]{32}", secret) or not accounts.turn_on_second(account, secret, body.code):
        raise HTTPException(422, "That isn't the code it's showing now.")
    return {"second_step": True}


@app.post("/api/second-step/off")
def turn_off_second_step(body: SecondStepIn, request: Request) -> dict:
    account, _ = _really_them(request, body.password)
    if not login.code_throttle.take(came_from(request)):
        raise HTTPException(429, SignIn.BUSY)
    if not accounts.check_second(account, body.code):
        raise HTTPException(403, "That code isn't right, or was used already.")
    login.code_throttle.right(came_from(request))
    accounts.turn_off_second(account)
    return {"second_step": False}


@app.put("/api/password")
def change_password(body: PasswordIn, request: Request) -> dict:
    account, this = _really_them(request, body.current)
    try:
        accounts.set_password(account, body.new.get_secret_value(), keep=this)
    except Refused as e:
        raise HTTPException(422, e.said) from None
    return {"changed": True}


@app.exception_handler(Unavailable)
def no_database(_request: Request, _e: Unavailable) -> JSONResponse:
    return JSONResponse({"detail": SignIn.DOWN}, 503)


if STATIC:
    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        return FileResponse(FilePath(STATIC) / "index.html", headers={"Cache-Control": "no-cache"})

    app.mount("/", StaticFiles(directory=STATIC))


class Wins:
    """Hands quests won by a request on to the phone, in a header."""

    def __init__(self, inner):
        self.inner = inner

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.inner(scope, receive, send)
        won: list[str] = []
        token = core.WINS.set(won)

        async def with_wins(message):
            if won and message["type"] == "http.response.start":
                message = {**message, "headers": [*message["headers"], (b"x-quests-won", won[-1].encode("latin-1"))]}
            await send(message)

        try:
            await self.inner(scope, receive, with_wins)
        finally:
            core.WINS.reset(token)


app.add_middleware(Wins)
app.add_middleware(
    # With the built-in login, a name passed on in a header is never believed:
    # the proxy in front may sign nobody in.
    Guard, proxy=PROXY, users="" if login else USERS,
    tokens=TokenCheck(ISSUER, os.environ.get("HEALTH_APP_OIDC_CLIENT_ID", ""),
                      os.environ.get("HEALTH_APP_OIDC_AUDIENCE", ""), USERS)
    if ISSUER else BuiltIn(), open_paths=SignIn.PATHS | SettingsPages.PATHS if login else ())
