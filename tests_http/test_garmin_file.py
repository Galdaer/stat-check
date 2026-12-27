"""An activity's file from Garmin (garmin_key.py). Here because reading one needs fitparse."""
import io
import sys
import zipfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import garmin_key  # noqa: E402


def zipped(name, inside):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr(name, inside)
    return out.getvalue()


@pytest.mark.parametrize("sent", [b"not a zip", zipped("notes.txt", b"x"), zipped("1.fit", b"not a fit file")])
def test_a_file_that_is_not_one(monkeypatch, sent):
    garmin = garmin_key.Garmin("my-key")
    monkeypatch.setattr(garmin, "download_activity", lambda _: sent)
    assert garmin_key.heart_rates(garmin, "123", {}) == []
