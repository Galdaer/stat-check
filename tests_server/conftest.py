import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "server"), str(ROOT), str(ROOT / "food"), str(ROOT / "api")]
os.environ.setdefault("APP_DB_NAME", "stat_check_login_test")
os.environ.setdefault("APP_SECRET_KEY", "only for tests")
