# Food and nutrition (being moved in)

A second service that logs meals with full vitamins and minerals from USDA
FoodData Central, and suggests what to eat from what you're short of. It isn't
in a release yet, and the phone app that goes with it hasn't been moved here.

Everything outside it is optional: Tandoor (recipes, meal plan, pantry),
Kroger (prices), a USDA key (packaged foods), InfluxDB (watch and scale data)
and Claude. A new install starts with no diet, no targets of its own and
nothing connected. Until the built-in recipes, plan and pantry are written,
those three pages need Tandoor.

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
Load USDA's generic foods once with
`docker exec stat-check-food python nutrition_fdc_import.py <the zip files>`,
from https://fdc.nal.usda.gov/download-datasets.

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
