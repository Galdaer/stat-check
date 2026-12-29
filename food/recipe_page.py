"""Reads a recipe off a web page, from the schema.org data most recipe sites
put in it for search engines. A page without it is read by its headings, and
that is only a draft for someone to check, never saved as it is.
"""

from __future__ import annotations

import html
import json
import re
import textwrap
from html.parser import HTMLParser
from typing import Any, Iterator, Optional
from urllib.parse import urljoin, urlsplit

from nutrition_match import VOLUME, WEIGHT

SIGNS = {"½": "1/2", "¼": "1/4", "¾": "3/4", "⅓": "1/3", "⅔": "2/3", "⅛": "1/8", "⅜": "3/8", "⅝": "5/8", "⅞": "7/8"}
UNITS = {*WEIGHT, *VOLUME, "clove", "can", "jar", "slice", "pinch", "dash", "stick", "bunch", "sprig", "stalk", "head", "package",
         "handful", "fillet", "piece"}
SCRIPT = re.compile(r"<script[^>]*application/ld\+json[^>]*>(.*?)</script>", re.S | re.I)
LINE = re.compile(r"(?P<n>\d+\s+\d+/\d+|\d+/\d+|\d*\.\d+|\d+)(?P<to>\s*(?:-|–|to|or)\s*[\d/.]+(?:\s+\d+/\d+)?)?\s*(?P<rest>.*)", re.S)


def _things(x: Any) -> Iterator[dict]:
    if isinstance(x, list):
        for i in x:
            yield from _things(i)
    elif isinstance(x, dict):
        yield x
        yield from _things(x.get("@graph"))
        yield from _things(x.get("mainEntity"))


def _is(x: dict, kind: str) -> bool:
    t = x.get("@type")
    return kind in t if isinstance(t, list) else t == kind


def _plain(x: Any) -> str:
    text = re.sub(r"</?(?:a|b|i|em|strong|span|sup|sub)\b[^>]*>", "", html.unescape(str(x or "")))
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", text)).split())


def _minutes(x: Any) -> int:
    m = re.fullmatch(r"P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:[\d.]+S)?)?", str(x or ""))
    return int(m[1] or 0) * 1440 + int(m[2] or 0) * 60 + int(m[3] or 0) if m else 0


def _steps(x: Any) -> list[str]:
    if isinstance(x, str):
        return [p for p in (_plain(line) for line in re.split(r"\n+|</(?:p|li)>|<br\s*/?>", x)) if p]
    if isinstance(x, list):
        return [s for i in x for s in _steps(i)]
    if isinstance(x, dict):
        return _steps(x["itemListElement"]) if x.get("itemListElement") else [s for s in [_plain(x.get("text") or x.get("name"))] if s]
    return []


def _picture(x: Any) -> Optional[str]:
    if isinstance(x, list):
        return next((u for u in map(_picture, x) if u), None)
    if isinstance(x, dict):
        x = x.get("url") or x.get("contentUrl")
    return x if isinstance(x, str) and x.startswith(("http://", "https://")) else None


def _pictures_in(x: Any) -> Iterator[str]:
    if isinstance(x, list):
        for i in x:
            yield from _pictures_in(i)
    elif found := (x if isinstance(x, str) else _picture(x)):
        yield found


TAG = re.compile(r"<(meta|img|source)\b((?:[^>\"']|\"[^\"]*\"|'[^']*')*)>", re.I)
ATTRIBUTE = re.compile(r"""([\w:-]+)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'>]+))""")
PLAIN_KIND = re.compile(r"\.(?:jpe?g|png|webp)$", re.I)
SIZED = re.compile(r"-(\d{2,4})x(\d{2,4})(?=\.\w+$)")
# What a page draws around its recipe.
AROUND = re.compile(r"(?<![a-z])(?:logo|icon|avatar|gravatar|sprite|badge|emoji|placeholder|spinner|loader|pixel|author|profile|button)s?(?![a-z])|(?<![a-z0-9])ads?(?![a-z0-9])|(?-i:[a-z]Logo)", re.I)
SMALLEST = 200  # pixels, when the page says how large it shows it


