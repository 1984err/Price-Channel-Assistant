from __future__ import annotations

from typing import Any, Callable

import pandas as pd

from market_data import fetch_hyperliquid_candles
from strategy_engine import ensure_core_strategy, trials_frame


SCENARIOS = {
    "Normal direction · 1% TP / 1% SL": {"flipped": False, "target": .01, "stop": .01},
    "Normal direction · 2% TP / 2% SL": {"flipped": False, "target": .02, "stop": .02},
    "Normal direction · 1% TP / 2% SL": {"flipped": False, "target": .01, "stop": .02},
    "Flipped direction · 2% TP / 1% SL": {"flipped": True, "target": .02, "stop": .01},
    "Flipped direction · 1% TP / 2% SL": {"flipped": True, "target": .01, "stop": .02},
}
HYPERLIQUID_SYMBOL_ALIASES = {"KPEPE": "kPEPE"}


def recent_crypto_signals(per_boundary: int = 20) -> pd.DataFrame:
    frame = trials_frame(ensure_core_strategy(), independent_only=True)
    frame = frame[(frame.timeframe == "15m") & (frame.asset_class == "crypto")].copy()
    return (frame.sort_values("signal_time").groupby("boundary", group_keys=False)
            .tail(per_boundary).sort_values(["boundary", "signal_time"]))


def _resolve(candles: pd.DataFrame, start: str, entry: float, direction: str,
             target_pct: float, stop_pct: float) -> str:
    future = candles[candles.time >= pd.Timestamp(start)]
    if direction == "LONG":
        target, stop = entry * (1 + target_pct), entry * (1 - stop_pct)
    else:
        target, stop = entry * (1 - target_pct), entry * (1 + stop_pct)
    for candle in future.itertuples():
        if direction == "LONG":
            target_hit, stop_hit = float(candle.high) >= target, float(candle.low) <= stop
        else:
            target_hit, stop_hit = float(candle.low) <= target, float(candle.high) >= stop
        if target_hit and stop_hit:
            return "Ambiguous"
        if target_hit:
            return "Win"
        if stop_hit:
            return "Loss"
    return "Open"


def compare_recent(per_boundary: int = 20, candle_limit: int = 1200,
                   loader: Callable[[str, str, int], pd.DataFrame] = fetch_hyperliquid_candles
                   ) -> tuple[pd.DataFrame, pd.DataFrame]:
    signals = recent_crypto_signals(per_boundary)
    candles: dict[str, pd.DataFrame] = {}
    for ticker in signals.ticker.unique():
        api_symbol = HYPERLIQUID_SYMBOL_ALIASES.get(str(ticker), str(ticker))
        value = loader(api_symbol, "15m", candle_limit).copy()
        value["time"] = pd.to_datetime(value.time, utc=True)
        candles[str(ticker)] = value
    details: list[dict[str, Any]] = []
    for signal in signals.itertuples():
        normal_direction = "LONG" if signal.boundary == "Lower" else "SHORT"
        for name, scenario in SCENARIOS.items():
            direction = normal_direction
            if scenario["flipped"]:
                direction = "SHORT" if direction == "LONG" else "LONG"
            result = _resolve(candles[str(signal.ticker)], signal.evaluation_start,
                              float(signal.entry_price), direction,
                              float(scenario["target"]), float(scenario["stop"]))
            reward_r = float(scenario["target"]) / float(scenario["stop"])
            details.append({"Boundary": signal.boundary, "Signal time": signal.signal_time,
                            "Asset": signal.ticker, "Entry": signal.entry_price,
                            "Scenario": name, "Direction": direction, "Result": result,
                            "R": reward_r if result == "Win" else -1.0 if result == "Loss" else None})
    detail_frame = pd.DataFrame(details)
    rows = []
    for keys, group in detail_frame.groupby(["Boundary", "Scenario"], sort=False):
        decided = group[group.Result.isin(["Win", "Loss"])]
        rows.append({"Boundary": keys[0], "Scenario": keys[1], "Signals": len(group),
                     "Wins": int(decided.Result.eq("Win").sum()),
                     "Losses": int(decided.Result.eq("Loss").sum()),
                     "Ambiguous": int(group.Result.eq("Ambiguous").sum()),
                     "Open": int(group.Result.eq("Open").sum()),
                     "Win rate": float(decided.Result.eq("Win").mean()) if len(decided) else None,
                     "Average R": float(decided.R.mean()) if len(decided) else None})
    return pd.DataFrame(rows), detail_frame
