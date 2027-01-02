"""Snacks on sale at Kroger that fit what the person avoids, on paper.

Uses Kroger's public product API with the app's own client credentials: no
Kroger account, no cart, read-only. Its data has the maker's declarations,
the ingredient list, allergens with a containment level, nutrition and the
sale's end date.

For each strict rule (nutrition_diet), a product is shown only if its
ingredient list is there and names nothing that breaks it, and no allergen of
that kind is marked contained or possible. Strict gluten also needs the maker's
word: a gluten-free claim, or "free from cereals", which is how the product
data standard (GS1) writes grains with gluten. "Gluten free crackers" with whey
in them are common, so no single one of these is enough.

"Undeclared" is no sign either way. GS1 defines it as not intentionally
included; some makers use it for not saying.
"""

from __future__ import annotations

import logging
import re
import statistics
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any, Collection, Mapping, Optional
from zoneinfo import ZoneInfo

import requests

from nutrition_diet import RULES, at, find
from said import NotReady, Wrong

log = logging.getLogger("nutrition-api")

BASE = "https://api.kroger.com/v1"
TERMS = ("larabar", "fruit and nut bars", "{gf}snack bar", "rice cakes", "{gf}crackers",
         "tortilla chips", "popcorn", "mixed nuts", "almonds", "cashews", "pistachios", "trail mix",
         "dried fruit", "{gf}jerky", "{df}snack", "roasted chickpeas", "seaweed snacks",
         "pumpkin seeds")
PICTURES = {"image/jpeg", "image/png", "image/webp"}
CACHE_S, RETRY_S = 6 * 3600, 600
SOLD_S, SOLD_MOST = 7 * 86400, 200
SHELVES = {"Snacks"}

NUTRIENTS = {"ENER-": ("energy_kcal", None), "PRO-": ("protein_g", "GRM"), "CHO-": ("carbs_g", "GRM"),
             "FAT": ("fat_g", "GRM"), "FIBTSW": ("fiber_g", "GRM"), "NA": ("sodium_mg", "MGM"),
             "K": ("potassium_mg", "MGM"), "CA": ("calcium_mg", "MGM"), "FE": ("iron_mg", "MGM"),
             "VITD": ("vit_d_ug", "MC")}
CLEAR_LEVELS = {"free from", "not intentionally nor inherently included"}
NO_SIGN = CLEAR_LEVELS | {"undeclared"}
# "Cocoa butter" and "almond milk" have no dairy in them.
NOT_DAIRY = re.compile(r"\b(?:cocoa|cacao|shea|peanut|almond|cashew|sunflower(?: seed)?|nut|seed|coconut|apple|mango)"
                       r"\s+butter|\b(?:almond|coconut|soy|oat|rice|cashew)\s*milk|\bcoconut cream|\bcream of tartar")
DAIRY = re.compile(r"\b(?:milk\w*|butter\w*|cream|cheese\w*|cheddar|parmesan|whey|casein\w*|lactose|ghee|yogh?urt)\b")
GLUTEN = re.compile(r"\b(?:wheat|barley|rye|malt|malted|spelt|triticale|semolina|farro|seitan)\b")


def terms(diet: Mapping[str, str]) -> tuple[str, ...]:
    """What to search for: Kroger only answers searches, it has no sale list."""
    return tuple(t.format(gf="gluten free " if "gluten" in diet else "",
                          df="dairy free " if "dairy" in diet or "vegan" in diet else "healthy ") for t in TERMS)


def breaks(product: dict, rule: str) -> bool:
    """Do the ingredient or allergen lists name something against this rule?"""
    facts = (product.get("nutritionInformation") or [{}])[0]
    listed = NOT_DAIRY.sub(" ", (facts.get("ingredientStatement") or "").casefold())
    if rule in ("dairy", "vegan") and DAIRY.search(listed) or rule == "gluten" and GLUTEN.search(listed):
        return True
    # Only vegan may skip "almond milk": it names a nut to anyone else.
    text = listed if rule == "vegan" else (facts.get("ingredientStatement") or "").casefold()
    if rule not in ("gluten", "dairy") and find(rule, text):
        return True
    return any(RULES[rule].listed.search(a.get("name") or "")
               and (a.get("levelOfContainmentName") or "").casefold() not in NO_SIGN
               for a in product.get("allergens") or [])


