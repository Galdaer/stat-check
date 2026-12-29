"""The report for an appointment: what's kept, how much of it there is, and never what it means."""

import json
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import health_app_core as core  # noqa: E402
import report as reports  # noqa: E402

NOW = datetime(2026, 12, 21, 9, 0, tzinfo=ZoneInfo("America/New_York"))
RECORDS = {
    "medicines": [{"id": 1, "name": "Madeupine", "how": "10 mg every morning", "since": "2026-03-01", "as_needed": False},
                  {"id": 2, "name": "Sometimesol", "how": "", "since": None, "as_needed": True}],
    "stopped": [{"id": 3, "name": "Oldine", "how": "", "since": None, "stopped_on": "2026-12-01"},
                {"id": 4, "name": "Ancientine", "how": "", "since": None, "stopped_on": "2025-01-01"}],
    "missed": [{"id": 1, "name": "Madeupine", "day": "2026-12-10"}, {"id": 1, "name": "Madeupine", "day": "2026-12-02"}],
    "symptoms": [{"id": 9, "what": "Headache", "how_bad": 3, "day": "2026-12-20", "note": "after lunch"},
                 {"id": 8, "what": "headache ", "how_bad": 1, "day": "2026-12-11", "note": ""},
                 {"id": 7, "what": "Rash", "how_bad": 2, "day": "2026-01-02", "note": ""}],
    "labs": [{"id": 1, "test": "Ferritin", "value": 12.5, "unit": "ng/mL", "low": 20, "high": 250, "day": "2026-12-05", "compared": "below"}],
    "glucose": [{"id": 1, "mg_dl": 90.0, "taken_at": "2026-12-20T12:00:00+00:00", "moment": "fasting"},
                {"id": 2, "mg_dl": 110.0, "taken_at": "2026-12-19T12:00:00+00:00", "moment": "fasting"}],
    "range": {"low": 70, "high": 180, "theirs": False}}
SETTINGS = {"birth_year": 1980, "sex": "female", "height_in": 65.0, "units": "us", "diet": {"gluten": "strict", "tree_nut": "strict", "dairy": "prefer"}}


def make_food(**over):
    answers = {"/api/settings": SETTINGS, "/api/diet-lists": {"lists": [{"key": "fodmap", "name": "Low FODMAP"}]}, "/api/records": RECORDS,
               "/api/supplements": {"supplements": [{"name": "Vitamin D", "dose": "1 tablet", "since": "2026-05-01"}]},
               "/api/goal": {"units": "us", "days": [{"date": "2026-01-01", "lb": 170.0}, {"date": "2026-12-01", "lb": 150.0}, {"date": "2026-12-20", "lb": 152.4}]},
               "/api/period": {"days_logged": 12, "daily_average": [{"key": "sodium_mg", "label": "Sodium", "amount": 1500.4, "unit": "mg", "coverage": .5},
                                                                    {"key": "vit_d_ug", "label": "Vitamin D", "amount": 4.25, "unit": "ug", "coverage": 1.0}]}, **over}

    def food(method, path, params, body):
        assert method == "GET"
        if isinstance(answers[path], Exception):
            raise answers[path]
        return answers[path]
    return food


def make_stat(**over):
    readings = [{"timestamp": f"2026-12-{d}T14:05:00+00:00", "posture": "sitting", "systolic": s, "diastolic": 80.0, "pulse": 60.0,
                 "single_reading_category": "Stage 1 Hypertension"} for d, s in ((18, 131.0), (19, 135.0))]

    def stat(method, path, params, body):
        assert method == "GET"
        if path in over:
            raise over[path]
        if path == "/heart-vitals-history":
            return {"readings": readings}
        if path == "/health-metric" and params["metric"] in ("restingHeartRate", "sleepTimeSeconds"):
            v = 55.0 if params["metric"] == "restingHeartRate" else 27000.0
            return {"points": [{"date": "2026-01-01", "value": 999999.0}, {"date": "2026-12-19", "value": v}, {"date": "2026-12-20", "value": v}]}
        if path == "/health-trend":
            return {"direction": "inconclusive"}
        raise core.Upstream(404, "none")
    return stat


def made(days=90, food=None, stat=None):
    got = reports.report(stat or make_stat(), food or make_food(), NOW, days)
    return got, {p["key"]: p for p in got["parts"]}


def test_every_part_with_something_in_it_is_there():
    got, parts = made()
    assert list(parts) == ["about", "medicines", "symptoms", "pressure", "labs", "glucose", "weight", "device", "food"]
    assert got["from"] == "2026-09-23" and got["to"] == "2026-12-21" and got["missing"] == []
    for p in got["parts"]:
        for t in p["tables"]:
            assert t["rows"] and all(len(r) == len(t["columns"]) and all(isinstance(c, str) for c in r) for r in t["rows"]), p["key"]


