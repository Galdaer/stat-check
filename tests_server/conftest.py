import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
os.environ.setdefault("APP_DB_NAME", "stat_check_login_test")
os.environ.setdefault("APP_SECRET_KEY", "only for tests")
