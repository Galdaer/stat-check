# Food and nutrition

An optional part of Stat Check that logs meals with full vitamins and minerals from USDA
FoodData Central, and suggests what to eat from what you're short of. New in
0.6.0. The phone app that uses it is separate and isn't in this
repository.

Everything outside it is optional: Tandoor (recipes, meal plan, pantry),
Kroger (prices), a USDA key (packaged foods), the watch database
and Claude. A new install starts with no diet, no targets of its own and
nothing connected.

Without Tandoor, it keeps its own recipes, meal plan and pantry. Recipes can be
added by hand or from a web page that lists its recipe for search engines, as
most recipe sites do, then changed or deleted, all from a phone app. Its picture
can be any on that page, or a photo. Connect Tandoor and it
is used instead.

A planned meal is made of parts with the same date and meal: recipes, plain foods with their grams, or only a title. Plain foods count
toward the plan's nutrients as logging them would, and go on the shopping list when the pantry doesn't have them. The whole meal can
be logged at once.

### Leaving Tandoor

```bash
docker compose exec stat-check python main.py tandoor copy
```

copies its recipes, pictures, meal plan and pantry here, then compares the two. It only reads from Tandoor, and nothing uses the copy
yet. Run it as often as you like. `tandoor switch` in place of `tandoor copy` does the same, and if nothing differs, uses the copy from
then on. Restart Stat Check after it. `tandoor back` returns to Tandoor as you left it, without what you changed here since. Recipe
comments, ratings, unit conversions, store aisles and Tandoor's own shopping list aren't copied.

## Try it

Set these in `.env`, the last two each from `openssl rand -hex 32`:

```
STAT_CHECK_PARTS=food
COMPOSE_PROFILES=food-db
FOOD_DB_PASSWORD=
FOOD_SECRET_KEY=
```

`FOOD_SECRET_KEY` encrypts the keys saved in Settings, so back it up with the
database. Then:

```bash
docker compose up -d --build
```

It answers on `127.0.0.1:8016` with `Authorization: Bearer <FOOD_API_TOKEN>`.
The app server doesn't need that key; set it only if you connect something else.

Load USDA's generic foods once. Download the Foundation, SR Legacy and FNDDS
files as JSON from https://fdc.nal.usda.gov/download-datasets, put the zip files
in a folder named `usda` here, and run:

```bash
docker compose run --rm -v "$PWD/usda:/usda:ro" health-api sh -c 'python main.py load-foods /usda/*.zip'
```

## Comparing food with sleep, HRV and the rest

Each complete day's totals are saved beside the watch data, in whichever
database `DATABASE_BACKEND` names.
They show up as metrics such as `nutrition_sodium_mg` and
`nutrition_caffeine_mg`. With an extension module of your own
(`HEALTH_API_EXTENSION`), merge in the
three dictionaries from `api/food_metrics.py`.

Weight is one too, as `weight_lb`, with `body_fat_pct`, `muscle_mass_lb` and the
rest of what a scale measures. It comes from the scale, Health Connect, a connected
device or weights typed into the app, whichever there is.

## One PostgreSQL for everything

If garmin-grafana already keeps your watch data in PostgreSQL, the food
service can keep its own tables in that same database, so there's no second
one to run or back up. Leave `COMPOSE_PROFILES` empty and set these to
the values already in `.env`:

```
FOOD_DB_HOST=<POSTGRES_HOST>
FOOD_DB_NAME=<POSTGRES_DATABASE>
FOOD_DB_USER=<POSTGRES_USER>
FOOD_DB_PASSWORD=<POSTGRES_PASSWORD>
```

Choose this before you log anything: nothing is moved between databases.

## Rules it keeps

- Low FODMAP and low histamine are long lists, and each food on them has a level
  of its own: always avoided, avoided when possible, or fine. Where a food starts
  depends on how many published lists name it, which the settings show beside it.
  They go by names, not amounts. The sources are in `food/nutrition_lists.py`.
- An ingredient it can't place counts as a "no" for a strict diet, and it never
  calls a food safe.
- Suggestions, quests and rewards never push eating less.
- Targets come from the published reference intakes for your age and sex.
  Under 18, they stay off.

## Tests

```bash
python -m pytest -q tests_food
```

## Health records

The food service also keeps what someone writes down about their health: medicines, symptoms, blood tests and finger-stick glucose. They're
included in the backup.

- **Medicines** count as taken every day unless marked otherwise. One that's only for when it's needed is never counted.
- **Blood tests** are set beside the range the lab printed, and nothing else.
- **Glucose** uses the range the person's care team gave them, or the published one until they enter it. See [Glucose](ANALYTICS.md#glucose).
  Someone who tracks it is never given a quest to eat less sugar.

It never advises on a dose, a medicine or what to eat for a reading. The routes are under `/api/records`.