def _widest(srcset: str) -> Optional[str]:
    """The largest picture in "a.jpg 300w, b.jpg 900w"."""
    found = re.findall(r"(\S+)\s+(\d+(?:\.\d+)?)[wx]\s*(?:,|$)", srcset)  # some leave out the space after the comma
    return max(found, key=lambda f: float(f[1]))[0] if found else next(iter(srcset.split()), "").rstrip(",") or None


def distinct(urls: list[str]) -> list[str]:
    """Each picture once, as the largest copy that's listed, without logos and other people's faces."""
    best: dict[str, tuple[float, str]] = {}
    for url in urls:
        try:
            at = urlsplit(url)
        except ValueError:
            continue
        if at.scheme not in ("http", "https") or at.path.lower().endswith((".svg", ".gif", ".ico")) or AROUND.search(at.path) or "gravatar" in at.netloc:
            continue
        plain = bool(PLAIN_KIND.search(at.path))
        size = SIZED.search(at.path)
        key = at.netloc + SIZED.sub("", at.path) + ("" if plain else "?" + at.query)
        room = float(size[1]) * float(size[2]) if size else float("inf")
        if key not in best or room > best[key][0]:
            best[key] = (room, url)  # its place in the list stays
    return [url for _, url in best.values()]


def pictures(page: str, url: str) -> list[str]:
    """The pictures on a recipe's page, the recipe's own first."""
    page, found = page[:5_000_000], []
    for block in SCRIPT.findall(page):
        try:
            data = json.loads(block.strip(), strict=False)
        except ValueError:
            continue
        found += [p for r in _things(data) if _is(r, "Recipe") for p in _pictures_in(r.get("image"))]
    shared, shown = [], []
    for kind, inside in TAG.findall(page):
        a = {m[0].lower(): html.unescape(m[1] or m[2] or m[3]).strip() for m in ATTRIBUTE.findall(inside)}
        if kind.lower() == "meta":
            if (a.get("property") or a.get("name")) in ("og:image", "og:image:secure_url", "twitter:image") and a.get("content"):
                shared.append(a["content"])
        elif not any(re.fullmatch(r"\d+", a.get(k, "")) and int(a[k]) < SMALLEST for k in ("width", "height")):
            sets = [_widest(a[k]) for k in ("srcset", "data-srcset", "data-lazy-srcset") if a.get(k) and not a[k].startswith("data:")]
            one = [a[k] for k in ("data-src", "data-lazy-src", "data-original", "src") if a.get(k)]
            shown += [next((u for u in (*sets, *one) if u and not u.startswith("data:")), "")]
    whole = []
    for u in filter(None, (*found, *shared, *shown)):
        try:
            whole.append(urljoin(url, u))
        except ValueError:
            continue
    return distinct(whole)


def _number(text: str) -> float:
    return sum(float(a) / (float(b) or 1) for a, _, b in (p.partition("/") for p in text.split()) for b in [b or "1"])


def ingredient(text: str, order: int) -> dict:
    """ "1 ½ cups (180 g) oats, soaked" -> 1.5, "cups", "oats", "(180 g), soaked". """
    text = _plain(text)
    for sign, plain in SIGNS.items():
        text = text.replace(sign, " " + plain)
    text = " ".join(text.split())
    out: dict = {"amount": 0, "no_amount": True, "unit": None, "order": order}
    notes = []
    if m := LINE.fullmatch(text):
        rest = m["rest"].strip()
        word = re.match(r"([A-Za-z]+)\.?(?=\s|$)", rest)
        stem = word[1].casefold() if word else ""
        if word and (stem in UNITS or stem.removesuffix("s") in UNITS) and rest[word.end():].strip():
            out["unit"], rest = {"name": word[1]}, rest[word.end():].strip()
        out.update(amount=round(_number(m["n"]), 4), no_amount=False)
        if m["to"]:
            notes.append(re.sub(r"(or|to)", r" \1 ", f"{m['n']}{m['to']}".replace(" ", "")))
        text = rest
    notes += [n for n in re.findall(r"\([^()]*\)", text) if not re.fullmatch(r"\(\$[\d.,]+\)", n)]  # some sites give each one's price
    name, _, after = re.sub(r"\([^()]*\)", " ", text).partition(",")
    food = " ".join(name.split()).removeprefix("of ") or text
    return {**out, "food": {"name": food[:128]}, "note": ", ".join(x for x in (*notes, " ".join(after.split())) if x)[:256]}


