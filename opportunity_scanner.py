from __future__ import annotations

import pandas as pd

from guidance import estimate_guidance


def build_opportunities(current: pd.DataFrame, research: pd.DataFrame) -> pd.DataFrame:
    if current.empty:
        return pd.DataFrame()
    rows = []
    for event in current.itertuples():
        timeframe = str(event.timeframes).split(",")[0].strip()
        side = str(event.zone_side)
        current_features = {
            key: getattr(event, key, None)
            for key in ("cvd_share", "open_interest_change_pct", "book_imbalance", "spread_bps")
        }
        estimate = estimate_guidance(
            research, ticker=str(event.ticker), timeframe=timeframe, side=side,
            direction=str(event.directions), distance_atr=float(event.distance_atr),
            asset_class=getattr(event, "asset_class", None),
            liquidity_group=getattr(event, "liquidity_group", None),
            current_features=current_features,
        )
        bias, projection, evidence, sample = "Insufficient evidence", None, "None", 0
        if estimate.get("available"):
            leader = max(estimate["rows"], key=lambda item: item["Estimate"])
            bias = leader["Outcome"]
            if bias == "Rejection":
                bias = "Rejection" if side == "Upper" else "Bounce"
            elif bias == "Breakthrough":
                bias = "Breakout" if side == "Upper" else "Breakdown"
            elif bias == "Unresolved / chop":
                bias = "Unresolved"
            projection = float(leader["Estimate"])
            evidence = str(estimate["status"])
            sample = int(estimate["events"])
        rows.append({
            "Asset": str(event.ticker), "Timeframe": timeframe, "Boundary": side,
            "Status": "At boundary" if float(event.distance_atr) == 0 else "Near boundary",
            "Distance (ATR)": float(event.distance_atr), "Bias": bias,
            "Projection": projection, "Evidence": evidence, "Comparable events": sample,
            "Last checked": pd.to_datetime(event.captured_at, utc=True),
        })
    result = pd.DataFrame(rows)
    # A single asset/timeframe/side can have overlapping detected structures; show the closest one.
    return result.sort_values("Distance (ATR)").drop_duplicates(
        ["Asset", "Timeframe", "Boundary"], keep="first"
    ).reset_index(drop=True)