def says_gluten_free(product: dict) -> bool:
    return ("Gluten Free" in (product.get("manufacturerDeclarations") or [])
            or bool(re.search(r"\bgluten[\s-]*free\b", product.get("description") or "", re.I))
            or any(re.match(r"cereals\b", a.get("name") or "", re.I) and (a.get("levelOfContainmentName") or "").casefold() == "free from"
                   for a in product.get("allergens") or []))


def clears(product: dict, diet: Mapping[str, str]) -> bool:
    strict = at(diet, "strict")
    if "gluten" in strict and not says_gluten_free(product):
        return False
    facts = (product.get("nutritionInformation") or [{}])[0]
    if strict and not (facts.get("ingredientStatement") or "").strip():
        return False
    return not any(breaks(product, r) for r in strict)


def amounts(product: dict) -> dict[str, float]:
    """Per labeled serving. A nutrient without a number is left out."""
    out = {}
    for n in ((product.get("nutritionInformation") or [{}])[0].get("nutrients") or []):
        key, unit = NUTRIENTS.get(n.get("code"), (None, None))
        if key and n.get("quantity") is not None and unit in (None, (n.get("unitOfMeasure") or {}).get("code")):
            out[key] = float(n["quantity"])
    return out


def picture(product: dict) -> Optional[str]:
    """The front of the package, medium size, from Kroger's own site only."""
    for i in sorted(product.get("images") or [], key=lambda i: i.get("perspective") != "front"):
        for size in i.get("sizes") or []:
            url = size.get("url") or ""
            if size.get("size") == "medium" and url.startswith("https://www.kroger.com/product/images/"):
                return url
    return None


def store(place: dict) -> Optional[dict]:
    """A shop to choose, or None: the list has warehouses in it too, which
    have no departments."""
    where = place.get("address") or {}
    if not place.get("departments") or not re.fullmatch(r"\d{8}", place.get("locationId") or ""):
        return None
    return {"id": place["locationId"], "name": place.get("name") or "Kroger",
            "address": ", ".join(p for p in (where.get("addressLine1"), where.get("city"), where.get("state")) if p)}


def per_ounce(product: dict) -> Optional[float]:
    """Regular price an ounce, None if the size isn't a plain weight."""
    item = (product.get("items") or [{}])[0]
    size = SIZE.fullmatch((item.get("size") or "").strip())
    price = (item.get("price") or {}).get("regular")
    if not size or not price or size[2].casefold() not in TO_OZ or not float(size[1]):
        return None
    return price / (float(size[1]) * TO_OZ[size[2].casefold()])


def low_prices(found: list[dict]) -> set[str]:
    """Which of one search's products cost no more an ounce than its middle
    one. Kroger doesn't mark its everyday low prices, so this stands in."""
    each = {p["productId"]: cost for p in found if (cost := per_ounce(p)) is not None}
    if len(each) < 3:
        return set()
    middle = statistics.median(each.values())
    return {upc for upc, cost in each.items() if cost <= middle}


def offer(product: dict, tz: ZoneInfo, everyday: bool = False) -> Optional[dict]:
    """The product as a card's raw material, or None if it isn't on sale.
    everyday: one at its regular price will do, and has no "promo"."""
    item = (product.get("items") or [{}])[0]
    price = item.get("price") or {}
    regular, promo = price.get("regular"), price.get("promo")
    if not regular:
        return None
    if not promo or promo >= regular:
        if not everyday:
            return None
        promo = None
    ends = None
    stamp = promo and (price.get("expirationDate") or {}).get("value")
    if stamp:
        ends = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        if ends.tzinfo is None:
            ends = ends.replace(tzinfo=timezone.utc)
        ends = ends.astimezone(tz)
    return {"upc": product["productId"], "brand": product.get("brand") or "",
            "name": re.sub(r"\s*[™®]", "", product["description"]).strip(), "size": item.get("size") or "",
            "regular": regular, "promo": promo, "ends": ends, "amounts": amounts(product),
            "image": picture(product)}


