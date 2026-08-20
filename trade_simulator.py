from __future__ import annotations

from itertools import combinations
from typing import Any
import json

import numpy as np
import pandas as pd


NUMERIC_RULES = {
    "contact_cvd_share_median": "CVD", "contact_open_interest_change_pct_median": "OI change",
}


def historical_events(events: pd.DataFrame) -> pd.DataFrame:
    if events.empty:
        return events.copy()
    frame = events.copy()
    frame["timeframe"] = frame.timeframes.astype(str).str.split(",").str[0].str.strip()
    frame["started_at"] = pd.to_datetime(frame.started_at, utc=True, errors="coerce")
    frame["max_inward_move_atr"] = pd.to_numeric(frame.max_inward_move_atr, errors="coerce")
    frame["max_outward_move_atr"] = pd.to_numeric(frame.max_outward_move_atr, errors="coerce")
    return frame[frame.status.eq("complete") & frame.max_inward_move_atr.notna()
                 & frame.max_outward_move_atr.notna()].sort_values("started_at").reset_index(drop=True)


def _channel_width_atr(row: pd.Series) -> float:
    try:
        channel = json.loads(row.get("channel_json"))
        return abs(float(channel["opposite_offset"])) / max(float(row["reference_atr"]), 1e-12)
    except (json.JSONDecodeError, KeyError, TypeError, ValueError):
        return np.nan


def simulate_history(events: pd.DataFrame, *, stop_atr: float, rr_ratio: float,
                     trade_value: float, target_mode: str = "Fixed ATR target") -> pd.DataFrame:
    """Test return-into-channel trades without guessing unknown hit order."""
    frame = historical_events(events)
    if frame.empty:
        return frame.assign(sim_result=pd.Series(dtype=str))
    if target_mode == "Opposite channel boundary":
        frame["target_atr"] = frame.apply(_channel_width_atr, axis=1)
        frame = frame[frame.target_atr.notna() & frame.target_atr.gt(0)].copy()
    else:
        frame["target_atr"] = float(stop_atr) * float(rr_ratio)
    target_hit = frame.max_inward_move_atr.ge(frame.target_atr)
    stop_hit = frame.max_outward_move_atr.ge(float(stop_atr))
    frame["sim_result"] = np.select(
        [target_hit & stop_hit, target_hit, stop_hit], ["Ambiguous", "Win", "Loss"], default="Unresolved"
    )
    reward_r = frame.target_atr / max(float(stop_atr), 1e-12)
    frame["r_multiple"] = np.select(
        [frame.sim_result.eq("Win"), frame.sim_result.eq("Loss")], [reward_r, -1.0], default=0.0)
    reference = pd.to_numeric(frame.reference_atr, errors="coerce")
    entry = pd.to_numeric(frame.zone_center, errors="coerce").abs().replace(0, np.nan)
    risk_fraction = (float(stop_atr) * reference / entry).clip(lower=0, upper=1).fillna(0)
    frame["pnl"] = float(trade_value) * risk_fraction * frame.r_multiple
    return frame


def performance(simulated: pd.DataFrame) -> dict[str, Any]:
    results = simulated.get("sim_result", pd.Series(index=simulated.index, dtype=str))
    decided = simulated[results.isin(["Win", "Loss"])].copy()
    if decided.empty:
        return {"trades": 0, "wins": 0, "win_rate": None, "expectancy_r": None, "pnl": 0.0,
                "max_drawdown": 0.0, "ambiguous": int(results.eq("Ambiguous").sum()),
                "unresolved": int(results.eq("Unresolved").sum())}
    equity = decided.pnl.cumsum()
    drawdown = equity - equity.cummax().clip(lower=0)
    return {"trades": int(len(decided)), "wins": int(decided.sim_result.eq("Win").sum()),
            "win_rate": float(decided.sim_result.eq("Win").mean()),
            "expectancy_r": float(decided.r_multiple.mean()), "pnl": float(decided.pnl.sum()),
            "max_drawdown": float(drawdown.min()), "ambiguous": int(results.eq("Ambiguous").sum()),
            "unresolved": int(results.eq("Unresolved").sum())}


