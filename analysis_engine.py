from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

import numpy as np
import pandas as pd


MODEL_VERSION = "0.4.0-boundary-events"
CONTACT_ATR = 0.25
MAX_SWEEP_ATR = 0.50
CONFIRM_INWARD_ATR = 0.25
OBSERVATION_CANDLES = 3


@dataclass
class Evidence:
    group: str
    name: str
    value: str
    points: float
    interpretation: str


def prepare(frame: pd.DataFrame) -> pd.DataFrame:
    df = frame.copy().sort_values("time").reset_index(drop=True)
    df["time"] = pd.to_datetime(df.time, utc=True)
    for n in (20, 50):
        df[f"ema{n}"] = df.close.ewm(span=n, adjust=False).mean()
    previous = df.close.shift(1)
    true_range = pd.concat([
        df.high - df.low, (df.high - previous).abs(), (df.low - previous).abs(),
    ], axis=1).max(axis=1)
    df["atr"] = true_range.ewm(alpha=1 / 14, adjust=False).mean()
    volume_mean = df.volume.rolling(30).mean()
    volume_std = df.volume.rolling(30).std().replace(0, np.nan)
    df["volume_z"] = ((df.volume - volume_mean) / volume_std).fillna(0.0)
    return df


def project_boundary(times: pd.Series, anchor1_time: Any, anchor1_price: float,
                     anchor2_time: Any, anchor2_price: float) -> pd.Series:
    t1, t2 = pd.Timestamp(anchor1_time), pd.Timestamp(anchor2_time)
    t1 = t1.tz_localize("UTC") if t1.tzinfo is None else t1.tz_convert("UTC")
    t2 = t2.tz_localize("UTC") if t2.tzinfo is None else t2.tz_convert("UTC")
    elapsed = (t2 - t1).total_seconds()
    if elapsed == 0:
        raise ValueError("The two lane anchors must have different timestamps.")
    slope_per_second = (float(anchor2_price) - float(anchor1_price)) / elapsed
    utc_times = pd.to_datetime(times, utc=True)
    return float(anchor1_price) + (utc_times - t1).dt.total_seconds() * slope_per_second


def _touch_clusters(touched: pd.Series) -> int:
    active = touched.fillna(False).astype(bool)
    return int((active & ~active.shift(1, fill_value=False)).sum())


def _latest_event_start(touched: pd.Series) -> int | None:
    starts = touched & ~touched.shift(1, fill_value=False)
    candidates = starts[starts].index
    if not len(candidates):
        return None
    index = int(candidates[-1])
    latest_touch = int(touched[touched].index[-1])
    return index if len(touched) - 1 - latest_touch <= OBSERVATION_CANDLES else None


