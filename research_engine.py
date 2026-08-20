from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from analysis_engine import prepare
from lane_detection import add_channel, propose_neutral_lanes


RESEARCH_TIMEFRAMES = ("1h", "4h", "8h", "1d")


def independent_timeframe_zones(frames: dict[str, pd.DataFrame]) -> list[dict[str, Any]]:
    """Return separate best upper/lower zones per timeframe and annotate nearby cross-timeframe lines."""
    reference_key = "15m" if "15m" in frames else "1h" if "1h" in frames else next(iter(frames))
    reference_atr = max(float(prepare(frames[reference_key]).iloc[-1].atr), 1e-12)
    raw: list[dict[str, Any]] = []
    for interval, frame in frames.items():
        proposals = propose_neutral_lanes(frame)
        for position, side in (("Top of lane", "Upper"), ("Bottom of lane", "Lower")):
            choices = [proposal for proposal in proposals if proposal["lane_position"] == position]
            if not choices:
                continue
            proposal = max(choices, key=lambda item: item["rank_score"])
            row = add_channel(frame, proposal).iloc[-1]
            center = float(row.boundary)
            padding = max(reference_atr * .10, float(row.atr) * .10)
            raw.append({
                "Side": side, "Zone low": center - padding, "Zone high": center + padding,
                "Timeframes": interval, "Primary timeframe": interval,
                "Directions": proposal["channel_direction"], "Agreement": 1,
                "Candidates": 1, "Strength": round(float(proposal["fit_score"]), 1),
                "Channel": {key: proposal[key] for key in (
                    "lane_position", "anchor1_time", "anchor1_price", "anchor2_time", "anchor2_price",
                    "opposite_offset", "touches", "fit_score", "channel_direction", "detected_position",
                    "reaction_found", "distance_atr", "rank_score",
                )},
            })
    for zone in raw:
        center = (zone["Zone low"] + zone["Zone high"]) / 2
        nearby = [other for other in raw if other is not zone and other["Side"] == zone["Side"]
                  and abs((other["Zone low"] + other["Zone high"]) / 2 - center) <= .50 * reference_atr]
        zone["Agreement"] = 1 + len({other["Primary timeframe"] for other in nearby})
        zone["Nearby timeframes"] = ", ".join(sorted({other["Primary timeframe"] for other in nearby}))
        zone["Nearby directions"] = ", ".join(sorted({other["Directions"] for other in nearby}))
    return raw


def current_timeframe_map(frames: dict[str, pd.DataFrame]) -> tuple[pd.DataFrame, pd.DataFrame, dict[str, int]]:
    """Describe current structure and cluster independently fitted boundaries into zones."""
    rows: list[dict[str, Any]] = []
    boundaries: list[dict[str, Any]] = []
    reference_key = "1h" if "1h" in frames else "15m" if "15m" in frames else next(iter(frames))
    reference = prepare(frames[reference_key])
    reference_atr = max(float(reference.iloc[-1].atr), 1e-12)

    for interval, frame in frames.items():
        proposals = propose_neutral_lanes(frame)
        best = proposals[0]
        rows.append({
            "Timeframe": interval,
            "Location": best["detected_position"],
            "Channel": best["channel_direction"],
            "Distance (ATR)": round(float(best["distance_atr"]), 2),
            "Fit": round(float(best["fit_score"]), 1),
            "Reaction found": bool(best["reaction_found"]),
        })
        # Use every defensible candidate, but allow each timeframe only one vote per side/direction.
        for proposal in proposals:
            projected = add_channel(frame, proposal).iloc[-1]
            boundaries.append({
                "timeframe": interval,
                "side": "Upper" if proposal["lane_position"] == "Top of lane" else "Lower",
                "direction": proposal["channel_direction"],
                "price": float(projected.boundary),
                "weight": max(1.0, float(proposal["fit_score"])),
            })

    counts = {
        "top": sum(row["Location"] == "Top boundary" for row in rows),
        "bottom": sum(row["Location"] == "Bottom boundary" for row in rows),
        "nowhere": sum(row["Location"] == "Middle / away from boundary" for row in rows),
    }

    zones: list[dict[str, Any]] = []
    cluster_distance = reference_atr * 0.50
    for side in ("Upper", "Lower"):
        side_items = sorted((item for item in boundaries if item["side"] == side), key=lambda item: item["price"])
        clusters: list[list[dict[str, Any]]] = []
        for item in side_items:
            if not clusters or item["price"] - np.average(
                [entry["price"] for entry in clusters[-1]],
                weights=[entry["weight"] for entry in clusters[-1]],
            ) > cluster_distance:
                clusters.append([item])
            else:
                clusters[-1].append(item)
        for cluster in clusters:
            distinct_timeframes = sorted({item["timeframe"] for item in cluster})
            center = float(np.average([item["price"] for item in cluster], weights=[item["weight"] for item in cluster]))
            spread = max(item["price"] for item in cluster) - min(item["price"] for item in cluster)
            padding = max(reference_atr * .10, spread * .25)
            zones.append({
                "Side": side,
                "Zone low": center - spread / 2 - padding,
                "Zone high": center + spread / 2 + padding,
                "Timeframes": ", ".join(distinct_timeframes),
                "Agreement": len(distinct_timeframes),
                "Candidates": len(cluster),
                "Directions": ", ".join(sorted({item["direction"] for item in cluster})),
                "Strength": round(sum(item["weight"] for item in cluster), 1),
            })
    zones.sort(key=lambda row: (row["Agreement"], row["Strength"]), reverse=True)
    return pd.DataFrame(rows), pd.DataFrame(zones), counts


