"""Ask one version for every page, and move what it holds. In a process of its own, like asking.py.

    MOVE_FROM=<zip>  put this in first, instead of making data up
    MOVE_TO=<zip>    save everything at the end
"""

import json
import os
import re
import sys
from pathlib import Path

FROM, TO = os.environ.get("MOVE_FROM"), os.environ.get("MOVE_TO")
if FROM and sys.argv[1] == "phone":  # as the app does it: picked, then put in place at the next start
    kept_in = Path(sys.argv[3]) / "stat-check"
    kept_in.mkdir(parents=True, exist_ok=True)
    (kept_in / "restore.zip").write_bytes(Path(FROM).read_bytes())
from version import OUT, PHONE, ROOT, TZ, go  # noqa: E402

import demo_data  # noqa: E402
import food_api  # noqa: E402

if FROM and not PHONE:
    import backup

    with backup._connect({**os.environ}) as conn:
        backup.load(conn, FROM)
elif not FROM:
    demo_data.fill(TZ)
    demo_data.fill_food()
    for body in ({"diet": {"gluten": "strict"}, "never_eat": ["mush, \"room\""]}, {"pages_off": ["strap"]}, {"boxes_off": ["water.week", "trends.day-steps"]}):
        assert go("PUT", "settings", body)[0] == 200
    assert go("POST", "water", {"key": "key-00000001", "ml": 500})[0] == 200
    assert go("POST", "records/symptoms", {"what": "Headache,\n\"bad\" \u00e9", "how_bad": 2, "key": "key-00000002"})[0] == 200
    assert go("POST", "shopping", {"name": "Eggs", "amount": ""})[0] == 200
service = food_api.get_service()
service.forget_tandoor()
service.forget_readings()
service._read_ideas(False)
answers = {}
pages = re.findall(r'@app\.get\("/api/([^"{]*)"\)', (ROOT / "server/app_api.py").read_text())
pages += [f"trends?metric={m}&period=90" for m in ("hrv", "rhr", "sleep", "steps")] + ["patterns?period=90"] + [f"recipe/{n}" for n in range(1000000000, 1000000012)]
for page in pages:
    status, got, _ = go("GET", page)
    answers[page] = [status, got if status != 422 else "refused"]
if TO:
    if PHONE:
        import on_phone

        on_phone.save(TO)
    else:
        with open(TO, "wb") as f:
            backup.save(os.environ, f)
# New rows must not collide with the ones that moved.
answers["another"] = [go("POST", "water", {"key": "key-00000009", "ml": 250})[0], go("POST", "shopping", {"name": "Milk", "amount": "1"})[0]]
Path(OUT).write_text(json.dumps(answers))
os._exit(0)
