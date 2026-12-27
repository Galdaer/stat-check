"""main.py with real servers: it stops when a part does, so Docker can start it
again, and it stops when asked."""
import signal
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PART = """
import threading, time
from fastapi import FastAPI
app = FastAPI()
stuck = threading.Event()
@app.get("/health")
async def health():
    if stuck.is_set():
        time.sleep(60)  # holds this part's event loop, as a bug would
    return {}
@app.post("/stick")
def stick():
    stuck.set()
"""


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def two(tmp_path):
    (tmp_path / "one_part.py").write_text(PART)
    (tmp_path / "other_part.py").write_text(PART)
    (tmp_path / "broken_part.py").write_text("raise RuntimeError('no')")
    started = []

    def start(second="other_part"):
        ports = free_port(), free_port()
        code = (f"import sys; sys.path[:0] = [{str(ROOT)!r}, {str(tmp_path)!r}]\nimport os, main\n"
                "main.CHECK_EVERY, main.ANSWER_WITHIN, main.MISSES = .2, .3, 3\nmain.answers.__defaults__ = (.3,)\n"
                f"os._exit(main.run([main.Part('one', 'one_part', {ports[0]}), main.Part('two', {second!r}, {ports[1]})]))")
        started.append(subprocess.Popen([sys.executable, "-c", code], stderr=subprocess.PIPE, text=True))
        return started[-1], ports
    yield start
    for p in started:
        p.kill()


def ask(port, path="/health", data=None):
    until = time.monotonic() + 15
    while True:
        try:
            return urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", data=data, timeout=2).status
        except OSError:
            if time.monotonic() > until:
                raise
            time.sleep(.1)


def test_it_runs_both_and_stops_cleanly_when_asked(two):
    p, ports = two()
    assert [ask(n) for n in ports] == [200, 200]
    p.send_signal(signal.SIGTERM)
    assert p.wait(12) == 0


def test_a_stuck_part_ends_the_program(two):
    p, ports = two()
    assert [ask(n) for n in ports] == [200, 200]
    time.sleep(.6)  # seen answering
    ask(ports[1], "/stick", b"")
    assert p.wait(20) == 1
    assert "two stopped answering" in p.stderr.read()


def test_a_part_that_cant_start_ends_the_program(two):
    p, _ = two("broken_part")
    assert p.wait(20) == 1
