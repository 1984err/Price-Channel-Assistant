from __future__ import annotations

from datetime import datetime, timezone
import json
from typing import Any

import numpy as np
import pandas as pd

import journal
from analysis_engine import prepare
from market_data import fetch_hyperliquid_candles_range


VERSION = "frozen-vwap-zone-v1"
OUTPUT_FILE = journal.DATA_DIR / "vwap-zone-audit.json"
LOOKBACK = 20
HISTORY_DAYS = 30
HORIZON_BARS = 48
COOLDOWN_BARS = 16
ROUND_TRIP_COST_PCT = .13
TARGET_WEIGHTS = (.50, .25, .25)
ZONE_CANDIDATES = (
    (0.00, 0.50, 1.00),
    (0.50, 1.00, 1.50),
    (0.75, 1.375, 2.00),
    (1.00, 1.75, 2.50),
)
STOP_DEPTHS = (2.50, 3.00, 3.50, 4.00, 5.00)


def research_markets() -> list[str]:
    with journal._connect() as conn:
        rows = conn.execute(
            "SELECT DISTINCT ticker FROM passive_events WHERE ticker IS NOT NULL ORDER BY ticker"
        ).fetchall()
    return [str(row[0]) for row in rows]


def _history(symbol: str, start: pd.Timestamp, end: pd.Timestamp) -> pd.DataFrame:
    frame = prepare(fetch_hyperliquid_candles_range(symbol, "15m", start, end)).sort_values("time").reset_index(drop=True)
    typical = (frame.high.astype(float) + frame.low.astype(float) + frame.close.astype(float)) / 3
    volume = frame.volume.astype(float)
    weight = volume.rolling(LOOKBACK).sum().replace(0, np.nan)
    vwap = typical.mul(volume).rolling(LOOKBACK).sum() / weight
    second = typical.pow(2).mul(volume).rolling(LOOKBACK).sum() / weight
    deviation = (second - vwap.pow(2)).clip(lower=0).pow(.5)
    frame["vwap"], frame["lower_band"] = vwap, vwap - deviation
    return frame


def frozen_events(frame: pd.DataFrame, ticker: str) -> list[dict[str, Any]]:
    events = []
    last = -10_000
    for i in range(LOOKBACK, len(frame) - HORIZON_BARS):
        if pd.isna(frame.iloc[i].lower_band) or pd.isna(frame.iloc[i - 1].lower_band):
            continue
        crossed = (float(frame.iloc[i - 1].close) >= float(frame.iloc[i - 1].lower_band)
                   and float(frame.iloc[i].close) < float(frame.iloc[i].lower_band))
        if not crossed or i - last < COOLDOWN_BARS:
            continue
        last = i
        events.append({
            "ticker": ticker, "index": i,
            "event_at": pd.to_datetime(frame.iloc[i].time, utc=True).isoformat(),
            "vwap": float(frame.iloc[i].vwap), "lower_band": float(frame.iloc[i].lower_band),
            "atr": max(float(frame.iloc[i].atr), 1e-12),
        })
    return events


def simulate(frame: pd.DataFrame, event: dict[str, Any], levels: tuple[float, float, float],
             stop_depth: float) -> dict[str, Any] | None:
    if stop_depth <= levels[-1]:
        return None
    band, vwap, atr = event["lower_band"], event["vwap"], event["atr"]
    prices = [band - depth * atr for depth in levels]
    stop = band - stop_depth * atr
    targets = (band, band + (vwap - band) / 2, vwap)
    positions: list[dict[str, Any]] = []
    full_vwap = False
    failure = False
    worst_low = band
    last_close = float(frame.iloc[event["index"]].close)
    for j in range(event["index"] + 1, min(len(frame), event["index"] + HORIZON_BARS + 1)):
        candle = frame.iloc[j]
        low, high, last_close = float(candle.low), float(candle.high), float(candle.close)
        worst_low = min(worst_low, low)
        for number, price in enumerate(prices):
            if number >= len(positions) and low <= price:
                positions.append({"entry": price, "remaining": 1.0, "pnl_pct": 0.0,
                                  "targets_done": set()})
        if positions and low <= stop:
            for position in positions:
                if position["remaining"]:
                    position["pnl_pct"] += position["remaining"] * ((stop / position["entry"] - 1) * 100 - ROUND_TRIP_COST_PCT)
                    position["remaining"] = 0.0
            failure = True
            break
        for target_number, (target, weight) in enumerate(zip(targets, TARGET_WEIGHTS)):
            if high < target:
                continue
            if target_number == 2:
                full_vwap = True
            for position in positions:
                if target_number in position["targets_done"] or not position["remaining"]:
                    continue
                fraction = min(weight, position["remaining"])
                position["pnl_pct"] += fraction * ((target / position["entry"] - 1) * 100 - ROUND_TRIP_COST_PCT)
                position["remaining"] -= fraction
                position["targets_done"].add(target_number)
        if positions and all(position["remaining"] <= 1e-12 for position in positions):
            break
    if not positions:
        return None
    for position in positions:
        if position["remaining"]:
            position["pnl_pct"] += position["remaining"] * ((last_close / position["entry"] - 1) * 100 - ROUND_TRIP_COST_PCT)
            position["remaining"] = 0.0
    pnl = float(np.mean([position["pnl_pct"] for position in positions]))
    average_entry = float(np.mean([position["entry"] for position in positions]))
    return {"pnl_pct": pnl, "win": pnl > 0, "full_vwap": full_vwap, "failure": failure,
            "filled_tranches": len(positions), "mae_atr": max(0.0, (average_entry - worst_low) / atr)}