def on_shelf(products: list[dict], tz: ZoneInfo, low: Collection[str] = ()) -> list[dict]:
    """Every snack on sale or in low, with the facts suited() needs."""
    out: dict[str, dict] = {}
    for p in products:
        if p["productId"] in out or not SHELVES & set(p.get("categories") or []):
            continue
        found = offer(p, tz, p["productId"] in low)
        if found:
            out[p["productId"]] = {**found, "facts": {k: p.get(k) for k in (
                "manufacturerDeclarations", "allergens", "nutritionInformation")}}
    return list(out.values())


def suited(offers: list[dict], diet: Mapping[str, str]) -> list[dict]:
    """The offers that pass the strict rules, with the preferences each breaks."""
    return [{**{k: v for k, v in o.items() if k != "facts"},
             "avoid": [r for r in at(diet, "prefer") if breaks(o["facts"], r)]}
            for o in offers if clears(o["facts"], diet)]


SHARED = re.compile(r"\b(?:may (?:also )?contain|(?:processed|made|manufactured|produced|packaged|packed) (?:on|in)\b|shared (?:equipment|facility)).*", re.I | re.S)


def holds(product: dict, rule: str) -> bool:
    """Is it in there, and not only a trace that may be? breaks() counts both."""
    facts = (product.get("nutritionInformation") or [{}])[0]
    return breaks({"nutritionInformation": [{**facts, "ingredientStatement": SHARED.sub("", facts.get("ingredientStatement") or "")}],
                   "allergens": [a for a in product.get("allergens") or [] if (a.get("levelOfContainmentName") or "").casefold() == "contains"]}, rule)


NOT_FOOD = {"Pet Care", "Personal Care", "Beauty", "Health", "Cleaning Products", "Kitchen", "Baby"}
HOLDER = {"packet", "packag", "sheet", "envelop", "box", "bag", "jar", "tub"}  # how it comes, as stems
ALIKE = 3  # products that must agree before a name nobody knows is believed


def all_without(name: Collection[str], products: list[dict], rules: Collection[str]) -> bool:
    """Do all the products with these words in their name go without what these rules are about?
    Only those with an ingredient list count, and one that has it settles it."""
    stem = lambda w: re.sub(r"(?:ies|y|es|s|e)$", "", w)  # noqa: E731
    want = {stem(w) for w in name} - HOLDER
    alike = [p for p in products if want and want <= {stem(w) for w in re.findall(r"[a-zñ]+", full_name(p).casefold())}
             and not NOT_FOOD & set(p.get("categories") or [])]
    listed = [p for p in alike if ((p.get("nutritionInformation") or [{}])[0].get("ingredientStatement") or "").strip()]
    return len(listed) >= ALIKE and not any(breaks(p, r) for p in alike for r in rules)


def unsuited(offers: list[dict], diet: Mapping[str, str]) -> list[dict]:
    """The offers the strict rules leave out, each with why: {"breaks": rules, "traces": rules it may break, "unsure": what the listing doesn't say}."""
    strict, out = at(diet, "strict"), []
    for o in offers:
        if clears(o["facts"], diet):
            continue
        broken = [r for r in strict if breaks(o["facts"], r)]
        listed = (((o["facts"].get("nutritionInformation") or [{}])[0]).get("ingredientStatement") or "").strip()
        out.append({**{k: v for k, v in o.items() if k != "facts"}, "avoid": [], "breaks": [r for r in broken if holds(o["facts"], r)],
                    "traces": [r for r in broken if not holds(o["facts"], r)],
                    "unsure": None if broken else "Kroger doesn't list its ingredients" if not listed else "Not labeled gluten free"})
    return out


