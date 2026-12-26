"""Notes from the app to Claude, and the morning check-in."""

import json
from datetime import date, datetime, timedelta, timezone

import pytest

import test_nutrition_api as base
from test_nutrition_api import svc  # noqa: F401
import nutrition_butler as butler
import nutrition_influx
import nutrition_keys

GOOD = "https://api.anthropic.com/v1/claude_code/routines/trig_01ABCdef/fire"
KEY = "note-key-{}"


class Said:
    def __init__(self, status=200, body=None):
        self.status_code, self.body = status, body

    def json(self):
        if self.body is None:
            raise ValueError
        return self.body


@pytest.fixture
def chat(svc):  # noqa: F811
    runs = []

    def wake():
        runs.append(1)
        if svc.refuses:
            raise ValueError(svc.refuses)
        return f"https://claude.ai/code/session_{len(runs)}"
    svc.wake, svc.awake, svc.refuses, svc.runs = wake, lambda: True, "", runs
    return svc


class TestTrigger:
    def test_sends_no_words_of_the_note_and_follows_no_redirect(self):
        sent = {}

        def post(url, **kw):
            sent.update(kw, url=url)
            return Said(200, {"claude_code_session_url": "https://claude.ai/code/session_1"})
        assert butler.call_trigger(GOOD, "tok", post) == "https://claude.ai/code/session_1"
        assert sent["json"] == {"text": butler.SAYS} and sent["allow_redirects"] is False
        assert sent["headers"]["Authorization"] == "Bearer tok"

    @pytest.mark.parametrize("url", [
        "https://evil.test/v1/claude_code/routines/trig_01ABCdef/fire", GOOD.replace("https", "http"), GOOD + "/x",
        GOOD.replace("api.anthropic.com", "api.anthropic.com.evil.test"), GOOD.replace("trig_", "x/../trig_"), GOOD + "\n"])
    def test_goes_nowhere_else(self, url):
        def post(*a, **kw):
            raise AssertionError("sent")
        with pytest.raises(ValueError, match="isn't a Claude trigger"):
            butler.call_trigger(url, "tok", post)

    @pytest.mark.parametrize("status,words", [(401, "refused that token"), (429, "limit"), (400, "paused"), (302, "isn't available"), (503, "isn't available")])
    def test_failures_are_said(self, status, words):
        with pytest.raises(ValueError, match=words):
            butler.call_trigger(GOOD, "tok", lambda *a, **kw: Said(status))

    def test_an_odd_run_page_is_dropped(self):
        assert butler.call_trigger(GOOD, "tok", lambda *a, **kw: Said(200, {"claude_code_session_url": "https://evil.test"})) == ""
        assert butler.call_trigger(GOOD, "tok", lambda *a, **kw: Said(200)) == ""

    def test_the_saved_address_must_be_anthropics(self):
        store = base.MemoryStore()
        keys = nutrition_keys.Keys(store, {"claude": lambda f: None}, "secret")
        with pytest.raises(ValueError, match="starts with"):
            keys.save("claude", {"address": "https://evil.test/fire", "token": "tok"})
        assert not keys.ready("claude") and store.sealed == {}
        keys.save("claude", {"address": GOOD, "token": "sk-hidden"})
        assert keys.ready("claude") and "sk-hidden" not in json.dumps(keys.status()) and GOOD not in json.dumps(keys.status())


