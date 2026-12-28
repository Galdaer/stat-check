"""USDA FoodData Central client (https://fdc.nal.usda.gov/api-guide).

Free api.data.gov key in FDC_API_KEY (from .shan-bootstrap.conf, never the
repo). Limit: 1,000 requests an hour per IP; a 429 blocks the key for an
hour. Each food is fetched once and cached in Postgres, so normal use is a
handful of requests a day.
"""

from __future__ import annotations

import os
from typing import Callable, Optional

import requests
from said import Said

FDC_BASE_URL = os.environ.get("FDC_BASE_URL", "https://api.nal.usda.gov/fdc/v1")
TIMEOUT_SECONDS = 15

# Generic foods with the fullest micronutrient profiles first; Branded
# (packaged foods, mostly label nutrients only) last.
DEFAULT_DATA_TYPES = ["Foundation", "SR Legacy", "Survey (FNDDS)", "Branded"]
DATA_TYPE_RANK = {t: i for i, t in enumerate(DEFAULT_DATA_TYPES)}


class FdcError(Said):
    """FDC couldn't answer; status_code lets the API return a 502/503."""

    def __init__(self, message: str, status_code: int = 502):
        super().__init__(message)
        self.status_code = status_code


class FdcClient:
    def __init__(self, api_key: Optional[str] = None, base_url: str = FDC_BASE_URL):
        self._given = api_key
        # Set by api.py, so a key saved from the app is used without a restart.
        self.live_key: Optional[Callable[[], str]] = None
        self.base_url = base_url.rstrip("/")

    @property
    def api_key(self) -> str:
        if self._given is not None:
            return self._given
        return self.live_key() if self.live_key else os.environ.get("FDC_API_KEY", "")

    def _request(self, method: str, path: str, **kwargs) -> dict | list:
        if not self.api_key or self.api_key.startswith("REPLACE_WITH"):
            raise FdcError("FDC_API_KEY is not set (still the bootstrap placeholder?)",
                           status_code=503)
        params = dict(kwargs.pop("params", {}) or {})
        params["api_key"] = self.api_key
        try:
            resp = requests.request(method, f"{self.base_url}{path}", params=params,
                                    timeout=TIMEOUT_SECONDS, **kwargs)
        except requests.RequestException as e:
            raise FdcError(f"FoodData Central unreachable: {type(e).__name__}") from e
        if resp.status_code == 429:
            raise FdcError("FoodData Central rate limit reached; try again within the hour",
                           status_code=503)
        if resp.status_code == 404:
            raise FdcError("No such FDC food", status_code=404)
        if resp.status_code != 200:
            # Never echo the request URL: it carries the API key.
            raise FdcError(f"FoodData Central returned HTTP {resp.status_code}")
        return resp.json()

    def search(self, query: str, data_types: Optional[list[str]] = None,
               page_size: int = 15) -> list[dict]:
        body = {
            "query": query,
            "dataType": data_types or DEFAULT_DATA_TYPES,
            "pageSize": max(1, min(page_size, 50)),
        }
        data = self._request("POST", "/foods/search", json=body)
        foods = data.get("foods", []) if isinstance(data, dict) else []
        # Stable sort keeps FDC's relevance order within each data type.
        return sorted(foods, key=lambda f: DATA_TYPE_RANK.get(f.get("dataType", ""), 99))

    def by_barcode(self, code: str) -> Optional[dict]:
        """The newest branded food with this barcode, or None."""
        bare = code.lstrip("0")
        # It is matched as a word, exactly as the brand sent it in, which may be with zeros in front.
        forms = " ".join(dict.fromkeys([*(bare.zfill(n) for n in (14, 13, 12, 8)), bare]))
        data = self._request("POST", "/foods/search",
                             json={"query": forms, "dataType": ["Branded"], "pageSize": 25})
        hits = [f for f in (data.get("foods", []) if isinstance(data, dict) else [])
                if str(f.get("gtinUpc") or "").lstrip("0") == bare]
        return self.get_food(max(int(f["fdcId"]) for f in hits)) if hits else None

    def get_food(self, fdc_id: int) -> dict:
        data = self._request("GET", f"/food/{int(fdc_id)}")
        if not isinstance(data, dict):
            raise FdcError("Unexpected FoodData Central response")
        return data
