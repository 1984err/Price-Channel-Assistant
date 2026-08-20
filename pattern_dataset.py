from __future__ import annotations

import pandas as pd


NUMERIC_FEATURES = (
    "distance_atr", "funding_rate", "open_interest", "open_interest_change_pct",
    "cvd_share", "book_imbalance", "spread_bps", "oracle_basis_bps",
)


def compact_pattern_dataset(observations: pd.DataFrame) -> pd.DataFrame:
    """Create one AI/statistics-ready row per event with phase levels and changes."""
    if observations.empty:
        return observations.copy()
    rows = []
    identity = (
        "event_id", "ticker", "started_at", "zone_side", "zone_low", "zone_high",
        "zone_center", "reference_atr", "agreement",
        "timeframes", "directions", "status", "outcome", "outcome_at", "source",
        "asset_class", "liquidity_group", "volume_percentile",
        "nearby_timeframes", "nearby_directions", "channel_json",
    )
    for _, event in observations.sort_values("captured_at").groupby("event_id"):
        first = event.iloc[0]
        row = {key: first.get(key) for key in identity}
        for phase in ("approach", "contact", "after"):
            phase_rows = event[event.phase.fillna("approach") == phase]
            if phase_rows.empty:
                continue
            for feature in NUMERIC_FEATURES:
                if feature not in phase_rows:
                    continue
                values = pd.to_numeric(phase_rows[feature], errors="coerce").dropna()
                if len(values):
                    row[f"{phase}_{feature}_median"] = float(values.median())
        for feature in NUMERIC_FEATURES:
            before = row.get(f"approach_{feature}_median")
            contact = row.get(f"contact_{feature}_median")
            after = row.get(f"after_{feature}_median")
            if before is not None and contact is not None:
                row[f"contact_change_{feature}"] = contact - before
            if contact is not None and after is not None:
                row[f"after_change_{feature}"] = after - contact
        row["observation_count"] = len(event)
        prices = (pd.to_numeric(event["price"], errors="coerce").dropna()
                  if "price" in event else pd.Series(dtype=float))
        center = pd.to_numeric(pd.Series([first.get("zone_center")]), errors="coerce").iloc[0]
        atr = pd.to_numeric(pd.Series([first.get("reference_atr")]), errors="coerce").iloc[0]
        # A single backfill contact price is not an excursion history.
        if len(prices) >= 2 and pd.notna(center) and pd.notna(atr) and atr > 0:
            signed = (prices - float(center)) / float(atr)
            inward = -signed if str(first.get("zone_side", "")).lower() == "upper" else signed
            row["max_inward_move_atr"] = float(inward.max())
            row["max_outward_move_atr"] = float((-inward).max())
        started = pd.to_datetime(first.get("started_at"), utc=True, errors="coerce")
        ended = pd.to_datetime(first.get("outcome_at"), utc=True, errors="coerce")
        if pd.notna(started) and pd.notna(ended):
            row["resolution_hours"] = float((ended - started).total_seconds() / 3600)
        rows.append(row)
    return pd.DataFrame(rows)
