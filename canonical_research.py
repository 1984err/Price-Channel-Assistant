from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any

import numpy as np
import pandas as pd

from analysis_engine import prepare
from journal import _connect, init_db


TARGET_RETURN = 0.02
STOP_RETURN = 0.01
LEVERAGE = 10.0
COOLDOWN_HOURS = {"15m": 4, "4h": 24, "1d": 72}
MAX_HOURS = {"15m": 24, "4h": 24 * 7, "1d": 24 * 30}


def _number(value: Any) -> float | None:
    try:
        result = float(value)
        return result if np.isfinite(result) else None
    except (TypeError, ValueError):
        return None


def _return(frame: pd.DataFrame, bars: int) -> float | None:
    if len(frame) <= bars:
        return None
    latest, prior = float(frame.iloc[-1].close), float(frame.iloc[-1 - bars].close)
    return (latest / prior - 1.0) * 100 if prior else None


def build_regime(frames: dict[str, pd.DataFrame], extras: dict[str, Any], zone: dict[str, Any]) -> dict[str, Any]:
    """Freeze only information available when the boundary event is detected."""
    fast = prepare(frames["15m"])
    four_hour = prepare(frames["4h"])
    daily = prepare(frames["1d"])
    last = fast.iloc[-1]
    recent_atr_pct = (fast.atr / fast.close.replace(0, np.nan) * 100).tail(120)
    atr_rank = float(recent_atr_pct.rank(pct=True).iloc[-1]) if len(recent_atr_pct.dropna()) else None
    recent_hour = _return(fast, 4)
    prior_hour = None
    if len(fast) > 8:
        current = float(fast.iloc[-5].close)
        prior = float(fast.iloc[-9].close)
        prior_hour = (current / prior - 1) * 100 if prior else None
    channel = zone.get("Channel") or {}
    asset_4h = _return(fast, 16)
    asset_24h = _return(fast, 96)
    benchmark_4h = _number(extras.get("benchmark_return_4h_pct"))
    benchmark_24h = _number(extras.get("benchmark_return_24h_pct"))
    return {
        "asset_return_1h_pct": recent_hour,
        "asset_return_4h_pct": asset_4h,
        "asset_return_24h_pct": asset_24h,
        "asset_return_5d_pct": _return(daily, 5),
        "momentum_acceleration_pct": None if recent_hour is None or prior_hour is None else recent_hour - prior_hour,
        "atr_pct": _number(float(last.atr) / max(float(last.close), 1e-12) * 100),
        "atr_percentile": atr_rank,
        "volume_z": _number(last.volume_z),
        "extension_ema20_atr": _number((float(last.close) - float(last.ema20)) / max(float(last.atr), 1e-12)),
        "above_4h_ema20": bool(float(four_hour.iloc[-1].close) >= float(four_hour.iloc[-1].ema20)),
        "above_1d_ema20": bool(float(daily.iloc[-1].close) >= float(daily.iloc[-1].ema20)),
        "channel_fit": _number(channel.get("fit_score")),
        "channel_touches": _number(channel.get("touches")),
        "channel_direction": channel.get("channel_direction") or str(zone.get("Directions", "")),
        "distance_atr": _number(zone.get("Distance (ATR)", 0)),
        "funding_rate": _number(extras.get("funding_rate")),
        "open_interest": _number(extras.get("open_interest")),
        "open_interest_change_pct": _number(extras.get("open_interest_change_pct")),
        "taker_buy_sell_ratio": _number(extras.get("recent_taker_buy_sell_ratio")),
        "book_imbalance": _number(extras.get("book_imbalance")),
        "spread_bps": _number(extras.get("spread_bps")),
        "oracle_basis_bps": _number(extras.get("oracle_basis_bps")),
        "day_notional_volume": _number(extras.get("day_notional_volume")),
        "liquidity_group": extras.get("liquidity_group"),
        "benchmark": extras.get("benchmark"),
        "benchmark_return_4h_pct": benchmark_4h,
        "benchmark_return_24h_pct": benchmark_24h,
        "relative_strength_4h_pct": None if asset_4h is None or benchmark_4h is None else asset_4h - benchmark_4h,
        "relative_strength_24h_pct": None if asset_24h is None or benchmark_24h is None else asset_24h - benchmark_24h,
        "binance_spot_taker_buy_share": _number(extras.get("binance_spot_taker_buy_share")),
        "binance_spot_spread_bps": _number(extras.get("binance_spot_spread_bps")),
        "binance_perp_basis_bps": _number(extras.get("binance_perp_basis_bps")),
        "binance_funding_rate": _number(extras.get("binance_funding_rate")),
        "binance_open_interest": _number(extras.get("binance_open_interest")),
    }


