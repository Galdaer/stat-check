"""Food totals must work the same in InfluxDB and PostgreSQL."""

import json
import os
import subprocess
import sys
import uuid

import psycopg
import requests
from test_backends import INFLUX_URL, POSTGRES, ROOT, TZ, differences


def _run(**env):
    run = subprocess.run([sys.executable, str(ROOT / "tests_db" / "food_totals.py")], capture_output=True, text=True, env={
        **os.environ, "HEALTH_METRICS_TZ": TZ, "HEALTH_API_KEY": "", "HEALTH_API_EXTENSION": "food_metrics", **env})
    assert run.returncode == 0, run.stderr
    return json.loads(run.stdout)


def test_both_databases_agree():
    name = f"stat_check_food_{uuid.uuid4().hex[:8]}"
    with psycopg.connect(
        host=POSTGRES["POSTGRES_HOST"], port=POSTGRES["POSTGRES_PORT"], user=POSTGRES["POSTGRES_USER"],
        password=POSTGRES["POSTGRES_PASSWORD"], dbname=POSTGRES["POSTGRES_DATABASE"], autocommit=True,
    ) as conn:
        conn.execute(f"CREATE DATABASE {name}")
        try:
            influx = _run(DATABASE_BACKEND="influxdb", INFLUXDB_URL=INFLUX_URL, INFLUXDB_DB=name)
            postgres = _run(DATABASE_BACKEND="postgres", **{**POSTGRES, "POSTGRES_DATABASE": name})
        finally:
            conn.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
            requests.post(f"{INFLUX_URL}/query", data={"q": f'DROP DATABASE "{name}"'}, timeout=30)
    assert not differences(influx, postgres), json.dumps(differences(influx, postgres), indent=1)

    sodium, days = postgres["sodium by day"], postgres["days"]
    assert sodium[days["again"]] == 900 and not set(days["taken out"]) & set(sodium) and len(sodium) == 38
    assert postgres["before anything"] == [[], []] and postgres["check-in"] == [[3, None]]
    assert len(postgres["burned"]) >= 30 and postgres["scale"][0][:3] == ["2026-07-17", "09:15", 170.5]
    weights = postgres["/health-metric?metric=weight_lb&days=30"][1]["points"]
    assert [p["value"] for p in weights] == [171, 168, 167]  # typed, typed, a phone; the scale's is older and the watch's left out
    asked = {k: v for k, v in postgres.items() if k.startswith("/")}
    assert len(asked) == 4 and all(v[0] == 200 for v in asked.values()), asked
