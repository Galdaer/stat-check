"""A restaurant's logo, for its card.

With a Logo.dev secret key, that one service covers them all. Its API is made
for a server that keeps its own copies: each logo costs 2 credits, so it's
stored in the database and only looked up again after a year. (Its public
address, img.logo.dev with a publishable key, isn't to be copied from.)
Without a key, the restaurant's own website icon is used, and a site that
turns programs away is left alone. After that the card shows a letter. No
logos are kept in this repo, and only the restaurants listed are looked up."""

import io
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping, Optional
from urllib.parse import urljoin, urlsplit

import requests
from PIL import Image

from nutrition_charts import AGENT, Unreadable, _get, _welcome
from said import Wrong

SITES = {
    "Arby's": "https://www.arbys.com/", "BIBIBOP": "https://bibibop.com/", "Bob Evans": "https://www.bobevans.com/",
    "Buffalo Wild Wings": "https://www.buffalowildwings.com/", "Chick-fil-A": "https://www.chick-fil-a.com/",
    "Chili's": "https://www.chilis.com/", "Chipotle": "https://www.chipotle.com/", "El Pollo Loco": "https://www.elpolloloco.com/",
    "Five Guys": "https://www.fiveguys.com/", "LongHorn Steakhouse": "https://www.longhornsteakhouse.com/",
    "Moe's Southwest Grill": "https://www.moes.com/", "Olive Garden": "https://www.olivegarden.com/",
    "P.F. Chang's": "https://www.pfchangs.com/", "Subway": "https://www.subway.com/",
}
API = "https://api.logo.dev/v2"
REFRESH = timedelta(days=365)  # logos hardly ever change
SIZE = 192
CLEAR = 48  # narrower than this looks blurred on a card, so a better one is looked for
AGAIN = 24 * 3600  # how long to leave a source alone after it gave nothing
WAIT = 6

_failed: dict[tuple[str, bool], float] = {}


def slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.casefold()).strip("-")


BY_SLUG = {slug(n): url for n, url in SITES.items()}


def key(name: str, marks: Mapping[str, str]) -> Optional[str]:
    """Ends in a mark of the picture itself, so a phone can keep it for good and still notice a new one."""
    if name not in SITES:
        return None
    which = slug(name)
    return f"place:{which}" + (f".{marks[which]}" if which in marks else "")


def icons(page: str, site: str) -> list[str]:
    """The page's icons, largest first, then the usual places. Android can't
    draw an SVG, so those are passed over."""
    found = []
    for tag in re.findall(r"<link\b[^>]*>", page, re.I):
        rel = re.search(r"\brel=[\"']?([^\"'>]+)", tag, re.I)
        link = re.search(r"\bhref=[\"']?([^\"' >]+)", tag, re.I)
        if not rel or not link or "icon" not in rel[1].casefold() or "mask" in rel[1].casefold() or ".svg" in link[1].casefold():
            continue
        size = re.search(r"\bsizes=[\"']?(\d+)", tag, re.I)
        found.append((int(size[1]) if size else 180 if "apple" in rel[1].casefold() else 0, urljoin(site, link[1])))
    ranked = [u for _, u in sorted(found, key=lambda f: -f[0])]
    usual = [urljoin(site, "/apple-touch-icon.png"), urljoin(site, "/favicon.ico")]
    return [u for u in dict.fromkeys(ranked[:2] + usual) if u.startswith("https://")]


def _ask(path: str, key: str, **params: str) -> requests.Response:
    return requests.get(f"{API}/{path}", params=params, timeout=WAIT, allow_redirects=False,
                        headers={"Authorization": f"Bearer {key}", "User-Agent": AGENT})


def logo_dev(which: str, key: str) -> Optional[bytes]:
    """The logo to keep, or None when it has none or is still looking for it."""
    host = str(urlsplit(BY_SLUG[which]).hostname).removeprefix("www.")
    r = _ask("brands/logo", key, domain=host)
    if r.status_code != 200:
        return None
    where = urlsplit(str(r.json()["data"].get("url") or ""))
    if where.scheme != "https" or where.hostname != "img.logo.dev":
        return None
    picture = requests.get(where.geturl(), params={"format": "png", "size": str(SIZE)}, timeout=WAIT, allow_redirects=False,
                           headers={"User-Agent": AGENT})
    picture.raise_for_status()
    return drawn(picture.content)[0]


def try_key(fields: dict[str, str]) -> None:
    """Raises ValueError with what to say when Logo.dev refuses the key. Asking about the account costs no credits."""
    try:
        code = _ask("account", fields["key"]).status_code
    except requests.RequestException:
        raise Wrong("Logo.dev didn't answer.") from None
    if code in (401, 403):
        raise Wrong("Logo.dev didn't accept that key.")
    if code != 200:
        raise Wrong("Logo.dev had a problem. Try again later.")


def own(which: str) -> list[str]:
    site = BY_SLUG[which]
    return icons(_get(site, 4_000_000, timeout=WAIT).text, site) if _welcome(site, WAIT) else []


def drawn(data: bytes) -> tuple[bytes, int]:
    """The picture redrawn as a small PNG, so nothing else in the file is passed on,
    and how wide it is."""
    with Image.open(io.BytesIO(data), formats=("PNG", "ICO", "JPEG", "WEBP", "GIF")) as image:
        if max(image.size) > 2048 or min(image.size) < 12:
            raise Wrong("not an icon")
        small = image.convert("RGBA")
    small.thumbnail((SIZE, SIZE))
    out = io.BytesIO()
    small.save(out, "PNG")
    return out.getvalue(), small.width


def fetch(store: Any, which: str, key: str = "") -> Optional[tuple[bytes, str]]:
    """The logo kept for this restaurant. One is looked for when there's none,
    when it's old, or when a key has been added since."""
    if which not in BY_SLUG:
        return None
    now = datetime.now(timezone.utc)
    row = store.logo(which)
    current = row and now - row["seen_at"] < REFRESH and (row["source"] == "logo.dev" or not key)
    if not current and time.time() - _failed.get((which, bool(key)), 0) >= AGAIN:
        found = _look(which, key)
        # Its own icon doesn't replace a better one that's only old.
        if found and not (row and row["source"] == "logo.dev" and found[1] == "site"):
            store.save_logo(which, found[0], found[1], now)
            row = {"picture": found[0]}
        if not found or (key and found[1] == "site"):
            _failed[(which, bool(key))] = time.time()
    return (bytes(row["picture"]), "image/png") if row else None


def _look(which: str, key: str) -> Optional[tuple[bytes, str]]:
    if key:
        try:
            picture = logo_dev(which, key)
            if picture:
                return picture, "logo.dev"
        except (requests.RequestException, OSError, ValueError, KeyError, TypeError, AttributeError):
            pass
    small = None
    try:
        places = own(which)
    except (requests.RequestException, Unreadable):
        places = []
    for url in places:
        try:
            picture, side = drawn(_get(url, 1_000_000, timeout=WAIT).content)
        except (requests.RequestException, Unreadable, OSError, ValueError):
            continue
        if side >= CLEAR:
            return picture, "site"
        small = small or picture
    return (small, "site") if small else None