def ensure_trade(event_id: int, price: float, frames: dict[str, pd.DataFrame],
                 extras: dict[str, Any], zone: dict[str, Any]) -> bool:
    init_db()
    now = datetime.now(timezone.utc)
    timeframe = str(zone["Timeframes"]).split(",")[0].strip()
    boundary = str(zone["Side"])
    direction = "LONG" if boundary == "Lower" else "SHORT"
    entry = float(price)
    target = entry * (1 + TARGET_RETURN if direction == "LONG" else 1 - TARGET_RETURN)
    stop = entry * (1 - STOP_RETURN if direction == "LONG" else 1 + STOP_RETURN)
    evaluation_start = pd.Timestamp(now).ceil("15min").isoformat()
    episode_hours = COOLDOWN_HOURS.get(timeframe, 24)
    bucket = int(now.timestamp() // (episode_hours * 3600))
    market_episode = f"{extras.get('asset_class') or 'unknown'}|{timeframe}|{direction}|{bucket}"
    regime = build_regime(frames, extras, zone)
    with _connect() as conn:
        event = conn.execute("SELECT ticker,asset_class,source FROM passive_events WHERE id=?", (event_id,)).fetchone()
        if not event:
            return False
        cutoff = (now - pd.Timedelta(hours=episode_hours)).isoformat()
        overlap = conn.execute(
            """SELECT id FROM canonical_boundary_trades
               WHERE ticker=? AND timeframe=? AND direction=? AND signal_time>=?
               ORDER BY signal_time DESC LIMIT 1""",
            (event["ticker"], timeframe, direction, cutoff),
        ).fetchone()
        cursor = conn.execute(
            """INSERT OR IGNORE INTO canonical_boundary_trades
               (passive_event_id,ticker,asset_class,timeframe,boundary,direction,signal_time,
                evaluation_start,entry_price,target_price,stop_price,independent,exclusion_reason,
                market_episode,regime_json,source)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (event_id, event["ticker"], event["asset_class"], timeframe, boundary, direction,
             now.isoformat(), evaluation_start, entry, target, stop, 0 if overlap else 1,
             "same market and setup still inside its cooldown" if overlap else None,
             market_episode, json.dumps(regime), event["source"]),
        )
        return bool(cursor.rowcount)


def update_trades(ticker: str, candles: pd.DataFrame) -> int:
    init_db()
    frame = candles.copy().sort_values("time").reset_index(drop=True)
    frame["time"] = pd.to_datetime(frame.time, utc=True)
    completed = 0
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM canonical_boundary_trades WHERE ticker=? AND status='open'",
            (ticker.upper(),),
        ).fetchall()
        for trade in rows:
            future = frame[frame.time >= pd.Timestamp(trade["evaluation_start"])]
            result = resolved_at = None
            ambiguous = 0
            for candle in future.itertuples():
                if trade["direction"] == "LONG":
                    target_hit = float(candle.high) >= float(trade["target_price"])
                    stop_hit = float(candle.low) <= float(trade["stop_price"])
                else:
                    target_hit = float(candle.low) <= float(trade["target_price"])
                    stop_hit = float(candle.high) >= float(trade["stop_price"])
                if target_hit and stop_hit:
                    result, ambiguous = "Ambiguous", 1
                elif target_hit:
                    result = "Win"
                elif stop_hit:
                    result = "Loss"
                if result:
                    resolved_at = pd.Timestamp(candle.time).isoformat()
                    break
            elapsed = pd.Timestamp(frame.iloc[-1].time) - pd.Timestamp(trade["signal_time"])
            if result is None and elapsed >= pd.Timedelta(hours=MAX_HOURS.get(trade["timeframe"], 72)):
                result, resolved_at = "Expired", pd.Timestamp(frame.iloc[-1].time).isoformat()
            if result:
                gross_r = 2.0 if result == "Win" else -1.0 if result == "Loss" else None
                roi = 20.0 if result == "Win" else -10.0 if result == "Loss" else None
                conn.execute(
                    """UPDATE canonical_boundary_trades SET status='complete',result=?,resolved_at=?,
                       gross_r=?,gross_roi_pct=?,ambiguous=? WHERE id=?""",
                    (result, resolved_at, gross_r, roi, ambiguous, trade["id"]),
                )
                completed += 1
    return completed


def import_existing_events(ticker: str, candles: pd.DataFrame) -> int:
    """Recover exact fixed-percentage outcomes when stored candles cover the entire post-signal path."""
    init_db()
    frame = candles.copy().sort_values("time").reset_index(drop=True)
    frame["time"] = pd.to_datetime(frame.time, utc=True)
    if frame.empty:
        return 0
    earliest = frame.iloc[0].time
    inserted = 0
    with _connect() as conn:
        rows = conn.execute(
            """SELECT e.*,o.captured_at,o.price,o.context_json
               FROM passive_events e JOIN passive_event_observations o ON o.event_id=e.id
               WHERE e.ticker=? AND o.captured_at=(SELECT MIN(x.captured_at)
                 FROM passive_event_observations x WHERE x.event_id=e.id)
                 AND NOT EXISTS (SELECT 1 FROM canonical_boundary_trades c WHERE c.passive_event_id=e.id)
               ORDER BY e.started_at""",
            (ticker.upper(),),
        ).fetchall()
        previous: dict[tuple[str, str], pd.Timestamp] = {}
        for event in rows:
            signal = pd.Timestamp(event["captured_at"])
            evaluation_start = signal.ceil("15min")
            if evaluation_start < earliest:
                continue
            timeframe = str(event["timeframes"]).split(",")[0].strip()
            direction = "LONG" if event["zone_side"] == "Lower" else "SHORT"
            entry = float(event["price"])
            target = entry * (1 + TARGET_RETURN if direction == "LONG" else 1 - TARGET_RETURN)
            stop = entry * (1 - STOP_RETURN if direction == "LONG" else 1 + STOP_RETURN)
            key = (timeframe, direction)
            cooldown = pd.Timedelta(hours=COOLDOWN_HOURS.get(timeframe, 24))
            independent = key not in previous or signal - previous[key] >= cooldown
            previous[key] = signal
            bucket = int(signal.timestamp() // (COOLDOWN_HOURS.get(timeframe, 24) * 3600))
            try:
                context = json.loads(event["context_json"] or "{}")
            except (json.JSONDecodeError, TypeError):
                context = {}
            regime = {key: context.get(key) for key in (
                "funding_rate", "open_interest", "open_interest_change_pct", "book_imbalance",
                "spread_bps", "oracle_basis_bps", "recent_taker_buy_sell_ratio",
                "day_notional_volume", "liquidity_group",
            )}
            cursor = conn.execute(
                """INSERT OR IGNORE INTO canonical_boundary_trades
                   (passive_event_id,ticker,asset_class,timeframe,boundary,direction,signal_time,
                    evaluation_start,entry_price,target_price,stop_price,independent,exclusion_reason,
                    market_episode,regime_json,source) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (event["id"], event["ticker"], event["asset_class"], timeframe, event["zone_side"],
                 direction, signal.isoformat(), evaluation_start.isoformat(), entry, target, stop,
                 int(independent), None if independent else "same market and setup inside cooldown",
                 f"{event['asset_class'] or 'unknown'}|{timeframe}|{direction}|{bucket}",
                 json.dumps(regime), "reconstructed-live"),
            )
            inserted += int(bool(cursor.rowcount))
    if inserted:
        update_trades(ticker, frame)
    return inserted


def trades_frame(independent_only: bool = False) -> pd.DataFrame:
    init_db()
    where = "WHERE independent=1" if independent_only else ""
    with _connect() as conn:
        frame = pd.read_sql_query(
            f"SELECT * FROM canonical_boundary_trades {where} ORDER BY signal_time DESC", conn,
        )
    if not frame.empty:
        regime = frame.regime_json.map(lambda value: json.loads(value or "{}"))
        expanded = pd.json_normalize(regime)
        frame = pd.concat([frame.drop(columns=["regime_json"]), expanded], axis=1)
    return frame
