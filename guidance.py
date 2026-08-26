from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd


CATEGORIES = ("Rejection", "Breakthrough", "Unresolved / chop")
FEATURES = ("cvd_share", "open_interest_change_pct", "book_imbalance", "spread_bps")


def _category(outcome: str) -> str | None:
    if outcome in {"strong rejection", "break then rejected"}:
        return "Rejection"
    if outcome == "strong breakthrough":
        return "Breakthrough"
    if outcome == "chop/control":
        return "Unresolved / chop"
    return None


def _contains_timeframe(value: Any, timeframe: str) -> bool:
    return timeframe in {item.strip() for item in str(value or "").split(",")}


def estimate_guidance(dataset: pd.DataFrame, *, ticker: str, timeframe: str, side: str,
                      direction: str, distance_atr: float,
                      asset_class: str | None = None, liquidity_group: str | None = None,
                      current_features: dict[str, float | None] | None = None) -> dict[str, Any]:
    """Estimate descriptive outcome frequencies from completed comparable events."""
    if dataset.empty:
        return {"available": False, "reason": "No completed research events exist yet."}
    if "captured_at" in dataset:
        events = dataset.sort_values("captured_at").groupby("event_id", as_index=False).first()
    else:
        events = dataset.drop_duplicates("event_id").copy()
    events["category"] = events.outcome.map(_category)
    events = events[
        events.category.notna()
        & events.timeframes.map(lambda value: _contains_timeframe(value, timeframe))
        & (events.zone_side == side)
    ].copy()
    if events.empty:
        return {"available": False, "reason": f"No completed {timeframe} {side.lower()} events exist yet."}

    same_asset = events[events.ticker.astype(str).str.upper() == ticker.upper()]
    same_class = events[events.asset_class == asset_class] if asset_class and "asset_class" in events else events.iloc[0:0]
    same_liquidity = same_class[same_class.liquidity_group == liquidity_group] if liquidity_group and "liquidity_group" in same_class else same_class
    if len(same_asset) >= 10:
        events, comparison_scope = same_asset, "exact asset"
    elif len(same_liquidity) >= 15:
        events, comparison_scope = same_liquidity, "asset class + liquidity"
    elif len(same_class) >= 15:
        events, comparison_scope = same_class, "asset class"
    else:
        comparison_scope = "all comparable markets"

    weights = np.ones(len(events), dtype=float)
    weights *= np.where(events.ticker.astype(str).str.upper() == ticker.upper(), 1.25, 1.0)
    weights *= np.where(events.directions.astype(str).str.contains(direction, case=False, regex=False), 1.20, .90)
    distance_column = next((column for column in (
        "distance_atr", "contact_distance_atr_median", "approach_distance_atr_median"
    ) if column in events), None)
    historical_distance = (pd.to_numeric(events[distance_column], errors="coerce").fillna(1.5).to_numpy()
                           if distance_column else np.full(len(events), 1.5))
    weights *= np.clip(np.exp(-np.abs(historical_distance - abs(float(distance_atr)))), .20, 1.0)

    feature_count = 0
    current_features = current_features or {}
    live = events[events.source == "live"]
    for feature in FEATURES:
        current = current_features.get(feature)
        stored_feature = feature if feature in live else f"contact_{feature}_median"
        values = pd.to_numeric(live.get(stored_feature), errors="coerce").dropna() if stored_feature in live else pd.Series(dtype=float)
        if current is None or len(values) < 10:
            continue
        median = float(values.median())
        mad = float((values - median).abs().median())
        scale = max(mad * 1.4826, float(values.std()) * .25, 1e-9)
        stored_feature = feature if feature in events else f"contact_{feature}_median"
        event_values = pd.to_numeric(events.get(stored_feature), errors="coerce")
        similarity = np.exp(-.5 * ((event_values - float(current)) / scale).clip(-4, 4) ** 2)
        weights *= similarity.fillna(1.0).to_numpy() ** .5
        feature_count += 1

    weighted_counts = {category: .5 for category in CATEGORIES}
    for category, weight in zip(events.category, weights):
        weighted_counts[category] += float(weight)
    total = sum(weighted_counts.values())
    effective_n = float(weights.sum() ** 2 / max(float((weights ** 2).sum()), 1e-12))
    rows = []
    for category in CATEGORIES:
        probability = weighted_counts[category] / total
        standard_error = np.sqrt(probability * (1 - probability) / max(effective_n + 1.5, 1))
        rows.append({
            "Outcome": category,
            "Estimate": probability,
            "Low": max(0.0, probability - 1.64 * standard_error),
            "High": min(1.0, probability + 1.64 * standard_error),
        })
    status = "Very limited" if len(events) < 10 else "Exploratory" if len(events) < 30 else "Developing"
    return {
        "available": True,
        "rows": rows,
        "events": int(len(events)),
        "effective_events": effective_n,
        "live_events": int((events.source == "live").sum()),
        "backfill_events": int((events.source == "price_backfill").sum()),
        "feature_count": feature_count,
        "tier": "feature-enriched" if feature_count else "price-only",
        "status": status,
        "validated": False,
        "comparison_scope": comparison_scope,
    }
