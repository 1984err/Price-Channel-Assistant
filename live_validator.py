from __future__ import annotations

import hashlib
import json
import math

import pandas as pd

import journal
from experiment_runner import _event_rows
from quant_workflow import (append_live_outcome, live_validation_frame, load_specification,
                            record_live_signal, specifications_frame)
from research_templates import add_research_features
from study_modules import get_study_module
from study_notifications import deliver_pending_study_alerts


_CANDLE_CACHE: dict[tuple[str, str], pd.DataFrame] = {}


def _eligible_specs(symbol: str, timeframe: str) -> list[tuple[int, object]]:
    frame = specifications_frame()
    frame = frame[frame.current_state.eq("Live validation")]
    rows = []
    for row in frame.itertuples():
        spec = load_specification(int(row.id))
        if spec.timeframe != timeframe:
            continue
        if spec.markets != ("ALL_ELIGIBLE",) and symbol not in spec.markets:
            continue
        module = get_study_module(spec.engine)
        if module is None or module.execution_mode != "historical":
            continue
        rows.append((int(row.id), spec))
    return rows


def active_live_targets(default_markets: list[str]) -> set[tuple[str, str]]:
    targets: set[tuple[str, str]] = set()
    frame = specifications_frame()
    frame = frame[frame.current_state.eq("Live validation")]
    for row in frame.itertuples():
        spec = load_specification(int(row.id))
        module = get_study_module(spec.engine)
        if module is None or module.execution_mode != "historical":
            continue
        markets = default_markets if spec.markets == ("ALL_ELIGIBLE",) else list(spec.markets)
        targets.update((market, spec.timeframe) for market in markets)
        if spec.engine == "relative_strength":
            targets.add((str(spec.event.get("benchmark") or "BTC"), spec.timeframe))
    return targets


def record_automatic_study_signals(symbol: str, timeframe: str, candles: pd.DataFrame) -> int:
    if candles.empty:
        return 0
    created = 0
    raw = candles.reset_index(drop=True).copy()
    _CANDLE_CACHE[(symbol, timeframe)] = raw.tail(600).copy()
    for specification_id, spec in _eligible_specs(symbol, timeframe):
        featured = add_research_features(raw)
        if spec.engine == "relative_strength":
            benchmark_symbol = str(spec.event.get("benchmark") or "BTC")
            benchmark_raw = _CANDLE_CACHE.get((benchmark_symbol, timeframe))
            if benchmark_raw is None:
                continue
            lookback = int(spec.event.get("lookback_bars") or 5)
            benchmark = benchmark_raw[["time", "close"]].copy()
            benchmark["time"] = pd.to_datetime(benchmark.time, utc=True)
            benchmark["benchmark_return"] = pd.to_numeric(benchmark.close, errors="coerce").pct_change(lookback)
            featured["time"] = pd.to_datetime(featured.time, utc=True)
            featured = featured.merge(benchmark[["time", "benchmark_return"]], on="time", how="left")
            featured["asset_return"] = featured.close.pct_change(lookback)
            featured["relative_return"] = featured.asset_return - featured.benchmark_return
        events = _event_rows(featured, spec)
        if events.empty or int(events.iloc[-1].entry_index) != len(featured) - 1:
            continue
        event = events.iloc[-1]
        direction = int(event.trade_direction)
        entry, atr = float(event.close), float(event.atr)
        stop = entry - direction * float(spec.outcome.get("stop_atr") or 1) * atr
        target = entry + direction * float(spec.outcome.get("target_atr") or 1) * atr
        width = pd.Timedelta({"15m": "15min", "1h": "1h", "4h": "4h", "8h": "8h", "1d": "1d"}[timeframe])
        signal_at = pd.to_datetime(event.event_at, utc=True) + width
        expires = signal_at + width * int(spec.outcome["horizon_bars"])
        detected_at = pd.Timestamp.now(tz="UTC")
        close_time = event.get("close_time")
        closed_at = pd.to_datetime(float(close_time), unit="ms", utc=True) if pd.notna(close_time) else None
        delay_seconds = None if closed_at is None else max(0.0, (detected_at - closed_at).total_seconds())
        default_delay = {"15m": 300, "1h": 600, "4h": 900, "8h": 1200, "1d": 1800}[timeframe]
        maximum_delay = float(spec.stopping_rules.get("maximum_signal_delay_seconds") or default_delay)
        if delay_seconds is not None and delay_seconds > maximum_delay:
            continue
        raw_key = f"{specification_id}|{symbol}|{timeframe}|{signal_at.isoformat()}"
        signal_key = "automatic-" + hashlib.sha256(raw_key.encode()).hexdigest()[:20]
        existing = live_validation_frame(specification_id)
        if not existing.empty and signal_key in set(existing.signal_key):
            continue
        record_live_signal(specification_id, signal_key, "automatic", {
            "market": symbol, "timeframe": timeframe,
            "direction": "long" if direction > 0 else "short", "signal_at": signal_at.isoformat(),
            "detected_at": detected_at.isoformat(), "detection_delay_seconds": delay_seconds,
            "entry": entry, "stop": stop, "target": target, "expires_at": expires.isoformat(),
            "modeled_cost_bps": 2 * float(spec.costs.get("fee_bps", 0)) + 2 * float(spec.costs.get("slippage_bps", 0)),
            "study_version": specification_id,
            "timing_version": 2,
        })
        try:
            deliver_pending_study_alerts(specification_id)
        except Exception:
            # The paper record is primary evidence. Failed delivery remains unsent
            # and will be retried by the collector without duplicating the signal.
            pass
        created += 1
    return created


