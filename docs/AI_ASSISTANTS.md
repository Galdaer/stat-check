# Asking an AI assistant about your data

The MCP server gives Claude, or any other MCP client, one tool for each read-only
analysis: `readiness`, `trend`, `sleep_regularity` and about 30 more. It can't
log, change or delete anything. What a tool returns goes to the company that
runs the assistant, like the rest of that chat.

Answers include data-quality flags (`is_stale`, `is_sparse`, `gap_days`), so an
assistant can tell when the data is thin. [EXAMPLES.md](EXAMPLES.md) has
questions to try.

The commands below depend on how you run Stat Check:

| You started it from | Network | Address |
|---|---|---|
| `install/compose.yml` | `stat-check_default` | `http://stat-check:8011` |
| `docker-compose.yml`, beside garmin-grafana | `garmin-grafana_default` | `http://stat-check-api:8011` |

They use the first. For the second, change both values.

## Claude Code or Claude Desktop (stdio)

Uses the published image `ghcr.io/galdaer/stat-check-mcp` (or build your own with `docker build -t stat-check-mcp ./mcp` and use that name below).

Claude Code:

```bash
claude mcp add --transport stdio stat-check -- \
  docker run --rm -i --network stat-check_default \
  -e HEALTH_API_URL=http://stat-check:8011 ghcr.io/galdaer/stat-check-mcp
```

Claude Desktop (`claude_desktop_config.json`):

```json
{
  "mcpServers": {
    "stat-check": {
      "command": "docker",
      "args": ["run", "--rm", "-i", "--network", "stat-check_default",
               "-e", "HEALTH_API_URL=http://stat-check:8011",
               "ghcr.io/galdaer/stat-check-mcp"]
    }
  }
}
```

## Over HTTP

This one and Open WebUI below are for the setup beside garmin-grafana.

```bash
docker compose --profile mcp-http up -d --build
```

This serves Streamable HTTP at `http://localhost:8012/mcp`. It has no authentication by default, so don't expose it to the internet without the sign-in below.

### Signing in with OIDC (optional)

To reach the server from outside your network, for example as a custom connector in Claude or ChatGPT, put it behind an HTTPS reverse proxy and have it sign users in with your own OpenID Connect provider (Authelia, Authentik, Keycloak, Google, ...).

1. Register a confidential client with your provider, with the redirect URI `https://<your public address>/auth/callback`.
2. Set these in `.env`. The server refuses to start if only some are set.

   | Setting | Value |
   |---|---|
   | `MCP_PUBLIC_URL` | The server's public address, such as `https://health.example.com` |
   | `MCP_OIDC_CONFIG_URL` | Your provider's discovery document, ending in `/.well-known/openid-configuration` |
   | `MCP_OIDC_CLIENT_ID`, `MCP_OIDC_CLIENT_SECRET` | From step 1 |
   | `MCP_OIDC_ALLOWED_USERS` | Who may read your data: subject IDs or emails, comma-separated |

3. Restart it, then add `https://<your public address>/mcp` to your client.

An email matches only if your provider's ID token includes it and marks it verified; some providers leave it out. If you're refused, the server's log shows your subject ID, which you can add to the list instead. `*` lets in everyone your provider can sign in, so use it only with a provider that is yours alone.

`MCP_OIDC_SCOPES` replaces the default scopes (`openid profile email offline_access`, without the last for Google, which rejects it). `MCP_OIDC_REDIRECT_URIS` replaces the MCP clients allowed to receive a sign-in, by default Claude, ChatGPT and apps on your own computer. ChatGPT needs its developer mode, and this has not been tried with it yet.

**Testing your provider.** The automated tests sign in through Keycloak and Dex, and Authelia is used daily. Google, Authentik and others haven't been tried. You can test one from your own computer, with no public address or reverse proxy, because providers generally allow `http://localhost`:

1. Add `http://localhost:8012/auth/callback` as a redirect URI on the client you registered.
2. Set `MCP_PUBLIC_URL=http://localhost:8012` and the other settings in `.env`, then run `docker compose --profile mcp-http up -d`.
3. Run `npx @modelcontextprotocol/inspector`, choose Streamable HTTP, enter `http://localhost:8012/mcp` and connect. After you sign in, the tools should be listed.
4. Take your address off `MCP_OIDC_ALLOWED_USERS`, put another there, and restart the server. You should now be refused.

Please [open an issue](https://github.com/Galdaer/stat-check/issues) to say how it went, whichever provider it was.

This protects the MCP server only. To protect the API on port 8011 as well, set `HEALTH_API_KEY` (see [GARMIN_GRAFANA.md](GARMIN_GRAFANA.md#configuration)).

## Open WebUI and other OpenAPI clients

Point an OpenAPI tool server at `http://<host>:8011/openapi.json`. No MCP server is needed. If you set `HEALTH_API_KEY`, enter it as the bearer token.

Open WebUI can also use an MCP server. In its admin settings, under Integrations, add an MCP connection:

- **On your home network, without sign-in:** the server's address ending in `/mcp`. For the food service, choose Bearer and enter `FOOD_API_TOKEN`.
- **With sign-in:** choose OAuth 2.1. First allow `https://<your Open WebUI>/oauth/clients/mcp:<Connection ID>/callback` in `MCP_OIDC_REDIRECT_URIS`, which replaces the default list, or in `NUTRITION_OIDC_REDIRECT_URIS` for the food service, which adds to it.