def chronological_validation(simulated: pd.DataFrame, training_share: float = .70) -> tuple[dict, dict]:
    frame = simulated.sort_values("started_at")
    cut = max(1, int(len(frame) * training_share))
    return performance(frame.iloc[:cut]), performance(frame.iloc[cut:])


def _apply_rule(frame: pd.DataFrame, rule: dict) -> pd.DataFrame:
    if rule["kind"] == "category":
        return frame[frame[rule["column"]].astype(str).eq(rule["value"])]
    values = pd.to_numeric(frame[rule["column"]], errors="coerce")
    return frame[values.ge(rule["value"])] if rule["side"] == "high" else frame[values.lt(rule["value"])]


def discover_patterns(events: pd.DataFrame, *, stop_atr: float, rr_ratio: float, trade_value: float,
                      target_mode: str = "Fixed ATR target",
                      minimum_trades: int = 30, minimum_markets: int = 5, limit: int = 8) -> list[dict]:
    """Rank on the first 70%; report but never rank with the later 30%."""
    simulated = simulate_history(events, stop_atr=stop_atr, rr_ratio=rr_ratio,
                                 trade_value=trade_value, target_mode=target_mode)
    if len(simulated) < minimum_trades:
        return []
    cut = int(len(simulated) * .70)
    training, validation = simulated.iloc[:cut], simulated.iloc[cut:]
    rules = []
    for column, label in (("directions", "Channel"), ("asset_class", "Asset class"),
                          ("liquidity_group", "Liquidity")):
        rules.extend({"kind": "category", "column": column, "value": str(value),
                      "label": f"{label}: {value}"} for value in training[column].dropna().unique())
    for column, label in NUMERIC_RULES.items():
        values = pd.to_numeric(training.get(column), errors="coerce").dropna() if column in training else pd.Series(dtype=float)
        if len(values) < 20:
            continue
        rules.extend([{"kind": "number", "column": column, "value": 0.0, "side": "high", "label": f"{label}: Positive"},
                      {"kind": "number", "column": column, "value": 0.0, "side": "low", "label": f"{label}: Negative"}])
    candidates = []
    for size in (1, 2):
        for selected in combinations(rules, size):
            if len({rule["column"] for rule in selected}) < size:
                continue
            train_part, later_part = training, validation
            for rule in selected:
                train_part, later_part = _apply_rule(train_part, rule), _apply_rule(later_part, rule)
            train_stats, later_stats = performance(train_part), performance(later_part)
            markets = int(train_part.ticker.nunique())
            if train_stats["trades"] < max(20, int(minimum_trades * .7)) or markets < minimum_markets:
                continue
            candidates.append({"pattern": " + ".join(rule["label"] for rule in selected),
                               "filters": [dict(rule) for rule in selected],
                               "training": train_stats, "validation": later_stats, "markets": markets,
                               "_train_ids": set(train_part.event_id), "_later_ids": set(later_part.event_id),
                               "confirmed": later_stats["trades"] >= max(8, int(minimum_trades * .3))
                               and later_stats["expectancy_r"] is not None and later_stats["expectancy_r"] > 0})
    candidates.sort(key=lambda item: (item["training"]["expectancy_r"] or -99,
                                      item["training"]["trades"]), reverse=True)
    distinct = []
    for candidate in candidates:
        duplicate = False
        for kept in distinct:
            union = candidate["_train_ids"] | kept["_train_ids"]
            overlap = len(candidate["_train_ids"] & kept["_train_ids"]) / max(len(union), 1)
            if overlap >= .90 and abs(candidate["training"]["expectancy_r"] - kept["training"]["expectancy_r"]) <= .05:
                duplicate = True
                break
        if not duplicate:
            distinct.append(candidate)
        if len(distinct) >= limit:
            break
    for candidate in distinct:
        candidate.pop("_train_ids", None); candidate.pop("_later_ids", None)
    return distinct
