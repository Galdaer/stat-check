"""install/open-wearables/setup.sh: passwords of its own, and only a plain secure address."""

import pathlib
import re
import shutil
import subprocess

import brand_steps

FOLDER = pathlib.Path(__file__).parent.parent / "install" / "open-wearables"


def run(folder, *given):
    shutil.copy(FOLDER / "setup.sh", folder)
    return subprocess.run(["sh", str(folder / "setup.sh"), *given], capture_output=True, text=True)


def test_it_writes_its_own_passwords_once(tmp_path):
    out = run(tmp_path, "https://mine.example.net/")
    made = dict(re.findall(r"^([A-Z_]+)=(.*)$", (tmp_path / ".env").read_text(), re.M))
    assert out.returncode == 0 and made["ADMIN_PASSWORD"] in out.stdout and (tmp_path / ".env").stat().st_mode & 0o077 == 0
    assert made["API_BASE_URL"] == f"https://mine.example.net:{brand_steps.PORT}" and len(made["SECRET_KEY"]) == 64
    assert len({made["ADMIN_PASSWORD"], made["DB_PASSWORD"], made["SECRET_KEY"]}) == 3 and made["ENVIRONMENT"] == "production"
    assert all(f"{b.key.upper()}_CLIENT_{x}" in made for b in brand_steps.BRANDS for x in ("ID", "SECRET"))
    before = (tmp_path / ".env").read_text()
    assert run(tmp_path, "https://mine.example.net").returncode == 1 and (tmp_path / ".env").read_text() == before


def test_anything_but_a_secure_address_is_refused(tmp_path):
    for odd in ((), ("http://a.b",), ("https://a.b:8443",), ("https://a.b/c",), ("https://a.b$(id)",), ("https://alone",), ("https://a.b\nX=1",)):
        assert run(tmp_path, *odd).returncode == 1 and not (tmp_path / ".env").exists(), odd


def test_nothing_is_opened_to_the_network():
    ports = re.findall(r'^\s+- "([^"]*:\d+)"', (FOLDER / "compose.yml").read_text(), re.M)
    assert ports == ["127.0.0.1:8020:8000", "127.0.0.1:8021:3000"]
