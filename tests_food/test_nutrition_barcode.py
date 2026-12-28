

def test_usda_is_asked_for_every_way_a_barcode_is_written(monkeypatch):
    """USDA matches the code as a word, exactly as the brand sent it in: 14 digits, 12, or with no zeros in front."""
    from nutrition_fdc import FdcClient

    usda = FdcClient.__new__(FdcClient)
    monkeypatch.setattr(usda, "get_food", lambda i: {"fdcId": i}, raising=False)
    for stored in ("00051500255162", "0051500255162", "051500255162", "51500255162"):
        def ask(verb, path, json):
            return {"foods": [{"fdcId": 7, "gtinUpc": stored}] if stored in json["query"].split() else []}
        monkeypatch.setattr(usda, "_request", ask, raising=False)
        assert usda.by_barcode("0051500255162") == {"fdcId": 7}, stored
    assert usda.by_barcode("0016000275287") is None
