# Beside garmin-grafana

Already running [garmin-grafana](https://github.com/arpanghosh8453/garmin-grafana)?
Stat Check can read the database it fills, and leaves its tables alone. For
everything on its own instead, see [Start here](../README.md#start-here).

## Requirements

- A running garmin-grafana stack using **InfluxDB 1.x** (its default) or its **PostgreSQL** backend.
  InfluxDB 3 isn't supported: its open-source edition only answers queries over the last 72 hours, and every analysis here needs weeks of history.
- Docker with Compose.

## Setup

1. Clone this repository next to your garmin-grafana folder.
2. Copy `.env.example` to `.env` and fill in the database settings from your garmin-grafana `compose.yml` (the `INFLUXDB_*` ones, or `DATABASE_BACKEND=postgres` and the `POSTGRES_*` ones), your time zone, and the name of garmin-grafana's Docker network (usually `<folder-name>_default`; check with `docker network ls`).
3. Start the API. This pulls the published image (amd64 or arm64); pin a release with `STAT_CHECK_VERSION=0.16.0` in `.env`.

   ```bash
   docker compose pull health-api
   docker compose up -d health-api
   ```

   To build from source instead: `docker compose up -d --build health-api`.

4. Check it:

   ```bash
   curl "http://localhost:8011/health-metric?metric=restingHeartRate&days=7"
   ```

   Interactive docs are at `http://localhost:8011/docs`.

## Chest-strap HRV (optional)

garmin-grafana stores each activity's smoothed heart rate, not the beat-to-beat R-R intervals a chest strap records. The R-R extractor fills that gap: every 30 minutes it downloads new activities' original FIT files with garmin-grafana's own Garmin Connect tokens and stores their R-R intervals in `HRV_RR_Intervals`.

1. Set `GARMIN_TOKENS_PATH` in `.env` to garmin-grafana's token folder (the one mounted at `/home/appuser/.garminconnect` in its compose file).
2. Start it:

   ```bash
   docker compose --profile chest-strap pull rr-extractor
   docker compose --profile chest-strap up -d rr-extractor
   ```

It mounts the tokens read-only and never refreshes them, so it can't interfere with garmin-grafana's login: when the token is about to expire it waits for garmin-grafana to refresh it. Each activity is downloaded once; wrist-only recordings are noted in `HRV_RR_Checked` and skipped after that. For a morning HRV reading, record a 3-5 minute seated activity with the strap soon after waking, about three mornings a week.

## Sleep score ratings (optional)

`/health-sleep-night` shows last night's score and stages from what garmin-grafana already stores. Garmin also rates each part of the score (time asleep, deep, REM, stress, wake-ups, restlessness) and says how much sleep you needed. The service above fetches those too, one request per new night, into `SleepScoreParts`. You don't need a chest strap for it: start the same `chest-strap` profile. `SLEEP_PARTS_INTERVAL_MINUTES=0` turns it off.

## Configuration

| Variable | Default | Purpose |
|---|---|---|
| `DATABASE_BACKEND` | `influxdb` | `influxdb` or `postgres`, matching garmin-grafana's setting |
| `INFLUXDB_URL` | `http://influxdb:8086` | InfluxDB 1.x URL |
| `INFLUXDB_DB` | `GarminStats` | Database garmin-grafana writes to |
| `INFLUXDB_USER` / `INFLUXDB_PASSWORD` | empty | InfluxDB credentials |
| `POSTGRES_HOST` / `POSTGRES_PORT` | `postgres` / `5432` | PostgreSQL server |
| `POSTGRES_USER` / `POSTGRES_PASSWORD` | `garmin` / empty | PostgreSQL credentials |
| `POSTGRES_DATABASE` | `garmin_stats` | Database garmin-grafana writes to |
| `POSTGRES_SSLMODE` | `prefer` | libpq `sslmode` |
| `HEALTH_METRICS_TZ` | `UTC` | IANA time zone used to group days |
| `HEALTH_API_KEY` | empty | When set, every request except `/health` needs this key |
| `GOTENBERG_URL` | empty | Enables `/health-data-summary-pdf` |
| `STAT_CHECK_VERSION` | `latest` | Image tag the compose file pulls, e.g. `0.16.0` |
| `GARMIN_TOKENS_PATH` | `../garmin-grafana/garminconnect-tokens` | R-R extractor: garmin-grafana's token folder (mounted read-only) |
| `RR_EXTRACT_INTERVAL_MINUTES` | `30` | R-R extractor: how often to look for new activities; `0` = only on `POST /extract-rr/{id}` |
| `RR_EXTRACT_LOOKBACK_DAYS` / `RR_EXTRACT_RETRY_HOURS` | `7` / `6` | R-R extractor: how far back to look, and when to retry a failed download |

The `POSTGRES_*` names and defaults are the same as garmin-grafana's, so you can copy them across. The API only reads garmin-grafana's tables. It writes its own: `HealthAnnotations` (annotations), `HeartVitalsManual` (blood pressure) and, from the extractor, `HRV_RR_Intervals` and `HRV_RR_Checked`. On PostgreSQL these use garmin-grafana's table layout, so its migration and dashboards treat them like any other.

To fix or remove a note, find its `id` and use it (add `-H "X-API-Key: <key>"` if you set one):

```bash
curl "http://localhost:8011/annotations?days=30"
curl -X PATCH http://localhost:8011/annotation/<id> -H "Content-Type: application/json" -d '{"text": "Travel week", "end_date": "2026-12-20"}'
curl -X DELETE http://localhost:8011/annotation/<id>
```

An edit changes only what you send. `"end_date": null` turns a note about a period into a single-day one.

![A Grafana chart of resting heart rate, overnight HRV and sleep score with a "Travel week (conference)" annotation](images/grafana-annotation.png)

To show annotations in Grafana, add an annotation query to a dashboard. On InfluxDB: `SELECT text FROM HealthAnnotations WHERE $timeFilter`. On PostgreSQL: `SELECT time, text FROM "HealthAnnotations" WHERE $__timeFilter(time)`.

The example compose file publishes the API on `127.0.0.1` only. If anything else can reach it, set `HEALTH_API_KEY` (for example the output of `openssl rand -hex 32`): every request except the `/health` liveness check then needs that key, in an `X-API-Key` header or as `Authorization: Bearer <key>`. That covers reading, logging and deleting, and also the `/docs` page, which a browser can't open without the header. Give the MCP server the same `HEALTH_API_KEY`. The key travels unencrypted over plain HTTP, so use a reverse proxy with HTTPS beyond your own LAN.

## Custom metrics

Weight and body composition are built in, as `weight_lb`, `body_fat_pct` and others. If you write other measurements to the same database, you can make them queryable like the built-in metrics. Put a Python module on the API's path and name it in `HEALTH_API_EXTENSION`:

```python
# my_metrics.py
EXTRA_METRICS = {
    "weight_kg": {"measurement": "ScaleStats"},  # field name = metric name
    "left_arm_systolic": {"measurement": "BP", "field": "systolic", "tags": {"arm": "left"}},
    "fat_to_muscle": {"measurement": "ScaleStats", "ratio": ("fat_pct", "muscle_pct")},
}
EXTRA_CADENCE_DAYS = {"ScaleStats": None, "BP": None}  # None = irregular, no gap checks
EXTRA_STALENESS_DAYS = {"ScaleStats": 14, "BP": 14}
EXTRA_SUMMARY_METRICS = ["weight_kg"]  # also shown in /health-summary
```

A tag filter keeps only points with those tag values, and a ratio divides the two fields' daily means. For deeper changes, a wrapper module can import `api` and add its own routes to `api.app`.

## Trying it without a Garmin account

`demo/generate_demo_data.py` writes 91 days of made-up data in garmin-grafana's InfluxDB layout. It has patterns for the analyses to find: resting heart rate slowly improves, a travel week 18 to 24 days ago raises resting HR and lowers HRV and sleep scores, sleep is better after active days, and a lifestyle journal shows worse sleep after alcohol (morning caffeine makes no difference). It needs only the Python standard library.

1. Start a throwaway InfluxDB on a network named like garmin-grafana's, under the name `influxdb`, so the defaults in `.env.example` reach it:

   ```bash
   docker network create garmin-grafana_default
   docker run -d --name demo-influx --network garmin-grafana_default --network-alias influxdb \
     -p 127.0.0.1:8086:8086 -e INFLUXDB_DB=GarminStats influxdb:1.8
   python3 demo/generate_demo_data.py --influx-url http://localhost:8086 --tz America/Chicago
   ```

2. Copy `.env.example` to `.env`, set `HEALTH_METRICS_TZ=America/Chicago`, and empty `INFLUXDB_USER` and `INFLUXDB_PASSWORD` (the demo database has no login).
3. Start the API as in [Setup](#setup) and try `http://localhost:8011/health-lifestyle-effects`.

To remove it all afterwards: `docker compose down`, `docker rm -f -v demo-influx` and `docker network rm garmin-grafana_default`.
