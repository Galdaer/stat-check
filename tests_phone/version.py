"""One version of Stat Check to ask: a server's real libraries on PostgreSQL, or the phone's stand-ins on SQLite.

Importing this decides which, from the command line: <server or phone> <answers.json> [the phone's folder]"""

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WHICH, OUT = sys.argv[1], sys.argv[2]
TZ = "America/Chicago"
PHONE = WHICH == "phone"
sys.path[1:1] = [str(ROOT / p) for p in (*(["phone/standins", "phone"] if PHONE else []), "", "server", "food", "api", "demo")]
if PHONE:
    import on_phone

    on_phone.start(sys.argv[3], TZ)
    go = lambda verb, path, body=None: (lambda a: (a["status"], a["body"], a["won"]))(  # noqa: E731
        json.loads(on_phone.ask(verb, path, json.dumps(body) if body is not None else "")))
else:
    os.environ.update(DATABASE_BACKEND="postgres", HEALTH_METRICS_TZ=TZ, HEALTH_APP_TZ=TZ, NUTRITION_TZ=TZ, NUTRITION_API_TOKEN="t",
                      HEALTH_API_KEY="", HEALTH_APP_OIDC_ISSUER="https://none.invalid", RESTAURANT_CHARTS="off", STAT_CHECK_DATA=str(Path(OUT).parent))
    from fastapi.testclient import TestClient

    import app_api
    import food_api
    import health_app_core as core
    from api import app as analysis

    def client(name, app):
        c = TestClient(app, headers={"Authorization": "Bearer t", "X-From-App": "1"})

        def call(verb, path, params, body):
            r = c.request(verb, path, params=params, json=body)
            if r.status_code >= 400:
                detail = r.json().get("detail")
                raise core.Upstream(r.status_code, detail if isinstance(detail, str) else f"{name} returned an error ({r.status_code}).")
            if (won := r.headers.get("X-Quests-Won")) and core.WINS.get() is not None:
                core.WINS.get().append(won)
            return r.json()
        return call

    food_api._fdc.search = lambda *_, **__: []  # neither may ask USDA
    app_api.stat, app_api.food = client("Stat Check", analysis), client("The nutrition service", food_api.app)
    app_api.app.user_middleware = [m for m in app_api.app.user_middleware if m.cls is app_api.Wins]  # nobody signs in here
    real = TestClient(app_api.app, raise_server_exceptions=False)

    def go(verb, path, body=None):
        from urllib.parse import unquote

        r = real.request(verb, "/api/" + path, json=body)
        won = r.headers.get("X-Quests-Won")
        try:
            return r.status_code, r.json(), json.loads(unquote(won)) if won else None
        except ValueError:
            return r.status_code, "not JSON", None
