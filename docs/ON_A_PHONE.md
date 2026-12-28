# Stat Check inside a phone app

For people building an app: Stat Check can run inside an Android app, with no server. The app itself isn't in this
repo.

[`phone/on_phone.py`](../phone/on_phone.py) has these functions:

- `start(folder, timezone, foods, shrink, safe)` once, before anything else. `shrink` is the
  app's own object for making pictures small; without it, recipes have no pictures. `safe` is for [keys](#keys)
- `ask(verb, path, body)` gives what the [app server](APP_SERVER.md) would have answered, as `{status, body, won}`
- `photo(key)` gives a picture's bytes, or nothing
- `save(to)`, `look(file)`, `bring_back(file)` and `said()` are for [backups](#backups)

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

## Keys

With a key for USDA, barcodes and searches that find nothing on the phone are looked up there too. The app gives `start` an object that encrypts with the
phone's own key store, so Stat Check only ever keeps the encrypted copy:

- `safe.seal(bytes)` gives the encrypted bytes
- `safe.open(bytes)` gives them back, or `None` if it can't, as when the phone's key is gone

Without `safe`, no key can be saved. Keys are never shown again, and they stay out of backups.

## Backups

`save(to)` writes everything to one zip file, the same kind a server saves. So a backup moves from phone to phone, from a
phone to a server, or from a server to a phone. Saved keys stay out of it.

- `look(file)` gives `{"saved"}`, when the backup was made, or `{"problem"}` in words you can show.
- `bring_back(file)` checks it too and keeps a copy. The next `start` puts that in place of everything there, before anything
  opens it, so start the app again right after. If the backup turns out to be damaged, nothing changes.
- `said()` tells once how that went, as `{"done"}` or `{"problem"}`.

The zip isn't locked. Before it leaves the phone, lock it with a password the way [`locked.py`](../locked.py) describes. A server's
**Your data** page opens such a file with its password. Tell people to write it down, because nobody can open the file without it.

## Updates

Put the new version's code in the app and call `start` on the same `folder`. It adds what the older files lack and changes
nothing that was saved. If the phone dies partway, the next `start` finishes the job.

## What doesn't work there yet

- Reading a restaurant's chart, and logos
- Kroger and Tandoor
- AI apps, which need a server to connect to

## Tests

`tests_phone` asks a server and the phone version the same things, on the same made-up data, and compares every answer.
It also fills a folder with earlier releases and opens it with today's code, which needs their git tags.
It needs PostgreSQL:

```bash
POSTGRES_PASSWORD=test python -m pytest tests_phone
```
