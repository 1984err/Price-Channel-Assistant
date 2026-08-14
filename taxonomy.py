from __future__ import annotations

from typing import Any


COMMODITIES = {"GOLD", "SILVER", "CL", "BRENTOIL", "OIL", "COPPER", "NATGAS"}
INDICES = {"XYZ100", "SP500", "SPX", "NDX", "DJI", "DXY"}
EQUITIES = {
    "MU", "NVDA", "SNDK", "PLTR", "TSLA", "AAPL", "MSFT", "AMZN", "GOOGL",
    "META", "SPCX", "DRAM", "SKHX", "SKHY", "SMSN",
}


def asset_class(symbol: str) -> str:
    base = symbol.split(":")[-1].upper()
    if base in COMMODITIES:
        return "commodity"
    if base in INDICES:
        return "index"
    if base in EQUITIES or symbol.lower().startswith("xyz:"):
        return "equity"
    return "crypto"


def enrich_catalog(catalog: list[dict[str, Any]]) -> list[dict[str, Any]]:
    ordered = sorted(catalog, key=lambda item: float(item.get("day_notional_volume") or 0), reverse=True)
    count = max(len(ordered), 1)
    for rank, item in enumerate(ordered):
        percentile = 1 - rank / count
        item["asset_class"] = asset_class(item["symbol"])
        item["volume_percentile"] = percentile
        item["liquidity_group"] = "high" if percentile >= .67 else "medium" if percentile >= .33 else "low"
    return ordered