def pick(products: list[dict], tz: ZoneInfo, diet: Mapping[str, str]) -> list[dict]:
    return suited(on_shelf(products, tz), diet)


SIZE = re.compile(r"([\d.]+)\s*(fl oz|oz|lb|g|kg|ml|l|ct|gal|qt|pt)\b", re.I)
TO_OZ = {"oz": 1.0, "lb": 16.0, "g": 1 / 28.3495, "kg": 35.274}
TO_FL_OZ = {"fl oz": 1.0, "ml": 1 / 29.5735, "l": 33.814, "gal": 128.0, "qt": 32.0, "pt": 16.0}


def full_name(product: dict) -> str:
    """With its brand, which Kroger often leaves out: "Thai Kitchen Red Curry Paste"."""
    said = lambda s: " ".join(re.sub(r"[™®]", "", s or "").split())  # noqa: E731
    name, brand = said(product.get("description")), said(product.get("brand"))
    letters = lambda s: re.sub(r"[\W_]", "", s.casefold())  # noqa: E731
    # Loose produce has a made-up one, "Fresh Citrus".
    if not brand or brand.casefold().startswith("fresh") or letters(brand) in letters(name):
        return name
    return f"{brand} {name}"


def searched(name: str) -> str:
    return " ".join(re.findall(r"[\w%-]+", name)[:8])


COUNTERS = (("produce", re.compile(r"\b(?:produce|fruits?|vegetables?|salads?)\b", re.I)),
            ("meat", re.compile(r"\b(?:meat|seafood|poultry|butcher)\b", re.I)), ("dairy", re.compile(r"\bdairy\b", re.I)))


def zone(at: Mapping[str, Any], product: Optional[dict] = None) -> Optional[str]:
    """The kind of place a spot is, to walk a store by: "aisle", "produce", "meat", "dairy", "chilled", "freezer" or
    "other". An aisle's number doesn't say if it's a freezer, so that takes the product; None without one."""
    if at.get("zone"):
        return at["zone"]
    if at.get("aisle") is None:
        return next((z for z, named in COUNTERS if named.search(at.get("name") or "")), "other")
    if product is None:
        return None
    kept = (product.get("temperature") or {}).get("indicator")
    if kept == "Frozen" or "Frozen" in (product.get("categories") or []):
        return "freezer"
    return "chilled" if kept == "Refrigerated" else "aisle"


def spot(product: dict) -> Optional[dict]:
    """Where it is in the store: {"aisle": 9, "name": "Aisle 9", "bay": 10, "zone": "aisle"}, or aisle None for a
    department. Kroger numbers those too (dairy is 100), but no sign in the store does."""
    for at in product.get("aisleLocations") or []:
        said = " ".join(str(at.get("description") or "").split())
        if not said:
            continue
        numbered = re.fullmatch(r"aisle\s*#?\s*0*(\d{1,3})", said, re.I)
        bay = str(at.get("bayNumber") or "")
        found = {"aisle": int(numbered[1]) if numbered else None,
                 "name": f"Aisle {int(numbered[1])}" if numbered else said.capitalize()[:60],
                 "bay": int(bay) if bay.isdigit() else None}
        return {**found, "zone": zone(found, product)}
    return None


