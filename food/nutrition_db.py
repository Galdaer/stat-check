"""Postgres storage for the food service.

Tables, created on first use:
- foods: FDC foods cached on first use (positive id = FDC id) and your own
  foods/supplements (negative ids). Nutrients are per 100 g, tracked keys only.
- recipes / recipe_ingredients: a recipe as written, raw grams per food.
- batches: one cooking of a recipe: scale, portions made, swaps.
- intake_log: what was eaten, from a batch (portions) or a food (grams).
  Undo sets deleted_at; rows are never removed.

One short-lived connection per call: a single-user service doesn't need a
pool, and a dead database fails one request instead of the whole process.
"""

from __future__ import annotations

import os
import threading
import time
from contextlib import contextmanager
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Iterable, Iterator, Optional

import nutrition_records as records

_SCHEMA_LOCK = threading.Lock()
# The same between programs, such as loading a backup while the first request comes in.
ONE_AT_A_TIME = "SELECT pg_advisory_xact_lock(7214033)"

SCHEMA = """
CREATE TABLE IF NOT EXISTS foods (
    id           integer PRIMARY KEY,
    description  text NOT NULL,
    data_type    text NOT NULL DEFAULT '',
    brand        text,
    nutrients    jsonb NOT NULL DEFAULT '{}'::jsonb,
    portions     jsonb NOT NULL DEFAULT '[]'::jsonb,
    source       text NOT NULL CHECK (source IN ('fdc', 'custom')),
    fetched_at   timestamptz NOT NULL DEFAULT now()
);
CREATE SEQUENCE IF NOT EXISTS custom_food_seq;

CREATE TABLE IF NOT EXISTS recipes (
    id          serial PRIMARY KEY,
    name        text NOT NULL,
    source_url  text,
    servings    numeric NOT NULL CHECK (servings > 0),
    notes       text,
    created_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS recipe_ingredients (
    id             serial PRIMARY KEY,
    recipe_id      integer NOT NULL REFERENCES recipes(id) ON DELETE CASCADE,
    food_id        integer NOT NULL REFERENCES foods(id),
    grams          numeric NOT NULL CHECK (grams > 0),
    original_text  text,
    position       integer NOT NULL
);
CREATE INDEX IF NOT EXISTS recipe_ingredients_recipe_idx ON recipe_ingredients(recipe_id);

CREATE TABLE IF NOT EXISTS batches (
    id           serial PRIMARY KEY,
    recipe_id    integer NOT NULL REFERENCES recipes(id),
    cooked_on    date NOT NULL,
    scale        numeric NOT NULL DEFAULT 1 CHECK (scale > 0),
    portions     numeric NOT NULL CHECK (portions > 0),
    adjustments  jsonb NOT NULL DEFAULT '[]'::jsonb,
    notes        text,
    finished     boolean NOT NULL DEFAULT false,
    created_at   timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS intake_log (
    id          serial PRIMARY KEY,
    eaten_on    date NOT NULL,
    meal        text,
    batch_id    integer REFERENCES batches(id),
    food_id     integer REFERENCES foods(id),
    portions    numeric CHECK (portions > 0),
    grams       numeric CHECK (grams > 0),
    note        text,
    created_at  timestamptz NOT NULL DEFAULT now(),
    deleted_at  timestamptz,
    CHECK ((batch_id IS NOT NULL AND portions IS NOT NULL AND food_id IS NULL AND grams IS NULL)
        OR (food_id IS NOT NULL AND grams IS NOT NULL AND batch_id IS NULL AND portions IS NULL))
);
CREATE INDEX IF NOT EXISTS intake_log_eaten_on_idx ON intake_log(eaten_on) WHERE deleted_at IS NULL;
CREATE INDEX IF NOT EXISTS intake_log_batch_idx ON intake_log(batch_id) WHERE deleted_at IS NULL;

-- Cooking losses (USDA retention factors, Release 6). Codes are not foreign
-- keys: the table is filled from USDA's file after first start.
CREATE TABLE IF NOT EXISTS retention_codes (
    code         text PRIMARY KEY,
    food_group   text NOT NULL,
    description  text NOT NULL,
    factors      jsonb NOT NULL
);
ALTER TABLE recipe_ingredients ADD COLUMN IF NOT EXISTS retention_code text;
-- food_id -> retention code, fixed when the batch is recorded, so later
-- recipe changes never alter what was already eaten.
ALTER TABLE batches ADD COLUMN IF NOT EXISTS retention jsonb NOT NULL DEFAULT '{}'::jsonb;
ALTER TABLE intake_log ADD COLUMN IF NOT EXISTS retention_code text;

-- The Tandoor recipe a nutrition recipe was made from (Tandoor holds the
-- recipe itself: steps, notes; this service holds grams and nutrients).
ALTER TABLE recipes ADD COLUMN IF NOT EXISTS tandoor_id integer;
-- Its ingredients were changed after these nutrients were worked out.
ALTER TABLE recipes ADD COLUMN IF NOT EXISTS outdated boolean NOT NULL DEFAULT false;

-- What each restaurant's own allergen chart said when this server read it.
CREATE TABLE IF NOT EXISTS restaurant_charts (
    chain       text PRIMARY KEY,
    url         text,
    sha256      text,
    items       jsonb NOT NULL DEFAULT '[]',
    problem     text,
    miss        text,
    seen_at     timestamptz,
    tried_at    timestamptz NOT NULL
);

-- A restaurant's logo, so a source that charges for each isn't asked twice.
CREATE TABLE IF NOT EXISTS restaurant_logos (
    slug     text PRIMARY KEY,
    picture  bytea NOT NULL,
    source   text NOT NULL,
    seen_at  timestamptz NOT NULL
);

-- What they never want suggested again, and what they want more often.
CREATE TABLE IF NOT EXISTS suggestion_prefs (
    key         text PRIMARY KEY,
    name        text NOT NULL,
    pref        text NOT NULL CHECK (pref IN ('hidden', 'favorite')),
    updated_at  timestamptz NOT NULL DEFAULT now()
);

-- What they said about a day: everything is logged, or something is missing.
CREATE TABLE IF NOT EXISTS day_marks (
    day         date PRIMARY KEY,
    finished    boolean NOT NULL,
    updated_at  timestamptz NOT NULL DEFAULT now()
);
-- Quests for a day, kept from the first time the day is looked at so they
-- don't change under them. slot 0 is for logging the whole day.
CREATE TABLE IF NOT EXISTS quests (
    day         date NOT NULL,
    slot        integer NOT NULL,
    kind        text NOT NULL,
    key         text NOT NULL,
    title       text NOT NULL,
    goal        numeric NOT NULL,
    was         numeric,
    floor       numeric,
    points      integer NOT NULL CHECK (points > 0),
    status      text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'won', 'missed')),
    created_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (day, slot)
);
-- What they are saving up for. A claimed one has been paid for with points.
CREATE TABLE IF NOT EXISTS quest_rewards (
    id          serial PRIMARY KEY,
    name        text NOT NULL,
    cost        integer NOT NULL CHECK (cost > 0),
    created_at  timestamptz NOT NULL DEFAULT now(),
    claimed_at  timestamptz
);
CREATE UNIQUE INDEX IF NOT EXISTS quest_rewards_one_open ON quest_rewards ((true)) WHERE claimed_at IS NULL;
-- The weight goal: one person, so one row.
CREATE TABLE IF NOT EXISTS weight_goal (
    id          integer PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    kind        text NOT NULL CHECK (kind IN ('gain', 'maintain', 'lose')),
    rate        double precision NOT NULL,
    target_lb   double precision,
    sex         text NOT NULL,
    birth_year  integer NOT NULL,
    height_in   double precision NOT NULL,
    activity    text NOT NULL,
    trains      boolean NOT NULL,
    updated_at  timestamptz NOT NULL DEFAULT now()
);
-- Weights typed into the app. The scale's own are with the watch data (FitDaysStats).
CREATE TABLE IF NOT EXISTS weigh_ins (
    id          bigserial PRIMARY KEY,
    day         date NOT NULL,
    weight_lb   double precision NOT NULL CHECK (weight_lb > 0),
    client_key  text UNIQUE,
    created_at  timestamptz NOT NULL DEFAULT now(),
    deleted_at  timestamptz
);
-- Set by the phone, so sending an entry again after a lost connection
-- doesn't log it twice.
ALTER TABLE intake_log ADD COLUMN IF NOT EXISTS client_key text;
CREATE UNIQUE INDEX IF NOT EXISTS intake_log_client_key_idx ON intake_log(client_key);
-- The food they saved for a barcode, after checking it against the package.
CREATE TABLE IF NOT EXISTS barcodes (
    code        text PRIMARY KEY,
    food_id     integer NOT NULL REFERENCES foods(id),
    updated_at  timestamptz NOT NULL DEFAULT now()
);
-- What a package's listing says is in it, so every scan can check it against the diet of that day.
-- pantry_key: the name it was given in the pantry. An empty list: asked, and there was none.
CREATE TABLE IF NOT EXISTS product_listings (
    code         text PRIMARY KEY,
    ingredients  text NOT NULL DEFAULT '',
    allergens    jsonb NOT NULL DEFAULT '[]'::jsonb,
    source       text NOT NULL DEFAULT '',
    pantry_key   text,
    checked_at   timestamptz NOT NULL DEFAULT now()
);
-- So telling the app twice that something was cooked records it once.
ALTER TABLE batches ADD COLUMN IF NOT EXISTS client_key text;
ALTER TABLE batches ADD COLUMN IF NOT EXISTS frozen numeric NOT NULL DEFAULT 0;
ALTER TABLE batches ADD COLUMN IF NOT EXISTS room_temp numeric NOT NULL DEFAULT 0;
-- Portions that went without being logged; below 0 when there are more than was thought.
ALTER TABLE batches ADD COLUMN IF NOT EXISTS gone numeric NOT NULL DEFAULT 0;
CREATE UNIQUE INDEX IF NOT EXISTS batches_client_key_idx ON batches(client_key);

-- Plain water. Other drinks are in intake_log. Kept apart
-- so a glass of water never makes a day look like food was logged.
CREATE TABLE IF NOT EXISTS water_log (
    id          serial PRIMARY KEY,
    drunk_on    date NOT NULL,
    ml          integer NOT NULL CHECK (ml > 0),
    name        text NOT NULL DEFAULT '',
    client_key  text UNIQUE,
    created_at  timestamptz NOT NULL DEFAULT now(),
    deleted_at  timestamptz
);
CREATE INDEX IF NOT EXISTS water_log_day_idx ON water_log(drunk_on) WHERE deleted_at IS NULL;

-- What they take (nutrition_supplements.py). nutrients are for one serving.
CREATE TABLE IF NOT EXISTS supplements (
    id          serial PRIMARY KEY,
    name        text NOT NULL,
    serving     text NOT NULL,
    nutrients   jsonb NOT NULL DEFAULT '{}'::jsonb,
    also        text NOT NULL DEFAULT '',
    created_at  timestamptz NOT NULL DEFAULT now(),
    stopped_at  timestamptz
);
-- amounts are kept as taken, so correcting a label later never changes
-- what was already counted.
CREATE TABLE IF NOT EXISTS supplement_log (
    id             serial PRIMARY KEY,
    supplement_id  integer NOT NULL REFERENCES supplements(id),
    taken_on       date NOT NULL,
    servings       numeric NOT NULL CHECK (servings > 0),
    amounts        jsonb NOT NULL,
    created_at     timestamptz NOT NULL DEFAULT now(),
    deleted_at     timestamptz
);
ALTER TABLE supplements ADD COLUMN IF NOT EXISTS take numeric CHECK (take > 0);
ALTER TABLE supplements ADD COLUMN IF NOT EXISTS times integer NOT NULL DEFAULT 1 CHECK (times > 0);
ALTER TABLE supplements ADD COLUMN IF NOT EXISTS since date NOT NULL DEFAULT current_date;
-- One entry a day for each, so ticking it twice counts once.
CREATE UNIQUE INDEX IF NOT EXISTS supplement_log_day_idx ON supplement_log(taken_on, supplement_id)
    WHERE deleted_at IS NULL;

-- Their own targets and foods they won't eat (nutrition_home.DEFAULTS).
CREATE TABLE IF NOT EXISTS food_settings (
    key         text PRIMARY KEY,
    value       jsonb NOT NULL,
    updated_at  timestamptz NOT NULL DEFAULT now()
);
-- What they avoid. A new install starts with nothing; one from before this
-- setting was strictly gluten- and dairy-free, and stays so.
INSERT INTO food_settings (key, value)
SELECT 'diet', CASE WHEN EXISTS (SELECT 1 FROM intake_log) OR EXISTS (SELECT 1 FROM food_settings)
                    THEN '{"gluten": "strict", "dairy": "strict"}'::jsonb ELSE '{}'::jsonb END
ON CONFLICT (key) DO NOTHING;

-- The built-in recipes, meal plan and pantry (recipe_book.py), used while
-- Tandoor isn't connected. Ids start far above Tandoor's.
CREATE SEQUENCE IF NOT EXISTS book_seq START 1000000000 MAXVALUE 2147483647;
CREATE TABLE IF NOT EXISTS book (
    id    integer PRIMARY KEY DEFAULT nextval('book_seq'),
    kind  text NOT NULL CHECK (kind IN ('recipe', 'picture', 'property-type', 'meal', 'place', 'stock')),
    data  jsonb NOT NULL
);
CREATE INDEX IF NOT EXISTS book_kind_idx ON book(kind);

-- key is the food's plain name, so the plan doesn't add what is there.
CREATE TABLE IF NOT EXISTS shopping_list (
    id          serial PRIMARY KEY,
    key         text NOT NULL,
    name        text NOT NULL,
    amount      text NOT NULL DEFAULT '',
    meals       text NOT NULL DEFAULT '',
    product     jsonb,
    created_at  timestamptz NOT NULL DEFAULT now(),
    got_at      timestamptz,
    removed_at  timestamptz
);
CREATE UNIQUE INDEX IF NOT EXISTS shopping_list_open_idx ON shopping_list(key)
    WHERE got_at IS NULL AND removed_at IS NULL;
-- Where they mean to buy it, in their words. Empty for anywhere.
ALTER TABLE shopping_list ADD COLUMN IF NOT EXISTS store text NOT NULL DEFAULT '';
-- Whose diet it has to fit: empty for theirs, 'guest' for nobody's, 'pet:' and an id from the pets setting.
ALTER TABLE shopping_list ADD COLUMN IF NOT EXISTS for_whom text NOT NULL DEFAULT '';

-- Keys saved from the app, encrypted (nutrition_keys.py).
CREATE TABLE IF NOT EXISTS saved_keys (
    name        text PRIMARY KEY,
    sealed      bytea NOT NULL,
    updated_at  timestamptz NOT NULL DEFAULT now()
);

-- Notes from the health app and Claude's answers. See nutrition_butler.py.
CREATE TABLE IF NOT EXISTS butler_messages (
    id           serial PRIMARY KEY,
    sender       text NOT NULL CHECK (sender IN ('me', 'claude')),
    text         text NOT NULL,
    reply_to     integer REFERENCES butler_messages(id),
    client_key   text UNIQUE,
    run_url      text NOT NULL DEFAULT '',
    problem      text NOT NULL DEFAULT '',
    created_at   timestamptz NOT NULL DEFAULT now(),
    fired_at     timestamptz,
    read_at      timestamptz,
    answered_at  timestamptz,
    deleted_at   timestamptz
);

-- 1 is best, 5 is worst. See nutrition_checkin.py.
CREATE TABLE IF NOT EXISTS morning_checkin (
    day         date PRIMARY KEY,
    tired       smallint CHECK (tired BETWEEN 1 AND 5),
    stress      smallint CHECK (stress BETWEEN 1 AND 5),
    sore        smallint CHECK (sore BETWEEN 1 AND 5),
    stomach     smallint CHECK (stomach BETWEEN 1 AND 5),
    updated_at  timestamptz NOT NULL DEFAULT now()
);
"""

