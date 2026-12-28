"""Oura's and Whoop's own scores: their names, their words, and nothing mixed."""
from datetime import datetime, timezone

import pytest
from fastapi import HTTPException

import api
import db


def _rows(*given):
    return [{"Brand": b, "Score": s, "value": v, "time_ns": int(datetime(2026, 3, d, tzinfo=timezone.utc).timestamp()) * 10**9} for b, s, d, v in given]


def test_each_under_its_own_name(monkeypatch):
    monkeypatch.setattr(db, "select_rows", lambda *a, **k: _rows(("whoop", "strain", 9, 12.44), ("oura", "readiness", 10, 84.0), ("oura", "readiness", 9, 91.0), ("polar", "recovery", 9, 4.0), ("whoop", "recovery", 9, None)))
    got = api.get_health_device_scores(days=30).scores
    assert [(s.name, s.top, s.latest.value, str(s.latest.date), s.word, len(s.points)) for s in got] == [
        ("Oura Readiness", 100, 84.0, "2026-03-10", "Good", 2), ("Whoop Day Strain", 21, 12.4, "2026-03-09", "Moderate", 1)]


@pytest.mark.parametrize("kind,value,word", [(("oura", "readiness"), 85, "Optimal"), (("oura", "activity"), 59, "Pay attention"), (("whoop", "recovery"), 67, "Green"),
                                             (("whoop", "recovery"), 66.6, "Green"), (("whoop", "recovery"), 33, "Red"), (("whoop", "strain"), 21, "All out"), (("whoop", "strain"), 0, "Light")])
def test_the_brands_own_words(kind, value, word):
    assert api.device_scores._word(api.device_scores.KINDS[kind], value) == word


def test_none(monkeypatch):
    monkeypatch.setattr(db, "select_rows", lambda *a, **k: [])
    with pytest.raises(HTTPException) as e:
        api.get_health_device_scores(days=30)
    assert e.value.status_code == 404
