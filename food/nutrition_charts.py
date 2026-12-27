"""Restaurants' allergen charts, read from their own sites by this server.

Nothing from a chart ships with the app: this is where each chain keeps its
chart, how it's laid out, and what must be true for the reading to be
trusted. A chain whose chart can't be read, or hasn't been seen for a while,
isn't shown. A site that turns programs away is left alone."""
from __future__ import annotations

import hashlib
import html
import logging
import re
import time
import urllib.robotparser
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping, Optional
from urllib.parse import urljoin, urlsplit

import requests

from nutrition_chart_read import Item, Unreadable, about, check, read
from nutrition_diet import RULES, at, find, said
from said import Missing, Wrong, words

log = logging.getLogger("nutrition-api")

AGENT = "StatCheck-chart-reader/1.0"
EVERY = timedelta(days=7)
TOO_OLD = timedelta(days=45)       # not seen for this long, so it isn't shown
MAX_BYTES = 15_000_000
MAX_BROUGHT = 5_000_000
PATIENCE = 8.0                      # seconds before giving up on whose a file is
OUT_OF_DATE = timedelta(days=540)  # a shared file made longer ago than this
NOT_WELCOME = "the site doesn't let programs read it"
NINE = {"dairy", "egg", "fish", "shellfish", "soy", "wheat", "gluten", "peanut", "tree_nuts", "sesame"}


@dataclass(frozen=True)
class Chart:
    chain: str
    reader: str
    link: str                       # the chart's address on the page, as a pattern
    page: Optional[str] = None      # where the chain links to it
    file: Optional[str] = None      # used when the page can't be followed
    hosts: tuple[str, ...] = ()     # the only places the file may come from
    columns: frozenset[str] = frozenset(NINE)
    at_least: int = 60
    known: Mapping[str, frozenset[str]] = field(default_factory=dict)
    contact: str = ""


def _k(**items: str) -> dict[str, frozenset[str]]:
    return {name.replace("_", " "): frozenset(has.split()) for name, has in items.items()}


