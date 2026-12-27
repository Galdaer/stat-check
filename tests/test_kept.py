"""What an install keeps for itself: made once, private, and never half written."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import kept  # noqa: E402
import main  # noqa: E402


@pytest.fixture
def data(tmp_path, monkeypatch):
    monkeypatch.setenv("STAT_CHECK_DATA", str(tmp_path))
    return tmp_path


def test_the_key_is_made_once_and_is_private(data):
    a, b = {}, {}
    main.settings(a)
    main.settings(b)
    assert a["APP_SECRET_KEY"] == b["NUTRITION_SECRET_KEY"] and len(a["APP_SECRET_KEY"]) == 64
    assert (data / "secret_key").stat().st_mode & 0o777 == 0o600


def test_a_key_of_your_own_wins_and_none_is_made(data):
    env = {"FOOD_SECRET_KEY": "mine"}
    main.settings(env)
    assert env["APP_SECRET_KEY"] == "mine" and not (data / "secret_key").exists()


def test_a_key_that_cant_be_kept_isnt_used(monkeypatch):
    """A new one at each start would lock away everything saved with the last."""
    monkeypatch.setenv("STAT_CHECK_DATA", "/nowhere/at/all")
    env = {}
    main.settings(env)
    assert env["APP_SECRET_KEY"] == ""


def test_the_time_zone_comes_from_the_settings_page_unless_it_is_set(data):
    kept.change(timezone="Asia/Tokyo")
    kept.change(demo=False)
    chosen, fixed = {"HEALTH_METRICS_TZ": ""}, {"HEALTH_METRICS_TZ": "Europe/Paris"}
    main.settings(chosen)
    main.settings(fixed)
    assert (chosen["HEALTH_METRICS_TZ"], chosen["STAT_CHECK_TZ_FIXED"]) == ("Asia/Tokyo", "")
    assert (fixed["HEALTH_METRICS_TZ"], fixed["STAT_CHECK_TZ_FIXED"]) == ("Europe/Paris", "yes")


def test_a_password_can_come_from_a_file(data):
    (data / "pw").write_text("s3cret\n")
    env = {"FOOD_DB_PASSWORD_FILE": str(data / "pw"), "FOOD_SECRET_KEY": "k"}
    main.settings(env)
    assert env["APP_DB_PASSWORD"] == env["NUTRITION_DB_PASSWORD"] == "s3cret"


def test_a_damaged_file_is_treated_as_empty(data):
    (data / "server.json").write_text("{half")
    assert kept.read() == {}