def typed(text: str) -> list[dict]:
    """Ingredients someone typed or pasted, one a line, in tandoor_client.create's shape.
    A heading such as "For the sauce:" goes along as a note, since each one moves to its step."""
    out, part = [], ""
    for line in text.splitlines():
        line = re.sub(r"^\s*(?:[-*\u2022\u25aa\u2610]|\[ ?\])\s*", "", line).strip()
        if line.endswith(":"):
            part = line[:-1].strip().lower()
        elif line:
            i = ingredient(line, 0)
            out.append({"food": i["food"]["name"], "amount": None if i["no_amount"] else i["amount"], "unit": (i["unit"] or {}).get("name"),
                        "note": ", ".join(x for x in (i["note"], part) if x)[:256]})
    return out


def typed_steps(text: str) -> list[str]:
    """One a line, or one a paragraph when there are empty lines between them. Their own numbers are dropped."""
    parts = re.split(r"\n\s*\n", text) if re.search(r"\n\s*\n", text.strip()) else text.splitlines()
    plain = [re.sub(r"^\s*(?:step\s*\d{1,2}\s*[.):]?\s+|\d{1,2}\s*[.):]\s+|[-*\u2022]\s+)", "", p, flags=re.I).strip() for p in parts]
    return [p for p in plain if p and not re.fullmatch(r"(?:step\s*)?\d{1,2}[.):]?", p, re.I)]


def read(page: str, url: str) -> Optional[dict]:
    """A draft in Tandoor's shape, or None if the page has no recipe data."""
    for block in SCRIPT.findall(page[:5_000_000]):
        try:
            data = json.loads(block.strip(), strict=False)
        except ValueError:
            continue
        for r in _things(data):
            if not _is(r, "Recipe") or not r.get("recipeIngredient") or not _plain(r.get("name")):
                continue
            served = re.search(r"\d+", " ".join(map(str, r["recipeYield"])) if isinstance(r.get("recipeYield"), list) else str(r.get("recipeYield") or ""))
            lines = r["recipeIngredient"] if isinstance(r["recipeIngredient"], list) else [r["recipeIngredient"]]
            steps = _steps(r.get("recipeInstructions")) or [""]
            prep, cook = _minutes(r.get("prepTime")), _minutes(r.get("cookTime"))
            return {"name": _plain(r["name"])[:128], "description": _plain(r.get("description"))[:512], "source_url": url,
                    "servings": max(1, int(served[0])) if served else 1, "working_time": prep or _minutes(r.get("totalTime")), "waiting_time": cook,
                    "keywords": [], "image_url": _picture(r.get("image")),
                    "steps": [{"instruction": s, "order": n, "ingredients": [ingredient(x, i) for i, x in enumerate(lines) if _plain(x)] if n == 0 else []}
                              for n, s in enumerate(steps)]}
    return None


# Pages without that data: their own words, by the headings a person would look for. Only ever a draft to be checked.

BLOCKS = {"p", "li", "div", "td", "tr", "section", "article", "dd", "dt", "blockquote", "ul", "ol", "table", "main", "aside"}
SKIPPED = {"script", "style", "svg", "noscript", "template", "nav", "footer", "form", "button", "select", "iframe"}
WHAT = re.compile(r"(?:the |recipe )?ingredients?(?: list)?(?: you(?:'|\u2019)?(?: wi)?ll need)?\s*:?", re.I)
HOW = re.compile(r"(?:the |recipe |cooking )?(?:instructions?|directions?|methods?|preparation|procedure|steps)\s*:?|how to (?:make|cook|prepare)\b.{0,80}", re.I)
AFTER = re.compile(r"(?:recipe |cook'?s? |chef'?s? )?(?:notes?|tips?|nutrition|related|comments?|reviews?|equipment|video|share|leave a|you (?:may|might)|more |did you|about|print|tags?|storage|faq)\b.*", re.I)
MAKES = re.compile(r"\b(?:servings|serves|yields?|makes)\b\s*:?\s*(?P<said>(?:about |approximately |approx\.? )?(?P<n>\d{1,3})(?P<rest>[^.;|]{0,100}))", re.I)
PEOPLE = re.compile(r"\s*(?:(?:-|\u2013|to)\s*\d{1,3})?\s*(?:servings?|people|persons?|portions?|as\b.*)?\s*", re.I)


