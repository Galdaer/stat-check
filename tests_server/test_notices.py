"""Alerts for the phone: what's worth one, and what isn't."""

import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "server")]

import health_app_core as core  # noqa: E402
import notices  # noqa: E402

NOW = datetime(2026, 12, 29, 8, 0, tzinfo=ZoneInfo("America/Chicago"))
FINE = {"flagged": False, "respiration_flagged": False, "respiration_rise": None, "recent_dates": ["2026-12-28", "2026-12-29"]}


def server(**paths):
    """Answers by path. An int is that error."""
    def stat(method, path, params, body):
        got = paths.get(path.strip("/").replace("-", "_"), 404)
        got = got(params) if callable(got) else got
        if isinstance(got, int):
            raise core.Upstream(got, "x")
        return got
    return stat


def no_food(*_):
    raise core.Upstream(0, "x")


def ask(kind, now=NOW, **paths):
    return notices.notices(server(**paths), no_food, now, [kind])


def outliers(value, day="2026-12-29", median=50, n=30, only="restingHeartRate"):
    def got(params):
        return {"point_count": n, "median": median, "outliers": [{"date": day, "value": value}]} if params["metric"] == only else 404
    return {"health_outliers": got, "health_metric": lambda p: {"points": []}}


class TestUnusual:
    def test_a_high_heart_rate_is_told_with_the_usual(self):
        [one] = ask("unusual", **outliers(66))["alerts"]
        assert one["id"] == "unusual:restingHeartRate:2026-12-29" and one["kind"] == "unusual"
        assert one["text"].startswith("Your resting heart rate today was 66 beats a minute. Your usual is about 50 beats a minute.")

    @pytest.mark.parametrize("change", [{"value": 38}, {"value": 66, "day": "2026-12-27"}, {"value": 66, "n": 9}])
    def test_good_news_old_news_and_guesses_are_not(self, change):
        assert ask("unusual", **outliers(**change)) == {"today": "2026-12-29", "alerts": [], "unread": []}

    def test_low_hrv_is_told_and_high_is_not(self):
        assert ask("unusual", **outliers(20, only="avgOvernightHrv"))["alerts"]
        assert not ask("unusual", **outliers(90, only="avgOvernightHrv"))["alerts"]


class TestIllness:
    def test_the_same_spell_keeps_its_id(self):
        def ids(last):
            return [a["id"] for a in ask("illness", health_baseline_deviation={**FINE, "flagged": True, "recent_dates": [last]})["alerts"]]
        assert ids("2026-12-28") == ids("2026-12-29") == ["illness:heart"] and ids("2026-12-27") == []

    def test_breathing_alone_and_nothing(self):
        got = ask("illness", health_baseline_deviation={**FINE, "respiration_flagged": True, "respiration_rise": 3.4})["alerts"]
        assert [a["id"] for a in got] == ["illness:breath"] and "3.4 times a minute faster" in got[0]["text"]
        assert ask("illness", health_baseline_deviation=FINE)["alerts"] == []


class TestStrap:
    BAD = {"date": "2026-12-29", "start_local": "2026-12-29T07:10:00", "skipped_reason": "too many beats misread (> 5%)", "pct_beats_corrected": 12}

    def test_only_while_theres_time(self):
        paths = {"health_morning_hrv": {"readings": [self.BAD]}}
        [one] = ask("strap", **paths)["alerts"]
        assert "12% of the beats were misread" in one["text"] and one["text"].endswith("before noon.")
        # One from just before noon still takes a while to arrive.
        assert ask("strap", NOW.replace(hour=13), **paths)["alerts"][0]["text"].endswith("tomorrow morning.")
        assert ask("strap", NOW.replace(hour=14), **paths)["alerts"] == []

    def test_a_good_one_or_none_is_quiet(self):
        assert ask("strap", health_morning_hrv={"readings": [{**self.BAD, "skipped_reason": None}]})["alerts"] == []
        assert ask("strap", health_morning_hrv={"readings": []})["alerts"] == []

    def test_one_that_counts_is_its_own_alert(self):
        good = {**self.BAD, "skipped_reason": None, "rmssd_ms": 41.6, "mean_hr": 57.8, "pct_beats_corrected": 1.24}
        [one] = ask("reading", NOW.replace(hour=16), health_morning_hrv={"readings": [good]})["alerts"]
        assert one["id"] == "reading:2026-12-29T07:10:00" and one["text"] == "It counts. HRV 42 ms, heart rate 58, and 1.2% of beats misread."
        for other in ([self.BAD], [], [{**good, "date": "2026-12-28"}]):
            assert ask("reading", health_morning_hrv={"readings": other})["alerts"] == []
        stat = server(health_morning_hrv={"readings": [good]})
        assert notices.notices(stat, lambda *_: {"pages_off": ["strap"]}, NOW, ["reading"])["alerts"] == []


