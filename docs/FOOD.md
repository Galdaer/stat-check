# Food and nutrition (being moved in)

A second service that logs meals with full vitamins and minerals from USDA
FoodData Central, and suggests what to eat from what you're short of. It isn't
in a release yet. The phone app that uses it is separate and isn't in this
repository.

Everything outside it is optional: Tandoor (recipes, meal plan, pantry),
Kroger (prices), a USDA key (packaged foods), the watch database
and Claude. A new install starts with no diet, no targets of its own and
nothing connected.

Without Tandoor, it keeps its own recipes, meal plan and pantry. Recipes can be
added by hand or from a web page that lists its recipe for search engines, as
most recipe sites do. Connect Tandoor and it is used instead; the two are kept
apart, and nothing is copied between them yet.

## Try it

Add these to `.env`, each from `openssl rand -hex 32`:

```
FOOD_DB_PASSWORD=
FOOD_API_TOKEN=
FOOD_SECRET_KEY=
```

`FOOD_SECRET_KEY` encrypts the keys saved in Settings, so back it up with the
database. Then:

```bash
docker compose --profile food up -d --build food-api
```

It answers on `127.0.0.1:8016` with `Authorization: Bearer <FOOD_API_TOKEN>`.

Load USDA's generic foods once. Download the Foundation, SR Legacy and FNDDS
files as JSON from https://fdc.nal.usda.gov/download-datasets, put the zip files
in a folder named `usda` here, and run:

```bash
docker compose --profile food run --rm -v "$PWD/usda:/usda:ro" food-api sh -c 'python nutrition_fdc_import.py /usda/*.zip'
```

## Comparing food with sleep, HRV and the rest

Each complete day's totals are saved beside the watch data, in whichever
database `DATABASE_BACKEND` names. To use them in Stat Check, add this to
`.env`:

```
HEALTH_API_EXTENSION=food_metrics
```

and start the API again, built from this copy, because the last release doesn't
have it yet:

```bash
docker compose up -d --build health-api
```

They show up as metrics such as `nutrition_sodium_mg` and
`nutrition_caffeine_mg`. With an extension module of your own, merge in the
three dictionaries from `api/food_metrics.py`.

## One PostgreSQL for everything

If garmin-grafana already keeps your watch data in PostgreSQL, the food
service can keep its own tables in that same database, so there's no second
one to run or back up. Set these to the values already in `.env`:

```
FOOD_DB_HOST=<POSTGRES_HOST>
FOOD_DB_NAME=<POSTGRES_DATABASE>
FOOD_DB_USER=<POSTGRES_USER>
FOOD_DB_PASSWORD=<POSTGRES_PASSWORD>
```

and start it without its own database:

```bash
docker compose --profile food up -d --build --no-deps food-api
```

Choose this before you log anything: nothing is moved between databases.

## Rules it keeps

- An ingredient it can't place counts as a "no" for a strict diet, and it never
  calls a food safe.
- Suggestions, quests and rewards never push eating less.
- Targets come from the published reference intakes for your age and sex.
  Under 18, they stay off.

## Tests

```bash
python -m pytest -q tests_food
```
