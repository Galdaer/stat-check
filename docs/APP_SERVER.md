# The app server (being moved in)

What a phone app talks to. It turns Stat Check's analysis and the food service
into screens, and looks after signing in. The phone app itself is separate and
isn't in this repository. Nothing here is in a release yet.

## Try it

Set up the food service first ([FOOD.md](FOOD.md)), then:

```bash
docker compose --profile app up -d --build
```

Find the setup code in the log:

```bash
docker logs stat-check-app 2>&1 | grep "enter this code"
```

Open `http://127.0.0.1:8018/setup`, enter the code, and choose a name and
password. The code works until there is an account, and changes at each restart.

## The built-in login

- One account. The password needs 12 characters or more.
- A phone stays signed in until it hasn't been used for 90 days.
- Six wrong tries from one address, or 40 from anywhere, stop new sign-ins for
  15 minutes. Phones already signed in carry on.
- `GET /app/api/devices` lists the phones that are signed in, and
  `DELETE /app/api/devices/<id>` removes one, for example a lost phone.
- `PUT /app/api/password` changes the password and signs out every other phone.
- Forgot the password? This sets a new one and signs every phone out:

```bash
docker exec -it stat-check-app python accounts.py reset
```

**Phones need HTTPS.** Put a reverse proxy with a certificate, or a private
network such as Tailscale, in front of port 8018. Set `HEALTH_APP_PROXY_IP` to
the proxy's address, so wrong guesses are counted for whoever made them and not
for the proxy.

## Your own sign-in service

Fill in the `HEALTH_APP_OIDC_...` lines to use one instead, and the built-in
login is switched off. It has only been used with Authelia: the addresses it
asks for are Authelia's.

## For an app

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