class TestChat:
    def test_a_note_is_read_and_answered_once(self, chat):
        one = chat.butler_send(KEY.format(1), " What's for dinner? ")["id"]
        assert chat.butler_chat()["messages"][0]["state"] == "sent"
        got = chat.app_notes()
        assert [(n["note_id"], n["text"]) for n in got["to_answer"]] == [(one, "What's for dinner?")] and got["earlier"] == []
        assert chat.butler_chat()["messages"][0]["state"] == "read"
        assert chat.reply_in_app(one, "Chicken and rice.")["posted"] and not chat.reply_in_app(one, "Again.")["posted"]
        shown = chat.butler_chat()["messages"]
        assert [m["from"] for m in shown] == ["me", "claude"] and shown[0]["state"] == "answered" and shown[1]["answers"] == one
        later = chat.app_notes()
        assert later["to_answer"] == [] and [m["from"] for m in later["earlier"]] == ["them", "you"]

    def test_the_same_note_twice_starts_one_run(self, chat):
        assert chat.butler_send(KEY.format(1), "Hi") == chat.butler_send(KEY.format(1), "Hi")
        assert len(chat.runs) == 1 and len(chat.butler_chat()["messages"]) == 1

    def test_a_second_note_joins_a_run_that_hasnt_read_yet(self, chat):
        chat.butler_send(KEY.format(1), "One")
        chat.butler_send(KEY.format(2), "Two")
        assert len(chat.runs) == 1 and len(chat.app_notes()["to_answer"]) == 2
        chat.butler_send(KEY.format(3), "Three")
        assert len(chat.runs) == 2

    def test_an_old_unread_note_doesnt_hold_up_a_new_one(self, chat):
        chat.butler_send(KEY.format(1), "One")
        butler.send(chat.store, chat._wake, KEY.format(2), "Two", datetime.now(timezone.utc) + timedelta(seconds=61))
        assert len(chat.runs) == 2

    def test_a_failure_keeps_the_note_and_can_be_sent_again(self, chat):
        chat.refuses = "Claude has reached its limit for now."
        one = chat.butler_send(KEY.format(1), "Hi")["id"]
        m = chat.butler_chat()["messages"][0]
        assert (m["state"], m["problem"]) == ("failed", chat.refuses)
        chat.refuses = ""
        chat.butler_again(one)
        m = chat.butler_chat()["messages"][0]
        assert (m["state"], m["problem"]) == ("sent", None) and m["run"]
        chat.reply_in_app(one, "Hello.")
        with pytest.raises(ValueError, match="answered"):
            chat.butler_again(one)

    def test_not_connected_says_so(self, chat):
        chat.awake = lambda: False
        chat.butler_send(KEY.format(1), "Hi")
        got = chat.butler_chat()
        assert got["connected"] is False and "isn't connected" in got["messages"][0]["problem"] and chat.runs == []

    def test_limits_and_gone_messages(self, chat):
        for bad in ("  ", "x" * 2001):
            with pytest.raises(ValueError):
                chat.butler_send(KEY.format(1), bad)
        one = chat.butler_send(KEY.format(2), "Hi")["id"]
        chat.butler_drop(one)
        assert chat.butler_chat()["messages"] == [] and chat.app_notes()["to_answer"] == []
        for gone in (lambda: chat.reply_in_app(one, "x"), lambda: chat.butler_drop(one), lambda: chat.butler_again(99)):
            with pytest.raises(LookupError):
                gone()


class TestCheckin:
    def test_saved_changed_and_cleared(self, svc):  # noqa: F811
        wrote = []
        svc.checkin_write = lambda day, line: wrote.append(line)
        assert svc.checkins()["today"] is None
        got = svc.set_checkin({"tired": 2, "stomach": 5})["today"]
        assert (got["tired"], got["stress"], got["stomach"]) == (2, None, 5)
        assert wrote[-1].startswith("MorningCheckin tired=2.0,stomach=5.0 ")
        assert svc.set_checkin({"tired": 1})["today"]["stomach"] is None
        assert svc.set_checkin({})["today"] is None and wrote[-1] is None

    @pytest.mark.parametrize("v", [0, 6, 2.5, "3", True])
    def test_only_1_to_5(self, svc, v):  # noqa: F811
        with pytest.raises(ValueError):
            svc.set_checkin({"tired": v})

    def test_influx_down_still_saves(self, svc):  # noqa: F811
        def down(*a):
            raise OSError
        svc.checkin_write = down
        assert svc.set_checkin({"sore": 3})["today"]["sore"] == 3

    def test_only_its_own_measurement_is_cleared(self):
        assert 'FROM "MorningCheckin"' in nutrition_influx.delete_query([date(2026, 12, 22)], "America/New_York", "MorningCheckin")