CHARTS = (
    Chart("Chili's", "colored", r"https://cdn\.builder\.io/o/assets[^\"'\s<>]+token=[^\"'\s<>]+", "https://www.chilis.com/nutrition",
          hosts=("cdn.builder.io",), columns=frozenset(NINE | {"animal", "meat"}), at_least=200,
          known={"Margarita Grilled Chicken": frozenset({"animal", "meat", "soy"}), "Mexican Rice": frozenset(),
                 "Guiltless 6 oz Sirloin": frozenset({"animal", "meat", "dairy"})},
          contact="Chili's chart says what is in the food, not what it may touch in the kitchen."),
    Chart("Olive Garden", "y_below", r"https://media\.olivegarden\.com/[^\"'\s<>]*allergen_guide\.pdf", "https://www.olivegarden.com/nutrition",
          "https://media.olivegarden.com/en_us/pdf/allergen_guide.pdf",
          hosts=("media.olivegarden.com",), at_least=80,
          known={"Gluten-Free Rotini": frozenset({"egg"}), "Meat Sauce": frozenset({"soy"}), "Spaghetti": frozenset({"wheat", "gluten"}),
                 "Herb-Grilled Salmon": frozenset({"dairy", "fish"})},
          contact="Olive Garden says its kitchens aren't gluten free, and food may touch other food that has gluten."),
    Chart("Buffalo Wild Wings", "drawn", r"https://assets\.ctfassets\.net/[^\"'\s<>]*Allergen[^\"'\s<>]*Guide[^\"'\s<>]*\.pdf",
          "https://www.buffalowildwings.com/nutrition", hosts=("assets.ctfassets.net",), at_least=180,
          known={"Hamburger Patty": frozenset(), "Challah Bun": frozenset({"soy", "wheat", "gluten"}), "American Cheese": frozenset({"dairy", "soy"})},
          contact="Buffalo Wild Wings says it can't rule out cross-contact, and that nothing there is certified gluten free."),
    Chart("Arby's", "named", r"(?:https:)?//assets\.ctfassets\.net/[^\"'\s<>]*Nutritional_and_Allergen[^\"'\s<>]*\.pdf", "https://www.arbys.com/nutrition",
          hosts=("assets.ctfassets.net",), columns=frozenset(NINE - {"gluten"}), at_least=90,
          known={"Super Roast Beef": frozenset({"sesame", "soy", "wheat"}), "Roast Beef Gyro": frozenset({"dairy", "egg", "wheat"})},
          contact="Arby's fried food shares its oil with food that has other allergens."),
    Chart("Bob Evans", "x", r"https://assets\.ctfassets\.net/[^\"'\s<>]*Allergens[^\"'\s<>]*\.pdf", "https://www.bobevans.com/nutrition",
          "https://assets.ctfassets.net/81w9kb7f1jq4/2VMkN3a0qkth0PmO9X1xHk/01d57c0e26b3bd9768abf863ccb6801f/Allergens_Fall_FY2027.pdf",
          ("assets.ctfassets.net",), at_least=140,
          known={"Beef, Country Fried Steak": frozenset({"dairy", "soy", "wheat", "gluten"}), "Side, Fruit": frozenset(), "Side, Hash Browns": frozenset({"soy"})},
          contact="Bob Evans says other allergens may touch your food, and that its fried food shares a fryer."),
    Chart("El Pollo Loco", "position", r"https://www\.elpolloloco\.com/[^\"'\s<>]*nutrition[^\"'\s<>]*\.pdf", "https://www.elpolloloco.com/nutrition",
          "https://www.elpolloloco.com/content/pdfs/epl_web_nutrition_guide_mod_5_2026_hr-2.pdf", ("www.elpolloloco.com",),
          columns=frozenset(NINE - {"gluten"}), at_least=70,
          known={"Chicken Breast": frozenset(), "Coleslaw": frozenset({"egg"}), "Cheese Quesadilla": frozenset({"dairy", "soy", "wheat"})},
          contact="El Pollo Loco's chart says what is in the food, not what it may touch in the kitchen."),
)
BY_CHAIN = {c.chain: c for c in CHARTS}

# Meals made of items on the charts. What each one has comes from the chart
# every time. Calories are from the chain's nutrition guide on the day given,
# except where the chart has them itself.
ORDERS: tuple[dict[str, Any], ...] = (
    {"id": "chilis platter", "chain": "Chili's", "parts": ("Guiltless Grill Chicken Platter",), "order": "Guiltless Grill Chicken Platter, as it comes"},
    {"id": "olive rotini", "chain": "Olive Garden", "parts": ("Gluten-Free Rotini", "Meat Sauce", "Grilled Chicken"),
     "order": "Create your own pasta: gluten-free rotini, meat sauce and grilled chicken", "ask": "No breadsticks and no cheese on top.",
     "amounts": {"energy_kcal": 810, "protein_g": 49, "fiber_g": 7, "sodium_mg": 1840}},
    {"id": "bww patties", "chain": "Buffalo Wild Wings", "parts": ("Hamburger Patty", "Sautéed Mushrooms", "Guacamole"),
     "order": "Two hamburger patties with sautéed mushrooms and guacamole, no bun", "ask": "No bun, cheese or sauce.",
     "amounts": {"energy_kcal": 475, "protein_g": 36, "fiber_g": 3, "sodium_mg": 725}},
    {"id": "bob breakfast", "chain": "Bob Evans", "parts": ("Breakfast, Sausage Links (Pork)", "Side, Home Fries", "Side, Fruit"),
     "order": "3 pork sausage links, home fries and fruit", "ask": "Only those three, with no toast or biscuit.",
     "amounts": {"energy_kcal": 580, "protein_g": 17, "fiber_g": 5, "sodium_mg": 605}},
    {"id": "epl breast", "chain": "El Pollo Loco", "parts": ("Chicken Breast", "Pinto Beans", "Guacamole (small)", "Corn Tortillas (2)"),
     "order": "Chicken breast with pinto beans, guacamole and corn tortillas"},
    {"id": "arbys roast beef", "chain": "Arby's", "parts": ("Classic Roast Beef",), "order": "Classic Roast Beef sandwich"},
)

