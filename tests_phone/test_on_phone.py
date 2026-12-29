"""The phone's entry point: it keeps what it's told, loads the foods once and never breaks the app."""

import gzip
import json
import re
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


def test_a_key_is_kept_only_as_the_phone_sealed_it(tmp_path):
    safe = """
import os, sqlite3, food_api, nutrition_fdc
class Got:
    status_code = 200
    def json(self): return {'foods': [{'fdcId': 7, 'description': 'Made Up Bar', 'dataType': 'Branded', 'gtinUpc': '000000000024'}]}
class Refused(Got): status_code = 403
nutrition_fdc.requests.request = lambda m, u, headers=None, **k: Got() if headers == {'X-Api-Key': 'made-up-key'} else Refused()
class Safe:
    def seal(self, b): return b'S' + bytes(x ^ 90 for x in b)
    def open(self, b): return bytes(x ^ 90 for x in b[1:]) if b[:1] == b'S' and OPENS else None
OPENS = True
food_api._keys.keep_with(on_phone._Safe(Safe()), on_phone.KEYS)
"""
    got = inside(tmp_path, safe + """
before = ask('GET', 'foods?q=zzbar')
wrong = ask('PUT', 'connections/usda', {'fields': {'api_key': 'wrong'}})
saved = ask('PUT', 'connections/usda', {'fields': {'api_key': 'made-up-key'}})
db = open(os.path.join(os.environ['STAT_CHECK_DATA'], 'food.db'), 'rb').read() + b''.join(open(os.path.join(os.environ['STAT_CHECK_DATA'], f), 'rb').read() for f in os.listdir(os.environ['STAT_CHECK_DATA']) if f.endswith('-wal'))
on_phone.save('""" + str(tmp_path / "b.zip") + """')
print(json.dumps({'before': before, 'wrong': wrong, 'saved': saved, 'plain': b'made-up-key' in db, 'settings': ask('GET', 'settings')['body']['connections'],
                  'kroger': ask('PUT', 'connections/kroger', {'fields': {'client_id': 'x'}})['status'], 'test': ask('POST', 'connections/usda/test')['body'],
                  'key': food_api._keys.get('usda')}))""")
    assert got["before"]["status"] == 200 and got["wrong"]["status"] == 400 and "refused" in json.dumps(got["wrong"]["body"])
    assert got["saved"]["status"] == 200 and got["plain"] is False and got["key"] == {"api_key": "made-up-key"}
    assert [c["id"] for c in got["settings"]["connections"]] == ["usda"] and got["settings"]["can_save"] and "made-up-key" not in json.dumps(got["settings"])
    assert got["kroger"] == 404 and got["test"]["ok"]
    import zipfile
    with zipfile.ZipFile(tmp_path / "b.zip") as z:
        assert not any("saved_keys" in n for n in z.namelist())
    # The next start, and then a phone whose key store has lost its key.
    again = inside(tmp_path, safe + "a = food_api._keys.get('usda')\nOPENS = False\nfood_api._keys.keep_with(on_phone._Safe(Safe()), on_phone.KEYS)\nprint(json.dumps([a, food_api._keys.get('usda'), ask('GET', 'foods?q=zzbar')['status']]))")
    assert again == [{"api_key": "made-up-key"}, {"api_key": ""}, 200]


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
from datetime import datetime
from zoneinfo import ZoneInfo
now = int(time.time()) - 5
today = str(datetime.fromtimestamp(now, ZoneInfo('America/Chicago')).date())  # the phone's day, not this computer's
ask('PUT', 'phone-health', {'on': True})
before = json.dumps(ask('GET', 'goal')['body'])  # and now it's remembered
sent = ask('POST', 'phone-health', {'first': today, 'last': today, 'weight': [[now, 70.0]]})
print(json.dumps({'sent': sent['body'], 'before': '154.' in before, 'after': '154.' in json.dumps(ask('GET', 'goal')['body'])}))""")
    assert got == {"sent": {"stored": 1}, "before": False, "after": True}


def test_a_weigh_in_from_a_scales_app_is_saved_once_beside_other_weights(tmp_path):
    got = inside(tmp_path, """
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
now = datetime.now(ZoneInfo('America/Chicago')); today = now.date().isoformat(); before = (now - timedelta(days=1))
ask('PUT', 'phone-health', {'on': True})
ask('POST', 'phone-health', {'first': before.date().isoformat(), 'last': today, 'weight': [[int(before.timestamp()) - 3600, 70.0]]})
row = {'date': today + 'T00:05', 'weight_lb': 150.2, 'body_fat_pct': 20.1, 'muscle_mass_lb': 114.0}  # no heart rate, so that column is never made
first = ask('POST', 'scale', {'rows': [row]}); page = json.dumps(ask('GET', 'goal')['body'])
print(json.dumps({'first': first['body'], 'again': ask('POST', 'scale', {'rows': [row]})['body'], 'both': ['150.2' in page, '154.' in page], 'fat': '20.1' in page,
    'bad': ask('POST', 'scale', {'rows': [{**row, 'weight_lb': 5}]})['status'], 'file': ask('POST', 'scale/export', {'file': 'YWJj' * 40})['body']}))""")
    assert got == {"first": {"added": 1, "filled": 0, "same": 0}, "again": {"added": 0, "filled": 0, "same": 1}, "both": [True, True], "fat": True, "bad": 422,
                   "file": {"detail": "That isn't an export of weigh-ins from FitDays."}}


def test_a_bad_backup_changes_nothing_and_says_so(tmp_path):
    first = inside(tmp_path, """
