"""A picture for a recipe: fetched from the web, or made ready to send.

The address comes from a chat, so this server must not become a way into the
home network: only http(s) on the usual ports, only public addresses, and the
connection goes to the very address that was checked (a name can't answer
"public" first and "192.168..." a moment later). Each redirect is checked the
same way. A site that refuses is not worked around.
"""

from __future__ import annotations

import http.client
import io
import ipaddress
import socket
import ssl
import time
from concurrent.futures import ThreadPoolExecutor, wait
from typing import Optional
from urllib.parse import quote, urljoin, urlsplit
from said import Wrong

PORTS = (80, 443)
MAX_BYTES = 15_000_000
MAX_PIXELS = 60_000_000  # a 60-megapixel photo; more is refused before decoding
MAX_REDIRECTS = 4
CHOICE_SIDE, SMALLEST = 480, 300  # pixels: shown to pick from, and the least a recipe's picture should have
MOST_ASKED, MOST_SHOWN = 20, 12
EMPTY = 1500  # bytes: a blank strip, once it's a small JPEG
CONNECT_S, TOTAL_S = 10, 30
USER_AGENT = "nutrition-api/1.0 (self-hosted recipe box)"


def public_address(host: str) -> str:
    """The IPv4 address of a public host. Refuses if any answer is private."""
    try:
        found = {str(a[4][0]) for a in socket.getaddrinfo(host, None, socket.AF_INET, socket.SOCK_STREAM)}
    except (OSError, UnicodeError):
        raise Wrong(f"{host} can't be found") from None
    for a in found:
        ip = ipaddress.ip_address(a)
        if not ip.is_global or ip.is_multicast:
            raise Wrong(f"{host} isn't a public address")
    if not found:
        raise Wrong(f"{host} can't be found")
    return min(found)


class _Connection(http.client.HTTPConnection):
    """Connects to an address that was already checked, and for https still
    checks the certificate against the host's name."""

    def __init__(self, host: str, port: int, address: str, tls: Optional[ssl.SSLContext], wait: float = CONNECT_S):
        super().__init__(host, port, timeout=wait)
        self.address, self.tls = address, tls

    def connect(self) -> None:
        self.sock = socket.create_connection((self.address, self.port), self.timeout)
        if self.tls:
            self.sock = self.tls.wrap_socket(self.sock, server_hostname=self.host)


def _tls() -> ssl.SSLContext:
    import certifi  # comes with requests

    return ssl.create_default_context(cafile=certifi.where())


def _one(url: str, until: float, page: bool = False) -> tuple[Optional[str], bytes]:
    """One request: (where it redirects to, or None, and the body)."""
    what = "page" if page else "picture"
    try:
        parts = urlsplit(url)
        port = parts.port or (443 if parts.scheme == "https" else 80)
        host = (parts.hostname or "").encode("idna").decode()
    except (ValueError, UnicodeError):
        raise Wrong("That isn't a web address") from None
    if parts.scheme not in ("http", "https") or not host or parts.username is not None:
        raise Wrong(f"The {what}'s address must start with http:// or https://")
    if port not in PORTS:
        raise Wrong(f"The {what}'s address uses an unusual port")
    target = quote(parts.path or "/", safe="/%:=&~+!$,;'@()*") + (
        "?" + quote(parts.query, safe="/%:=&?~+!$,;'@()*[]") if parts.query else "")
    left = max(1.0, min(CONNECT_S, until - time.monotonic()))
    conn = _Connection(host, port, public_address(host), _tls() if parts.scheme == "https" else None, left)
    try:
        conn.request("GET", target, headers={
            "Host": host if port in (80, 443) else f"{host}:{port}", "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml" if page else "image/jpeg,image/png,image/webp,image/gif", "Connection": "close"})
        r = conn.getresponse()
        if r.status in (301, 302, 303, 307, 308) and r.headers.get("Location"):
            return urljoin(url, r.headers["Location"]), b""
        if r.status != 200:
            raise Wrong(f"{host} answered {r.status}, so there's no {what} from there. "
                             f"Try the {what}'s address on another site")
        if not page and r.headers.get_content_type() in ("text/html", "application/xhtml+xml"):
            raise Wrong("That address is a web page; give the address of the picture itself")
        size, body = 0, []
        if (r.length or 0) > MAX_BYTES:
            raise Wrong(f"The {what} is too large (over {MAX_BYTES // 1_000_000} MB)")
        while chunk := r.read(65_536):
            size += len(chunk)
            if size > MAX_BYTES:
                raise Wrong(f"The {what} is too large (over {MAX_BYTES // 1_000_000} MB)")
            if time.monotonic() > until:
                raise Wrong(f"{host} is too slow")
            body.append(chunk)
        return None, b"".join(body)
    except (OSError, http.client.HTTPException) as e:
        raise Wrong(f"{host} didn't send a {what} ({type(e).__name__})") from None
    finally:
        conn.close()


def fetch(url: str, page: bool = False, until: Optional[float] = None) -> bytes:
    """The bytes at a public web address: a picture, or with page a web page.
    ValueError says why not. until is when to give up, on time.monotonic()'s clock."""
    url, until = (url or "").strip(), until or time.monotonic() + TOTAL_S
    for _ in range(MAX_REDIRECTS + 1):
        on, body = _one(url, until, page)
        if on is None:
            return body
        url = on
    raise Wrong("That address has too many redirects")


def choices(urls: list[str], until: float) -> list[dict]:
    """The pictures at these addresses that are large enough for a recipe, as {url, jpeg} to pick from."""
    def one(url: str) -> Optional[dict]:
        try:
            return {"url": url, "jpeg": as_jpeg(fetch(url, until=until), CHOICE_SIDE, SMALLEST)}
        except ValueError:
            return None

    pool = ThreadPoolExecutor(4)
    try:
        asked = [pool.submit(one, u) for u in urls[:MOST_ASKED]]
        wait(asked, timeout=max(0.0, until - time.monotonic()))
        got = [a.result() for a in asked if a.done()]
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    seen: set[bytes] = set()
    return [g for g in got if g and len(g["jpeg"]) > EMPTY and not (g["jpeg"] in seen or seen.add(g["jpeg"]))][:MOST_SHOWN]


def as_jpeg(data: bytes, longest: int, least: int = 0) -> bytes:
    """A photo as an upright JPEG with no side over `longest`, and without its
    hidden data (where it was taken). Tandoor and the chat both take that.
    One with a side under `least` is refused. Inside a phone app, the phone does this (phone/on_phone.py)."""
    from PIL import Image, ImageOps

    try:
        with Image.open(io.BytesIO(data), formats=("JPEG", "PNG", "WEBP", "GIF")) as img:
            if img.width * img.height > MAX_PIXELS:
                raise Wrong("The picture is too large")
            if min(img.width, img.height) < least:
                raise Wrong("The picture is too small")
            img.draft("RGB", (longest, longest))
            shown = ImageOps.exif_transpose(img).convert("RGBA")
    except Image.DecompressionBombError:
        raise Wrong("The picture is too large") from None
    except (OSError, SyntaxError, EOFError):
        raise Wrong("That isn't a picture I can read (JPEG, PNG, WebP or GIF)") from None
    shown.thumbnail((longest, longest))
    flat = Image.new("RGB", shown.size, "white")
    flat.paste(shown, mask=shown.getchannel("A"))
    out = io.BytesIO()
    flat.save(out, "JPEG", quality=85, optimize=True)
    return out.getvalue()
