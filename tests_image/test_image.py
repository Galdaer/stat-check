"""The image people run, with every part on and an empty database. Needs Docker."""
import subprocess
import time
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
RUN = "stat-check-test-" + uuid.uuid4().hex[:8]


def docker(*args, check=True):
    return subprocess.run(["docker", *args], check=check, capture_output=True, text=True).stdout.strip()


@pytest.fixture(scope="module")
def running():
    docker("build", "-q", "-t", RUN, str(ROOT))
    docker("network", "create", RUN)
    try:
        docker("run", "-d", "--name", RUN, "--network", RUN, "-e", "STAT_CHECK_PARTS=app", "-e", "FOOD_DB_PASSWORD=t",
               "-e", "FOOD_SECRET_KEY=only-for-tests", "-e", "RESTAURANT_CHARTS=off", "--restart", "unless-stopped", RUN)
        until = time.monotonic() + 120
        while subprocess.run(["docker", "exec", RUN, "python", "main.py", "check"], capture_output=True).returncode:
            assert time.monotonic() < until, subprocess.run(["docker", "logs", RUN], capture_output=True, text=True).stderr[-3000:]
            time.sleep(2)
        # The database comes last, as it can after a power cut.
        assert status(RUN, 8018, "/setup") == "503"
        docker("run", "-d", "--name", RUN + "-db", "--network", RUN, "--network-alias", "food-db",
               "-e", "POSTGRES_USER=nutrition", "-e", "POSTGRES_PASSWORD=t", "postgres:16-alpine")
        while status(RUN, 8018, "/setup") != "200":
            assert time.monotonic() < until, "setup never opened"
            time.sleep(1)
        yield RUN
    finally:
        docker("rm", "-f", "-v", RUN, RUN + "-db", check=False)
        docker("network", "rm", RUN, check=False)
        docker("rmi", RUN, check=False)


def status(name, port, path):
    return docker("exec", name, "curl", "-s", "-o", "/dev/null", "-w", "%{http_code}", f"http://127.0.0.1:{port}{path}")


def test_every_part_answers_and_the_private_ones_stay_shut(running):
    assert [status(running, p, "/health") for p in (8011, 8016, 8018)] == ["200"] * 3
    assert status(running, 8018, "/setup") == "200"
    assert status(running, 8018, "/app/api/today") == "401"
    assert status(running, 8016, "/api/day") == "401"


def test_food_metrics_are_there_without_another_setting(running):
    assert "nutrition_sodium_mg" in docker("exec", running, "curl", "-s", "http://127.0.0.1:8011/openapi.json") \
        or "nutrition_sodium_mg" in docker("exec", running, "curl", "-s", "http://127.0.0.1:8011/metrics-available")


def test_it_isnt_root(running):
    assert docker("exec", running, "id", "-u") == "1000"
