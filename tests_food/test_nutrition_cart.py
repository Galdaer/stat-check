"""The shopping list's way into the real Kroger cart. Nothing here calls Kroger."""
import pytest
import requests
from test_nutrition_api import svc  # noqa: F401 - the service fixture

import nutrition_kroger as nk

OATS = {"upc": "0001111000001", "name": "Oats", "price": 3.5, "regular": 3.5}


@pytest.fixture
def shop(svc):  # noqa: F811
    svc.sent = []
    svc.cart = lambda items, modality: svc.sent.append((items, modality))
    svc.add_shopping([{"name": "oats"}, {"name": "leeks"}])
    svc.change_shopping(1, product=OATS)
    return svc


def test_it_adds_each_item_once(shop):
    got = shop.cart_shopping([{"id": 1, "quantity": 2}], "PICKUP")
    assert shop.sent == [([{"upc": OATS["upc"], "quantity": 2}], "PICKUP")]
    assert got["added"] == ["oats"] and got["items"][0]["carted"] == 2 and got["cart"]
    assert shop.cart_shopping([{"id": 1, "quantity": 2}], "PICKUP")["added"] == [] and len(shop.sent) == 1


def test_nothing_goes_when_one_item_is_not_ready(shop):
    for bad in ([{"id": 1, "quantity": 1}, {"id": 2, "quantity": 1}], [{"id": 99, "quantity": 1}]):
        with pytest.raises(ValueError):
            shop.cart_shopping(bad, "PICKUP")
    shop.cart = None
    with pytest.raises(RuntimeError):
        shop.cart_shopping([{"id": 1, "quantity": 1}], "PICKUP")
    assert shop.sent == []


def test_a_failure_leaves_it_unmarked(shop):
    def no(*_a):
        raise nk.CartError("no")
    shop.cart = no
    with pytest.raises(RuntimeError):
        shop.cart_shopping([{"id": 1, "quantity": 1}], "PICKUP")
    assert shop.shopping()["items"][0]["carted"] is None


def test_their_pick_is_remembered(shop):
    shop.cart_shopping([{"id": 1, "quantity": 1}], "DELIVERY")
    shop.change_shopping(1, got=True)
    shop.add_shopping([{"name": "oats"}])
    new = next(i for i in shop.shopping()["items"] if not i["got"] and i["name"] == "oats")
    assert new["product"]["upc"] == OATS["upc"] and new["product"]["again"] and new["carted"] is None


@pytest.mark.parametrize("answer,said", [(200, None), (409, "sign in again"), (502, "nothing was added"), (504, "may be in your cart"),
                                         (requests.ConnectTimeout(), "nothing was added"), (requests.ReadTimeout(), "may be in your cart"),
                                         (requests.ConnectionError(), "Look in your Kroger cart")])
def test_what_it_says_and_never_twice(monkeypatch, answer, said):
    calls = []

    def post(url, **kw):
        calls.append(kw)
        if isinstance(answer, Exception):
            raise answer
        r = requests.Response()
        r.status_code = answer
        return r
    monkeypatch.setattr(nk.requests, "post", post)
    if said is None:
        nk.fill_cart("http://k/cart", "key", [], "PICKUP")
    else:
        with pytest.raises(nk.CartError, match=said):
            nk.fill_cart("http://k/cart", "key", [], "PICKUP")
    assert len(calls) == 1


def test_what_is_for_another_store_stays_away_from_kroger(shop):
    got = shop.change_shopping(1, store="Costco")
    oats = got["items"][0]
    assert (oats["store"], oats["elsewhere"], oats["product"], got["total"], got["stores"]) == ("Costco", True, None, None, ["Costco"])
    with pytest.raises(ValueError, match="Costco"):
        shop.cart_shopping([{"id": 1, "quantity": 1}], "PICKUP")
    assert shop.sent == []
    back = shop.change_shopping(1, store="")["items"][0]  # the pick was only out of sight
    assert back["product"]["upc"] == OATS["upc"] and not back["elsewhere"]


def test_a_store_is_remembered_and_spelled_one_way(shop):
    shop.change_shopping(1, store="  Trader   Joe's ")
    shop.change_shopping(2, store="trader joe's")
    assert [i["store"] for i in shop.shopping()["items"]] == ["Trader Joe's"] * 2
    shop.change_shopping(1, got=True)
    shop.add_shopping([{"name": "oats"}, {"name": "rice", "store": "Kroger"}])
    new = {i["name"]: i for i in shop.shopping()["items"] if not i["got"]}
    assert new["oats"]["store"] == "Trader Joe's" and new["rice"]["store"] == "Kroger" and not new["rice"]["elsewhere"]
    with pytest.raises(ValueError):
        shop.change_shopping(1, store="x" * 41)


@pytest.mark.parametrize("store, away", [("", False), ("Kroger", False), ("kroger ", False), ("Fry's", False), ("Smith\u2019s", False), ("Costco", True), ("Pharmacy", True)])
def test_krogers_own_stores(store, away):
    import nutrition_home
    assert nutrition_home.elsewhere(store) is away