def _metrics(results: pd.DataFrame, events_total: int) -> dict[str, Any]:
    return {
        "events": events_total, "trades": len(results), "fill_rate": len(results) / events_total if events_total else None,
        "markets": int(results.ticker.nunique()) if len(results) else 0,
        "days": int(pd.to_datetime(results.event_at, utc=True).dt.date.nunique()) if len(results) else 0,
        "win_rate": float(results.win.mean()) if len(results) else None,
        "average_return_pct": float(results.pnl_pct.mean()) if len(results) else None,
        "median_return_pct": float(results.pnl_pct.median()) if len(results) else None,
        "total_return_pct_equal_sized": float(results.pnl_pct.sum()) if len(results) else None,
        "full_vwap_rate": float(results.full_vwap.mean()) if len(results) else None,
        "hard_failure_rate": float(results.failure.mean()) if len(results) else None,
        "median_adverse_excursion_atr": float(results.mae_atr.median()) if len(results) else None,
        "p90_adverse_excursion_atr": float(results.mae_atr.quantile(.90)) if len(results) else None,
    }


def summarize(results: pd.DataFrame, event_frame: pd.DataFrame, cutoff: pd.Timestamp,
              levels: tuple[float, float, float], stop_depth: float) -> dict[str, Any]:
    result_times = pd.to_datetime(results.event_at, utc=True)
    event_times = pd.to_datetime(event_frame.event_at, utc=True)
    return {
        "entry_depths_atr": list(levels), "failure_depth_atr": stop_depth,
        "overall": _metrics(results, len(event_frame)),
        "discovery": _metrics(results[result_times < cutoff], int((event_times < cutoff).sum())),
        "validation": _metrics(results[result_times >= cutoff], int((event_times >= cutoff).sum())),
    }


def run_audit() -> dict[str, Any]:
    end = pd.Timestamp.now(tz="UTC").floor("15min")
    start = end - pd.Timedelta(days=HISTORY_DAYS)
    errors, frames, events = [], {}, []
    for ticker in research_markets():
        try:
            frame = _history(ticker, start, end)
            frames[ticker] = frame
            events.extend(frozen_events(frame, ticker))
        except Exception as exc:
            errors.append(f"{ticker}: {exc}")
    rows = []
    event_frame = pd.DataFrame(events)
    validation_cutoff = end - pd.Timedelta(days=10)
    for levels in ZONE_CANDIDATES:
        for stop in STOP_DEPTHS:
            trials = []
            for event in events:
                result = simulate(frames[event["ticker"]], event, levels, stop)
                if result is not None:
                    trials.append({**result, "ticker": event["ticker"], "event_at": event["event_at"]})
            if trials:
                rows.append(summarize(pd.DataFrame(trials), event_frame, validation_cutoff, levels, stop))
    eligible = [row for row in rows if row["discovery"]["trades"] >= 100 and row["discovery"]["days"] >= 15]
    eligible.sort(key=lambda row: row["discovery"]["average_return_pct"], reverse=True)
    best = eligible[0] if eligible else None
    holdout = best.get("validation", {}) if best else {}
    credible = bool(best and holdout.get("trades", 0) >= 100 and holdout.get("days", 0) >= 5
                    and holdout.get("average_return_pct", 0) > 0 and holdout.get("median_return_pct", 0) > 0
                    and holdout.get("win_rate", 0) > .50 and holdout.get("hard_failure_rate", 1) < .35)
    report = {
        "version": VERSION, "created_at": datetime.now(timezone.utc).isoformat(),
        "period": {"start": start.isoformat(), "end": end.isoformat(), "days": HISTORY_DAYS},
        "validation_cutoff": validation_cutoff.isoformat(),
        "definition": {
            "event": "15m close crosses below a rolling 20-bar VWAP lower one-standard-deviation band; references freeze at that close.",
            "entries": "Three equal staggered limits at fixed ATR depths below the frozen lower band.",
            "exits": "50% at frozen lower band, 25% halfway to frozen VWAP, 25% at frozen VWAP.",
            "failure": "Conservative stop-first handling when a candle reaches both an entry/target and the fixed failure level.",
            "horizon": "48 completed 15m bars (12 hours). Remaining exposure closes at the final candle.",
            "cost": f"{ROUND_TRIP_COST_PCT:.2f}% round-trip allowance on each closed portion.",
        },
        "markets_requested": len(research_markets()), "markets_completed": len(frames),
        "independent_events": len(events), "fetch_errors": errors,
        "candidate_found": credible, "best_exploratory_candidate": best,
        "all_candidates": rows,
        "warning": "The configuration is selected only on the first 20 days and reported on the untouched final 10 days. It remains a research lead until it survives prospective collection and day-block uncertainty tests.",
    }
    OUTPUT_FILE.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


def latest_report() -> dict[str, Any] | None:
    try:
        return json.loads(OUTPUT_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


if __name__ == "__main__":
    print(json.dumps(run_audit(), indent=2))
