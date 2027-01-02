"""One page asks the database hundreds of questions, so a connection is used again."""
import sys
import types

import pytest

import nutrition_db


class Conn:
    made: list = []

    def __init__(self):
        self.said, self.open, self.broken = [], True, False
        Conn.made.append(self)

    def execute(self, *_):
        if self.broken:
            raise OSError("the database restarted")

    def cursor(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def commit(self):
        self.said.append("commit")

    def close(self):
        self.open = False


@pytest.fixture
def store(monkeypatch):
    Conn.made = []
    psycopg, rows = types.ModuleType("psycopg"), types.ModuleType("psycopg.rows")
    psycopg.connect, rows.dict_row = lambda *_, **__: Conn(), None
    monkeypatch.setitem(sys.modules, "psycopg", psycopg)
    monkeypatch.setitem(sys.modules, "psycopg.rows", rows)
    monkeypatch.delenv("FOOD_SQLITE_DIR", raising=False)
    one = nutrition_db.PostgresStore("x")
    one._schema_ready = True
    return one


def use(store):
    with store._connect() as conn:
        return conn


def test_it_is_saved_and_used_again(store):
    assert use(store) is use(store) and len(Conn.made) == 1 and Conn.made[0].said == ["commit", "commit"]


def test_what_failed_is_undone_and_not_used_again(store):
    with pytest.raises(ValueError):
        with store._connect():
            raise ValueError
    assert Conn.made[0].said == [] and not Conn.made[0].open and use(store) is not Conn.made[0]


def test_a_database_that_restarted_gets_a_new_one(store):
    first = use(store)
    first.broken = True
    assert use(store) is not first and not first.open


def test_two_at_once_never_share(store):
    with store._connect() as a, store._connect() as b:
        assert a is not b


def test_an_old_one_and_one_too_many_are_closed(store, monkeypatch):
    first = use(store)
    monkeypatch.setattr(store, "KEEP_S", -1)
    assert use(store) is not first and not first.open
    store._keep = 0  # as on a phone, where the database is a file
    store._spare.clear()
    assert not use(store).open
