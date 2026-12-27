"""Sign-in for AI apps at /mcp, through an OpenID Connect provider.

Claude and ChatGPT connectors sign in with OAuth, not a fixed header, so /mcp
uses FastMCP's OIDCProxy: the app registers with this server (or presents
its published client ID, CIMD), the browser is sent to the provider to log in,
and this server hands the app its own token.

Left unset (no NUTRITION_OIDC_CLIENT_ID), /mcp falls back to the bearer
token, so a home network and existing setups keep working.
"""

from __future__ import annotations

import os
from typing import Optional

# Where a sign-in may send its result. NUTRITION_OIDC_REDIRECT_URIS adds more,
# such as an Open WebUI's own address.
AI_REDIRECTS = [
    "https://claude.ai/api/mcp/auth_callback",
    "https://claude.com/api/mcp/auth_callback",
    "https://chatgpt.com/connector_platform_oauth_redirect",
    "https://chatgpt.com/connector/oauth/*",
]

# Paths the OAuth flow serves. They and /mcp skip the bearer check; /mcp
# checks the OAuth token itself.
OAUTH_PREFIXES = (
    "/.well-known/",
    "/authorize",
    "/token",
    "/register",
    "/revoke",
    "/consent",
    "/auth/callback",
)


def oidc_enabled(env=None) -> bool:
    env = os.environ if env is None else env
    return bool(env.get("NUTRITION_OIDC_CLIENT_ID"))


def oidc_settings(env=None) -> Optional[dict]:
    """Collect OIDCProxy arguments from the environment, or None if off."""
    env = os.environ if env is None else env
    if not oidc_enabled(env):
        return None
    missing = [k for k in ("NUTRITION_OIDC_CLIENT_SECRET", "NUTRITION_OIDC_JWT_KEY",
                           "NUTRITION_OIDC_CONFIG_URL", "NUTRITION_PUBLIC_URL")
               if not env.get(k)]
    if missing:
        raise RuntimeError("NUTRITION_OIDC_CLIENT_ID is set but these are not: "
                           + ", ".join(missing))
    public = env["NUTRITION_PUBLIC_URL"].rstrip("/")
    return {
        "config_url": env["NUTRITION_OIDC_CONFIG_URL"],
        "client_id": env["NUTRITION_OIDC_CLIENT_ID"],
        "client_secret": env["NUTRITION_OIDC_CLIENT_SECRET"],
        "jwt_signing_key": env["NUTRITION_OIDC_JWT_KEY"],
        "base_url": public,
        # Authelia and some others give opaque access tokens, so check the ID token.
        "verify_id_token": True,
        # Authelia rejects the resource parameter with invalid_target.
        "forward_resource": False,
        "required_scopes": ["openid"],
        "valid_scopes": ["openid", "profile", "email", "offline_access"],
        "allowed_client_redirect_uris": AI_REDIRECTS + env.get("NUTRITION_OIDC_REDIRECT_URIS", "").replace(",", " ").split(),
    }


def build_auth(env=None):
    """Return an OIDCProxy for /mcp, or None when sign-in isn't configured."""
    settings = oidc_settings(env)
    if settings is None:
        return None
    from fastmcp.server.auth.oidc_proxy import OIDCProxy
    return OIDCProxy(**settings)


def is_oauth_path(path: str) -> bool:
    return path == "/mcp" or path.startswith("/mcp/") or path.startswith(OAUTH_PREFIXES)