import os
ask('POST', 'water', {'key': 'key-00000001', 'ml': 300})
bad = str(os.path.join(os.environ['STAT_CHECK_DATA'], 'bad.zip')); open(bad, 'wb').write(b'not a zip')
good = bad.replace('bad.zip', 'good.zip'); on_phone.save(good); data = open(good, 'rb').read()
cut = bad.replace('bad.zip', 'cut.zip'); open(cut, 'wb').write(data[:-200])
print(json.dumps([json.loads(on_phone.bring_back(f)) for f in (bad, cut, '/nowhere')] + [os.path.exists(os.path.join(os.environ['STAT_CHECK_DATA'], 'restore.zip'))]))""")
    assert all("problem" in x for x in first[:3]) and first[3] is False
    # One that goes wrong only while it's being put in place.
    kept = tmp_path / "data" / "stat-check"
    import io
    import zipfile
    out = io.BytesIO()
    with zipfile.ZipFile(kept / "good.zip") as old, zipfile.ZipFile(out, "w") as new:
        for n in old.namelist():
            data = old.read(n)
            new.writestr(n, data.replace(b"300", b"three hundred") if n == "tables/water_log.csv" else data)
    (kept / "restore.zip").write_bytes(out.getvalue())
    again = "print(json.dumps({'said': json.loads(on_phone.said()), 'then': json.loads(on_phone.said()), 'water': '300' in json.dumps(ask('GET', 'water')['body']), 'left': [f for f in __import__('os').listdir(__import__('os').environ['STAT_CHECK_DATA']) if 'new' in f or f == 'restore.zip']}))"
    got = inside(tmp_path, again)
    assert "Nothing was changed" in got["said"]["problem"] and got["then"] == {} and got["water"] and got["left"] == []


def test_a_backup_comes_back_with_the_foods_the_app_brings(tmp_path):
    inside(tmp_path, "ask('POST', 'water', {'key': 'key-00000001', 'ml': 300}); on_phone.save('" + str(tmp_path / "mine.zip") + "'); print('1')")
    inside(tmp_path, "ask('POST', 'water', {'key': 'key-00000002', 'ml': 700}); print(on_phone.bring_back('" + str(tmp_path / "mine.zip") + "'))")
    got = inside(tmp_path, "print(json.dumps({'said': json.loads(on_phone.said()), 'water': ask('GET', 'water')['body'], 'oats': ask('GET', 'foods?q=oat')['body']}))")
    assert "is back" in got["said"]["done"] and "173904" in json.dumps(got["oats"])
    assert re.search(r": 300(\.0)?\b", json.dumps(got["water"])) and not re.search(r": 700(\.0)?\b", json.dumps(got["water"]))


def test_pages_opening_the_readings_at_once_all_get_them(tmp_path):
    out = subprocess.run([sys.executable, "-c", """
