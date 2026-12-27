# A secure address for your phone

Phones refuse plain `http://` connections, so an app needs an `https://` address
for this server. Set the server up on its own computer first
([APP_SERVER.md](APP_SERVER.md)), then choose one of these.

| | Private network (recommended) | Your own web address |
|---|---|---|
| Who can reach it | Only your own devices | Your home network, unless you open it further |
| What you need | A Tailscale account, and its app on the phone | A domain name, and two ports open on your router |
| Away from home | Works | Needs a VPN to your home, or a sign-in service in front |

Whichever you choose, leave the ports in `docker-compose.yml` on `127.0.0.1`. Only
port 8018 is for phones. Ports 8011 and 8016 never need an address.

## Private network: Tailscale

1. Install [Tailscale](https://tailscale.com/download) on the computer that runs
   Stat Check, and on your phone. Sign in to the same account on both.
2. The address will contain the computer's name, and certificates are listed
   publicly. If the name says something about you, rename the computer in
   Tailscale's admin page first.
3. On the computer, run:

   ```bash
   sudo tailscale serve --bg 8018
   ```

   The first time, it may give you a link to turn on HTTPS certificates. Open
   it, agree, and run the command again.
4. It prints an address such as `https://my-server.tail1234.ts.net`. That is the
   one to enter in the app. Open it in the phone's browser with `/setup` on the end to
   check it: you should see the setup page, or "Already set up".

It starts again by itself after a reboot. The phone needs Tailscale switched on
to reach it. To stop:

```bash
sudo tailscale serve --https=443 off
```

Use `serve`, not `funnel`: `funnel` puts it on the open internet.

## Your own web address: Caddy

[Caddy](https://caddyserver.com/docs/install) gets the certificate and renews it by itself.
Install it on the computer itself, not in Docker, so it can tell your home
network from the internet.

1. Point a domain name, such as `health.example.com`, at your home's public IPv4 address.
   Leave out an IPv6 (AAAA) record: with one, your own phone looks like an
   outsider to the rule below.
2. On your router, send ports 80 and 443 to this computer. Caddy needs them to get
   the certificate.
3. Put this in `/etc/caddy/Caddyfile` and reload Caddy:

   ```
   health.example.com {
       @outside not remote_ip private_ranges
       abort @outside
       reverse_proxy 127.0.0.1:8018
   }
   ```

   The two middle lines hang up on anyone outside your home network. The
   certificate still works.
4. Some routers can't reach their own public address from inside. If the phone
   can't connect at home, add the name to your router's DNS with this computer's home address.
5. So that wrong passwords are counted for whoever typed them, find the address
   Caddy's requests come from:

   ```bash
   docker inspect stat-check-api -f '{{range .NetworkSettings.Networks}}{{.Gateway}}{{end}}'
   ```

   Put it in `.env` as `HEALTH_APP_PROXY_IP=`, then run `docker compose up -d`.

### Open to the internet

Taking out the two middle lines lets anyone reach the sign-in page. Don't do that with only the
built-in login. Use a sign-in service, such as Authelia, that is itself kept up to date.
Stat Check then trusts only what that service signs. For Authelia, add a client:

```yaml
- client_id: 'stat-check-app'
  client_name: 'Stat Check'
  public: true
  authorization_policy: 'two_factor'
  require_pkce: true
  pkce_challenge_method: 'S256'
  redirect_uris:
    - 'statcheck:/signed-in'
  scopes: ['openid', 'profile', 'offline_access']
  grant_types: ['authorization_code', 'refresh_token']
  response_types: ['code']
  audience:
    - 'https://health.example.com'
  requested_audience_mode: 'implicit'
  access_token_signed_response_alg: 'RS256'
  token_endpoint_auth_method: 'none'
```

and these in `.env`:

```
HEALTH_APP_CLIENT_ID=stat-check-app
HEALTH_APP_OIDC_ISSUER=https://auth.example.com
HEALTH_APP_OIDC_AUDIENCE=https://health.example.com
HEALTH_APP_ALLOWED_USERS=your-authelia-username
```

## If the phone can't connect

- Open the address with `/health` on the end in the phone's browser. `{"status":"ok"}` means the
  address works, and the problem is in signing in.
- A certificate warning means the certificate isn't ready or the name is wrong.
  Don't click past it.
- Nothing at all: on Tailscale, check it is switched on in the phone. On your own
  address, check you are on your home network.