class TestReady:
    def test_only_todays_and_once_whatever_the_score(self):
        def got(day="2026-12-29", said="typical", old=False):
            return ask("ready", health_readiness={"date": day, "is_stale": old, "interpretation": said})
        assert [(a["id"], a["text"]) for a in got()["alerts"]] == [("ready:2026-12-29", "A typical day for you.")]
        assert got(said="well_recovered")["alerts"][0]["id"] == "ready:2026-12-29"
        assert got("2026-12-28", old=True)["alerts"] == []
        for none in (404, 422):  # nothing to score yet isn't the same as not answering
            assert ask("ready", health_readiness=none) == {"today": "2026-12-29", "alerts": [], "unread": []}
        assert ask("ready", health_readiness=500)["unread"] == ["ready"]


def test_thawing_comes_from_the_food_side():
    def food(_method, path, *_):
        return {"items": [{"entry_id": 7, "on": "2026-12-31", "food": "Chicken thighs", "text": "For curry."}]} if path == "/api/thaw" else {}
    [one] = notices.notices(server(), food, NOW, ["thaw"])["alerts"]
    assert one == {"kind": "thaw", "id": "thaw:7:2026-12-31", "title": "Thaw the chicken thighs", "text": "For curry."}


class TestPressure:
    def read(self, *rows):
        return ask("pressure", heart_vitals_history={"readings": [
            {"timestamp": f"2026-12-29T1{i}:00:00+00:00", "posture": "sitting", "systolic": s, "diastolic": d, "single_reading_category": c}
            for i, (s, d, c) in enumerate(rows)]})["alerts"]

    def test_only_the_latest_counts(self):
        assert self.read((150, 95, "Stage 2 Hypertension"), (118, 76, "Normal")) == []
        [one] = self.read((118, 76, "Normal"), (150, 95, "Stage 2 Hypertension"))
        assert one["at"] == "2026-12-29T11:00:00+00:00" and one["text"].startswith("Sitting, 150/95.") and "911" not in one["text"]

    def test_very_high_says_when_to_call(self):
        assert "call 911 now" in self.read((190, 100, "Severe Hypertension"))[0]["text"]

    def test_the_names_are_still_the_ones_stat_check_uses(self):
        text = (ROOT / "api/statcheck/vitals.py").read_text()
        assert '"Stage 2 Hypertension"' in text and '"Severe Hypertension"' in text


class TestQuiet:
    def ask(self, day):
        return ask("quiet", health_metric=lambda p: {"points": [{"date": day, "value": 1}]} if day and p["metric"] == "totalSteps" else 404)

    def test_after_three_days_and_not_for_someone_without_a_watch(self):
        [one] = self.ask("2026-12-26")["alerts"]
        assert one["id"] == "quiet:2026-12-26" and "Saturday, December 26" in one["text"]
        assert self.ask("2026-12-27")["alerts"] == [] and self.ask(None) == {"today": "2026-12-29", "alerts": [], "unread": []}


def test_a_server_that_didnt_answer_is_not_good_news():
    got = notices.notices(server(health_baseline_deviation=0, health_outliers=500, health_metric=500, health_morning_hrv=0, health_readiness=500,
                                 heart_vitals_history=503), no_food, NOW, list(notices.KINDS))
    assert got["alerts"] == [] and got["unread"] == list(notices.KINDS)


def test_only_what_was_asked_for():
    assert notices.notices(server(), no_food, NOW, ["", "nonsense"]) == {"today": "2026-12-29", "alerts": [], "unread": []}


def test_what_they_hid_stays_quiet():
    got = notices.notices(server(health_baseline_deviation={**FINE, "flagged": True}), lambda *_: {"pages_off": ["illness"]}, NOW, ["illness"])
    assert got["alerts"] == [] and got["unread"] == []


def test_a_high_heart_rate_is_one_alert_not_two():
    stat = server(health_baseline_deviation={**FINE, "flagged": True}, **outliers(66))
    assert [a["id"] for a in notices.notices(stat, no_food, NOW, ["illness", "unusual"])["alerts"]] == ["illness:heart"]
    assert [a["kind"] for a in notices.notices(stat, no_food, NOW, ["unusual"])["alerts"]] == ["unusual"]
