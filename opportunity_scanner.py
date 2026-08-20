from __future__ import annotations

import json
import pandas as pd

from guidance import estimate_guidance
from pattern_research import developing_patterns

HORIZONS = {"15m": "up to 12h", "4h": "up to 7d", "1d": "up to 30d"}


def _contains_timeframe(value: object, timeframe: str) -> bool:
    return timeframe in {part.strip() for part in str(value or "").split(",")}


def _matches_lead(event: object, lead: dict) -> bool:
    mapping = {
        "timeframe": str(event.timeframes).split(",")[0].strip(), "zone_side": str(event.zone_side),
        "asset_class": getattr(event, "asset_class", None),
        "liquidity_group": getattr(event, "liquidity_group", None), "data_source": "Live metrics",
    }
    return all(str(mapping.get(key)) == str(value) for key, value in lead["conditions"].items())


def _trade_direction(side: str, bias: str) -> str | None:
    if (side == "Lower" and bias == "Bounce") or (side == "Upper" and bias == "Breakout"):
        return "Long"
    if (side == "Upper" and bias == "Rejection") or (side == "Lower" and bias == "Breakdown"):
        return "Short"
    return None


def _typical_result(research: pd.DataFrame, timeframe: str, side: str, bias: str) -> tuple[float | None, float | None]:
    if research.empty or not {"timeframes", "zone_side", "outcome"}.issubset(research.columns):
        return None, None
    frame = research[
        research.timeframes.map(lambda value: _contains_timeframe(value, timeframe))
        & research.zone_side.eq(side)
    ].copy()
    if bias in {"Rejection", "Bounce"}:
        frame, move_column = frame[frame.outcome.isin(["strong rejection", "break then rejected"])], "max_inward_move_atr"
    elif bias in {"Breakout", "Breakdown"}:
        frame, move_column = frame[frame.outcome.eq("strong breakthrough")], "max_outward_move_atr"
    else:
        return None, None
    moves = pd.to_numeric(frame.get(move_column), errors="coerce").dropna() if move_column in frame else pd.Series(dtype=float)
    times = pd.to_numeric(frame.get("resolution_hours"), errors="coerce").dropna() if "resolution_hours" in frame else pd.Series(dtype=float)
    return (None if moves.empty else float(moves.median()), None if times.empty else float(times.median()))


def _fit_score(channel_json: object) -> float:
    try:
        return float(json.loads(channel_json).get("fit_score", 0)) if channel_json else 0.0
    except (json.JSONDecodeError, TypeError, ValueError):
        return 0.0


def _projected_zone(event: object) -> tuple[float, float]:
    low, high = float(getattr(event, "zone_low", 0)), float(getattr(event, "zone_high", 0))
    try:
        channel = json.loads(getattr(event, "channel_json", None))
        first_time = pd.Timestamp(channel["anchor1_time"])
        second_time = pd.Timestamp(channel["anchor2_time"])
        current_time = pd.Timestamp(event.captured_at)
        elapsed = (second_time - first_time).total_seconds()
        slope = (float(channel["anchor2_price"]) - float(channel["anchor1_price"])) / elapsed
        boundary = float(channel["anchor1_price"]) + slope * (current_time - first_time).total_seconds()
        half_width = max((high - low) / 2, 1e-12)
        return boundary - half_width, boundary + half_width
    except (KeyError, TypeError, ValueError, json.JSONDecodeError, ZeroDivisionError):
        return low, high


