# Stat Check inside a phone app

For people building an app: Stat Check can run inside an Android app, with no server. The app itself isn't in this
repo.

[`phone/on_phone.py`](../phone/on_phone.py) has three functions:

- `start(folder, timezone, foods)` once, before anything else
- `ask(verb, path, body)` gives what the [app server](APP_SERVER.md) would have answered, as `{status, body, won}`
- `photo(key)` gives a picture's bytes, or nothing

Everything is kept in `folder`, in two SQLite files. Nothing listens on the network, and there is no login: the
phone's own lock is what protects it, so keep `folder` where only your app can read it.

## What it needs

Python 3.12 in the app, for example with [Chaquopy](https://chaquo.com/chaquopy/), and `requests`, `PyJWT`, `segno` and
`tzdata`. Put these on its path, in this order: `phone/standins`, `phone`, the top folder, `server`, `food` and `api`.

Some of Stat Check's libraries are compiled, with no published build for Android. `phone/standins` has small versions of
the parts it uses: FastAPI, pydantic, and PostgreSQL's driver on top of SQLite. Never put that folder on a server's path.

`foods` is USDA's generic foods and cooking losses in one 1.3 MB file. Make it from a server that has
[loaded them](FOOD.md):

```bash
docker compose exec -T stat-check python - < phone/pack_foods.py > foods.json.gz
```

## Watches, rings and scales

They come from the phone's own health store, such as Health Connect. Send them to `phone-health` as an app would to a
server: see [OTHER_DEVICES.md](OTHER_DEVICES.md).

## What doesn't work there yet

- Reading a restaurant's chart, and pictures and logos
- Saving keys, so no Kroger, Tandoor or USDA search
- AI apps, which need a server to connect to

## Tests

`tests_phone` asks a server and the phone version the same things, on the same made-up data, and compares every answer.
It needs PostgreSQL:

```bash
POSTGRES_PASSWORD=test python -m pytest tests_phone
```