def analyze_lane(frame: pd.DataFrame, lane_position: str, anchor1_time: Any, anchor1_price: float,
                 anchor2_time: Any, anchor2_price: float, extras: dict[str, Any],
                 opposite_offset: float | None = None) -> dict[str, Any]:
    df = prepare(frame)
    if len(df) < 55:
        raise ValueError("At least 55 completed candles are required.")
    a1, a2 = pd.to_datetime(anchor1_time, utc=True), pd.to_datetime(anchor2_time, utc=True)
    if a1 >= a2:
        raise ValueError("Anchor 1 must occur before Anchor 2.")
    if a2 >= df.iloc[-1].time:
        raise ValueError("Anchor 2 must predate the latest completed candle.")

    df["boundary"] = project_boundary(df.time, a1, anchor1_price, a2, anchor2_price)
    if opposite_offset is not None:
        df["opposite_boundary"] = df.boundary + float(opposite_offset)
        df["lane_midpoint"] = (df.boundary + df.opposite_boundary) / 2

    top = lane_position == "Top of lane"
    inward_sign = -1 if top else 1
    atr_safe = df.atr.replace(0, np.nan)
    df["outside_close_atr"] = ((df.close - df.boundary) / atr_safe) * (1 if top else -1)
    df["outside_extreme_atr"] = ((df.high - df.boundary) / atr_safe) if top else ((df.boundary - df.low) / atr_safe)
    df["inward_close_atr"] = -df.outside_close_atr
    df["contact"] = df.outside_extreme_atr >= -CONTACT_ATR

    event_index = _latest_event_start(df.contact)
    event = df.iloc[0:0] if event_index is None else df.loc[event_index:len(df) - 1]
    candles_after = 0 if event_index is None else min(OBSERVATION_CANDLES, len(df) - 1 - event_index)

    consecutive_outside = False
    if len(event) >= 2:
        outside = event.outside_close_atr > 0
        consecutive_outside = bool((outside & outside.shift(1, fill_value=False)).any())
    strong_outside_close = bool(len(event) and event.outside_close_atr.max() > MAX_SWEEP_ATR)
    accepted = consecutive_outside or strong_outside_close
    closed_inside = bool(len(event) and event.outside_close_atr.iloc[-1] <= 0)
    max_inward = float(event.inward_close_atr.max()) if len(event) else 0.0
    max_penetration = float(max(0.0, event.outside_extreme_atr.max())) if len(event) else 0.0
    sweep = bool(len(event) and 0 < max_penetration <= MAX_SWEEP_ATR and not accepted)
    confirmed = bool(len(event) and closed_inside and max_inward >= CONFIRM_INWARD_ATR and not accepted)
    developing = bool(len(event) and closed_inside and not confirmed and not accepted)

    if event_index is None:
        verdict = "NO BOUNDARY EVENT"
    elif accepted:
        verdict = "BREAKOUT ACCEPTED" if top else "BREAKDOWN ACCEPTED"
    elif confirmed:
        verdict = "UPPER REJECTION CONFIRMED" if top else "LOWER BOUNCE CONFIRMED"
    elif developing:
        verdict = "UPPER REJECTION DEVELOPING" if top else "LOWER BOUNCE DEVELOPING"
    else:
        verdict = "CONTACT UNRESOLVED"

    evidence: list[Evidence] = []
    if event_index is None:
        evidence.append(Evidence("Boundary event", "Recent contact", "none", 0,
                                 f"Price has not contacted this boundary within the last {OBSERVATION_CANDLES} completed candles."))
    else:
        event_time = pd.Timestamp(df.loc[event_index, "time"]).strftime("%Y-%m-%d %H:%M UTC")
        evidence.append(Evidence("Boundary event", "Contact", event_time, 10,
                                 f"Price reached within {CONTACT_ATR:.2f} ATR of the moving boundary."))
        evidence.append(Evidence("At the boundary", "Maximum penetration", f"{max_penetration:.2f} ATR", 10 if sweep else 0,
                                 "Price swept beyond the boundary without establishing acceptance." if sweep else
                                 "The event did not produce a qualifying sweep."))
        evidence.append(Evidence("After contact", "Latest completed close", "inside" if closed_inside else "outside",
                                 20 if closed_inside else -20,
                                 "The latest completed candle is back inside the channel." if closed_inside else
                                 "The latest completed candle remains outside the channel."))
        evidence.append(Evidence("After contact", "Deepest return inside", f"{max_inward:.2f} ATR",
                                 min(30, max(0, max_inward / CONFIRM_INWARD_ATR * 20)),
                                 "Price moved far enough inside to confirm the reaction." if max_inward >= CONFIRM_INWARD_ATR else
                                 "Price has not moved far enough inside to confirm the reaction."))
        evidence.append(Evidence("After contact", "Outside closes", "two consecutive" if consecutive_outside else
                                 "one strong close" if strong_outside_close else "not accepted",
                                 -35 if accepted else 10,
                                 "Price is being accepted outside the channel." if accepted else
                                 "Completed candles have not established acceptance outside the channel."))

    # A live pressure reading is relevant only when it is tied to a current boundary event.
    pressure_failure = False
    flow_ratio = extras.get("recent_taker_buy_sell_ratio", extras.get("taker_buy_sell_ratio"))
    if event_index is not None and flow_ratio is not None:
        ratio = float(flow_ratio)
        outward_pressure = ratio >= 1.10 if top else ratio <= 0.90
        inward_pressure = ratio <= 0.90 if top else ratio >= 1.10
        pressure_failure = bool(outward_pressure and closed_inside and not accepted)
        meaning = ("Outward market orders are failing to establish price outside the boundary." if pressure_failure else
                   "Market orders are moving back into the channel." if inward_pressure else
                   "Current market-order pressure does not show a clear boundary anomaly.")
        evidence.append(Evidence("At the boundary", "Pressure versus price", f"buy/sell {ratio:.2f}",
                                 15 if pressure_failure else 5 if inward_pressure else 0, meaning))

    reaction_volume_z = float(event.volume_z.max()) if len(event) else 0.0
    if event_index is not None:
        evidence.append(Evidence("At the boundary", "Event volume", f"z-score {reaction_volume_z:.2f}",
                                 5 if reaction_volume_z >= 1 else 0,
                                 "Boundary activity was unusually high." if reaction_volume_z >= 1 else
                                 "Boundary activity was not unusually high."))

    score = 0
    if event_index is not None:
        score = 25 + (20 if closed_inside else 0) + min(30, int(max(0, max_inward) / CONFIRM_INWARD_ATR * 20))
        score += 10 if sweep else 0
        score += 15 if pressure_failure else 0
        score -= 45 if accepted else 0
    score = int(np.clip(score, 0, 100))

    row = df.iloc[-1]
    price, atr, boundary = float(row.close), float(row.atr), float(row.boundary)
    distance_atr = float(row.outside_close_atr) * (1 if top else -1)
    eligible = confirmed
    risk = max(atr, price * .002)
    if confirmed:
        trigger = price
        invalidation = boundary + .40 * risk if top else boundary - .40 * risk
        targets = [price + inward_sign * risk, price + inward_sign * 2 * risk]
    else:
        trigger, invalidation, targets = None, None, []

    lane_targets = []
    if opposite_offset is not None:
        lane_targets = [float(row.lane_midpoint), float(row.opposite_boundary)]
    recent_since_anchor = df[df.time >= a1].tail(80)
    return {
        "verdict": verdict, "score": score, "confidence": min(100, 55 + candles_after * 10),
        "price": price, "line_price": boundary, "distance_atr": distance_atr, "atr": atr,
        "trigger": trigger, "invalidation": invalidation, "targets": targets,
        "evidence": [asdict(item) for item in evidence], "data": df, "eligible": eligible,
        "regime": "boundary event", "lane_position": lane_position, "reaction_index": event_index,
        "event_time": None if event_index is None else pd.Timestamp(df.loc[event_index, "time"]).isoformat(),
        "event_price": None if event_index is None else float(df.loc[event_index, "close"]),
        "event_boundary_price": None if event_index is None else float(df.loc[event_index, "boundary"]),
        "event_atr": None if event_index is None else float(df.loc[event_index, "atr"]),
        "event_candles_observed": candles_after, "event_state": verdict,
        "closed_inside": closed_inside, "sweep": sweep, "accepted_outside": accepted,
        "max_inward_atr": max_inward, "pressure_failure": pressure_failure,
        "touch_count": _touch_clusters(recent_since_anchor.contact),
        "opposite_offset": opposite_offset, "lane_targets": lane_targets,
        "penetration_atr": max_penetration if event_index is not None else None,
        "anchor1_time": pd.Timestamp(anchor1_time).isoformat(), "anchor1_price": float(anchor1_price),
        "anchor2_time": pd.Timestamp(anchor2_time).isoformat(), "anchor2_price": float(anchor2_price),
        "model_version": MODEL_VERSION,
    }


def analyze(frame: pd.DataFrame, line_price: float, line_role: str, extras: dict[str, Any]) -> dict[str, Any]:
    """Compatibility wrapper for static-line callers; the dashboard uses analyze_lane."""
    times = pd.to_datetime(frame.time, utc=True)
    lane_position = "Bottom of lane" if line_role == "Support / long reaction" else "Top of lane"
    return analyze_lane(frame, lane_position, times.iloc[0], line_price, times.iloc[-2], line_price, extras)