def build_opportunities(current: pd.DataFrame, research: pd.DataFrame) -> pd.DataFrame:
    if current.empty:
        return pd.DataFrame()
    leads = (developing_patterns(research, confirmed_only=True, limit=100)
             if {"status", "outcome", "timeframes"}.issubset(research.columns) else [])
    rows = []
    for event in current.itertuples():
        timeframe, side = str(event.timeframes).split(",")[0].strip(), str(event.zone_side)
        projected_low, projected_high = _projected_zone(event)
        try:
            opposite_offset = float(json.loads(getattr(event, "channel_json", None))["opposite_offset"])
        except (KeyError, TypeError, ValueError, json.JSONDecodeError):
            opposite_offset = None
        current_features = {key: getattr(event, key, None) for key in (
            "cvd_share", "open_interest_change_pct", "book_imbalance", "spread_bps"
        )}
        estimate = estimate_guidance(
            research, ticker=str(event.ticker), timeframe=timeframe, side=side,
            direction=str(event.directions), distance_atr=float(event.distance_atr),
            asset_class=getattr(event, "asset_class", None), liquidity_group=getattr(event, "liquidity_group", None),
            current_features=current_features,
        )
        bias, projection, sample = "Insufficient evidence", None, 0
        if estimate.get("available"):
            leader = max(estimate["rows"], key=lambda item: item["Estimate"])
            bias = leader["Outcome"]
            if bias == "Rejection":
                bias = "Rejection" if side == "Upper" else "Bounce"
            elif bias == "Breakthrough":
                bias = "Breakout" if side == "Upper" else "Breakdown"
            elif bias == "Unresolved / chop":
                bias = "Unresolved"
            projection, sample = float(leader["Estimate"]), int(estimate["events"])
        matched = [lead for lead in leads if _matches_lead(event, lead)]
        best_lead = max(matched, key=lambda lead: lead["validation_lift"], default=None)
        if best_lead:
            tier, tier_rank = "Higher evidence", 2
            validation = f"later sample {best_lead['validation_share']:.0%} · n={best_lead['validation_sample']}"
        elif estimate.get("available"):
            tier, tier_rank, validation = "Exploratory", 1, "not repeated in later research"
        else:
            tier, tier_rank, validation = "Unfiltered", 0, "no comparable research"
        move, resolution = _typical_result(research, timeframe, side, bias)
        rows.append({
            "_Event ID": int(getattr(event, "event_id", -1)), "_Channel JSON": getattr(event, "channel_json", None),
            "_Fit Score": _fit_score(getattr(event, "channel_json", None)), "_Tier Rank": tier_rank,
            "_Entry Price": float(getattr(event, "price", 0)), "_ATR": float(getattr(event, "reference_atr", 0)),
            "_Zone Low": projected_low, "_Zone High": projected_high,
            "_Zone Center": (projected_low + projected_high) / 2,
            "_Opposite Offset": opposite_offset,
            "_Asset Class": getattr(event, "asset_class", None),
            "_Liquidity Group": getattr(event, "liquidity_group", None),
            "_Channel Direction": str(getattr(event, "directions", "")),
            "_CVD": getattr(event, "cvd_share", None),
            "_OI Change": getattr(event, "open_interest_change_pct", None),
            "Asset": str(event.ticker), "Timeframe": timeframe, "Boundary": side,
            "Status": "At boundary" if float(event.distance_atr) == 0 else "Near boundary",
            "Distance (ATR)": float(event.distance_atr), "Bias": bias, "Direction": _trade_direction(side, bias),
            "Projection": projection, "Research tier": tier, "Validation": validation,
            "Comparable events": sample, "Typical move (ATR)": move,
            "Typical resolution (hours)": resolution, "Research horizon": HORIZONS.get(timeframe, "unknown"),
            "Last checked": pd.to_datetime(event.captured_at, utc=True),
        })

    raw = pd.DataFrame(rows).sort_values(["Distance (ATR)", "_Fit Score"], ascending=[True, False])
    canonical = []
    for _, group in raw.groupby(["Asset", "Timeframe"], sort=False):
        best = group.iloc[0].copy()
        if group.Boundary.nunique() > 1:
            best["Boundary"], best["Status"], best["Bias"] = "Upper + Lower", "Conflicting structures", "Withheld"
            best["Direction"], best["Projection"] = None, None
            best["Research tier"], best["Validation"], best["_Tier Rank"] = "Conflict", "opposing channels on same timeframe", -1
        canonical.append(best)
    result = pd.DataFrame(canonical).reset_index(drop=True)

    contexts = {}
    order = {"15m": 0, "4h": 1, "1d": 2}
    for asset, group in result.groupby("Asset"):
        pieces, directions = [], set()
        for row in group.sort_values("Timeframe", key=lambda values: values.map(order)).itertuples():
            probability = "" if pd.isna(row.Projection) else f" {row.Projection:.0%}"
            pieces.append(f"{row.Timeframe}: {row.Bias}{probability}")
            if row.Direction:
                directions.add(row.Direction)
        relation = "Timeframe disagreement" if len(directions) > 1 else "Timeframes aligned" if len(group) > 1 else "Single timeframe"
        contexts[asset] = (" | ".join(pieces), relation)
    result["Timeframe context"] = result.Asset.map(lambda asset: contexts[asset][0])
    result["Timeframe relationship"] = result.Asset.map(lambda asset: contexts[asset][1])
    return result
