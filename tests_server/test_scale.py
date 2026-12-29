"""Weigh-ins a phone sends: what's saved, what isn't changed, and what an export has in it."""
import sys
from datetime import datetime

import pytest

import scale

NOW = datetime(2026, 3, 10, 9)
ONE = {"date": "2026-03-10T08:15", "weight_lb": 150.2, "body_fat_pct": 20.1, "bmi": 21}


class Store:
    def __init__(self, *had):
        self.had, self.wrote = list(had), []

    def select_rows(self, name, columns, start_ns=None, end_ns=None):
        return [{"time_ns": t, columns[0]: f[columns[0]]} for t, f in self.had if columns[0] in f and start_ns <= t <= end_ns]

    def write_points(self, name, points):
        assert name == "FitDaysStats"
        self.wrote += points


def save(monkeypatch, store, *rows):
    monkeypatch.setitem(sys.modules, "db", store)
    return scale.save(scale.WeighInsIn.model_validate({"rows": rows}), NOW)


def test_a_new_one_keeps_the_scales_own_clock(monkeypatch):
    store = Store()
    assert save(monkeypatch, store, ONE) == {"added": 1, "filled": 0, "same": 0}
    [(t, tags, fields)] = store.wrote
    assert t == int(datetime.fromisoformat("2026-03-10T08:15+00:00").timestamp()) * 10**9 and tags == {}
    assert fields == {"weight_lb": 150.2, "body_fat_pct": 20.1, "bmi": 21.0} and all(type(v) is float for v in fields.values())


def test_the_same_one_again_fills_gaps_and_changes_nothing(monkeypatch):
    t = scale._ns(ONE["date"])
    store = Store((t, {"weight_lb": 150.2, "body_fat_pct": 19.0}))
    assert save(monkeypatch, store, ONE) == {"added": 0, "filled": 1, "same": 0} and store.wrote == [(t, {}, {"bmi": 21.0})]
    store = Store((t, {"weight_lb": 150.2, "body_fat_pct": 20.1, "bmi": 21.0}))
    assert save(monkeypatch, store, ONE) == {"added": 0, "filled": 0, "same": 1} and store.wrote == []


@pytest.mark.parametrize("day", ["2026-03-12T08:00", "2026-02-30T08:00"])
def test_a_day_that_cant_be_is_refused(monkeypatch, day):
    with pytest.raises(scale.Refused):
        save(monkeypatch, Store(), {**ONE, "date": day})


@pytest.mark.parametrize("raw,day", [("8:15 Mar.10,2026", "2026-03-10T08:15"), ("16:14 June.21,2026", "2026-06-21T16:14"), ("8:15 Foo.10,2026", None), ("", None), ("25:00 Mar.10,2026", None)])
def test_dates(raw, day):
    assert scale._when(raw) == day


@pytest.mark.parametrize("raw,field,value", [("150.2lb", "weight_lb", 150.2), ("70kg", "weight_lb", 154.32), ("11.2st", "weight_lb", None), ("150", "weight_lb", None),
                                             ("20.1%", "body_fat_pct", 20.1), ("-", "bmi", None), ("2.7L/min/m²", "cardiac_index", 2.7), (21.0, "bmi", 21.0)])
def test_numbers(raw, field, value):
    assert scale._number(raw, field) == value


class Sheet:
    def __init__(self, table):
        self.table, self.nrows, self.ncols = table, len(table), len(table[0])

    def cell_value(self, r, c):
        return self.table[r][c]


def export(monkeypatch, *lines):
    import xlrd
    from types import SimpleNamespace
    monkeypatch.setattr(xlrd, "open_workbook", lambda **_k: SimpleNamespace(sheet_by_index=lambda _i: Sheet([["Date", "Weight", "Body Fat", "Muscle Mass"], *lines])))
    return scale.read_export(b"x")


def test_an_export(monkeypatch):
    got = export(monkeypatch, ["8:15 Mar.10,2026", "150.0lb", "20.1%", "114.0lb"], ["7:00 Mar.9,2026", "151.0lb", "-", ""], ["?", "1lb", "", ""], ["7:00 Mar.8,2026", "", "20%", ""])
    assert got == [{"date": "2026-03-09T07:00", "weight_lb": 151.0}, {"date": "2026-03-10T08:15", "weight_lb": 150.0, "body_fat_pct": 20.1, "muscle_mass_lb": 114.0, "muscle_rate_pct": 76.0}]
    with pytest.raises(scale.Refused, match="pounds or kilograms"):
        export(monkeypatch, ["8:15 Mar.10,2026", "11.2st", "", ""])


def test_another_file_is_refused():
    with pytest.raises(scale.Refused, match="isn't an export"):
        scale.read_export(b"a,b,c\n1,2,3\n" * 20)
