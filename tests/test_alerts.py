"""Alerts: where they may go, what they say, and that each is said once."""
import json
import sys
import threading
from datetime import datetime
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from socketserver import TCPServer

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import alerts  # noqa: E402
import kept  # noqa: E402

BAD = {"date": "2026-01-05", "start_local": "2026-01-05T07:00", "pct_beats_corrected": 12.4, "skipped_reason": "12.4% of beats misread (> 5.0%)"}
GOOD = {"date": "2026-01-05", "start_local": "2026-01-05T07:20", "pct_beats_corrected": 0.4, "skipped_reason": None}


@pytest.fixture
def phone(tmp_path, monkeypatch):
    monkeypatch.setenv("STAT_CHECK_DATA", str(tmp_path))
    got, answer = [], {"code": 200}

    class Hook(BaseHTTPRequestHandler):
        def do_POST(self):
            got.append((self.path, dict(self.headers), self.rfile.read(int(self.headers["Content-Length"])).decode()))
            self.send_response(answer["code"])
            if answer["code"] == 302:
                self.send_header("Location", "/elsewhere")
            self.end_headers()

        def log_message(self, *_):
            pass

    server = TCPServer(("127.0.0.1", 0), Hook)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    kept.change(alerts={"how": "webhook", "to": f"http://127.0.0.1:{server.server_address[1]}/hook", "kinds": ["strap", "restarts"]})
    yield got, answer
    server.shutdown()
    server.server_close()


def test_only_a_full_web_address_will_do():
    for ok in ("https://ntfy.sh/a-long-topic", "http://192.0.2.4:8123/api/webhook/abc"):
        assert alerts.address(f" {ok} ") == ok
    for bad in ("", "ntfy.sh/topic", "https://ntfy.sh", "https://ntfy.sh/", "file:///etc/passwd", "ftp://x/y", "https://me:pw@x/y", "https://x/a b",
                "https://x/a\nHost: y", "https://[x/y", "https://x:99999/y"):
        with pytest.raises(alerts.CantSend):
            alerts.address(bad)


def test_what_each_kind_of_address_gets(phone):
    got, answer = phone
    to = kept.read()["alerts"]
    alerts.send(to, "T", "Größe")
    alerts.send({**to, "how": "ntfy"}, "T", "Größe")
    assert json.loads(got[0][2]) == {"title": "T", "message": "Größe"}
    assert (got[1][1]["Title"], got[1][2]) == ("T", "Größe")
    for code in (302, 500):  # a redirect isn't followed
        answer["code"] = code
        with pytest.raises(alerts.CantSend, match=str(code)):
            alerts.send(to, "T", "x")
    assert "/elsewhere" not in [path for path, *_ in got]


def test_starting_again_and_again_is_said_once(phone):
    got, _ = phone
    at = 1_000_000.0
    alerts.starting(lambda: at)
    for n in range(6):
        alerts.stopping("food", lambda: at + n * 60)
        alerts.starting(lambda: at + n * 60 + 5)
    assert len(got) == 1 and "3 times" in got[0][2] and "food" in got[0][2]
    later = at + 8 * 3600  # a quiet stretch, then trouble again
    alerts.stopping()
    alerts.starting(lambda: later)
    for n in range(3):
        alerts.stopping("app", lambda: later + n)
        alerts.starting(lambda: later + n + 1)
    assert len(got) == 2 and "app" in got[1][2]


def test_being_asked_to_stop_is_no_trouble_but_vanishing_is(phone):
    got, _ = phone
    for n in range(5):
        alerts.starting(lambda: 1000.0 + n)
        alerts.stopping()
    assert not got
    for n in range(4):  # killed each time, with no word
        alerts.starting(lambda: 2000.0 + n)
    assert len(got) == 1 and "The part" not in got[0][2]


def test_one_that_didnt_arrive_is_tried_again(phone):
    got, answer = phone
    answer["code"] = 503
    for n in range(4):
        alerts.starting(lambda: 1000.0 + n)
    answer["code"] = 200
    alerts.starting(lambda: 1010.0)
    alerts.starting(lambda: 1011.0)
    assert len(got) == 2  # one refused, one arrived, none after


def test_nothing_is_sent_until_its_set_up(phone):
    got, _ = phone
    for setting in (None, {"how": "ntfy", "to": "http://127.0.0.1:1/x", "kinds": []}):
        kept.change(alerts=setting, stops=None, running=None)
        for n in range(5):
            alerts.starting(lambda: 1000.0 + n)
    assert not got


def test_no_data_volume_is_no_reason_not_to_start(monkeypatch):
    monkeypatch.setenv("STAT_CHECK_DATA", "/nowhere/at/all")
    alerts.starting()
    alerts.stopping("food")


def test_what_is_said_about_a_strap_reading():
    said = alerts.strap_message(BAD, {}, 8)
    assert "12% of the beats were misread" in said and "limit is 5%" in said and said.endswith("before noon.")
    assert alerts.strap_message(BAD, {}, 12).endswith("tomorrow morning.")
    assert "too short" in alerts.strap_message({**BAD, "skipped_reason": "only 40 s left"}, {}, 8)
    told = {"date": BAD["date"], "start": BAD["start_local"], "bad": True}
    assert alerts.strap_message(BAD, told, 8) is None
    assert "retake is good" in alerts.strap_message(GOOD, told, 8)
    assert alerts.strap_message(GOOD, {}, 8) is None and alerts.strap_message(None, {}, 8) is None
    assert alerts.strap_message(GOOD, {**told, "start": GOOD["start_local"], "bad": False}, 9) is None


def test_a_rejected_reading_reaches_the_phone_once(phone, monkeypatch):
    got, _ = phone

    class Analysis(BaseHTTPRequestHandler):
        def do_GET(self):
            body = json.dumps({"readings": [BAD]}).encode()
            self.send_response(200)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    server = TCPServer(("127.0.0.1", 0), Analysis)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    for hour in (2, 8, 8, 20):
        alerts.check_strap(server.server_address[1], datetime(2026, 1, 5, hour))
    server.shutdown()
    server.server_close()
    assert len(got) == 1 and "misread" in got[0][2]
    alerts.check_strap(server.server_address[1], datetime(2026, 1, 5, 9))  # nothing answers: no trouble