def for_the_list(product: dict) -> Optional[dict]:
    """A product as the shopping list shows it, or None without a price.
    Something sold by weight is priced per pound but comes in packages, so
    its cost is an estimate from the usual weight of one package."""
    item = (product.get("items") or [{}])[0]
    price = item.get("price") or {}
    regular, promo = price.get("regular") or 0, price.get("promo") or 0
    each = promo if 0 < promo < (regular or promo + 1) else regular
    if not each:
        return None
    size = item.get("size") or ""
    out = {"upc": product["productId"], "name": full_name(product),
           "size": size, "price": each, "regular": regular or each, "by_weight": False,
           "about_lb": None, "cost": each, "unit_price": None, "spot": spot(product)}
    if (item.get("soldBy") or "").upper() == "WEIGHT":
        weight = re.match(r"([\d.]+)\s*\[lb_av\]", (product.get("itemInformation") or {}).get("averageWeightPerUnit") or "")
        pounds = float(weight[1]) if weight else None
        out.update(by_weight=True, about_lb=pounds, cost=round(each * pounds, 2) if pounds else None,
                   unit_price=f"${each:.2f} a pound")
        return out
    found = SIZE.search(size)
    if found and float(found[1]) > 0:
        n, unit = float(found[1]), found[2].casefold()
        for table, say in ((TO_OZ, "ounce"), (TO_FL_OZ, "fluid ounce")):
            if unit in table:
                out["unit_price"] = f"${each / (n * table[unit]):.2f} an {say}" if say == "ounce" else \
                    f"${each / (n * table[unit]):.2f} a {say}"
        if unit == "ct" and n > 1:
            out["unit_price"] = f"${each / n:.2f} each"
    return out


class CartError(NotReady):
    """Said to them as it is."""


def fill_cart(url: str, key: str, items: list[dict], modality: str) -> None:
    """Adds to their real Kroger cart through kroger-mcp, all or none. There's no
    way to take something out again, so nothing here tries twice."""
    try:
        r = requests.post(url, json={"items": items, "modality": modality}, headers={"Authorization": f"Bearer {key}"}, timeout=(4, 15))
    except requests.ConnectTimeout:
        raise CartError("The Kroger service isn't answering, so nothing was added.") from None
    except requests.Timeout:
        raise CartError(UNSURE) from None
    except requests.RequestException:
        raise CartError("The Kroger service can't be reached. Look in your Kroger cart before you try again.") from None
    if r.status_code == 409:
        raise CartError("Kroger needs you to sign in again, so nothing was added.")
    if r.status_code == 504:
        raise CartError(UNSURE)
    if r.status_code != 200:
        raise CartError("Kroger didn't accept these, so nothing was added.")


UNSURE = "Kroger didn't answer in time, so these may be in your cart already. Look there before you try again."