def resolve_automatic_study_signals(symbol: str, timeframe: str, candles: pd.DataFrame) -> int:
    if candles.empty:
        return 0
    resolved = 0
    for specification_id, _ in _eligible_specs(symbol, timeframe):
        records = live_validation_frame(specification_id)
        if records.empty:
            continue
        finished = set(records[records.event_type.eq("Outcome recorded")].signal_key)
        signals = records[(records.event_type.eq("Signal recorded")) & records.source.eq("automatic")
                          & ~records.signal_key.isin(finished)]
        for signal in signals.itertuples():
            payload = json.loads(signal.payload_json)
            if payload.get("market") != symbol or payload.get("timeframe") != timeframe:
                continue
            signal_at = pd.to_datetime(payload["signal_at"], utc=True)
            expires = pd.to_datetime(payload["expires_at"], utc=True)
            width = pd.Timedelta({"15m": "15min", "1h": "1h", "4h": "4h", "8h": "8h", "1d": "1d"}[timeframe])
            entry_boundary = signal_at if payload.get('timing_version') == 2 else signal_at + width
            future = candles[pd.to_datetime(candles.time, utc=True) >= entry_boundary].sort_values("time")
            direction = 1 if payload["direction"] == "long" else -1
            stop, target, entry = float(payload["stop"]), float(payload["target"]), float(payload["entry"])
            exit_price, result, exit_at = None, None, None
            expected = entry_boundary
            for candle in future.itertuples():
                opened = pd.to_datetime(candle.time, utc=True)
                closed = opened + width
                if opened != expected or closed > expires or not all(math.isfinite(float(v)) and float(v)>0 for v in (candle.high,candle.low,candle.close)):
                    result = 'Unresolved'
                    break
                expected = closed
                target_hit = float(candle.high) >= target if direction > 0 else float(candle.low) <= target
                stop_hit = float(candle.low) <= stop if direction > 0 else float(candle.high) >= stop
                if stop_hit:  # Conservative stop-first treatment for ambiguous candles.
                    exit_price, result, exit_at = stop, "Stop", closed
                    break
                if target_hit:
                    exit_price, result, exit_at = target, "Target", closed
                    break
                if closed == expires:
                    exit_price, result, exit_at = float(candle.close), "Expired", closed
                    break
            if result is None and pd.Timestamp.now(tz='UTC') >= expires + width:
                result = 'Unresolved'
            if result is None:
                continue
            net = None if result == 'Unresolved' else direction * (exit_price / entry - 1) - float(payload.get("modeled_cost_bps") or 0) / 10_000
            append_live_outcome(specification_id, signal.signal_key, "automatic", {
                "result": result, "exit": exit_price, "exit_at": None if exit_at is None else pd.to_datetime(exit_at, utc=True).isoformat(),
                "net_return": net, "execution_rule": "Only complete consecutive candles wholly inside the interval; conservative stop-first handling. Missing paths remain unresolved.",
            })
            resolved += 1
    return resolved