def _first_hit(future: pd.DataFrame, side: str, entry: float, boundary: float, atr: float) -> str:
    if side == "Top boundary":
        target, stop = entry - atr, boundary + .50 * atr
        for candle in future.itertuples():
            if float(candle.high) >= stop:
                return "accepted outside"
            if float(candle.low) <= target:
                return "returned inside"
    else:
        target, stop = entry + atr, boundary - .50 * atr
        for candle in future.itertuples():
            if float(candle.low) <= stop:
                return "accepted outside"
            if float(candle.high) >= target:
                return "returned inside"
    return "unresolved"


def walk_forward_timeframe(frame: pd.DataFrame, interval: str, horizon: int = 10,
                           max_scans: int = 16) -> dict[str, Any]:
    """Sample historical scans without allowing future candles into channel construction."""
    df = frame.copy().sort_values("time").reset_index(drop=True)
    minimum = 120
    available = len(df) - minimum - horizon
    if available <= 0:
        return {"Timeframe": interval, "Scans": 0, "Top": 0, "Bottom": 0, "Nowhere": 0,
                "Reaction events": 0, "Returned inside": 0, "Accepted outside": 0,
                "Unresolved": 0, "Observed return rate": None, "Average inward move (ATR)": None}
    step = max(horizon, int(np.ceil(available / max_scans)))
    positions = {"Top boundary": 0, "Bottom boundary": 0, "Middle / away from boundary": 0}
    outcomes: list[str] = []
    inward_returns: list[float] = []
    scans = 0
    for end in range(minimum, len(df) - horizon, step):
        history, future = df.iloc[:end].copy(), df.iloc[end:end + horizon].copy()
        try:
            proposal = propose_neutral_lanes(history, limit=1)[0]
        except ValueError:
            continue
        scans += 1
        location = proposal["detected_position"]
        positions[location] += 1
        if location == "Middle / away from boundary" or not proposal["reaction_found"]:
            continue
        channel = add_channel(history, proposal)
        row = channel.iloc[-1]
        entry, boundary, atr = float(row.close), float(row.boundary), max(float(row.atr), 1e-12)
        outcomes.append(_first_hit(future, location, entry, boundary, atr))
        direction = -1 if location == "Top boundary" else 1
        inward_returns.append(direction * (float(future.iloc[-1].close) - entry) / atr)

    returned = outcomes.count("returned inside")
    accepted = outcomes.count("accepted outside")
    decided = returned + accepted
    return {
        "Timeframe": interval, "Scans": scans,
        "Top": positions["Top boundary"], "Bottom": positions["Bottom boundary"],
        "Nowhere": positions["Middle / away from boundary"], "Reaction events": len(outcomes),
        "Returned inside": returned, "Accepted outside": accepted,
        "Unresolved": outcomes.count("unresolved"),
        "Observed return rate": returned / decided if decided else None,
        "Average inward move (ATR)": float(np.mean(inward_returns)) if inward_returns else None,
    }


def walk_forward_study(frames: dict[str, pd.DataFrame]) -> pd.DataFrame:
    return pd.DataFrame([walk_forward_timeframe(frame, interval) for interval, frame in frames.items()])


def historical_price_events(frame: pd.DataFrame, interval: str, horizon: int = 10,
                            max_scans: int = 80) -> list[dict[str, Any]]:
    """Return price-only boundary events constructed without future leakage."""
    df = frame.copy().sort_values("time").reset_index(drop=True)
    minimum = 120
    available = len(df) - minimum - horizon
    if available <= 0:
        return []
    step = max(horizon, int(np.ceil(available / max_scans)))
    events: list[dict[str, Any]] = []
    for end in range(minimum, len(df) - horizon, step):
        history, future = df.iloc[:end].copy(), df.iloc[end:end + horizon].copy()
        try:
            proposal = propose_neutral_lanes(history, limit=1)[0]
        except ValueError:
            continue
        location = proposal["detected_position"]
        if location == "Middle / away from boundary" or not proposal["reaction_found"]:
            continue
        channel = add_channel(history, proposal)
        row = channel.iloc[-1]
        entry, boundary, atr = float(row.close), float(row.boundary), max(float(row.atr), 1e-12)
        first_hit = _first_hit(future, location, entry, boundary, atr)
        outcome = {
            "returned inside": "strong rejection",
            "accepted outside": "strong breakthrough",
            "unresolved": "chop/control",
        }[first_hit]
        events.append({
            "event_time": pd.Timestamp(row.time).isoformat(),
            "outcome_time": pd.Timestamp(future.iloc[-1].time).isoformat(),
            "outcome": outcome,
            "side": "Upper" if location == "Top boundary" else "Lower",
            "zone_low": boundary - .10 * atr,
            "zone_high": boundary + .10 * atr,
            "price": entry,
            "atr": atr,
            "timeframe": interval,
            "direction": proposal["channel_direction"],
            "fit_score": float(proposal["fit_score"]),
            "touches": int(proposal["touches"]),
            "distance_atr": float(proposal["distance_atr"]),
            "volume_z": float(row.volume_z),
        })
    return events
