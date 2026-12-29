"""Finding the Kroger product a receipt's short name stands for. All made up."""
import re
from datetime import date, timedelta
from pathlib import Path

import pytest
from test_nutrition_api import svc  # noqa: F401
from test_nutrition_pick import Shop, thing

import nutrition_receipt as receipts
import nutrition_service

NOW = date(2026, 12, 29)


def sold(upc, name, price, short, **more):
    return {**thing(upc, name, "8 oz", price, "Dairy", **more), "receiptDescription": short}


CHEESES = [sold(1, "Mild Block", 2.49, "KRO CHEESE"), sold(2, "Sharp Block", 3.49, "KRO CHEESE", promo=2.99), sold(3, "Swiss Block", 3.49, "KRO CHEESE"), sold(4, "Kroger Dip", 2.49, "KRO DIP")]


def match(each, bought=NOW, chosen=(), name="KRO CHEESE", among=CHEESES):
    got = receipts.match(name, each, bought, NOW, among, {f"{c:013d}" for c in chosen})
    return got["sure"], [int(p["productId"]) for p in got["products"]]


@pytest.mark.parametrize("each, chosen, expect", [
    (2.49, (), (True, [1, 2, 3])), (2.99, (), (True, [2, 1, 3])),  # a sale price counts too
    (3.49, (), (False, [2, 3, 1])), (3.49, (3,), (True, [3, 2, 1])),  # two cost that, and one was on the list
    (9.99, (), (False, [1, 2, 3])), (9.99, (3,), (False, [3, 1, 2])),  # the price fits none of them
    (None, (), (False, [1, 2, 3])), (None, (2,), (True, [2, 1, 3]))])
def test_name_price_and_what_they_chose(each, chosen, expect):
    assert match(each, chosen=chosen) == expect


@pytest.mark.parametrize("bought", [None, NOW - timedelta(8), NOW + timedelta(1)])
def test_an_old_receipts_price_says_nothing(bought):
    assert match(2.49, bought) == (False, [1, 2, 3]), "today's prices are other ones"
    assert match(9.99, bought, among=CHEESES[:1]) == (True, [1])


def test_a_week_still_counts():
    assert match(2.49, NOW - timedelta(7))[0]


def test_only_the_very_same_name():
    assert match(2.49, name="KRO CHEES") == (False, []) and match(2.49, name="Kro. Dip") == (True, [4])


def test_what_is_asked():
    assert receipts.searches("HTGF CHK THGH", "Htgf chicken thighs") == ["htgf chk thgh", "htgf chicken thighs", "heritage farm chicken thighs"]
    assert receipts.searches("KRO GRN BNS", "Green beans") == ["kro grn bns", "green beans", "kroger green beans"]
    assert receipts.searches("BACON", "Bacon") == ["bacon"]


class Till(Shop):
    def numbered(self, upcs):
        self.numbers = upcs
        return [p for ps in self.sells.values() for p in ps if p["productId"] in upcs]


def test_a_receipts_lines(svc, monkeypatch):  # noqa: F811
    monkeypatch.setattr(nutrition_service, "today", lambda: NOW)
    svc.kroger = Till({"cheese": CHEESES})
    [mild, none] = svc.receipt_products([{"name": "KRO CHEESE", "spelled": "Cheese", "each": 2.49}, {"name": "ZZZ QQ", "spelled": "Zzz qq", "each": 1.0}], NOW)["lines"]
    assert mild["sure"] and mild["products"][0] == {"upc": f"{1:013d}", "name": "Mild Block", "size": "8 oz"}
    assert none == {"name": "ZZZ QQ", "sure": False, "products": []}
    [item] = svc.add_shopping([{"name": "swiss"}])["items"]
    svc.kroger.sells["swiss"] = [CHEESES[2]]
    svc.change_shopping(item["id"], product=svc.shopping_prices("swiss")["products"][0])
    [line] = svc.receipt_products([{"name": "KRO CHEESE", "spelled": "Cheese"}])["lines"]
    assert svc.kroger.numbers == [f"{3:013d}"] and line["sure"] and line["products"][0]["name"] == "Swiss Block"


def test_without_kroger(svc):  # noqa: F811
    with pytest.raises(nutrition_service.NotReady):
        svc.receipt_products([{"name": "KRO CHEESE"}])


def test_the_live_kroger_has_all_that_is_asked_of_it():
    """The other tests use a stand-in, so a name missing from the real one shows only here."""
    food = Path(nutrition_service.__file__).parent
    asked = set(re.findall(r"self\.kroger\.(\w+)", (food / "nutrition_service.py").read_text()))
    live = (food / "food_api.py").read_text().split("class LiveKroger:")[1].split("\n\n\n")[0]
    assert "numbered" in asked and asked <= set(re.findall(r"def (\w+)\(", live))