# The column that settles a rule. Without it an allergen isn't cleared at all,
# and anything else goes by the item's name, as something to ask about.
NEEDS = {**{r: r for r in NINE}, "vegetarian": "meat", "vegan": "animal", "pescatarian": "meat"}


# ---------------------------------------------------------------- fetching

def _get(url: str, limit: int, tries: int = 3, timeout: float = 30) -> requests.Response:
    r = requests.get(url, headers={"User-Agent": AGENT}, timeout=timeout, stream=True, allow_redirects=False)
    if r.is_redirect and tries:
        to = urljoin(url, r.headers.get("Location", ""))
        if not to.startswith("https://") or urlsplit(to).hostname != urlsplit(url).hostname:
            raise Unreadable("the page has moved to another site")
        return _get(to, limit, tries - 1, timeout)
    r.raise_for_status()
    data = b""
    for part in r.iter_content(65536):
        data += part
        if len(data) > limit:
            raise Unreadable("the file is too big")
    r._content = data
    return r


def _welcome(url: str, timeout: float = 20) -> bool:
    """Whether the site's robots.txt lets a program read this."""
    where = urlsplit(url)
    r = requests.get(f"{where.scheme}://{where.netloc}/robots.txt", headers={"User-Agent": AGENT}, timeout=timeout)
    if r.status_code in (401, 403):
        return False
    rules = urllib.robotparser.RobotFileParser()
    rules.parse(r.text.splitlines() if r.ok else [])
    return rules.can_fetch(AGENT, url)


def linked(chart: Chart, page: str) -> Optional[str]:
    text = html.unescape(page).replace("\\u002F", "/").replace("\\/", "/")
    got = re.search(chart.link, text)
    return urljoin("https:", got[0]) if got else None


def address(chart: Chart) -> str:
    if chart.page:
        try:
            if _welcome(chart.page) and (found := linked(chart, _get(chart.page, 3_000_000).text)):
                return found
        except (requests.RequestException, Unreadable) as e:
            if not chart.file:
                raise
            log.info("%s's page: %s", chart.chain, type(e).__name__)
    if not chart.file:
        raise Unreadable("its page has no link to the chart any more")
    return chart.file


def fetch(chart: Chart) -> tuple[str, bytes]:
    url = address(chart)
    if not url.startswith("https://") or urlsplit(url).hostname not in chart.hosts:
        raise Unreadable("the chart is somewhere unexpected")
    if not _welcome(url):
        raise Unreadable(NOT_WELCOME)
    return url, _get(url, MAX_BYTES).content


# ---------------------------------------------------------------- keeping up

def _packed(items: Mapping[str, Item]) -> list[dict]:
    return [{"name": i.name, "section": i.section, "has": sorted(i.has), "fried": i.fried, "amounts": i.amounts} for i in items.values()]


def refresh(store: Any, chart: Chart, now: datetime) -> str:
    """Look for a newer chart and read it. The old one stays only while the
    chain still offers the same file."""
    old = store.chart(chart.chain)
    try:
        url, data = fetch(chart)
    except (requests.RequestException, Unreadable) as e:
        # Not seen, so nothing is known to have changed. It ages out instead.
        why = e.said if isinstance(e, Unreadable) else "the site didn't answer"
        store.chart_missed(chart.chain, why, now)
        return why
    digest = hashlib.sha256(data).hexdigest()
    if old and old["sha256"] == digest and not old["problem"]:
        store.chart_seen(chart.chain, url, now)
        return "no change"
    try:
        items = _read(data, chart)
    except Unreadable as e:
        store.save_chart(chart.chain, url, digest, [], words(e), now)
        return words(e)
    store.save_chart(chart.chain, url, digest, _packed(items), None, now)
    return f"read {len(items)} items"


def _read(data: bytes, chart: Chart) -> dict[str, Item]:
    got = read(data, chart.reader)
    check(got, set(chart.columns), chart.at_least, {k: set(v) for k, v in chart.known.items()})
    return got.items