SCHEMA += records.SCHEMA

# Whose records these are. One person per install for now, so it is always 1
# and nothing filters on it yet. A second person also needs these tables' keys
# (a day, a setting's name) to include it.
PERSONAL = ("intake_log", "suggestion_prefs", "day_marks", "quests", "quest_rewards", "weight_goal", "weigh_ins", "water_log",
            "supplements", "supplement_log", "food_settings", "butler_messages", "morning_checkin", *records.TABLES)
# The home's, or the same for everybody.
SHARED = ("foods", "recipes", "recipe_ingredients", "batches", "barcodes", "product_listings", "book", "shopping_list", "saved_keys",
          "retention_codes", "restaurant_charts", "restaurant_logos")
SCHEMA += "".join(f"ALTER TABLE {t} ADD COLUMN IF NOT EXISTS owner integer NOT NULL DEFAULT 1 CHECK (owner > 0);\n"
                  for t in PERSONAL)


def _num(v: Any) -> Any:
    """numeric columns come back as Decimal; the math and JSON want floats."""
    return float(v) if isinstance(v, Decimal) else v


def _clean(row: Optional[dict]) -> Optional[dict]:
    return {k: _num(v) for k, v in row.items() if k != "owner"} if row else row


class PostgresStore:
    KEEP_S = 60.0  # one page can ask hundreds of questions, and connecting takes longer than most of them

    def __init__(self, conninfo: Optional[str] = None):
        self.conninfo = conninfo or self._conninfo_from_env()
        self._schema_ready = False
        self._spare: list[tuple[Any, float]] = []  # open connections nobody is using, and since when
        self._keep = 0 if os.environ.get("FOOD_SQLITE_DIR") else 4  # a file on the phone opens at once

    @staticmethod
    def _conninfo_from_env() -> str:
        parts = {
            "host": os.environ.get("NUTRITION_DB_HOST", "localhost"),
            "port": os.environ.get("NUTRITION_DB_PORT", "5432"),
            "dbname": os.environ.get("NUTRITION_DB_NAME", "nutrition"),
            "user": os.environ.get("NUTRITION_DB_USER", "nutrition"),
            "password": os.environ.get("NUTRITION_DB_PASSWORD", ""),
            "connect_timeout": "5",
        }
        return " ".join(f"{k}={_quote(v)}" for k, v in parts.items())

    @contextmanager
    def _connect(self) -> Iterator[Any]:
        """A connection for one piece of work: saved at the end, or undone if it failed."""
        conn = self._take() or self._open()
        try:
            yield conn
            conn.commit()
        except BaseException:
            conn.close()  # which undoes it
            raise
        if len(self._spare) < self._keep:
            self._spare.append((conn, time.monotonic()))
        else:
            conn.close()

    def _take(self) -> Any:
        """One that's still good, or None. The database may have restarted since it was last used."""
        while self._spare:
            try:
                conn, since = self._spare.pop()
            except IndexError:  # another thread took it
                return None
            try:
                if time.monotonic() - since < self.KEEP_S:
                    conn.execute("SELECT 1")
                    return conn
            except Exception:  # noqa: BLE001 - whatever is wrong with it, a new one is opened
                pass
            conn.close()
        return None

    def _open(self) -> Any:
        import psycopg
        from psycopg.rows import dict_row

        conn = psycopg.connect(self.conninfo, row_factory=dict_row)
        conn.prepare_threshold = None  # a prepared question would break when a restored backup makes its table anew
        if not self._schema_ready:
            # The startup table load and the first request can arrive together;
            # two concurrent CREATE ... IF NOT EXISTS can still collide.
            with _SCHEMA_LOCK:
                if not self._schema_ready:
                    with conn.cursor() as cur:
                        cur.execute(ONE_AT_A_TIME)
                        cur.execute(SCHEMA)
                    conn.commit()
                    self._schema_ready = True
        return conn

    def _all(self, sql: str, params: Any = ()) -> list[dict]:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(sql, params)
            return [_clean(r) or {} for r in cur.fetchall()]

    def _one(self, sql: str, params: Any = ()) -> Optional[dict]:
        rows = self._all(sql, params)
        return rows[0] if rows else None

    def ping(self) -> bool:
        return self._one("SELECT 1 AS ok") is not None

    # foods ------------------------------------------------------------
    def get_foods(self, ids: list[int]) -> dict[int, dict]:
        if not ids:
            return {}
        rows = self._all("SELECT * FROM foods WHERE id = ANY(%s)", (list(ids),))
        return {r["id"]: r for r in rows}

    def upsert_fdc_food(self, food: dict) -> None:
        from psycopg.types.json import Jsonb

        self._all(
            """INSERT INTO foods (id, description, data_type, brand, nutrients, portions, source)
               VALUES (%s, %s, %s, %s, %s, %s, 'fdc')
               ON CONFLICT (id) DO UPDATE SET description = EXCLUDED.description,
                 data_type = EXCLUDED.data_type, brand = EXCLUDED.brand,
                 nutrients = EXCLUDED.nutrients, portions = EXCLUDED.portions,
                 fetched_at = now()
               RETURNING id""",
            (food["fdc_id"], food["description"], food["data_type"], food.get("brand"),
             Jsonb(food["nutrients"]), Jsonb(food["portions"])),
        )

    def search_fdc_foods(self, words: list[str],
                         data_types: Optional[list[str]] = None) -> list[dict]:
        """Every saved FDC food whose description has all the words (each at
        the start of a word). Unranked; `words` are plain [a-z0-9] strings."""
        if not words:
            return []
        sql = "SELECT id, description, data_type, brand, nutrients FROM foods WHERE source = 'fdc'"
        params: list[Any] = []
        for w in words:
            sql += " AND description ~* %s"
            params.append(rf"\m{w}")
        if data_types:
            sql += " AND data_type = ANY(%s)"
            params.append(list(data_types))
        return self._all(sql, params)

    def recipe_lines(self) -> list[dict]:
        """Every saved ingredient with the recipe's own words, oldest first."""
        return self._all("SELECT original_text, food_id, grams FROM recipe_ingredients WHERE original_text IS NOT NULL ORDER BY id")

    def generic_foods(self, data_types: Iterable[str]) -> list[dict]:
        return self._all("SELECT id, description, data_type, nutrients FROM foods "
                         "WHERE source = 'fdc' AND data_type = ANY(%s)", (list(data_types),))

    def add_fdc_foods(self, foods: list[dict]) -> int:
        """Bulk load from USDA's download files, in one transaction. A food
        already saved is left alone, so logged meals never change."""
        from psycopg.types.json import Jsonb

        with self._connect() as conn, conn.cursor() as cur:
            cur.executemany(
                """INSERT INTO foods (id, description, data_type, brand, nutrients, portions, source)
                   VALUES (%s, %s, %s, %s, %s, %s, 'fdc') ON CONFLICT (id) DO NOTHING""",
                [(f["fdc_id"], f["description"], f["data_type"], f.get("brand"),
                  Jsonb(f["nutrients"]), Jsonb(f["portions"])) for f in foods],
            )
            return cur.rowcount

    def add_custom_food(self, name: str, nutrients: dict, portions: list[dict]) -> int:
        from psycopg.types.json import Jsonb

        row = self._one(
            """INSERT INTO foods (id, description, data_type, nutrients, portions, source)
               VALUES (-nextval('custom_food_seq'), %s, 'Custom', %s, %s, 'custom')
               RETURNING id""",
            (name, Jsonb(nutrients), Jsonb(portions)),
        )
        assert row is not None
        return int(row["id"])

    def change_custom_food(self, food_id: int, name: str, nutrients: dict, portions: list[dict]) -> None:
        from psycopg.types.json import Jsonb

        self._all("UPDATE foods SET description = %s, nutrients = %s, portions = %s WHERE id = %s AND source = 'custom' RETURNING id",
                  (name, Jsonb(nutrients), Jsonb(portions), food_id))

    def days_with_food(self, food_id: int, since: date) -> list[date]:
        """The days it was logged on, on its own or in something cooked."""
        return [r["eaten_on"] for r in self._all(
            """SELECT DISTINCT i.eaten_on FROM intake_log i LEFT JOIN batches b ON b.id = i.batch_id
                WHERE i.deleted_at IS NULL AND i.eaten_on >= %s
                  AND (i.food_id = %s OR b.recipe_id IN (SELECT recipe_id FROM recipe_ingredients WHERE food_id = %s))
                ORDER BY i.eaten_on""", (since, food_id, food_id))]

    def search_custom_foods(self, query: str, limit: int = 10) -> list[dict]:
        return self._all(
            """SELECT * FROM foods WHERE source = 'custom' AND description ILIKE %s
               ORDER BY description LIMIT %s""",
            (f"%{query}%", limit),
        )

    # recipes ----------------------------------------------------------
    def add_recipe(self, name: str, servings: float, source_url: Optional[str],
                   notes: Optional[str], ingredients: list[dict],
                   tandoor_id: Optional[int] = None) -> int:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                """INSERT INTO recipes (name, servings, source_url, notes, tandoor_id)
                   VALUES (%s, %s, %s, %s, %s) RETURNING id""",
                (name, servings, source_url, notes, tandoor_id),
            )
            row = cur.fetchone()
            assert row is not None
            recipe_id = int(row["id"])
            for pos, ing in enumerate(ingredients):
                cur.execute(
                    """INSERT INTO recipe_ingredients
                         (recipe_id, food_id, grams, original_text, position, retention_code)
                       VALUES (%s, %s, %s, %s, %s, %s)""",
                    (recipe_id, ing["food_id"], ing["grams"], ing.get("original_text"), pos,
                     ing.get("retention_code")),
                )
            return recipe_id

    def get_recipe(self, recipe_id: int) -> Optional[dict]:
        recipe = self._one("SELECT * FROM recipes WHERE id = %s", (recipe_id,))
        if recipe is None:
            return None
        recipe["ingredients"] = self._all(
            """SELECT ri.food_id, ri.grams, ri.original_text, ri.retention_code, f.description
                 FROM recipe_ingredients ri JOIN foods f ON f.id = ri.food_id
                WHERE ri.recipe_id = %s ORDER BY ri.position""",
            (recipe_id,),
        )
        return recipe

    def set_ingredient_retention(self, recipe_id: int, food_id: int, code: Optional[str]) -> int:
        rows = self._all(
            """UPDATE recipe_ingredients SET retention_code = %s
                WHERE recipe_id = %s AND food_id = %s RETURNING id""",
            (code, recipe_id, food_id),
        )
        return len(rows)

    def find_recipes(self, query: str, limit: int = 20) -> list[dict]:
        return self._all(
            """SELECT id, name, servings, source_url, tandoor_id, created_at FROM recipes
               WHERE name ILIKE %s ORDER BY created_at DESC LIMIT %s""",
            (f"%{query}%", limit),
        )

    def set_recipe_tandoor(self, recipe_id: int, tandoor_id: Optional[int]) -> bool:
        rows = self._all("UPDATE recipes SET tandoor_id = %s WHERE id = %s RETURNING id",
                         (tandoor_id, recipe_id))
        return bool(rows)

    def recipes_for_tandoor(self, tandoor_ids: list[int]) -> dict[int, list[int]]:
        if not tandoor_ids:
            return {}
        out: dict[int, list[int]] = {}
        for r in self._all("""SELECT id, tandoor_id FROM recipes WHERE tandoor_id = ANY(%s)
                              ORDER BY id""", (list(tandoor_ids),)):
            out.setdefault(int(r["tandoor_id"]), []).append(int(r["id"]))
        return out

    def recipe_outdated(self, tandoor_id: int) -> None:
        self._all("UPDATE recipes SET outdated = true WHERE tandoor_id = %s RETURNING id", (tandoor_id,))

    def outdated_recipes(self) -> set[int]:
        """Tandoor recipes whose newest nutrients are from before a change."""
        return {int(r["tandoor_id"]) for r in self._all("""SELECT DISTINCT ON (tandoor_id) tandoor_id, outdated FROM recipes
                  WHERE tandoor_id IS NOT NULL ORDER BY tandoor_id, id DESC""", ()) if r["outdated"]}

    def linked_recipes(self) -> list[dict]:
        """The newest recipe behind each linked Tandoor recipe."""
        return self._all("""SELECT DISTINCT ON (tandoor_id) id, name, tandoor_id FROM recipes
                             WHERE tandoor_id IS NOT NULL ORDER BY tandoor_id, id DESC""")

    # suggestions ------------------------------------------------------
    def suggestion_prefs(self) -> list[dict]:
        return self._all("SELECT key, name, pref FROM suggestion_prefs ORDER BY lower(name)", ())

    def set_suggestion_pref(self, key: str, name: str, pref: Optional[str]) -> None:
        if pref is None:
            self._all("DELETE FROM suggestion_prefs WHERE key = %s RETURNING key", (key,))
        else:
            self._all("""INSERT INTO suggestion_prefs (key, name, pref) VALUES (%s, %s, %s)
                         ON CONFLICT (key) DO UPDATE SET name = excluded.name, pref = excluded.pref,
                         updated_at = now() RETURNING key""", (key, name, pref))

    # batches ----------------------------------------------------------
    def add_batch(self, recipe_id: int, cooked_on: date, scale: float, portions: float,
                  adjustments: list[dict], notes: Optional[str],
                  retention: Optional[dict] = None, client_key: Optional[str] = None) -> int:
        from psycopg.types.json import Jsonb

        row = self._one(
            """INSERT INTO batches
                 (recipe_id, cooked_on, scale, portions, adjustments, notes, retention, client_key)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT (client_key) DO NOTHING RETURNING id""",
            (recipe_id, cooked_on, scale, portions, Jsonb(adjustments), notes,
             Jsonb({str(k): v for k, v in (retention or {}).items()}), client_key),
        ) or self._one("SELECT id FROM batches WHERE client_key = %s", (client_key,))
        assert row is not None
        return int(row["id"])

    def get_batch(self, batch_id: int) -> Optional[dict]:
        return self._one(
            """SELECT b.*, r.name AS recipe_name,
                      COALESCE((SELECT sum(portions) FROM intake_log i
                                 WHERE i.batch_id = b.id AND i.deleted_at IS NULL), 0)
                        + b.gone AS portions_logged
                 FROM batches b JOIN recipes r ON r.id = b.recipe_id
                WHERE b.id = %s""",
            (batch_id,),
        )

    def list_batches(self, include_finished: bool = False) -> list[dict]:
        rows = self._all(
            """SELECT b.id, b.recipe_id, r.name AS recipe_name, b.cooked_on, b.scale,
                      b.portions, b.finished, b.frozen, b.room_temp,
                      COALESCE((SELECT sum(portions) FROM intake_log i
                                 WHERE i.batch_id = b.id AND i.deleted_at IS NULL), 0)
                        + b.gone AS portions_logged
                 FROM batches b JOIN recipes r ON r.id = b.recipe_id
                ORDER BY b.cooked_on DESC, b.id DESC LIMIT 50"""
        )
        if include_finished:
            return rows
        return [r for r in rows if not r["finished"] and r["portions_logged"] < r["portions"]]

    def set_batch_frozen(self, batch_id: int, portions: float) -> None:
        self._all("UPDATE batches SET frozen = %s WHERE id = %s RETURNING id", (portions, batch_id))

    def set_batch_places(self, batch_id: int, frozen: float, room_temp: float) -> None:
        self._all("UPDATE batches SET frozen = %s, room_temp = %s WHERE id = %s RETURNING id", (frozen, room_temp, batch_id))

    def set_batch_left(self, batch_id: int, left: float, frozen: float, room_temp: float) -> None:
        """The portions made stay as they were: they're what each one's nutrients come from."""
        self._all("""UPDATE batches SET frozen = %s, room_temp = %s, finished = %s,
                            gone = portions - %s - COALESCE((SELECT sum(i.portions) FROM intake_log i
                                                              WHERE i.batch_id = batches.id AND i.deleted_at IS NULL), 0)
                      WHERE id = %s RETURNING id""", (frozen, room_temp, left <= 0, left, batch_id))

    def set_batch_finished(self, batch_id: int, finished: bool) -> None:
        self._all("UPDATE batches SET finished = %s WHERE id = %s RETURNING id",
                  (finished, batch_id))

    # intake -----------------------------------------------------------
    def add_intake(self, eaten_on: date, meal: Optional[str], batch_id: Optional[int],
                   food_id: Optional[int], portions: Optional[float], grams: Optional[float],
                   note: Optional[str], retention_code: Optional[str] = None,
                   client_key: Optional[str] = None) -> int:
        row = self._one(
            """INSERT INTO intake_log
                 (eaten_on, meal, batch_id, food_id, portions, grams, note, retention_code, client_key)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT (client_key) DO NOTHING RETURNING id""",
            (eaten_on, meal, batch_id, food_id, portions, grams, note, retention_code, client_key),
        ) or self._one("SELECT id FROM intake_log WHERE client_key = %s", (client_key,))
        assert row is not None
        return int(row["id"])

    def delete_intake(self, entry_id: int) -> Optional[dict]:
        return self._one(
            """UPDATE intake_log SET deleted_at = now()
                WHERE id = %s AND deleted_at IS NULL RETURNING *""",
            (entry_id,),
        )

    def get_intake(self, entry_id: int) -> Optional[dict]:
        return self._one("SELECT * FROM intake_log WHERE id = %s AND deleted_at IS NULL", (entry_id,))

    def change_intake(self, entry_id: int, amount: float) -> Optional[dict]:
        """Portions of something cooked, or grams of a food."""
        return self._one(
            """UPDATE intake_log SET portions = CASE WHEN batch_id IS NULL THEN NULL ELSE %s END,
                      grams = CASE WHEN food_id IS NULL THEN NULL ELSE %s END
                WHERE id = %s AND deleted_at IS NULL RETURNING *""",
            (amount, amount, entry_id),
        )

    def intake_between(self, start: date, end: date) -> list[dict]:
        return self._all(
            """SELECT * FROM intake_log
                WHERE eaten_on BETWEEN %s AND %s AND deleted_at IS NULL
                ORDER BY eaten_on, id""",
            (start, end),
        )

    def intake_by_key(self, client_key: str) -> Optional[int]:
        row = self._one("SELECT id FROM intake_log WHERE client_key = %s", (client_key,))
        return int(row["id"]) if row else None

    def day_marks(self, start: date, end: date) -> dict[date, bool]:
        return {r["day"]: r["finished"] for r in self._all(
            "SELECT day, finished FROM day_marks WHERE day BETWEEN %s AND %s", (start, end))}

    def mark_day(self, day: date, finished: Optional[bool]) -> None:
        if finished is None:
            self._all("DELETE FROM day_marks WHERE day = %s RETURNING day", (day,))
        else:
            self._all("""INSERT INTO day_marks (day, finished) VALUES (%s, %s)
                         ON CONFLICT (day) DO UPDATE SET finished = excluded.finished,
                         updated_at = now() RETURNING day""", (day, finished))

    # quests -----------------------------------------------------------
    def quests(self, start: date, end: date) -> list[dict]:
        rows = self._all("SELECT * FROM quests WHERE day BETWEEN %s AND %s ORDER BY day, slot", (start, end))
        return [{**r, **{k: None if r[k] is None else float(r[k]) for k in ("goal", "was", "floor")}} for r in rows]

    def add_quests(self, day: date, quests: list[dict]) -> None:
        """Kept only if the day has none, so two requests at once are safe."""
        with self._connect() as conn:
            for slot, q in enumerate(quests):
                conn.execute("""INSERT INTO quests (day, slot, kind, key, title, goal, was, floor, points)
                                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING""",
                             (day, slot, q["kind"], q["key"], q["title"], q["goal"], q["was"], q["floor"], q["points"]))

    def judge_quest(self, day: date, slot: int, status: str) -> bool:
        """Whether this call changed it. A won quest changes only by take_back_quest."""
        return bool(self._one("""UPDATE quests SET status = %s WHERE day = %s AND slot = %s AND status <> 'won'
                                 AND status <> %s RETURNING slot""", (status, day, slot, status)))

    def take_back_quest(self, day: date, slot: int, status: str) -> None:
        self._all("UPDATE quests SET status = %s WHERE day = %s AND slot = %s AND status = 'won' RETURNING slot", (status, day, slot))

    def quest_points(self) -> int:
        return int(self._all("SELECT coalesce(sum(points), 0) AS n FROM quests WHERE status = 'won'")[0]["n"])

    def quest_rewards(self) -> list[dict]:
        return self._all("SELECT id, name, cost, claimed_at FROM quest_rewards ORDER BY id")

    def set_reward(self, name: str, cost: int) -> None:
        self._one("""INSERT INTO quest_rewards (name, cost) VALUES (%s, %s)
                     ON CONFLICT ((true)) WHERE claimed_at IS NULL
                     DO UPDATE SET name = excluded.name, cost = excluded.cost RETURNING id""", (name, cost))

    def claim_reward(self, reward_id: int) -> bool:
        return bool(self._one("""UPDATE quest_rewards SET claimed_at = now() WHERE id = %s AND claimed_at IS NULL
                                 RETURNING id""", (reward_id,)))

    # weight goal ------------------------------------------------------
    def weight_goal(self) -> Optional[dict]:
        return self._one("""SELECT kind, rate, target_lb, sex, birth_year, height_in, activity, trains
                              FROM weight_goal WHERE id = 1""")

    def set_weight_goal(self, goal: Optional[dict]) -> None:
        if goal is None:
            self._all("DELETE FROM weight_goal RETURNING id")
            return
        self._all("""INSERT INTO weight_goal
                       (id, kind, rate, target_lb, sex, birth_year, height_in, activity, trains)
                     VALUES (1, %s, %s, %s, %s, %s, %s, %s, %s)
                     ON CONFLICT (id) DO UPDATE SET kind = excluded.kind, rate = excluded.rate,
                       target_lb = excluded.target_lb, sex = excluded.sex, birth_year = excluded.birth_year,
                       height_in = excluded.height_in, activity = excluded.activity, trains = excluded.trains,
                       updated_at = now() RETURNING id""",
                  tuple(goal[k] for k in ("kind", "rate", "target_lb", "sex", "birth_year", "height_in",
                                          "activity", "trains")))

    def weigh_ins(self, start: date) -> list[dict]:
        return self._all("""SELECT id, day, weight_lb FROM weigh_ins
                             WHERE day >= %s AND deleted_at IS NULL ORDER BY day, id""", (start,))

    def add_weigh_in(self, day: date, weight_lb: float, client_key: Optional[str]) -> int:
        row = self._one("""INSERT INTO weigh_ins (day, weight_lb, client_key) VALUES (%s, %s, %s)
                           ON CONFLICT (client_key) DO NOTHING RETURNING id""", (day, weight_lb, client_key)) \
            or self._one("SELECT id FROM weigh_ins WHERE client_key = %s", (client_key,))
        assert row is not None
        return int(row["id"])

    def delete_weigh_in(self, entry_id: int) -> bool:
        return self._one("""UPDATE weigh_ins SET deleted_at = now()
                             WHERE id = %s AND deleted_at IS NULL RETURNING id""", (entry_id,)) is not None

    def barcode_food(self, code: str) -> Optional[int]:
        row = self._one("SELECT food_id FROM barcodes WHERE code = %s", (code,))
        return int(row["food_id"]) if row else None

    def set_barcode(self, code: str, food_id: int) -> None:
        self._all("""INSERT INTO barcodes (code, food_id) VALUES (%s, %s)
                     ON CONFLICT (code) DO UPDATE SET food_id = excluded.food_id,
                     updated_at = now() RETURNING code""", (code, food_id))

    def listing(self, code: str, days: int) -> Optional[dict]:
        """fresh: asked for within this many days."""
        return self._one("SELECT *, checked_at > now() - make_interval(days => %s) AS fresh FROM product_listings WHERE code = %s", (days, code))

    def save_listing(self, code: str, ingredients: str, allergens: list[str], source: str) -> None:
        from psycopg.types.json import Jsonb

        self._all("""INSERT INTO product_listings (code, ingredients, allergens, source) VALUES (%s, %s, %s, %s)
                     ON CONFLICT (code) DO UPDATE SET ingredients = excluded.ingredients, allergens = excluded.allergens,
                     source = excluded.source, checked_at = now() RETURNING code""", (code, ingredients, Jsonb(allergens), source))

    def name_listing(self, code: str, pantry_key: str) -> None:
        self._all("UPDATE product_listings SET pantry_key = %s WHERE code = %s RETURNING code", (pantry_key, code))

    def named_listings(self) -> list[dict]:
        return self._all("SELECT pantry_key, ingredients, allergens FROM product_listings WHERE pantry_key IS NOT NULL AND ingredients <> ''")

    def last_active_intake(self, since_hours: float = 24) -> Optional[dict]:
        return self._one(
            """SELECT i.*, r.name AS recipe_name, f.description AS food_description
                 FROM intake_log i
                 LEFT JOIN batches b ON b.id = i.batch_id
                 LEFT JOIN recipes r ON r.id = b.recipe_id
                 LEFT JOIN foods f ON f.id = i.food_id
                WHERE i.deleted_at IS NULL
                  AND i.created_at >= now() - make_interval(secs => %s)
                ORDER BY i.created_at DESC, i.id DESC LIMIT 1""",
            (float(since_hours) * 3600,),
        )

    # drinks, settings, shopping, keys -----------------------------------
    def add_water(self, day: date, ml: int, name: str, client_key: str) -> int:
        row = self._one(
            """INSERT INTO water_log (drunk_on, ml, name, client_key) VALUES (%s, %s, %s, %s)
               ON CONFLICT (client_key) DO NOTHING RETURNING id""", (day, ml, name, client_key),
        ) or self._one("SELECT id FROM water_log WHERE client_key = %s", (client_key,))
        assert row is not None
        return int(row["id"])

    def water_between(self, start: date, end: date) -> list[dict]:
        return self._all("""SELECT id, drunk_on, ml, name, created_at FROM water_log
                             WHERE drunk_on BETWEEN %s AND %s AND deleted_at IS NULL
                             ORDER BY created_at, id""", (start, end))

    def delete_water(self, water_id: int) -> bool:
        return bool(self._all("""UPDATE water_log SET deleted_at = now()
                                  WHERE id = %s AND deleted_at IS NULL RETURNING id""", (water_id,)))

    # notes to Claude, and the morning check-in ---------------------------
    def butler_messages(self, limit: int) -> list[dict]:
        """The newest ones, oldest first."""
        return self._all("""SELECT * FROM (SELECT * FROM butler_messages WHERE deleted_at IS NULL
                             ORDER BY id DESC LIMIT %s) m ORDER BY id""", (limit,))

    def butler_message(self, message_id: int) -> Optional[dict]:
        return self._one("SELECT * FROM butler_messages WHERE id = %s AND deleted_at IS NULL", (message_id,))

    def add_butler_note(self, text: str, client_key: str) -> tuple[int, bool]:
        """Its id, and whether it's new rather than the same one sent again."""
        row = self._one("""INSERT INTO butler_messages (sender, text, client_key) VALUES ('me', %s, %s)
                           ON CONFLICT (client_key) DO NOTHING RETURNING id""", (text, client_key))
        if row:
            return int(row["id"]), True
        row = self._one("SELECT id FROM butler_messages WHERE client_key = %s", (client_key,))
        assert row is not None
        return int(row["id"]), False

    def butler_fired(self, note_id: int, run_url: str, problem: str) -> None:
        self._all("""UPDATE butler_messages SET run_url = %s, problem = %s, fired_at = now()
                      WHERE id = %s RETURNING id""", (run_url, problem, note_id))

    def butler_read(self, note_ids: list[int]) -> None:
        if note_ids:
            self._all("""UPDATE butler_messages SET read_at = coalesce(read_at, now()), problem = ''
                          WHERE id = ANY(%s) RETURNING id""", (note_ids,))

    def answer_butler(self, note_id: int, text: str) -> Optional[int]:
        """One statement, so two runs can't both answer a note."""
        row = self._one("""WITH note AS (UPDATE butler_messages SET answered_at = now(), problem = ''
                               WHERE id = %s AND sender = 'me' AND answered_at IS NULL AND deleted_at IS NULL
                               RETURNING id)
                           INSERT INTO butler_messages (sender, text, reply_to)
                           SELECT 'claude', %s, id FROM note RETURNING id""", (note_id, text))
        return int(row["id"]) if row else None

    def drop_butler(self, message_id: int) -> bool:
        return bool(self._all("""UPDATE butler_messages SET deleted_at = now()
                                  WHERE id = %s AND deleted_at IS NULL RETURNING id""", (message_id,)))

    def checkins(self, start: date, end: date) -> list[dict]:
        return self._all("""SELECT day, tired, stress, sore, stomach FROM morning_checkin
                             WHERE day BETWEEN %s AND %s ORDER BY day""", (start, end))

    def set_checkin(self, day: date, answers: dict) -> None:
        self._all("""INSERT INTO morning_checkin (day, tired, stress, sore, stomach) VALUES (%s, %s, %s, %s, %s)
                     ON CONFLICT (day) DO UPDATE SET tired = excluded.tired, stress = excluded.stress,
                       sore = excluded.sore, stomach = excluded.stomach, updated_at = now() RETURNING day""",
                  (day, answers["tired"], answers["stress"], answers["sore"], answers["stomach"]))

    def drop_checkin(self, day: date) -> None:
        self._all("DELETE FROM morning_checkin WHERE day = %s RETURNING day", (day,))

    def supplements(self) -> list[dict]:
        """What they take now, oldest first."""
        return self._all("""SELECT id, name, serving, nutrients, also, take, times, since FROM supplements
                             WHERE stopped_at IS NULL ORDER BY id""")

    def save_supplement(self, given: dict, supplement_id: Optional[int] = None) -> Optional[int]:
        """The id, or None when there is no such supplement to change."""
        from psycopg.types.json import Jsonb

        v = (given["name"], given["serving"], Jsonb(given["nutrients"]), given["also"], given["take"], given["times"])
        row = self._one("""INSERT INTO supplements (name, serving, nutrients, also, take, times, since)
                           VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id""", (*v, given["since"])) if supplement_id is None else \
            self._one("""UPDATE supplements SET name = %s, serving = %s, nutrients = %s, also = %s, take = %s, times = %s
                          WHERE id = %s AND stopped_at IS NULL RETURNING id""", (*v, supplement_id))
        return int(row["id"]) if row else None

    def stop_supplement(self, supplement_id: int) -> bool:
        return bool(self._all("""UPDATE supplements SET stopped_at = now()
                                  WHERE id = %s AND stopped_at IS NULL RETURNING id""", (supplement_id,)))

    def take_supplement(self, supplement_id: int, day: date, servings: float, amounts: dict) -> None:
        from psycopg.types.json import Jsonb

        self._all("""INSERT INTO supplement_log (supplement_id, taken_on, servings, amounts)
                     VALUES (%s, %s, %s, %s)
                     ON CONFLICT (taken_on, supplement_id) WHERE deleted_at IS NULL DO NOTHING
                     RETURNING id""", (supplement_id, day, servings, Jsonb(amounts)))

    def supplement_days(self, since: date) -> set[tuple[int, date]]:
        """Days each has any entry for, taken back ones too."""
        return {(int(r["supplement_id"]), r["taken_on"]) for r in self._all(
            "SELECT DISTINCT supplement_id, taken_on FROM supplement_log WHERE taken_on >= %s", (since,))}

    def redose_supplement(self, supplement_id: int, day: date, servings: float, amounts: dict) -> None:
        from psycopg.types.json import Jsonb

        self._all("""UPDATE supplement_log SET servings = %s, amounts = %s
                      WHERE supplement_id = %s AND taken_on = %s AND deleted_at IS NULL RETURNING id""",
                  (servings, Jsonb(amounts), supplement_id, day))

    def supplements_taken(self, start: date, end: date) -> list[dict]:
        return self._all("""SELECT l.id, l.supplement_id, l.taken_on, l.servings, l.amounts, s.name
                              FROM supplement_log l JOIN supplements s ON s.id = l.supplement_id
                             WHERE l.taken_on BETWEEN %s AND %s AND l.deleted_at IS NULL
                             ORDER BY l.taken_on, l.supplement_id""", (start, end))

    def untake_supplement(self, entry_id: int) -> Optional[date]:
        row = self._one("""UPDATE supplement_log SET deleted_at = now()
                            WHERE id = %s AND deleted_at IS NULL RETURNING taken_on""", (entry_id,))
        return row["taken_on"] if row else None

    def chart(self, chain: str) -> Optional[dict]:
        return self._one("SELECT * FROM restaurant_charts WHERE chain = %s", (chain,))

    def save_chart(self, chain: str, url: str, sha256: str, items: list[dict], problem: Optional[str], now: datetime) -> None:
        from psycopg.types.json import Jsonb

        self._all("""INSERT INTO restaurant_charts (chain, url, sha256, items, problem, miss, seen_at, tried_at)
                     VALUES (%s, %s, %s, %s, %s, NULL, %s, %s) ON CONFLICT (chain) DO UPDATE SET
                     url = excluded.url, sha256 = excluded.sha256, items = excluded.items, problem = excluded.problem,
                     miss = NULL, seen_at = excluded.seen_at, tried_at = excluded.tried_at RETURNING chain""",
                  (chain, url, sha256, Jsonb(items), problem, now, now))

    def chart_seen(self, chain: str, url: str, now: datetime) -> None:
        self._all("UPDATE restaurant_charts SET url = %s, miss = NULL, seen_at = %s, tried_at = %s WHERE chain = %s RETURNING chain",
                  (url, now, now, chain))

    def chart_missed(self, chain: str, why: str, now: datetime) -> None:
        self._all("""INSERT INTO restaurant_charts (chain, miss, tried_at) VALUES (%s, %s, %s)
                     ON CONFLICT (chain) DO UPDATE SET miss = excluded.miss, tried_at = excluded.tried_at RETURNING chain""",
                  (chain, why, now))

    def logo(self, slug: str) -> Optional[dict]:
        return self._one("SELECT * FROM restaurant_logos WHERE slug = %s", (slug,))

    def logo_marks(self) -> dict[str, str]:
        """{slug: a short mark that changes when its picture does}."""
        return {r["slug"]: r["mark"] for r in self._all("SELECT slug, left(md5(picture), 8) AS mark FROM restaurant_logos")}

    def save_logo(self, slug: str, picture: bytes, source: str, now: datetime) -> None:
        self._all("""INSERT INTO restaurant_logos (slug, picture, source, seen_at) VALUES (%s, %s, %s, %s)
                     ON CONFLICT (slug) DO UPDATE SET picture = excluded.picture, source = excluded.source,
                     seen_at = excluded.seen_at RETURNING slug""", (slug, picture, source, now))

    def food_settings(self) -> dict[str, Any]:
        return {r["key"]: r["value"] for r in self._all("SELECT key, value FROM food_settings")}

    def set_food_setting(self, key: str, value: Any) -> None:
        from psycopg.types.json import Jsonb

        if value is None:
            self._all("DELETE FROM food_settings WHERE key = %s RETURNING key", (key,))
        else:
            self._all("""INSERT INTO food_settings (key, value) VALUES (%s, %s)
                         ON CONFLICT (key) DO UPDATE SET value = excluded.value,
                         updated_at = now() RETURNING key""", (key, Jsonb(value)))

    def shopping(self) -> list[dict]:
        """What's to buy, then what was ticked off in the last day."""
        return self._all("""SELECT * FROM shopping_list WHERE removed_at IS NULL
                             AND (got_at IS NULL OR got_at > now() - interval '1 day')
                             ORDER BY got_at IS NOT NULL, id""")

    def add_shopping(self, key: str, name: str, amount: str, meals: str, store: str = "", for_whom: str = "") -> Optional[int]:
        """None when it's on the list already."""
        row = self._one("""INSERT INTO shopping_list (key, name, amount, meals, store, for_whom) VALUES (%s, %s, %s, %s, %s, %s)
                            ON CONFLICT (key) WHERE got_at IS NULL AND removed_at IS NULL
                            DO NOTHING RETURNING id""", (key, name, amount, meals, store, for_whom))
        return int(row["id"]) if row else None

    def more_shopping(self, key: str, amount: str, meals: str) -> None:
        """The same thing for another meal: both amounts, and what they're for."""
        row = self._one("SELECT id, amount, meals FROM shopping_list WHERE key = %s AND got_at IS NULL AND removed_at IS NULL", (key,))
        if row:
            both = " + ".join(a for a in (row["amount"], amount) if a)[:200]
            names = row["meals"] if meals in row["meals"].split(", ") else ", ".join(m for m in (row["meals"], meals) if m)[:200]
            self._all("UPDATE shopping_list SET amount = %s, meals = %s WHERE id = %s RETURNING id", (both, names, row["id"]))

    def last_product(self, key: str, for_whom: str = "") -> Optional[dict]:
        """The Kroger product they picked for this, for the same one, the last time."""
        row = self._one("SELECT product FROM shopping_list WHERE key = %s AND for_whom = %s AND product IS NOT NULL ORDER BY id DESC LIMIT 1", (key, for_whom))
        return row["product"] if row else None

    def chosen_products(self, days: int, most: int) -> list[str]:
        """The Kroger products picked for the shopping list lately, the latest first."""
        return [r["upc"] for r in self._all("""SELECT product->>'upc' AS upc, max(id) AS latest FROM shopping_list
            WHERE product IS NOT NULL AND created_at > now() - make_interval(days => %s) GROUP BY product->>'upc' ORDER BY latest DESC LIMIT %s""", (days, most)) if r["upc"]]

    def last_line(self, key: str) -> Optional[dict]:
        """Where they meant to buy this the last time, and whom for."""
        return self._one("SELECT store, for_whom FROM shopping_list WHERE key = %s ORDER BY id DESC LIMIT 1", (key,))

    def shopping_stores(self, days: int) -> list[str]:
        """The stores named on the list lately, the latest first."""
        return [r["store"] for r in self._all("""SELECT store, max(id) AS latest FROM shopping_list
            WHERE store <> '' AND created_at > now() - make_interval(days => %s) GROUP BY store ORDER BY latest DESC""", (days,))]

    def times_bought(self, days: int) -> dict[str, int]:
        """How often each thing was ticked off the list."""
        return {r["key"]: int(r["n"]) for r in self._all(
            "SELECT key, count(*) AS n FROM shopping_list WHERE got_at > now() - make_interval(days => %s) GROUP BY key", (days,))}

    def recently_off_shopping(self, days: int) -> set[str]:
        return {r["key"] for r in self._all(
            """SELECT DISTINCT key FROM shopping_list
                WHERE GREATEST(got_at, removed_at) > now() - make_interval(days => %s)""", (days,))}

    def change_shopping(self, item_id: int, got: Optional[bool] = None, removed: bool = False,
                        product: Optional[dict] = None, store: Optional[str] = None, for_whom: Optional[str] = None) -> bool:
        from psycopg.types.json import Jsonb

        if got is False and self._one(
                """SELECT 1 FROM shopping_list o JOIN shopping_list t ON t.key = o.key AND t.id <> o.id
                    WHERE t.id = %s AND o.got_at IS NULL AND o.removed_at IS NULL""", (item_id,)):
            got, removed = None, True  # it was added again since, so one line is enough
        sets, params = [], []
        if got is not None:
            sets.append("got_at = " + ("COALESCE(got_at, now())" if got else "NULL"))
        if removed:
            sets.append("removed_at = now()")
        if product is not None:
            sets.append("product = %s")
            params.append(Jsonb(product) if product else None)
        if store is not None:
            sets.append("store = %s")
            params.append(store)
        if for_whom is not None:
            sets.append("for_whom = %s")
            params.append(for_whom)
        if not sets:
            return True
        return bool(self._all(f"""UPDATE shopping_list SET {', '.join(sets)}
                                   WHERE id = %s AND removed_at IS NULL RETURNING id""", (*params, item_id)))

    # the built-in recipe book ---------------------------------------------
    def book_id(self) -> int:
        return int(self._all("SELECT nextval('book_seq') AS id")[0]["id"])

    def book_rows(self, kind: str) -> list[dict]:
        return [{**r["data"], "id": r["id"]} for r in self._all("SELECT id, data FROM book WHERE kind = %s ORDER BY id", (kind,))]

    def book_row(self, kind: str, row_id: int) -> Optional[dict]:
        row = self._one("SELECT id, data FROM book WHERE kind = %s AND id = %s", (kind, row_id))
        return {**row["data"], "id": row["id"]} if row else None

    def book_add(self, kind: str, data: dict) -> dict:
        from psycopg.types.json import Jsonb

        kept = {k: v for k, v in data.items() if k != "id"}
        return {**kept, "id": self._all("INSERT INTO book (kind, data) VALUES (%s, %s) RETURNING id", (kind, Jsonb(kept)))[0]["id"]}

    def book_put(self, kind: str, row_id: int, data: dict) -> dict:
        from psycopg.types.json import Jsonb

        kept = {k: v for k, v in data.items() if k != "id"}
        self._all("UPDATE book SET data = %s WHERE kind = %s AND id = %s RETURNING id", (Jsonb(kept), kind, row_id))
        return {**kept, "id": row_id}

    def book_drop(self, kind: str, row_id: int) -> None:
        self._all("DELETE FROM book WHERE kind = %s AND id = %s RETURNING id", (kind, row_id))

    def saved_keys(self) -> dict[str, bytes]:
        return {r["name"]: bytes(r["sealed"]) for r in self._all("SELECT name, sealed FROM saved_keys")}

    def save_key(self, name: str, sealed: bytes) -> None:
        self._all("""INSERT INTO saved_keys (name, sealed) VALUES (%s, %s)
                     ON CONFLICT (name) DO UPDATE SET sealed = excluded.sealed,
                     updated_at = now() RETURNING name""", (name, sealed))

    def drop_key(self, name: str) -> None:
        self._all("DELETE FROM saved_keys WHERE name = %s RETURNING name", (name,))

    # cooking losses ---------------------------------------------------
    def retention_count(self) -> int:
        row = self._one("SELECT count(*) AS n FROM retention_codes")
        return int(row["n"]) if row else 0

    def load_retention(self, rows: list[dict]) -> int:
        from psycopg.types.json import Jsonb

        with self._connect() as conn, conn.cursor() as cur:
            for r in rows:
                cur.execute(
                    """INSERT INTO retention_codes (code, food_group, description, factors)
                       VALUES (%s, %s, %s, %s)
                       ON CONFLICT (code) DO UPDATE SET food_group = EXCLUDED.food_group,
                         description = EXCLUDED.description, factors = EXCLUDED.factors""",
                    (r["code"], r["food_group"], r["description"], Jsonb(r["factors"])),
                )
        return len(rows)

    def search_retention(self, query: str, limit: int = 25) -> list[dict]:
        words = [w for w in query.replace(",", " ").split() if w]
        if not words:
            return self._all(
                "SELECT code, food_group, description FROM retention_codes ORDER BY code LIMIT %s",
                (limit,))
        where = " AND ".join(["description ILIKE %s"] * len(words))
        return self._all(
            f"""SELECT code, food_group, description FROM retention_codes
                 WHERE {where} ORDER BY description LIMIT %s""",
            (*[f"%{w}%" for w in words], limit),
        )

    def get_retention(self, codes: list[str]) -> dict[str, dict]:
        if not codes:
            return {}
        rows = self._all("SELECT * FROM retention_codes WHERE code = ANY(%s)", (list(codes),))
        return {r["code"]: r for r in rows}


def _quote(value: str) -> str:
    """libpq keyword/value quoting, so a password with spaces or quotes works."""
    escaped = str(value).replace("\\", "\\\\").replace("'", "\\'")
    return f"'{escaped}'"
