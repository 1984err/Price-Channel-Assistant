from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

import numpy as np
import pandas as pd


MODEL_VERSION = "0.3.0-lanes"


@dataclass
class Evidence:
    group: str
    name: str
    value: str
    points: float
    interpretation: str


def _rsi(series: pd.Series, length: int = 14) -> pd.Series:
    delta = series.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / length, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / length, adjust=False).mean()
    rs = gain / loss.replace(0, np.nan)
    return 100 - (100 / (1 + rs))


def prepare(frame: pd.DataFrame) -> pd.DataFrame:
    df = frame.copy().sort_values("time").reset_index(drop=True)
    df["time"] = pd.to_datetime(df.time, utc=True)
    for n in (20, 50, 200):
        df[f"ema{n}"] = df.close.ewm(span=n, adjust=False).mean()
    previous = df.close.shift(1)
    true_range = pd.concat([
        df.high - df.low, (df.high - previous).abs(), (df.low - previous).abs(),
    ], axis=1).max(axis=1)
    df["atr"] = true_range.ewm(alpha=1 / 14, adjust=False).mean()
    df["rsi"] = _rsi(df.close)
    volume_mean = df.volume.rolling(30).mean()
    volume_std = df.volume.rolling(30).std().replace(0, np.nan)
    df["volume_z"] = (df.volume - volume_mean) / volume_std
    df["return_5"] = df.close.pct_change(5)
    return df


def project_boundary(times: pd.Series, anchor1_time: Any, anchor1_price: float,
                     anchor2_time: Any, anchor2_price: float) -> pd.Series:
    t1 = pd.Timestamp(anchor1_time)
    t2 = pd.Timestamp(anchor2_time)
    if t1.tzinfo is None:
        t1 = t1.tz_localize("UTC")
    else:
        t1 = t1.tz_convert("UTC")
    if t2.tzinfo is None:
        t2 = t2.tz_localize("UTC")
    else:
        t2 = t2.tz_convert("UTC")
    elapsed = (t2 - t1).total_seconds()
    if elapsed == 0:
        raise ValueError("The two lane anchors must have different timestamps.")
    slope_per_second = (float(anchor2_price) - float(anchor1_price)) / elapsed
    utc_times = pd.to_datetime(times, utc=True)
    return float(anchor1_price) + (utc_times - t1).dt.total_seconds() * slope_per_second


def _touch_clusters(touched: pd.Series) -> int:
    active = touched.fillna(False).astype(bool)
    return int((active & ~active.shift(1, fill_value=False)).sum())


