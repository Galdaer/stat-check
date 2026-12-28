"""A newer version of the app keeps everything an older one saved.

The first release that could run on a phone and the last two each fill a folder with made-up data, and today's code
opens it. Needs the releases' git tags, and is skipped without them."""

import io
import json
import re
import shutil
import subprocess
import sys
import tarfile

import pytest

from rows import rows
from test_same_answers import HERE, run

ROOT = HERE.parent
FIRST = (0, 10, 0)  # the first that could run on a phone


def releases():
    try:
        tags = subprocess.run(["git", "-C", str(ROOT), "tag"], capture_output=True, text=True).stdout.split()
    except OSError:
        return []
    found = [tuple(map(int, m.groups())) for t in tags if (m := re.fullmatch(r"v(\d+)\.(\d+)\.(\d+)", t))]
    found = sorted(v for v in found if v >= FIRST)
    return ["v" + ".".join(map(str, v)) for v in (found if len(found) < 4 else [found[0], *found[-2:]])]


def python(script, *more):
    return subprocess.run([sys.executable, str(script), *map(str, more)], capture_output=True, text=True, timeout=600)


@pytest.fixture(scope="module", params=releases() or [pytest.param(None, marks=pytest.mark.skip(reason="no release tags here"))])
def old(request, tmp_path_factory):
    at = tmp_path_factory.mktemp(request.param)
    code = subprocess.run(["git", "-C", str(ROOT), "archive", request.param], capture_output=True, check=True).stdout
    tarfile.open(fileobj=io.BytesIO(code)).extractall(at / "code", filter="data")
    done = python(at / "code/tests_phone/asking.py", "phone", at / "old.json", at / "phone")
    assert (at / "old.json").exists(), done.stderr[-3000:]
    return at, rows(at / "phone/stat-check")


def lost(before, after):
    """What was there and isn't now, or is different. New tables, rows and columns are fine."""
    out = [f"{t} is gone" for t in before if t not in after]
    for t in set(before) & set(after):
        for i, row in enumerate(before[t]):
            now = after[t][i] if i < len(after[t]) else {}
            out += [f"{t}, row {i}: {k}" for k, v in row.items() if k not in now or now[k] != v]
    return out


def test_nothing_is_lost(old, tmp_path):
    at, before = old
    shutil.copytree(at / "phone", tmp_path / "phone")
    got = run("phone", tmp_path / "new.json", str(tmp_path / "phone"), script="updating.py")
    assert all(before[f"food.{t}"] for t in ("intake_log", "recipes", "book", "batches", "water_log", "symptoms", "medicines", "shopping_list"))
    assert sum(map(len, before.values())) > 10_000
    assert not lost(before, got["rows"])[:20]
    # Every page still opens, and what's logged next is saved beside it.
    assert not {p: s for p, s in got["pages"].items() if s >= 500}
    assert set(got["new"].values()) == {200}
    after = rows(tmp_path / "phone/stat-check")
    assert len(after["food.water_log"]) == len(before["food.water_log"]) + 1 and not lost({"food.intake_log": before["food.intake_log"]}, after)


@pytest.mark.parametrize("at_change", [1, 2, 12, 40])
def test_a_phone_that_dies_while_updating(old, tmp_path, at_change):
    at, before = old
    shutil.copytree(at / "phone", tmp_path / "phone")
    assert run("phone", tmp_path / "dies.json", str(tmp_path / "phone"), script="updating.py", DIE_AT=str(at_change)) == "stopped"
    got = run("phone", tmp_path / "new.json", str(tmp_path / "phone"), script="updating.py")
    assert not lost(before, got["rows"])[:20] and set(got["new"].values()) == {200}


def test_an_older_backup_opens(old, tmp_path):
    at, _ = old
    first = run("phone", tmp_path / "first.json", str(tmp_path / "first"), script=at / "code/tests_phone/moving.py", MOVE_TO=str(tmp_path / "a.zip"))
    now = run("phone", tmp_path / "now.json", str(tmp_path / "now"), script="moving.py", MOVE_FROM=str(tmp_path / "a.zip"))
    assert not [p for p, a in now.items() if a[0] == 500] and now["another"] == [200, 200]
    was, back = (rows(tmp_path / f"{n}/stat-check") for n in ("first", "now"))
    for t in ("intake_log", "recipes", "book", "batches", "symptoms", "food_settings"):
        assert was[f"food.{t}"] and not lost({t: was[f"food.{t}"]}, {t: back[f"food.{t}"]})[:20]


def test_every_later_column_can_be_added(tmp_path):
    """SQLite adds fewer kinds of column than PostgreSQL, so one that only a server can add fails here first."""
    done = python(HERE / "columns.py", tmp_path / "out.json", tmp_path)
    assert (tmp_path / "out.json").exists(), done.stderr[-3000:]
    got = json.loads((tmp_path / "out.json").read_text())
    assert any(set(got["added"][t]) - set(got["was"][t]) for t in got["was"])
    for t, (columns, count) in got["now"].items():
        assert set(got["added"][t]) <= set(columns) and count >= 1, t
