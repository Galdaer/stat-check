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
