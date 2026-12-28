# Oura, Whoop, Polar, Withings and other brands

Stat Check reads these through
[Open Wearables](https://github.com/the-momentum/open-wearables), a free program
that runs beside it on your own computer. Each brand also wants you to register
a free app of your own, which takes a few minutes and is what lets your server
ask for your data.

| | What it costs | What's missing |
|---|---|---|
| **Oura** | Needs an active Oura membership | |
| **Whoop** | Whoop only works with a membership | When each sleep stage happened. You get how long each lasted |
| **Polar** | Free | |
| **Withings** | Free, unless your account was made after October 12, 2026: then it needs a paid Withings+ membership | HRV, so no readiness |

A membership is between you and the brand. Stat Check charges nothing for this.

These steps were tried as far as each brand's own sign-in page. Nobody has
tested them with a real account yet, so please
[report anything odd](https://github.com/Galdaer/stat-check/issues).

## 1. Install Open Wearables

You need Stat Check running from `install/compose.yml`, and a private secure
address from [Tailscale](SECURE_ADDRESS.md#private-network-tailscale), because
Oura and Withings only send you back to an `https://` address.

1. Get Stat Check's files, which this part needs:

   ```bash
   git clone https://github.com/Galdaer/stat-check.git stat-check-files && cd stat-check-files/install/open-wearables
   ```

2. In that folder, run this with your own address:

   ```bash
   sh setup.sh https://my-server.tail1234.ts.net
   ```

   It makes the passwords and shows the one you sign in with. That is also kept in
   the `.env` file it writes there.
3. Start it. The first time downloads about 900 MB.

   ```bash
   docker compose up -d
   ```

4. Give it two addresses on your private network:

   ```bash
   sudo tailscale serve --bg --https=8443 8020
   ```

   ```bash
   sudo tailscale serve --bg --https=8444 8021
   ```

5. Open `https://my-server.tail1234.ts.net:8444` with your own name in it, and sign in as
   `me@example.com`.

Use `serve`, not `funnel`: `funnel` puts it on the open internet.

## 2. Register your app with the brand

In Stat Check, open **Settings**, then **Other watches and rings**, and unfold your
brand. The steps there show the exact address to give it.

Put the Client ID and Client Secret it gives you in
`install/open-wearables/.env`, then run `docker compose up -d` in that folder again.

## 3. Connect your device

1. In Open Wearables, choose **Users**, **Add user** and add yourself.
2. Copy your pairing link, open it, and choose your brand. You sign in on the
   brand's own site.
3. Choose **Settings**, **New key**. Copy the key right away: it's shown once.
4. In Stat Check, under **Other watches and rings**, enter
   `http://open-wearables:8000` as the address, and paste the key.

Stat Check takes the last 90 days, then looks every 10 minutes. Open Wearables
asks most brands for new data about once an hour.

Oura Readiness and Activity, and Whoop Recovery and Day Strain, are kept under the brand's own
name at `/health-device-scores`. They aren't mixed into Stat Check's own readiness.

## If something goes wrong

- **The brand says the redirect address doesn't match:** it has to be exactly the
  same in both places, with `:8443` and no slash at the end.
- **Open Wearables won't let you sign in:** open it at the `:8444` address, not by
  its number on your network. It refuses any other.
- **Stat Check can't find it:** `http://open-wearables:8000` works only when both run on
  the same computer from the files in `install/`. If you run Stat Check from
  `docker-compose.yml` instead, change `stat-check_default` in
  `install/open-wearables/compose.yml` to that setup's network, listed by `docker network ls`.

## To remove it

In `install/open-wearables`, `docker compose down -v` deletes it and its copy of
your data. What Stat Check already collected stays.