def analyze_lane(frame: pd.DataFrame, lane_position: str, anchor1_time: Any, anchor1_price: float,
                 anchor2_time: Any, anchor2_price: float, extras: dict[str, Any],
                 opposite_offset: float | None = None) -> dict[str, Any]:
    df = prepare(frame)
    if len(df) < 55:
        raise ValueError("At least 55 completed candles are required.")
    a1 = pd.to_datetime(anchor1_time, utc=True)
    a2 = pd.to_datetime(anchor2_time, utc=True)
    if a1 >= a2:
        raise ValueError("Anchor 1 must occur before Anchor 2.")
    if a2 >= df.iloc[-1].time:
        raise ValueError("Anchor 2 must predate the latest completed candle so the lane is not defined after the reaction.")
    df["boundary"] = project_boundary(df.time, a1, anchor1_price, a2, anchor2_price)
    if opposite_offset is not None:
        df["opposite_boundary"] = df.boundary + float(opposite_offset)
        df["lane_midpoint"] = (df.boundary + df.opposite_boundary) / 2
    row, previous = df.iloc[-1], df.iloc[-2]
    price, atr, boundary = float(row.close), float(row.atr), float(row.boundary)
    top = lane_position == "Top of lane"
    inward_sign = -1 if top else 1
    distance_atr = (price - boundary) / atr if atr else 0.0
    inside_distance_atr = (boundary - price) / atr if top else (price - boundary) / atr

    # A valid event is a boundary contact followed by a close back inside the lane.
    tolerance = df.atr * .20
    touched = (df.high >= df.boundary - tolerance) if top else (df.low <= df.boundary + tolerance)
    closed_inside = (df.close < df.boundary) if top else (df.close > df.boundary)
    reacted = touched & closed_inside
    reaction_candidates = df.tail(2).index[reacted.tail(2)]
    reaction_index = int(reaction_candidates[-1]) if len(reaction_candidates) else None
    reaction_recent = reaction_index is not None
    still_inside = bool(closed_inside.iloc[-1])
    penetration_atr = ((float(df.loc[reaction_index].high) - float(df.loc[reaction_index].boundary)) / float(df.loc[reaction_index].atr)
                       if reaction_index is not None and top else
                       (float(df.loc[reaction_index].boundary) - float(df.loc[reaction_index].low)) / float(df.loc[reaction_index].atr)
                       if reaction_index is not None else np.nan)

    evidence: list[Evidence] = []
    reaction_points = 28 if reaction_recent and still_inside else -30
    evidence.append(Evidence(
        "Lane", "Observed boundary reaction",
        f"inside by {inside_distance_atr:.2f} ATR" if reaction_recent else "not confirmed",
        reaction_points,
        "Price contacted the moving boundary and closed back inside the lane." if reaction_recent else
        "No recent touch-and-close-back-inside event exists.",
    ))

    follow_through = (price < float(previous.low)) if top else (price > float(previous.high))
    follow_points = 14 if follow_through else -3
    evidence.append(Evidence(
        "Lane", "Move back into lane", "confirmed" if follow_through else "not yet",
        follow_points,
        "Price continued away from the boundary and farther into the lane." if follow_through else
        "Price reacted at the boundary but has not continued farther into the lane.",
    ))

    recent = df[df.time >= a1].tail(80)
    touch_count = _touch_clusters(touched.loc[recent.index])
    test_points = 5 if touch_count <= 2 else -min(10, (touch_count - 2) * 3)
    evidence.append(Evidence(
        "Lane", "Independent boundary tests", str(touch_count), test_points,
        "A relatively fresh boundary is less structurally worn." if test_points > 0 else
        "Repeated tests can weaken the boundary and increase breakthrough risk.",
    ))

    outward_trend = (top and price > row.ema20 > row.ema50) or (not top and price < row.ema20 < row.ema50)
    inward_trend = (top and price < row.ema20 < row.ema50) or (not top and price > row.ema20 > row.ema50)
    trend_points = -14 if outward_trend else 9 if inward_trend else 0
    evidence.append(Evidence(
        "Pressure", "Trend stack", f"EMA20 {row.ema20:,.2f} / EMA50 {row.ema50:,.2f}", trend_points,
        "The prevailing trend is pressing through the boundary." if outward_trend else
        "Trend structure supports movement back into the lane." if inward_trend else "Trend structure is mixed.",
    ))

    if top:
        momentum_points = 7 if row.rsi >= 72 else -7 if 55 <= row.rsi < 72 else 2 if row.rsi < 50 else 0
    else:
        momentum_points = 7 if row.rsi <= 28 else -7 if 28 < row.rsi <= 45 else 2 if row.rsi > 50 else 0
    evidence.append(Evidence(
        "Pressure", "RSI exhaustion", f"{row.rsi:.1f}", momentum_points,
        "Momentum is stretched at the lane boundary." if momentum_points > 2 else
        "Momentum may still push price through the boundary." if momentum_points < 0 else "Momentum is not decisive.",
    ))

    reaction_volume = float(df.loc[reaction_index].volume_z) if reaction_index is not None else float(row.volume_z)
    volume_points = 9 if reaction_recent and reaction_volume >= 1 else 3 if reaction_recent and reaction_volume >= 0 else -4
    evidence.append(Evidence(
        "Participation", "Reaction volume", f"z-score {reaction_volume:.2f}", volume_points,
        "The move back inside attracted above-normal participation." if volume_points >= 9 else
        "The reaction has ordinary or weak participation.",
    ))

    if "funding_rate" in extras:
        rate = float(extras["funding_rate"])
        points = 7 if (top and rate > .0005) or (not top and rate < -.0005) else 0
        evidence.append(Evidence("Positioning", "Perpetual funding", f"{rate * 100:.4f}%", points,
                                 "Crowded positioning supports a contrarian move back into the lane." if points else "Funding is not extreme."))
    if "open_interest_change_pct" in extras:
        oi_change = float(extras["open_interest_change_pct"])
        outward_return = float(row.return_5) > 0 if top else float(row.return_5) < 0
        points = -7 if oi_change >= 2 and outward_return else 3 if oi_change <= -2 else 0
        evidence.append(Evidence("Positioning", "Open-interest change", f"{oi_change:+.2f}%", points,
                                 "New positioning is reinforcing pressure through the boundary." if points < 0 else
                                 "Positioning is not confirming a forceful breakthrough."))
    if "taker_buy_sell_ratio" in extras:
        ratio = float(extras["taker_buy_sell_ratio"])
        outward_flow = ratio >= 1.10 if top else ratio <= .90
        inward_flow = ratio <= .90 if top else ratio >= 1.10
        points = -8 if outward_flow else 8 if inward_flow else 0
        evidence.append(Evidence("Order flow", "Recent market-order flow", f"buy/sell {ratio:.2f}", points,
                                 "Recent market orders are still pushing through the lane boundary." if points < 0 else
                                 "Recent market orders support a move back into the lane." if points > 0 else "Recent buying and selling are balanced."))
    if "recent_taker_buy_sell_ratio" in extras:
        ratio = float(extras["recent_taker_buy_sell_ratio"])
        outward_flow = ratio >= 1.10 if top else ratio <= .90
        inward_flow = ratio <= .90 if top else ratio >= 1.10
        points = -8 if outward_flow else 8 if inward_flow else 0
        evidence.append(Evidence("Hyperliquid", "Recent market-order flow", f"buy/sell {ratio:.2f}", points,
                                 "Recent market orders are pushing through the boundary." if points < 0 else
                                 "Recent market orders support a move back into the lane." if points > 0 else "Recent buying and selling are balanced."))
    if "book_imbalance" in extras:
        imbalance = float(extras["book_imbalance"])
        outward_book = imbalance >= .15 if top else imbalance <= -.15
        inward_book = imbalance <= -.15 if top else imbalance >= .15
        points = -6 if outward_book else 6 if inward_book else 0
        evidence.append(Evidence("Hyperliquid", "Top-10 book imbalance", f"{imbalance:+.2f}", points,
                                 "Visible resting liquidity leans through the boundary." if points < 0 else
                                 "Visible liquidity leans back into the lane." if points > 0 else "The visible book is balanced."))
    if "oracle_basis_bps" in extras:
        basis = float(extras["oracle_basis_bps"])
        outward_premium = basis >= 3 if top else basis <= -3
        points = -5 if outward_premium else 0
        evidence.append(Evidence("Hyperliquid", "Market price versus oracle", f"{basis:+.2f} bps", points,
                                 "The Hyperliquid price is leaning beyond the boundary relative to its reference price." if points < 0 else "Market and reference prices are closely aligned."))
    if "spread_bps" in extras:
        spread = float(extras["spread_bps"])
        points = -5 if spread >= 8 else 0
        evidence.append(Evidence("Liquidity", "Visible spread", f"{spread:.2f} bps", points,
                                 "Thin liquidity makes the reaction less reliable." if points < 0 else "Visible spread is acceptable."))
    if "underlying_session" in extras:
        evidence.append(Evidence("Session", "Underlying market", str(extras["underlying_session"]), 0,
                                 "Session is recorded for separate validation; it does not receive an assumed directional weight."))
    if "fear_greed" in extras:
        sentiment = int(extras["fear_greed"])
        points = 4 if (top and sentiment >= 80) or (not top and sentiment <= 20) else 0
        evidence.append(Evidence("Sentiment", "Crypto Fear & Greed", str(sentiment), points,
                                 "Broad sentiment is extreme in the contrarian direction." if points else "Broad sentiment is not extreme."))

    raw = float(sum(item.points for item in evidence))
    readiness = int(round(np.clip(50 + raw / 2, 0, 100)))
    eligible = bool(reaction_recent and still_inside and abs(distance_atr) <= 1.25)
    if not eligible:
        verdict = "WAIT FOR REACTION"
    elif readiness >= 62:
        verdict = "REJECTION READY" if top else "BOUNCE READY"
    elif readiness <= 38:
        verdict = "BREAKOUT PRESSURE" if top else "BREAKDOWN PRESSURE"
    else:
        verdict = "STAND ASIDE"

    risk = max(atr, price * .002)
    if verdict in {"REJECTION READY", "BOUNCE READY"}:
        trigger = min(price, float(previous.low)) if top else max(price, float(previous.high))
        invalidation = boundary + .40 * risk if top else boundary - .40 * risk
        targets = [price + inward_sign * risk, price + inward_sign * 2 * risk]
    else:
        trigger, invalidation, targets = None, None, []

    coverage = min(100, 60 + 5 * len(extras) + (10 if len(df) >= 200 else 0))
    lane_targets = []
    if opposite_offset is not None:
        lane_targets = [float(df.iloc[-1].lane_midpoint), float(df.iloc[-1].opposite_boundary)]
    return {
        "verdict": verdict, "score": readiness, "confidence": coverage, "price": price,
        "line_price": boundary, "distance_atr": distance_atr, "atr": atr, "trigger": trigger,
        "invalidation": invalidation, "targets": targets, "evidence": [asdict(x) for x in evidence],
        "data": df, "eligible": eligible, "regime": (
            ("uptrend" if price > row.ema20 > row.ema50 else "downtrend" if price < row.ema20 < row.ema50 else "range")
            + " / " + ("high vol" if atr / price >= float((df.atr / df.close).tail(100).quantile(.70)) else "normal vol")
        ),
        "lane_position": lane_position, "reaction_index": reaction_index,
        "opposite_offset": opposite_offset, "lane_targets": lane_targets,
        "penetration_atr": None if np.isnan(penetration_atr) else float(penetration_atr),
        "anchor1_time": pd.Timestamp(anchor1_time).isoformat(), "anchor1_price": float(anchor1_price),
        "anchor2_time": pd.Timestamp(anchor2_time).isoformat(), "anchor2_price": float(anchor2_price),
        "model_version": MODEL_VERSION,
    }


def analyze(frame: pd.DataFrame, line_price: float, line_role: str, extras: dict[str, Any]) -> dict[str, Any]:
    """Compatibility wrapper for static-line callers; the dashboard uses analyze_lane."""
    times = pd.to_datetime(frame.time, utc=True)
    lane_position = "Bottom of lane" if line_role == "Support / long reaction" else "Top of lane"
    return analyze_lane(frame, lane_position, times.iloc[0], line_price, times.iloc[-2], line_price, extras)