def test_a_long_list_is_counted_not_written_out():
    diet = {"gluten": "strict", "fodmap.garlic": "strict", "fodmap.onion": "strict", "fodmap.okra": "prefer"}
    rows = made(food=make_food(**{"/api/settings": {**SETTINGS, "diet": diet}}))[1]["about"]["tables"][0]["rows"]
    assert ["Never eats", "gluten, 2 foods on the low FODMAP list"] in rows and ["Avoids when possible", "1 food on the low FODMAP list"] in rows


def test_medicines_say_what_is_taken_what_stopped_and_what_was_missed():
    current, stopped, missed, pills = made()[1]["medicines"]["tables"]
    assert current["rows"] == [["Madeupine", "10 mg every morning", "Mar 1, 2026"], ["Sometimesol", "", "Only when needed"]]
    assert [r[0] for r in stopped["rows"]] == ["Oldine"]
    assert missed["rows"] == [["Madeupine", "2"]] and pills["rows"] == [["Vitamin D", "1 tablet", "May 1, 2026"]]


def test_one_symptom_typed_two_ways_is_one():
    counted, each = made()[1]["symptoms"]["tables"]
    assert counted["rows"] == [["Headache", "2", "Severe", "Dec 20, 2026"]] and len(each["rows"]) == 2


def test_nothing_says_what_a_reading_means():
    got, parts = made()
    text = json.dumps(got).casefold()
    assert not any(word in text for word in ("hypertension", "stage 1", "elevated", "normal", "underweight", "healthy", "you should"))
    average, each = parts["pressure"]["tables"]
    assert average["rows"] == [["Sitting", "133/80", "60", "2"]] and each["rows"][0] == ["Dec 19, 2026, 9:05 am", "Sitting", "135/80", "60"]


def test_only_the_full_lists_go_to_the_back():
    assert [t["title"] for p in made()[0]["parts"] for t in p["tables"] if t["each"]] == ["Each symptom", "Each blood pressure reading"]


def test_only_this_time_is_counted():
    parts = made()[1]
    assert parts["weight"]["tables"][0]["rows"][1] == ["First in this time", "150 lb", "Dec 1, 2026"]
    assert parts["device"]["tables"][0]["rows"] == [["Resting heart rate", "55 bpm", "55 to 55", "2", "Can't tell"], ["Time asleep", "7.5 h", "7.5 to 7.5", "2", "Can't tell"]]
    assert "Rash" in json.dumps(made(365)[1]["symptoms"])


def test_food_says_what_is_uncertain():
    assert made()[1]["food"]["tables"][0]["rows"] == [["Sodium", "1,500 mg", "Some foods have no number for this"], ["Vitamin D", "4.2 mcg", ""]]


def test_metric_units():
    _, parts = made(food=make_food(**{"/api/settings": {**SETTINGS, "units": "metric"}, "/api/goal": {"units": "metric", "days": [{"date": "2026-12-20", "lb": 220.46226}]}}))
    assert parts["weight"]["tables"][0]["rows"] == [["Latest", "100 kg", "Dec 20, 2026"]]
    assert parts["glucose"]["tables"][0]["rows"] == [["Fasting", "5.6", "5 to 6.1", "2"]] and ["Height", "165 cm"] in parts["about"]["tables"][0]["rows"]


@pytest.mark.parametrize("path,titles", [("/api/records", ["Medicines and supplements", "Symptoms", "Blood tests", "Glucose"]), ("/api/supplements", ["Medicines and supplements"]),
                                         ("/api/period", ["Food and drink"]), ("/api/goal", ["Weight"]), ("/api/settings", ["About"]), ("/api/diet-lists", ["About"])])
def test_a_part_that_did_not_load_is_named_not_left_out(path, titles):
    got, parts = made(food=make_food(**{path: core.Upstream(500, "boom")}))
    assert got["missing"] == titles and not {t for t in titles} & {p["title"] for p in parts.values()}


@pytest.mark.parametrize("path,title", [("/heart-vitals-history", "Blood pressure"), ("/health-metric", "From a watch or ring"), ("/health-glucose", "Glucose")])
def test_the_same_for_the_health_side(path, title):
    assert made(stat=make_stat(**{path: core.Upstream(0, "no answer")}))[0]["missing"] == [title]


def test_someone_new_gets_an_empty_report_and_no_errors():
    empty = {"medicines": [], "stopped": [], "missed": [], "symptoms": [], "labs": [], "glucose": [], "range": {}}
    got, _ = made(food=make_food(**{"/api/settings": {}, "/api/records": empty, "/api/supplements": {"supplements": []}, "/api/goal": {"days": []}, "/api/period": {"days_logged": 0, "daily_average": []}}),
                  stat=lambda *a: (_ for _ in ()).throw(core.Upstream(404, "none")))
    assert got["parts"] == [] and got["missing"] == []


def test_a_long_list_says_it_was_cut():
    many = [{"id": i, "what": "Cough", "how_bad": 1, "day": "2026-12-20", "note": ""} for i in range(80)]
    each = made(food=make_food(**{"/api/records": {**RECORDS, "symptoms": many}}))[1]["symptoms"]["tables"][1]
    assert len(each["rows"]) == 60 and each["title"] == "Each symptom (the newest 60 of 80)" and each["each"]
