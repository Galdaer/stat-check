# The app server

What a phone app talks to. It turns Stat Check's analysis and the food service
into screens, and looks after signing in. The phone app itself is separate and
isn't in this repository. New in 0.6.0.

## Try it

Set up food first ([FOOD.md](FOOD.md)), change this line in `.env`:

```
STAT_CHECK_PARTS=app
```

and start it again:

```bash
docker compose up -d --build
```

Find the setup code in the log:

```bash
docker logs stat-check-api 2>&1 | grep "enter this code"
```

Open `http://127.0.0.1:8018/setup`, enter the code, and choose a name and
password. Then scan the picture with an authenticator app, so signing in also
needs a code from your phone. The setup code works until there is an account,
and changes at each restart.

## Keep it off the open internet

This server holds health data. After installing, it only answers on the computer
it runs on. [SECURE_ADDRESS.md](SECURE_ADDRESS.md) has the steps for reaching it
from your phone. In order of preference:

1. **A private network, such as Tailscale (recommended).** Only your own devices
   can reach it, and Tailscale can give it the HTTPS address phones need.
2. **A public address behind a sign-in service such as Authelia.** Strangers are
   stopped before they reach this server's screens. See below.
3. **A public address with only the built-in login: not recommended.** The login
   is new, and nothing stands in front of it. If you do it anyway, turn on the
   second step, use HTTPS only, and keep it updated.

## The built-in login

- One account. The password needs 12 characters or more.
- The second step asks for a 6-digit code from an authenticator app on each new
  sign-in. It needs `FOOD_SECRET_KEY` to be set. Each code works once, and five
  wrong ones stop new sign-ins for 15 minutes.
- A phone stays signed in until it hasn't been used for 90 days.
- Six wrong tries from one address, or 40 from anywhere, stop new sign-ins for
  15 minutes. Phones already signed in carry on.
- `GET /app/api/devices` lists the phones that are signed in, and
  `DELETE /app/api/devices/<id>` removes one, for example a lost phone.
- `PUT /app/api/password` changes the password and signs out every other phone.
- `GET /app/api/report?days=90` is a summary to bring to an appointment: medicines, symptoms,
  blood tests, home readings and averages, for 30, 90, 180 or 365 days. An app draws it as a PDF.
- `/app/api/phone-health` takes readings a phone app has from its own health store,
  such as Android's Health Connect. `PUT {"on": true}` turns it on, `GET` says which
  day to send from, and `POST` takes up to 15 days at a time. The fields are in
  [`phone_health.py`](../phone_health.py). Health Connect has no sleep score, so
  readiness uses time asleep. It still needs HRV and resting heart rate, which not
  every watch's app shares there.
  Workouts, skin temperature at night and a scale's lean mass, bone, water and
  resting calories come in too. See [the research behind them](ANALYTICS.md).
- `/app/api/second-step` turns the second step on or off, with the password and a
  code.
- A name passed on by a reverse proxy (`Remote-User`) is ignored. Only the login
  counts.
- `POST /api/scale` saves weigh-ins an app has read from a scale's own app
  (FitDays), and `POST /api/scale/export` reads the file FitDays exports without
  saving it. The same weigh-in sent twice fills in what was missing and never
  changes a number. See [`scale.py`](../scale.py).
- `/settings` in a browser changes the same things as an app's Settings, plus the
  time zone. It asks for the password, and the second step if that is on, and
  signs you out after an hour.
- **Alerts**, on the same pages, sends a message to your phone through the ntfy app or
  a webhook, such as Home Assistant's, when a chest strap reading didn't count or Stat
  Check keeps starting again. It's off until you fill it in.
- **Alerts in the app** need no other service. `GET /api/alerts?kinds=strap,illness,unusual,pressure,quiet` lists what is worth telling, and the app looks every few hours and tells each thing once.
- Forgot the password, or lost the authenticator? This sets a new password, turns
  the second step off and signs every phone out:

```bash
docker exec -it stat-check-api python main.py reset-password
```

If a reverse proxy is in front of port 8018, set `HEALTH_APP_PROXY_IP` to
the proxy's address, so wrong guesses are counted for whoever made them and not
for the proxy.

## Your own sign-in service

Fill in the `HEALTH_APP_OIDC_...` lines to use one instead, and the built-in
login is switched off. It has only been used with Authelia: the addresses it
asks for are Authelia's.

## For an app

`GET /.well-known/stat-check` answers anybody, so an app can check an address it
was given: `sign_in` is where signing in happens (empty for the built-in login)
and `client_id` is the name to use there.

It signs in with a code and PKCE (S256), as with any OpenID service:
`/api/oidc/authorization` and `/api/oidc/token`. `HEALTH_APP_CLIENT_ID`
(`stat-check-app` if empty) and `HEALTH_APP_REDIRECT_URIS`
(`statcheck:/signed-in` if empty, several split by spaces) say which app may.
An optional `device` names the phone in the list. Everything else is under
`/app/api/`, with `Authorization: Bearer <access token>`.

## Tests

```bash
APP_DB_HOST=localhost APP_DB_USER=postgres APP_DB_PASSWORD=... python -m pytest -q tests_server
```

It makes and drops a database of its own there. Without those settings, the
login's tests are skipped.