class Kroger:
    def image(self, upc: str) -> Optional[tuple[bytes, str]]:
        url = next((o["image"] for o in self._kept or [] if o["upc"] == upc), None)
        if not url and re.fullmatch(r"\d{13}", upc):  # where picture() finds them all
            url = f"https://www.kroger.com/product/images/medium/front/{upc}"
        if not url:
            return None
        try:
            r = requests.get(url, timeout=15, allow_redirects=False)
        except requests.RequestException as e:
            log.warning("Kroger picture: %s", e)
            return None
        kind = r.headers.get("Content-Type", "").split(";")[0]
        return (r.content, kind) if r.status_code == 200 and kind in PICTURES else None

    def __init__(self, client_id: str, secret: str, location: str, tz: str):
        self.auth, self.location, self.tz = (client_id, secret), location, ZoneInfo(tz)
        self._lock, self._lock_sold = threading.Lock(), threading.Lock()
        self._kept: Optional[list[dict]] = None
        self._next = 0.0
        self._terms: tuple[str, ...] = ()  # what the kept offers were searched with
        self._sold: dict[tuple[str, ...], tuple[float, list[dict]]] = {}  # a name's products, and when to ask again
        self._asking: set[tuple[str, ...]] = set()

    def _signed_in(self) -> dict[str, str]:
        r = requests.post(BASE + "/connect/oauth2/token", auth=self.auth, timeout=15,
                          data={"grant_type": "client_credentials", "scope": "product.compact"})
        r.raise_for_status()
        return {"Authorization": f"Bearer {r.json()['access_token']}", "Accept": "application/json"}

    def _products(self, head: dict[str, str], term: str, limit: int = 50) -> Any:
        got = requests.get(BASE + "/products", headers=head, timeout=15, params={
            "filter.term": term, "filter.locationId": self.location, "filter.limit": str(limit)})
        got.raise_for_status()
        return got.json().get("data") or []

    def stores(self, zip_code: str) -> list[dict]:
        """Shops of any Kroger chain near a ZIP code, nearest first."""
        try:
            head = self._signed_in()
        except requests.HTTPError:
            raise Wrong("Kroger refused that client ID and secret.") from None
        except (requests.RequestException, KeyError, ValueError):
            raise NotReady("Kroger didn't answer. Try again in a minute.") from None
        try:
            got = requests.get(BASE + "/locations", headers=head, timeout=15, params={
                "filter.zipCode.near": zip_code, "filter.radiusInMiles": "50", "filter.limit": "40"})
            got.raise_for_status()
            found = got.json().get("data") or []
        except (requests.RequestException, ValueError):
            raise NotReady("Kroger didn't answer. Try again in a minute.") from None
        return [s for s in (store(x) for x in found) if s][:15]

    def check(self) -> None:
        """Raises ValueError with a sentence to show if Kroger refuses."""
        try:
            head = self._signed_in()
        except requests.HTTPError:
            raise Wrong("Kroger refused that client ID and secret.") from None
        except (requests.RequestException, KeyError, ValueError):
            raise Wrong("Kroger didn't answer. Try again in a minute.") from None
        if not self.location:  # the store is chosen next, with these keys
            return
        try:
            found = self._products(head, "rice", 5)
        except requests.HTTPError:
            raise Wrong("Kroger doesn't know that store number.") from None
        except (requests.RequestException, ValueError):
            raise Wrong("Kroger didn't answer. Try again in a minute.") from None
        if not any(for_the_list(p) for p in found):
            raise Wrong("Kroger gave no prices for that store number.")

    def found(self, wanted: Mapping[str, Optional[str]]) -> dict[str, list[dict]]:
        """{name: products as Kroger sends them}. wanted gives a product to
        include by its number, sold or not. One that couldn't be asked about is left out."""
        try:
            head = self._signed_in()
        except (requests.RequestException, KeyError, ValueError) as e:
            log.warning("Kroger's products not read: %s", type(e).__name__)
            raise NotReady("Kroger didn't answer. Try again in a minute.") from None

        def one(name: str) -> tuple[str, Optional[list[dict]]]:
            term, upc = searched(name), wanted[name]
            try:
                got = self._products(head, term, 20) if len(term) > 2 else []
                if upc and all(p["productId"] != upc for p in got):
                    r = requests.get(BASE + "/products", headers=head, timeout=15,
                                     params={"filter.productId": upc, "filter.locationId": self.location})
                    got += (r.json().get("data") or []) if r.status_code == 200 else []
                return name, got
            except (requests.RequestException, ValueError):
                return name, None

        with ThreadPoolExecutor(6) as pool:
            return {n: got for n, got in pool.map(one, wanted) if got is not None}

    def sold(self, name: tuple[str, ...], rules: Collection[str]) -> bool:
        """all_without, for what this store sells. Never waits: a name not asked about yet is asked
        about in the background and is False until then."""
        if not 1 <= len(name) <= 4 or len(" ".join(name)) < 3:
            return False
        with self._lock_sold:
            until, products = self._sold.get(name, (0.0, []))
            if time.monotonic() >= until and name not in self._asking and len(self._asking) < SOLD_MOST:
                self._asking.add(name)
                if len(self._asking) == 1:
                    threading.Thread(target=self._ask_sold, daemon=True).start()
        return all_without(name, products, rules)

    def _ask_sold(self) -> None:
        head: Optional[dict[str, str]] = None
        while True:
            with self._lock_sold:
                name = next(iter(self._asking), None)
            if name is None:
                return
            try:
                head = head or self._signed_in()
                kept, wait = self._products(head, " ".join(name)), SOLD_S
            except Exception as e:  # noqa: BLE001  (anything else would leave the name waiting forever)
                log.warning("Kroger's products not read: %s", type(e).__name__)
                kept, wait = self._sold.get(name, (0.0, []))[1], RETRY_S
            with self._lock_sold:
                self._sold[name] = (time.monotonic() + wait, kept)
                while len(self._sold) > SOLD_MOST:
                    self._sold.pop(next(iter(self._sold)))
                self._asking.discard(name)
                if not self._asking:
                    return

    def numbered(self, upcs: list[str]) -> list[dict]:
        """These products by their numbers, as Kroger sends them. The ones it doesn't answer for are left out."""
        if not upcs:
            return []
        try:
            r = requests.get(BASE + "/products", headers=self._signed_in(), timeout=15,
                             params={"filter.productId": ",".join(upcs), "filter.locationId": self.location, "filter.limit": "50"})
            r.raise_for_status()
            return r.json().get("data") or []
        except (requests.RequestException, KeyError, ValueError) as e:
            log.warning("Kroger's products not read: %s", type(e).__name__)
            return []

    def spots(self, names: Collection[str]) -> dict[str, Optional[dict]]:
        """Where things like these are, from the closest few products for each. None when Kroger doesn't say.
        One that couldn't be asked about is left out."""
        try:
            head = self._signed_in()
        except (requests.RequestException, KeyError, ValueError) as e:
            log.warning("Kroger's aisles not read: %s", type(e).__name__)
            raise NotReady("Kroger didn't answer. Try again in a minute.") from None

        def one(name: str) -> tuple[str, Any]:
            term = searched(name)
            try:
                found = self._products(head, term, 5) if len(term) > 2 else []
            except (requests.RequestException, ValueError):
                return name, False
            at = [(s, 1 / n) for n, s in enumerate(map(spot, found), 1) if s]
            likely: Counter = Counter()  # Kroger's first answers count most: below "baby spinach" comes baby food
            for s, weight in at:
                likely[s["name"]] += weight
            return name, max((s for s, _ in at), key=lambda s: likely[s["name"]], default=None)

        with ThreadPoolExecutor(6) as pool:
            return {n: s for n, s in pool.map(one, names) if s is not False}

    def _fetch(self, wanted: tuple[str, ...]) -> list[dict]:
        head = self._signed_in()

        def search(term: str) -> Any:
            return self._products(head, term)

        with ThreadPoolExecutor(max_workers=6) as pool:
            found = list(pool.map(search, wanted))
        return on_shelf([p for f in found for p in f], self.tz, set().union(*map(low_prices, found)))

    def on_sale(self, diet: Mapping[str, str], now: Optional[datetime] = None) -> Optional[list[dict]]:
        """Today's sales and low regular prices, or None if Kroger couldn't be read. The rules are
        applied to what's kept on every call, so a change counts at once."""
        wanted = terms(diet)
        with self._lock:
            if time.monotonic() >= self._next or wanted != self._terms:
                try:
                    self._kept, wait = self._fetch(wanted), CACHE_S
                except (requests.RequestException, KeyError, ValueError) as e:
                    # The message of a requests error can hold the URL, never the secret.
                    log.warning("Kroger's sales not read: %s", e)
                    wait = RETRY_S
                self._next, self._terms = time.monotonic() + wait, wanted
            kept = self._kept
        return None if kept is None else suited(self._still_on(kept, now), diet)

    def _still_on(self, kept: list[dict], now: Optional[datetime] = None) -> list[dict]:
        now = now or datetime.now(self.tz)
        return [o for o in kept if o["ends"] is None or o["ends"] > now]

    def off_diet(self, diet: Mapping[str, str]) -> list[dict]:
        """What on_sale left out, from the same answers. Nothing new is asked for."""
        with self._lock:
            kept = self._kept
        return unsuited(self._still_on(kept or []), diet)