def bring(store: Any, data: bytes, now: datetime) -> dict:
    """A chart someone opened on the chain's site and shared with the app.
    Whose it is comes from the chart: only one chain's known items can match.
    One that can't be read changes nothing."""
    if len(data) > MAX_BROUGHT:
        raise Wrong("That file is too big to be an allergen chart.")
    if not data.startswith(b"%PDF"):
        raise Wrong("That isn't a PDF. Download the chart itself, then share that file.")
    made, words = about(data)
    until = time.monotonic() + PATIENCE
    for chart in sorted(CHARTS, key=lambda c: _plain(c.chain) not in words):
        if time.monotonic() > until:
            break
        try:
            items = _read(data, chart)
        except Unreadable:
            continue
        old = store.chart(chart.chain)
        if usable(old, now) and not old["miss"]:
            raise Wrong(f"Your server already keeps the {chart.chain} chart up to date.")
        if made and made < now - OUT_OF_DATE:
            raise Wrong(f"That {chart.chain} chart is from {made:%B %Y}, which is too old to trust. Download the current one.")
        store.save_chart(chart.chain, chart.page, hashlib.sha256(data).hexdigest(), _packed(items), None, now)
        # Still one a person brings, until the site says otherwise.
        store.chart_missed(chart.chain, NOT_WELCOME if old and old["miss"] == NOT_WELCOME else "brought by hand", now)
        return {"chain": chart.chain, "items": len(items), "made": made.date().isoformat() if made else None}
    raise Wrong("That isn't a chart the app can read. It knows these: " + ", ".join(c.chain for c in CHARTS) + ".")


def _plain(text: str) -> str:
    return re.sub(r"[^a-z]", "", text.casefold())


def refresh_due(store: Any, now: Optional[datetime] = None) -> dict[str, str]:
    now = now or datetime.now(timezone.utc)
    out = {}
    for chart in CHARTS:
        old = store.chart(chart.chain)
        if old and old["tried_at"] > now - (timedelta(days=1) if old["problem"] or old["miss"] else EVERY):
            continue
        try:
            out[chart.chain] = refresh(store, chart, now)
        except Exception as e:  # one chain's trouble is never another's
            log.warning("%s's chart: %s", chart.chain, type(e).__name__)
            out[chart.chain] = "failed"
    if out:
        log.info("restaurant charts: %s", out)
    return out


# ---------------------------------------------------------------- fitting

def usable(row: Optional[dict], now: datetime) -> bool:
    return bool(row and not row["problem"] and row["items"] and row["seen_at"] and row["seen_at"] > now - TOO_OLD)


def uncovered(chart: Chart, rules: list[str]) -> list[str]:
    """Allergens this chart has no column for. Those are never guessed at."""
    return [r for r in rules if r in NINE and r not in chart.columns]


def wheat_only(chart: Chart, rules: list[str]) -> bool:
    """Gluten is all that's missing, and wheat is marked. That isn't enough to
    say something fits, because barley and rye have gluten too. It is enough
    to say what to ask about."""
    return uncovered(chart, rules) == ["gluten"] and "wheat" in chart.columns


def guessed(chart: Chart, rules: list[str]) -> list[str]:
    """Rules that go by an item's name here, because the chart has no mark
    for them. A name often leaves out the bacon, so nobody is told it fits."""
    return [r for r in rules if r not in NINE and NEEDS.get(r) not in chart.columns]


def _sure(item: Mapping[str, Any], rule: str, chart: Chart) -> bool:
    """Marked as having no meat, so no pork either."""
    return rule == "pork" and "meat" in chart.columns and "meat" not in item["has"]


# Allergens that settle a rule the chart has no column of its own for.
TELLS = {"vegetarian": {"fish", "shellfish"}, "vegan": {"fish", "shellfish", "dairy", "egg"}}


