"""No home's own addresses in the code: only these made-up examples."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = {"192.168.1.20", "172.16.0.8", "172.16.0.1", "10.0.0.1", "10.0.0.5"}
HOME = re.compile(r"\b(?:192\.168|172\.(?:1[6-9]|2\d|3[01])|10\.\d+)\.\d+(?:\.\d+)?\b|\bduckdns\b")


def test_no_home_addresses():
    found = {(p.name, m) for d in ("food", "tests_food") for p in (ROOT / d).glob("*.py") if p != Path(__file__).resolve()
             for m in HOME.findall(p.read_text()) if m not in EXAMPLES}
    assert found == set()
