from __future__ import annotations

from dataclasses import dataclass, asdict

import numpy as np
import pandas as pd

from analysis_engine import prepare, project_boundary


@dataclass
class LaneProposal:
    lane_position: str
    anchor1_time: str
    anchor1_price: float
    anchor2_time: str
    anchor2_price: float
    opposite_offset: float
    touches: int
    fit_score: float
    note: str


def _pivot_indices(series: pd.Series, window: int, high: bool) -> list[int]:
    values = series.to_numpy(dtype=float)
    found: list[int] = []
    for index in range(window, len(values) - window):
        segment = values[index - window:index + window + 1]
        if (values[index] >= segment.max() if high else values[index] <= segment.min()):
            found.append(index)
    return found


def propose_lane(frame: pd.DataFrame, lane_position: str, lookback: int = 240,
                 slope_filter: str | None = None) -> dict:
    df = prepare(frame).tail(lookback).reset_index(drop=True)
    top = lane_position == "Top of lane"
    active_series = df.high if top else df.low
    pivots = _pivot_indices(active_series, 3, high=top)
    pivots = [index for index in pivots if index < len(df) - 2][-24:]
    if len(pivots) < 2:
        raise ValueError("Not enough confirmed swing points to propose this lane boundary.")

    best: tuple[float, int, int, pd.Series, int] | None = None
    for left_pos, first in enumerate(pivots[:-1]):
        for second in pivots[left_pos + 1:]:
            if second - first < 8:
                continue
            line = project_boundary(df.time, df.time.iloc[first], active_series.iloc[first],
                                    df.time.iloc[second], active_series.iloc[second])
            slope_atr = float(line.iloc[-1] - line.iloc[first]) / max(float(df.atr.iloc[-1]), 1e-12)
            direction = "rising" if slope_atr >= 1 else "falling" if slope_atr <= -1 else "flat"
            if slope_filter and direction != slope_filter:
                continue
            residual_atr = (active_series - line) / df.atr
            relevant = residual_atr.iloc[first:]
            near = relevant.abs() <= .30
            touches = int((near & ~near.shift(1, fill_value=False)).sum())
            violations = int((relevant > .55).sum()) if top else int((relevant < -.55).sum())
            latest_distance = abs(float(residual_atr.iloc[-1]))
            span = second - first
            recency = second / len(df)
            score = touches * 9 + min(span, 120) * .10 + recency * 5 - violations * 12 - latest_distance * 7
            if best is None or score > best[0]:
                best = (score, first, second, line, touches)
    if best is None:
        raise ValueError("No stable two-anchor lane candidate was found.")

    score, first, second, boundary, touches = best
    opposite_pivots = _pivot_indices(df.low if top else df.high, 3, high=not top)
    opposite_pivots = [index for index in opposite_pivots if index >= first]
    if opposite_pivots:
        offsets = ((df.low if top else df.high).iloc[opposite_pivots].to_numpy() - boundary.iloc[opposite_pivots].to_numpy())
        opposite_offset = float(np.median(offsets))
    else:
        opposite_offset = float((-4 if top else 4) * df.atr.iloc[-1])
    if top and opposite_offset >= 0:
        opposite_offset = -abs(float(df.atr.iloc[-1]) * 4)
    if not top and opposite_offset <= 0:
        opposite_offset = abs(float(df.atr.iloc[-1]) * 4)

    residual = (active_series - boundary) / df.atr
    relevant = residual.iloc[first:]
    violations = int((relevant > .55).sum()) if top else int((relevant < -.55).sum())
    latest_distance = abs(float(residual.iloc[-1]))
    fit_quality = float(np.clip(30 + touches * 10 + min((second - first) / 4, 15) - violations * 12 - latest_distance * 8, 0, 95))
    proposal = LaneProposal(
        lane_position=lane_position,
        anchor1_time=df.time.iloc[first].isoformat(), anchor1_price=float(active_series.iloc[first]),
        anchor2_time=df.time.iloc[second].isoformat(), anchor2_price=float(active_series.iloc[second]),
        opposite_offset=opposite_offset, touches=touches, fit_score=fit_quality,
        note="Algorithmic proposal only. Confirm that these anchors match the lane visible in your chart.",
    )
    return asdict(proposal)


def _describe_candidate(frame: pd.DataFrame, proposal: dict) -> dict:
    df = add_channel(frame, proposal)
    row = df.iloc[-1]
    atr = max(float(row.atr), 1e-12)
    top = proposal["lane_position"] == "Top of lane"
    active = df.boundary
    recent = df.tail(2)
    if top:
        reacted = (recent.high >= recent.boundary - recent.atr * .20) & (recent.close < recent.boundary)
        distance = abs(float(row.close - row.boundary)) / atr
    else:
        reacted = (recent.low <= recent.boundary + recent.atr * .20) & (recent.close > recent.boundary)
        distance = abs(float(row.close - row.boundary)) / atr
    projected_change = float(active.iloc[-1] - active.iloc[max(0, len(active) - 80)]) / atr
    direction = "Rising" if projected_change >= 1 else "Falling" if projected_change <= -1 else "Flat"
    reaction_found = bool(reacted.any())
    position = "Top boundary" if top else "Bottom boundary"
    rank_score = float(proposal["fit_score"] + (30 if reaction_found else 0) - min(distance, 10) * 4)
    return {
        **proposal,
        "channel_direction": direction,
        "detected_position": position if distance <= 1.5 or reaction_found else "Middle / away from boundary",
        "reaction_found": reaction_found,
        "distance_atr": distance,
        "rank_score": rank_score,
    }


def propose_neutral_lanes(frame: pd.DataFrame, limit: int = 6, lookback: int = 240) -> list[dict]:
    """Return ranked channels without using a requested trade direction."""
    candidates: list[dict] = []
    for direction in ("rising", "falling", "flat"):
        for position in ("Top of lane", "Bottom of lane"):
            try:
                proposal = propose_lane(frame, position, lookback=lookback, slope_filter=direction)
                candidates.append(_describe_candidate(frame, proposal))
            except ValueError:
                continue
    if not candidates:
        for position in ("Top of lane", "Bottom of lane"):
            try:
                candidates.append(_describe_candidate(frame, propose_lane(frame, position, lookback=lookback)))
            except ValueError:
                continue
    if not candidates:
        raise ValueError("No stable channel candidates were found in the available candles.")
    candidates.sort(key=lambda item: item["rank_score"], reverse=True)
    return candidates[:limit]


def add_channel(frame: pd.DataFrame, proposal: dict) -> pd.DataFrame:
    df = prepare(frame)
    df["boundary"] = project_boundary(
        df.time, proposal["anchor1_time"], proposal["anchor1_price"],
        proposal["anchor2_time"], proposal["anchor2_price"],
    )
    df["opposite_boundary"] = df.boundary + float(proposal["opposite_offset"])
    df["lane_midpoint"] = (df.boundary + df.opposite_boundary) / 2
    return df
