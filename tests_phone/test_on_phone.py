"""The phone's entry point: it keeps what it's told, loads the foods once and never breaks the app."""

import gzip
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PATHS = [str(ROOT / p) for p in ("phone/standins", "phone", "", "server", "food", "api")]
OATS = {"fdc_id": 173904, "description": "Cereals, oats, regular, dry", "data_type": "SR Legacy", "portions": [{"description": "1 cup", "grams": 81}],
        "nutrients": {"energy_kcal": 379, "protein_g": 13.15, "iron_mg": 4.25}}


def inside(tmp_path, code):
    """Runs in a process of its own, as an app start would. The last line printed is JSON."""
    packed = tmp_path / "foods.json.gz"
    if not packed.exists():
        packed.write_bytes(gzip.compress(json.dumps({"foods": [OATS], "retention": [
            {"code": "0001", "food_group": "01", "description": "CHEESE,BAKED", "factors": {"401": 65.0}}]}).encode()))
    head = (f"import sys, json; sys.path[1:1] = {PATHS!r}\n"
            "import requests\ndef no(*a, **k): raise requests.ConnectionError('the test has no network')\nrequests.sessions.Session.request = no\n"
            f"import on_phone; new = on_phone.start({str(tmp_path / 'data')!r}, 'America/Chicago', {str(packed)!r})\n"
            "ask = lambda v, p, b=None: json.loads(on_phone.ask(v, p, json.dumps(b) if b is not None else ''))\n")
    done = subprocess.run([sys.executable, "-c", head + code + "\nimport os; sys.stdout.flush(); os._exit(0)"], capture_output=True, text=True, timeout=120)
    assert done.stdout.strip(), done.stderr[-3000:]
    return json.loads(done.stdout.strip().splitlines()[-1])


def test_a_new_phone_finds_and_logs_food_and_still_has_it_next_time(tmp_path):
    first = inside(tmp_path, """
found = ask('GET', 'foods?q=oat')['body']
food = (found.get('foods') or found.get('fdc_foods') or found.get('own_foods'))[0]
print(json.dumps({'new': new, 'food': food, 'today': ask('GET', 'today')['status'],
                  'water': ask('POST', 'water', {'key': 'key-00000001', 'ml': 300}),
                  'nothing': ask('GET', 'foods?q=zzzz')}))""")
    assert first["new"] == 1 and first["food"]["food_id"] == OATS["fdc_id"]
    assert first["today"] == 200 and first["water"]["status"] == 200
    assert first["nothing"]["status"] == 200, "with no internet and no key, a search that finds nothing isn't an error"
    again = inside(tmp_path, "print(json.dumps({'new': new, 'water': ask('GET', 'water')['body']}))")
    assert again["new"] == 0 and "300" in json.dumps(again["water"])


def test_what_goes_wrong_is_an_answer(tmp_path):
    got = inside(tmp_path, """
import food_api
def boom(*a, **k): raise RuntimeError('secret path /data/x')
food_api._service.water = boom
print(json.dumps({'boom': ask('GET', 'water'), 'missing': ask('GET', 'recipe/12345'), 'nowhere': ask('GET', 'nope'),
                  'refused': ask('POST', 'water', {'key': 'x', 'ml': 5}), 'photo': on_phone.photo('recipe:t99'), 'odd': on_phone.photo('../../etc/passwd')}))""")
    assert got["boom"]["status"] in (500, 502) or "error" in json.dumps(got["boom"]["body"])
    assert "secret" not in json.dumps(got)
    assert (got["missing"]["status"], got["nowhere"]["status"], got["refused"]["status"]) == (404, 404, 422)
    assert isinstance(got["refused"]["body"]["detail"], list)
    assert got["photo"] is None and got["odd"] is None


def test_everything_it_keeps_is_in_its_own_folder(tmp_path):
    kept = inside(tmp_path, "import os; print(json.dumps([os.path.relpath(os.path.join(d, f), sys.argv[0] or '.') for d, _, fs in os.walk(os.environ['STAT_CHECK_DATA']) for f in fs]))")
    assert {Path(p).name.split(".db")[0] for p in kept if ".db" in p} <= {"food", "health"}


def test_only_generic_foods_are_packed():
    sys.path.insert(0, str(ROOT / "phone"))
    from pack_foods import pack

    asked = []

    class Store:
        def _all(self, sql, params=()):
            asked.append((sql, params))
            return [dict(OATS)] if "FROM foods" in sql else []

    got = json.loads(gzip.decompress(pack(Store())))
    assert [f["fdc_id"] for f in got["foods"]] == [OATS["fdc_id"]]
    assert "Branded" not in str(asked[0][1]) and "source = 'fdc'" in asked[0][0]


def test_a_new_weigh_in_shows_at_once(tmp_path):
    got = inside(tmp_path, """
import time
from datetime import date
today, now = str(date.today()), int(time.time()) - 5
ask('PUT', 'phone-health', {'on': True})
before = json.dumps(ask('GET', 'goal')['body'])  # and now it's remembered
sent = ask('POST', 'phone-health', {'first': today, 'last': today, 'weight': [[now, 70.0]]})
print(json.dumps({'sent': sent['body'], 'before': '154.' in before, 'after': '154.' in json.dumps(ask('GET', 'goal')['body'])}))""")
    assert got == {"sent": {"stored": 1}, "before": False, "after": True}
