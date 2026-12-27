"""Which parts run, the settings they get, and when the program gives up on one."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import main  # noqa: E402


def names(given):
    return [p.name for p in main.wanted(given)]


def test_which_parts_run():
    assert names("") == ["analysis"]
    assert names("food") == ["analysis", "food"]
    assert names("app") == names("food, App") == ["analysis", "food", "app"]
    with pytest.raises(SystemExit, match="nutrition"):
        names("nutrition")


def test_one_setting_reaches_every_part_that_needs_it():
    env = {"FOOD_DB_PASSWORD": "p", "FOOD_DB_HOST": "", "FOOD_SECRET_KEY": "k", "TANDOOR_URL": "http://t", "HEALTH_APP_TANDOOR_URL": "http://mine"}
    main.settings(env)
    assert (env["NUTRITION_DB_PASSWORD"], env["APP_DB_PASSWORD"], env["NUTRITION_DB_HOST"]) == ("p", "p", "food-db")
    assert env["APP_SECRET_KEY"] == env["NUTRITION_SECRET_KEY"] == "k"
    assert env["HEALTH_APP_TANDOOR_URL"] == "http://mine"
    assert env["HEALTH_API_EXTENSION"] == "food_metrics"


def test_food_metrics_are_left_out_without_food_and_never_replace_your_own():
    env, own = {}, {"HEALTH_API_EXTENSION": "mine"}
    main.settings(env, food=False)
    main.settings(own)
    assert "HEALTH_API_EXTENSION" not in env and own["HEALTH_API_EXTENSION"] == "mine"


def test_the_key_between_the_parts_is_hard_to_guess_and_new_each_time():
    a, b = {}, {}
    main.settings(a)
    main.settings(b)
    assert len(a["NUTRITION_API_TOKEN"]) > 40 and a["NUTRITION_API_TOKEN"] != b["NUTRITION_API_TOKEN"]


class Fakes:
    def __init__(self, *up):
        self.up, self.now = set(up), 0.0

    def watch(self, given="app"):
        return main.Watch(main.wanted(given), lambda port: port in self.up, lambda: self.now)


def test_a_part_that_stops_answering_is_given_up_on_only_after_several_misses():
    f = Fakes(8011, 8016, 8018)
    w = f.watch()
    assert w.stuck() is None
    f.up.discard(8016)
    assert [w.stuck() for _ in range(main.MISSES)] == [None] * (main.MISSES - 1) + ["food"]


def test_one_answer_starts_the_count_again():
    f = Fakes(8011, 8016)
    w = f.watch("food")
    w.stuck()
    for _ in range(3):
        f.up.discard(8016)
        assert not any(w.stuck() for _ in range(main.MISSES - 1))
        f.up.add(8016)
        assert w.stuck() is None


def test_a_slow_start_is_given_time():
    f = Fakes(8011)
    w = f.watch("food")
    assert not any(w.stuck() for _ in range(main.MISSES * 2))
    f.now = main.STARTING + 1
    assert [w.stuck() for _ in range(main.MISSES)][-1] == "food"