def breaks(item: Mapping[str, Any], rule: str, chart: Chart) -> bool:
    need = NEEDS.get(rule)
    if need in chart.columns:
        return need in item["has"]
    return bool(TELLS.get(rule, set()) & set(item["has"]) or find(rule, f"{item['name']} {item['section']}".casefold()))


def sort_out(items: list[dict], chart: Chart, diet: Mapping[str, str]) -> tuple[list[dict], list[dict]]:
    """(what the chart says fits, what might fit but has to be asked about).
    Each item says what they'd rather avoid."""
    strict, prefer = at(diet, "strict"), at(diet, "prefer")
    half = wheat_only(chart, strict)
    if uncovered(chart, strict) and not half:
        return [], []
    known = [r for r in prefer if not uncovered(chart, [r])]
    left = [{**i, "avoid": [r for r in known if breaks(i, r, chart)]} for i in items
            if not any(breaks(i, r, chart) for r in strict) and not (half and "wheat" in i["has"])]
    unsure = guessed(chart, strict)
    good: list[dict] = []
    maybe: list[dict] = []
    for i in left:
        (good if not half and all(_sure(i, r, chart) for r in unsure) else maybe).append(i)
    return good, maybe


def fits(items: list[dict], chart: Chart, diet: Mapping[str, str]) -> list[dict]:
    return sort_out(items, chart, diet)[0]


def marked(items: list[dict]) -> str:
    """"egg and soy", from what the chart marks."""
    has = {a for i in items for a in i["has"]} & (NINE - {"wheat"} if any("gluten" in i["has"] for i in items) else NINE)
    order = [r for r in RULES if r in has]
    return said(order, "and")


def places(store: Any, diet: Mapping[str, str], off: list[str], now: datetime) -> list[dict]:
    """ORDERS that fit, in the shape the suggestions use for a restaurant."""
    out = []
    kept: dict[str, dict[str, dict]] = {}
    seen: dict[str, dict] = {}
    for chart in CHARTS:
        row = store.chart(chart.chain) if chart.chain not in off else None
        if usable(row, now):
            assert row is not None
            seen[chart.chain] = row
            kept[chart.chain] = {i["name"]: i for i in fits(row["items"], chart, diet)}
    for o in ORDERS:
        have = kept.get(o["chain"], {})
        if not all(p in have for p in o["parts"]):
            continue
        parts = [have[p] for p in o["parts"]]
        amounts = o.get("amounts") or _sum(parts)
        has = marked(parts)
        out.append({
            "place": o["chain"], "id": o["id"], "order": o["order"], "price": None, "diners": None, "amounts": amounts,
            "avoid": sorted({r for p in parts for r in p["avoid"]}),
            "ask": o.get("ask"),
            "has": f"The chart marks {has} in this." if has else None,
            "contact": BY_CHAIN[o["chain"]].contact + (" Part of this is fried in shared oil." if any(p["fried"] for p in parts) else ""),
            "source": seen[o["chain"]]["url"], "checked": seen[o["chain"]]["seen_at"].date().isoformat(), "charted": True})
    return out


def _sum(parts: list[dict]) -> dict[str, float]:
    if not all("energy_kcal" in p["amounts"] for p in parts):
        return {}
    keys = set.intersection(*(set(p["amounts"]) for p in parts))
    return {k: sum(p["amounts"][k] for p in parts) for k in keys}


def _why_not(row: Optional[dict]) -> str:
    if row and row["miss"] == NOT_WELCOME:
        return "The chart you added is too old now." if row["seen_at"] else "Its site only lets people open the chart, not programs."
    if not row or not row["seen_at"]:
        return "Its chart hasn't been read yet."
    if row["problem"]:
        return "Its chart changed and couldn't be read, so it isn't shown."
    return "Its chart couldn't be checked lately, so it isn't shown."


