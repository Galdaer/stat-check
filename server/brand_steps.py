"""How someone gets their own free app at a brand, for Open Wearables to sign in
with. Each says first what it costs and what it leaves out.

From Open Wearables' own guides (docs.openwearables.io/providers), read
December 2026. The redirect addresses were checked against a running copy."""

from __future__ import annotations

import html
from typing import NamedTuple

GUIDE = "https://github.com/Galdaer/stat-check/blob/main/docs/OTHER_DEVICES.md"
INSIDE = "http://open-wearables:8000"  # where install/open-wearables/compose.yml puts it for Stat Check
PORT = 8443  # and for a browser, as setup.sh writes it
UNKNOWN = "https://your-address"


class Brand(NamedTuple):
    key: str
    name: str
    cost: str
    portal: str
    steps: tuple[str, ...]  # {back} is where the redirect address goes


BRANDS = (
    Brand("oura", "Oura", "The app you register is free. Sharing your data needs an active Oura membership.", "https://cloud.ouraring.com/", (
        "Sign in to {portal} with your Oura account. Oura emails you a code.",
        "Choose <b>Create New</b>. Name it anything, such as Stat Check. For the website, privacy policy and terms, enter your own server's address: it's only for you.",
        "Under <b>Redirect URIs</b>, enter {back}",
        "Tick these scopes: personal, daily, heartrate, workout, session, spo2, ring_configuration and heart_health. Agree, and choose <b>Create Application</b>.",
        "Open <b>View Details</b> to see the Client ID and Client Secret.")),
    Brand("whoop", "Whoop", "The app you register is free. Whoop itself needs a membership to record anything. It sends how long each sleep stage lasted, but not when.",
          "https://developer-dashboard.whoop.com/", (
              "Sign in to {portal} with your Whoop account, and make a team when it asks. Any name works.",
              "Create an app and tick every <b>read</b> scope, and <b>offline</b> if it's listed.",
              "Under <b>Redirect URIs</b>, enter {back}",
              "Create it to see the Client ID and Client Secret.")),
    Brand("polar", "Polar", "Free, with a Polar Flow account.", "https://admin.polaraccesslink.com", (
        "Sign in to {portal} with your Polar Flow account and choose <b>Create client</b>.",
        "Fill in your own name and address where it asks for an organization, and accept the agreement.",
        "Under <b>Authorization redirect URL</b>, enter {back}",
        "Turn on all three kinds of data, then choose <b>Confirm</b>.",
        "Copy the Client ID and Client Secret right away. Polar shows them only once.")),
    Brand("withings", "Withings", "The app you register is free. If you made your Withings account after October 12, 2026, you also need a paid Withings+ membership. "
          "The free plan leaves out HRV, and no sleep score comes through, so readiness can't be worked out.", "https://developer.withings.com/", (
              "Sign in to {portal} with your Withings account and choose <b>Create an application</b>, then <b>Public API integration</b>.",
              "Name it anything, such as Stat Check.",
              "Under <b>Registered URLs</b>, enter {back}",
              "Save it to see the Client ID and Client Secret.")),
)


def back(brand: str, host: str = "") -> str:
    """Where the brand sends someone after they sign in. Open Wearables makes it from its own API_BASE_URL."""
    return f"{f'https://{host}' if host else UNKNOWN}:{PORT}/api/v1/oauth/{brand}/callback"


def steps(host: str = "") -> str:
    """One fold-out per brand. host: this server's name, when it was opened at a secure address."""
    out = []
    for b in BRANDS:
        fill = {"portal": f'<a href="{b.portal}" target=_blank rel=noreferrer>{html.escape(b.portal.split("/")[2])}</a>',
                "back": f"<code>{html.escape(back(b.key, host))}</code>"}
        name = b.key.upper()
        out.append(f"<details><summary>{b.name}</summary><p>{html.escape(b.cost)}</p><ol>" + "".join(f"<li>{s.format(**fill)}</li>" for s in b.steps)
                   + f"<li>In <code>install/open-wearables/.env</code>, put them after <code>{name}_CLIENT_ID=</code> and <code>{name}_CLIENT_SECRET=</code>. "
                   "Then run <code>docker compose up -d</code> in that folder.</li></ol></details>")
    return "".join(out)
