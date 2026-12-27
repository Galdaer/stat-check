"""Only words written for people leave the server."""
import re
from pathlib import Path

import pytest
import requests

import said
import tandoor_client as tc
import weight_goal

FOOD = Path(said.__file__).parent


def test_words_for_people_pass_and_the_rest_stay_in_the_log(caplog):
    assert said.words(said.Wrong("That day isn't real.")) == "That day isn't real."
    for e in (ValueError("invalid literal for int(): '/srv/db'"), KeyError("password"), RuntimeError("host=10.0.0.5")):
        assert said.words(e) == said.GENERAL
    assert "10.0.0.5" in caplog.text


def test_no_message_is_raised_that_would_be_hidden():
    """A plain ValueError("Do this instead") would reach nobody."""
    plain = [f"{p.name}: {line.strip()}" for p in sorted(FOOD.glob("*.py")) if p.name != "nutrition_oidc.py"  # that one is at startup
             for line in p.read_text().splitlines() if re.search(r"raise (ValueError|LookupError|RuntimeError)\(", line)]
    assert plain == []


def test_tandoors_address_is_not_told(monkeypatch):
    client = tc.Client("t", "http://10.0.0.5:8080")

    def down(*_a, **_k):
        raise requests.ConnectionError("HTTPConnectionPool(host='10.0.0.5', port=8080)")
    monkeypatch.setattr(client.session, "request", down)
    with pytest.raises(tc.TandoorError) as e:
        client.request("GET", "recipe/")
    assert e.value.said == "Tandoor didn't answer. Try again in a minute"


def test_a_goal_that_is_refused_still_says_why():
    assert "adults" in said.words(weight_goal.NotAllowed("These rules are for adults 19 and over."))