import os, sqlite3, sys, threading
sys.path[:0] = [sys.argv[1] + '/phone/standins', sys.argv[1] + '/api']
import db_sqlite
class Failed(Exception): pass
wrong = []
for n in range(40):
    os.environ['SQLITE_PATH'] = f'{sys.argv[2]}/{n}.db'
    with sqlite3.connect(os.environ['SQLITE_PATH']) as made:
        made.execute('CREATE TABLE T (time INTEGER, v REAL)')
    made.close()
    backend, together = db_sqlite.SqliteBackend(Failed, 'HealthAnnotations'), threading.Barrier(12)
    def page():
        together.wait()
        for _ in range(2):
            try: backend.daily_mean('T', 'v', 7, 0, 'UTC')
            except Exception as e: wrong.append(repr(e))
    all_ = [threading.Thread(target=page) for _ in range(12)]
    [t.start() for t in all_]; [t.join() for t in all_]
print(len(wrong), set(wrong))""", str(Path(__file__).resolve().parents[1]), str(tmp_path)], capture_output=True, text=True, timeout=120)
    assert out.stdout.startswith("0 "), out.stdout + out.stderr[-1500:]


def test_the_phone_makes_the_pictures_small(tmp_path):
    got = inside(tmp_path, """
import base64
class Phone:
    def jpeg(self, data, longest, least): return b'small real' if b'real' in data else None
on_phone._pictures(Phone())
n = ask('POST', 'recipe', {'name': 'Rice', 'servings': 2, 'ingredients': '1 cup rice', 'steps': 'Cook it.'})['body']['id']
send = lambda b: ask('PUT', f'recipe/{n}/picture', {'photo': base64.b64encode(b * 40).decode()})
print(json.dumps({'sent': send(b'real')['body'], 'shown': on_phone.photo(f'recipe:t{n}').decode(), 'wrong': send(b'text')['status'],
                  'still': ask('GET', f'recipe/{n}')['body']['photo'] == f'recipe:t{n}', 'off': ask('PUT', f'recipe/{n}/picture', {})['body'],
                  'none': ask('GET', f'recipe/{n}')['body']['photo'], 'no page': ask('GET', f'recipe/{n}/pictures')['status']}))""")
    assert got == {"sent": {"picture": True}, "shown": "small real", "wrong": 400, "still": True, "off": {"picture": False}, "none": None, "no page": 404}


def test_a_blood_pressure_reading_is_kept(tmp_path):
    got = inside(tmp_path, """
from datetime import datetime, timezone
at = datetime.now(timezone.utc).isoformat()
sent = ask('POST', 'readings', {'posture': 'sitting', 'systolic': 118, 'diastolic': 76, 'pulse': 61, 'timestamp': at})
print(json.dumps({'sent': sent['status'], 'log': ask('GET', 'log')['body']}))""")
    assert got["sent"] == 200 and got["log"]["readings"][0]["systolic"] == 118


def test_a_recipe_goes_on_the_plan_and_the_shopping_list(tmp_path):
    got = inside(tmp_path, """
ask('POST', 'recipe', {'name': 'Oat bowl', 'servings': 2, 'ingredients': '1 cup oats\\n2 tbsp honey\\nWater', 'steps': 'Cook it.'})
rid = ask('GET', 'dishes')['body']['dishes'][0]['tandoor_id']
needs = ask('GET', f'recipe/{rid}/needs?times=2')['body']
first = ask('POST', 'shopping/recipe', {'recipe': needs['name'], 'items': [{'key': i['key'], 'name': i['name'], 'amount': i['amount']} for i in needs['items']]})
again = ask('POST', 'shopping/recipe', {'recipe': needs['name'], 'items': [{'name': 'honey', 'amount': '1 tbsp'}]})
from datetime import date
plan = ask('POST', 'plan', {'date': date.today().isoformat(), 'meal': 'Dinner', 'servings': 1, 'title': '', 'tandoor_id': rid})
print(json.dumps({'needs': needs, 'first': first, 'again': again['body']['items'], 'plan': plan['status'], 'bad': ask('GET', 'recipe/12345/needs')['status']}))""")
    assert [(i["name"], i["amount"]) for i in got["needs"]["items"]] == [("oats", "2 cup"), ("honey", "4 tbsp")]
    assert got["first"]["status"] == 200 and got["first"]["body"]["added"] == ["oats", "honey"]
    assert [i["amount"] for i in got["again"]] == ["2 cup", "4 tbsp + 1 tbsp"] and got["plan"] == 200 and got["bad"] == 404
