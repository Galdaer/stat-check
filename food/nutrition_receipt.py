"""Which Kroger product a line of a Kroger receipt was.

Kroger's products carry the name a receipt prints for them, but many share one:
"KRO CHEESE" is every block of it. Measured on 60 products (December 2026), a
name led to one product for 1 in 5, and with the price for 1 in 3, once to the
wrong one. So this only ever suggests. A price counts for a week, while the
store's are likely still the same.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Any, Iterable, Optional

PRICE_DAYS, CHOICES = 7, 8
BRANDS = {"KRO": "kroger", "KROGER": "kroger", "KRGR": "kroger", "ST": "simple truth", "STO": "simple truth organic",
          "PRSL": "private selection", "HTGF": "heritage farm", "SW": "smart way"}


def plain(name: Any) -> str:
    return re.sub(r"[^A-Z0-9%]+", " ", str(name or "").upper()).strip()


def searches(name: str, spelled: str) -> list[str]:
    """What to ask Kroger for: as printed, spelled out, and with a store brand's own name."""
    first, _, rest = plain(name).partition(" ")
    words = [plain(name).lower(), " ".join(spelled.lower().split())]
    if first in BRANDS and rest:
        words.append(f"{BRANDS[first]} {' '.join(w for w in words[1].split() if w.upper() != first)}")
    return [w for w in dict.fromkeys(words) if len(w) > 2]


def prices(product: dict) -> set[float]:
    price = ((product.get("items") or [{}])[0]).get("price") or {}
    return {round(float(v), 2) for v in (price.get("regular"), price.get("promo")) if v}


def match(name: str, each: Optional[float], bought: Optional[date], today: date, products: Iterable[dict], chosen: set[str]) -> dict:
    """{"sure": one product stands out, "products": the likeliest first}.
    each: the price of one, or of a pound. chosen: products they've put on their shopping list."""
    same = list({p["productId"]: p for p in products if plain(p.get("receiptDescription")) == plain(name)}.values())
    fresh = bought is not None and 0 <= (today - bought).days <= PRICE_DAYS
    paid = [p for p in same if fresh and each and round(each, 2) in prices(p)]
    theirs = [p for p in same if p["productId"] in chosen]
    one = next((g[0] for g in ([p for p in theirs if p in paid], paid, theirs, same) if len(g) == 1), None)
    # A price that fits none of them means it's something else, or the price has changed.
    sure = one is not None and not (fresh and each and not paid)
    rest = sorted(same, key=lambda p: (p is not one, p not in theirs, p not in paid))
    return {"sure": sure, "products": rest[:CHOICES]}