def listing(store: Any, diet: Mapping[str, str], now: datetime) -> list[dict]:
    """Every chain with a chart: how many items fit, or why none are shown."""
    out = []
    strict = at(diet, "strict")
    for chart in CHARTS:
        row = store.chart(chart.chain)
        missing = uncovered(chart, strict)
        why = None
        if not usable(row, now):
            why = _why_not(row)
        elif missing and not wheat_only(chart, strict):
            why = f"Its chart doesn't cover {said(missing)}."
        good, maybe = sort_out(row["items"], chart, diet) if row and not why else ([], [])
        out.append({"name": chart.chain, "fits": len(good), "maybe": len(maybe), "page": chart.page,
                    # Its site turns programs away, so a person has to bring the chart.
                    "bring": bool(row and row["miss"] == NOT_WELCOME), "of": len(row["items"]) if row else 0, "why": why, "menu": usable(row, now),
                    "read": row["seen_at"].date().isoformat() if row and row["seen_at"] else None})
    return out


def menu(store: Any, chain: str, diet: Mapping[str, str], now: datetime) -> dict:
    """What fits them at one chain, under the chart's own headings."""
    chart = BY_CHAIN.get(chain)
    if not chart:
        raise Missing("There's no chart for that restaurant.")
    info = next(c for c in listing(store, diet, now) if c["name"] == chain)
    row = store.chart(chain)
    good, maybe = sort_out(row["items"], chart, diet) if not info["why"] else ([], [])
    unsure = guessed(chart, at(diet, "strict"))
    return {**info, "groups": _groups(good), "ask_first": _groups(maybe),
            "all": whole(row["items"], chart, diet) if row and info["menu"] else [], "contact": chart.contact, "source": row["url"] if row else None,
            "ask": _to_ask(chart, unsure, wheat_only(chart, at(diet, "strict"))) if maybe else None}


def _to_ask(chart: Chart, unsure: list[str], half: bool) -> str:
    parts = []
    if half:
        parts.append("The chart marks wheat but not gluten, and none of these are marked with wheat. Barley and rye have gluten too, "
                     "so ask about barley, rye and malt before you order.")
    if unsure:
        parts.append(f"The chart doesn't mark {said(unsure)}. Nothing in these names rules them out, but a name often leaves something out, "
                     "so ask before you order.")
    return " ".join(parts)


def whole(items: list[dict], chart: Chart, diet: Mapping[str, str]) -> list[dict]:
    """The full menu. Anything that doesn't fit says why. What the chart has no
    column for isn't claimed either way. The one thing known without a gluten
    column is that wheat has it, so anything else is one to ask about."""
    strict, prefer = at(diet, "strict"), at(diet, "prefer")
    known = [r for r in strict if not uncovered(chart, [r])]
    unsure = guessed(chart, strict)
    told = []
    for i in items:
        bad = [r for r in known if breaks(i, r, chart)]
        if "gluten" in uncovered(chart, strict) and "wheat" in i["has"] and "wheat" not in bad:
            bad.append("wheat")
        ask = not bad and (wheat_only(chart, strict) or not all(_sure(i, r, chart) for r in unsure))
        told.append({**i, "avoid": [r for r in prefer if not uncovered(chart, [r]) and breaks(i, r, chart)],
                     "no": f"Has {said(bad, 'and')}" if bad else None, "ask": ask})
    return _groups(told)


def heading(section: str) -> str:
    """"Appetizers Appetizers served with..." is a title and its small print."""
    short = re.sub(r"^(.{3,40}?)\s+\1\b.*", r"\1", section)
    short = re.sub(r"(['\u2019])S\b", r"\1s", short)  # "Arby'S", from titling a heading in capitals
    return re.sub(r"\s+(?:choice of|served? with|serves? \d|items? excl).*", "", short, flags=re.I).strip() or "Menu"


def _groups(items: list[dict]) -> list[dict]:
    groups: dict[str, list[dict]] = {}
    for i in items:
        groups.setdefault(heading(i["section"]), []).append(
            {"name": i["name"], "kcal": i["amounts"].get("energy_kcal"), "marks": marked([i]) or None, "fried": i["fried"],
             "avoid": said(i["avoid"], "and") if i["avoid"] else None,
             **({"no": i["no"], "ask": i["ask"]} if "no" in i else {})})
    return [{"name": k, "items": v} for k, v in groups.items()]
