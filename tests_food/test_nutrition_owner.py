"""Every table is either one person's or the home's."""
import re

import nutrition_db as d


def test_every_table_is_sorted():
    tables = set(re.findall(r"CREATE TABLE IF NOT EXISTS (\w+)", d.SCHEMA))
    assert tables == {*d.PERSONAL, *d.SHARED} and not set(d.PERSONAL) & set(d.SHARED)


def test_the_owner_never_reaches_a_page():
    assert d._clean({"id": 1, "owner": 1}) == {"id": 1}
