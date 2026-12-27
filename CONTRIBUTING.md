# Contributing

Contributions are welcome, especially from people with a device or service the
maintainer doesn't have. Stat Check is developed with a Garmin watch. What would help most:

- **Trying a device for real.** Oura, Whoop, Polar, Withings, Ultrahuman and Health Connect are built, but
  have only seen made-up data. Saying what worked and what didn't is a contribution.
- **New connections:** Fitbit, Samsung Health, and blood-pressure cuffs that sync on their own.
- **Food:** recipe services besides Tandoor, and stores besides Kroger.

## Connecting something new

- **Data already in your database** (another tool writes it): register it with the extension module (`HEALTH_API_EXTENSION`, see [Custom metrics](docs/GARMIN_GRAFANA.md#custom-metrics)). No code in this repo needed, but a documented example is still a welcome pull request.
- **Data fetched from an app or device**: [`api/rr_extractor.py`](api/rr_extractor.py) reads a watch's files, and [`ultrahuman.py`](ultrahuman.py) reads a brand's own service. Write through `db.write_points` so both database backends work, use your own measurement (never garmin-grafana's), make re-runs safe so a repeated fetch doesn't duplicate data, and for daily values mark days you can't fully account for instead of writing a low number.
- Add unit tests with the app's API stubbed, and say in the pull request which real account or device you checked it against.

Questions, ideas and "how does this work?" belong in [Discussions](https://github.com/Galdaer/stat-check/discussions); keep Issues for bugs. Bug reports with the endpoint, the query and what you expected are just as useful. Please leave out real health values you don't want public; the [demo data](docs/GARMIN_GRAFANA.md#trying-it-without-a-garmin-account) can usually reproduce a problem.

Because Stat Check is dual licensed, by submitting a contribution you agree it may be distributed under both the AGPL-3.0 and the commercial license.

## Running the tests

```bash
pip install pytest
python -m pytest -q tests
```

The unit tests cover the statistics and the InfluxDB query building with stubbed dependencies, so they need no database. A second suite runs the real FastAPI app against a fake database, checking routes, validation and the OpenAPI spec:

```bash
pip install -r requirements.txt httpx2
python -m pytest -q tests_http
```

A third loads the demo data into a real InfluxDB and a real PostgreSQL and checks that every endpoint gives the same answer on both. It makes its own databases and drops them afterwards, but use throwaway servers anyway:

```bash
docker run -d --rm -p 8086:8086 influxdb:1.8
docker run -d --rm -p 5432:5432 -e POSTGRES_USER=garmin -e POSTGRES_PASSWORD=test -e POSTGRES_DB=garmin_stats postgres:16-alpine
POSTGRES_PASSWORD=test python -m pytest -q tests_db
POSTGRES_USER=garmin POSTGRES_PASSWORD=test python -m pytest -q tests_phone
```

Food and the app server have their own. The second needs a throwaway PostgreSQL, named by `APP_DB_HOST`, `APP_DB_PORT`, `APP_DB_USER` and `APP_DB_PASSWORD`:

```bash
python -m pytest -q tests_food
python -m pytest -q tests_server
```

To try your changes in the full install, build it from this folder instead of downloading it:

```bash
docker compose -f install/compose.yml -f install/build.yml up -d --build
```

This one builds the image and starts all of it, with food and the app server on:

```bash
python -m pytest -q tests_image
```

The last one signs in to the MCP server through real identity providers (Keycloak and Dex), which it starts in Docker:

```bash
pip install -r mcp/requirements.txt
python -m pytest -q tests_oidc
```

All of these run on every push, and a release is published only if they pass.

`requirements.txt`, here and in `mcp/`, lists the exact version of every package, so a release can be rebuilt as it was. After changing a `requirements.in`, regenerate it with Python 3.12: `pip-compile --strip-extras --annotation-style=line requirements.in`.
