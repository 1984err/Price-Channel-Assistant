from __future__ import annotations

import os
from typing import Any

import requests
from dotenv import load_dotenv

load_dotenv()


FRED_URL = "https://api.stlouisfed.org/fred/series/observations"
SERIES = {
    "policy_rate": "DFF",
    "us_2y": "DGS2",
    "us_10y": "DGS10",
    "high_yield_spread": "BAMLH0A0HYM2",
    "financial_conditions": "NFCI",
    "broad_dollar": "DTWEXBGS",
}


def configured() -> bool:
    return bool(os.getenv("FRED_API_KEY"))


def _latest(series_id: str, limit: int = 8) -> list[tuple[str, float]]:
    response = requests.get(FRED_URL, params={
        "series_id": series_id, "api_key": os.environ["FRED_API_KEY"], "file_type": "json",
        "sort_order": "desc", "limit": limit,
    }, timeout=12)
    response.raise_for_status()
    values = []
    for item in response.json().get("observations", []):
        if item.get("value") not in {None, "."}:
            values.append((item["date"], float(item["value"])))
    return values


def macro_snapshot() -> dict[str, Any]:
    if not configured():
        return {}
    snapshot: dict[str, Any] = {}
    warnings: list[str] = []
    for name, series_id in SERIES.items():
        try:
            values = _latest(series_id)
            if values:
                snapshot[name] = values[0][1]
                snapshot[f"{name}_date"] = values[0][0]
                if len(values) > 1:
                    snapshot[f"{name}_change"] = values[0][1] - values[1][1]
        except (requests.RequestException, KeyError, TypeError, ValueError) as exc:
            warnings.append(f"{series_id}: {type(exc).__name__}")
    if "us_10y" in snapshot and "us_2y" in snapshot:
        snapshot["curve_10y_2y"] = snapshot["us_10y"] - snapshot["us_2y"]
    stress = 0
    stress += 1 if snapshot.get("financial_conditions", 0) > 0 else 0
    stress += 1 if snapshot.get("high_yield_spread", 0) >= 5 else 0
    stress += 1 if snapshot.get("broad_dollar_change", 0) > 0 else 0
    snapshot["macro_regime"] = "risk stress" if stress >= 2 else "mixed" if stress == 1 else "benign"
    snapshot["warnings"] = warnings
    snapshot["attribution"] = "This product uses the FRED API but is not endorsed or certified by the Federal Reserve Bank of St. Louis."
    return snapshot