class _Blocks(HTMLParser):
    """The page's text as (kind, words): a heading's level as "h2", "li", "p", or "" for anything else."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[tuple[str, str]] = []
        self.said: list[str] = []
        self.kinds: list[str] = [""]
        self.skip = 0

    def _end(self) -> None:
        text = " ".join("".join(self.said).split())
        self.said = []
        if text:
            self.out.append((self.kinds[-1], text[:5000]))

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        if tag in SKIPPED:
            self.skip += 1
        elif tag == "br":
            self._end()
        elif tag in BLOCKS or re.fullmatch("h[1-6]", tag):
            self._end()
            # A paragraph in a list item is still the item.
            self.kinds.append(tag if tag[0] == "h" or tag == "li" else self.kinds[-1] if self.kinds[-1] else "p" if tag == "p" else "")

    def handle_endtag(self, tag: str) -> None:
        if tag in SKIPPED:
            self.skip = max(0, self.skip - 1)
        elif tag in BLOCKS or re.fullmatch("h[1-6]", tag):
            self._end()
            if len(self.kinds) > 1:
                self.kinds.pop()

    def handle_data(self, data: str) -> None:
        if not self.skip:
            self.said.append(data)


def _under(blocks: list[tuple[str, str]], start: int, ends: re.Pattern) -> list[tuple[str, str]]:
    """What's under the heading at start: up to one as big, or one about something else."""
    level, out = blocks[start][0], []
    for kind, text in blocks[start + 1:]:
        if ends.fullmatch(text) or AFTER.fullmatch(text) and kind[:1] == "h":
            break
        if kind[:1] == "h" and level[:1] == "h" and kind <= level:
            break
        out.append((kind, text))
    listed = [b for b in out if b[0] == "li" or b[0][:1] == "h"]
    if sum(k == "li" for k, _ in listed) >= 2:
        return listed
    told = [b for b in out if b[0]]  # loose words between the paragraphs are links and buttons
    return told if any(k in ("li", "p") for k, _ in told) else out


def guess(page: str) -> Optional[dict]:
    """The recipe as its reader sees it, as text for the form it's checked in. None without both headings' worth of it."""
    reader = _Blocks()
    try:
        reader.feed(re.sub(r"<!--.*?-->", "", page[:5_000_000], flags=re.S))
        reader.close()
    except (AssertionError, ValueError):
        return None
    reader._end()
    blocks = reader.out
    items: list[str] = []
    for i, (_, text) in enumerate(blocks):
        if WHAT.fullmatch(text):
            found = [(t.rstrip(":") + ":") if k[:1] == "h" else t for k, t in _under(blocks, i, HOW) if len(t) <= 300 and re.search(r"[^\W\d_]{2}", t)]
            if len([t for t in found if not t.endswith(":")]) >= 2:
                items = found[:200]
                break
    if not items:
        return None
    steps: list[str] = []
    for i, (_, text) in enumerate(blocks):
        if HOW.fullmatch(text) and (found := [t for k, t in _under(blocks, i, WHAT) if k[:1] != "h" and len(t) > 12]):
            steps = found[:100]
            break
    named = next((t for k, t in blocks if k == "h1"), None) or _plain((re.search(r"<title[^>]*>(.*?)</title>", page, re.S | re.I) or ["", ""])[1])
    if not named:
        return None
    makes = next((m for _, t in blocks if len(t) < 120 and (m := MAKES.search(t))), None)
    # "3 quarts" isn't how many it serves, so that's left for them to say.
    served = int(makes["n"]) if makes and PEOPLE.fullmatch(makes["rest"]) and 1 <= int(makes["n"]) <= 200 else None
    return {"name": named[:128], "servings": served, "makes": None if served or not makes else textwrap.shorten(makes["said"], 80, placeholder="\u2026"),
            "ingredients": "\n".join(items)[:20_000], "steps": "\n".join(steps)[:60_000]}
