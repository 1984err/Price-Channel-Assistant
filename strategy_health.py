from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from journal import _connect, init_db
from strategy_engine import ensure_core_strategy, trials_frame


LOCAL_ZONE = ZoneInfo("Asia/Bangkok")
RECENT_WINDOW = 20
FEATURE_LABELS = {
    "asset_return_4h_pct": "four-hour asset direction",
    "asset_return_24h_pct": "24-hour asset direction",
    "benchmark_return_4h_pct": "four-hour broader-market direction",
    "benchmark_return_24h_pct": "24-hour broader-market direction",
    "relative_strength_4h_pct": "relative strength",
    "momentum_acceleration_pct": "momentum acceleration",
    "atr_percentile": "volatility regime",
    "volume_z": "unusual volume",
    "extension_ema20_atr": "distance from the short-term trend",
    "taker_buy_sell_ratio": "Hyperliquid market buying versus selling",
    "book_imbalance": "visible order-book balance",
    "binance_spot_taker_buy_share": "Binance spot market buying",
    "binance_perp_basis_bps": "Binance futures basis",
}


def cohort_key(timeframe: str, asset_class: str, boundary: str, direction: str) -> str:
    return f"{timeframe}|{asset_class}|{boundary}|{direction}"


def _performance(frame: pd.DataFrame) -> dict[str, Any]:
    decided = frame[frame.result.isin(["Win", "Loss"])].sort_values("signal_time")
    count = len(decided)
    return {"trades": count, "wins": int(decided.result.eq("Win").sum()),
            "win_rate": float(decided.result.eq("Win").mean()) if count else None,
            "average_r": float(decided.gross_r.mean()) if count else None}


def _feature_differences(frame: pd.DataFrame) -> list[dict[str, Any]]:
    winners, losers = frame[frame.result.eq("Win")], frame[frame.result.eq("Loss")]
    findings = []
    for column, label in FEATURE_LABELS.items():
        if column not in frame:
            continue
        win = pd.to_numeric(winners[column], errors="coerce").dropna()
        loss = pd.to_numeric(losers[column], errors="coerce").dropna()
        if len(win) < 8 or len(loss) < 8:
            continue
        combined = pd.concat([win, loss])
        scale = float(combined.quantile(.75) - combined.quantile(.25))
        if not np.isfinite(scale) or scale <= 1e-12:
            continue
        difference = float(win.median() - loss.median())
        effect = difference / scale
        if abs(effect) < .25:
            continue
        findings.append({"feature": column, "label": label, "winner_median": float(win.median()),
                         "loser_median": float(loss.median()), "effect": effect,
                         "direction": "higher in winners" if effect > 0 else "lower in winners"})
    return sorted(findings, key=lambda item: abs(item["effect"]), reverse=True)[:3]


def evaluate_health(frame: pd.DataFrame) -> dict[str, Any]:
    decided = frame[frame.result.isin(["Win", "Loss"])].sort_values("signal_time")
    recent = decided.tail(RECENT_WINDOW)
    earlier = decided.iloc[:-len(recent)] if len(recent) else decided.iloc[:0]
    overall_stats, recent_stats, earlier_stats = _performance(decided), _performance(recent), _performance(earlier)
    reward = pd.to_numeric(decided.loc[decided.result.eq("Win"), "gross_r"], errors="coerce").median()
    reward = float(reward) if pd.notna(reward) and reward > 0 else 1.0
    breakeven = 1 / (1 + reward)
    reasons: list[str] = []
    if recent_stats["trades"] < 10:
        state = "Research only"
        reasons.append(f"Only {recent_stats['trades']} recent independent trades are complete.")
    else:
        recent_average = float(recent_stats["average_r"])
        recent_win = float(recent_stats["win_rate"])
        deteriorated = (earlier_stats["trades"] >= 10 and earlier_stats["win_rate"] is not None
                        and recent_win <= float(earlier_stats["win_rate"]) - .15)
        if recent_average <= 0 and (recent_win < breakeven or deteriorated):
            state = "Paused"
            reasons.append(f"The last {recent_stats['trades']} trades averaged {recent_average:+.2f} times risk.")
        elif recent_average > 0 and recent_win >= breakeven + .05 and not deteriorated:
            state = "Active"
            reasons.append(f"The last {recent_stats['trades']} trades remain above the {breakeven:.1%} breakeven win rate.")
        else:
            state = "Reduced confidence"
            reasons.append("Recent performance is too close to breakeven or is weakening versus its earlier baseline.")
        if deteriorated:
            reasons.append(f"Recent win rate is {recent_win:.1%}, down from {earlier_stats['win_rate']:.1%} in earlier trades.")
    differences = _feature_differences(recent)
    if differences:
        strongest = differences[0]
        reasons.append(f"The clearest current winner/loss difference is {strongest['label']} ({strongest['direction']}).")
    else:
        reasons.append("There are not yet enough feature-complete winners and losers to explain the regime statistically.")
    return {"state": state, "overall": overall_stats, "recent": recent_stats,
            "earlier": earlier_stats, "breakeven_win_rate": breakeven,
            "reasons": reasons, "feature_differences": differences}


def all_health(strategy_id: int | None = None) -> pd.DataFrame:
    strategy_id = strategy_id or ensure_core_strategy()
    frame = trials_frame(strategy_id, independent_only=True)
    if frame.empty:
        return pd.DataFrame()
    frame["asset_class"] = frame.asset_class.fillna("unknown")
    rows = []
    for keys, group in frame.groupby(["timeframe", "asset_class", "boundary", "direction"]):
        health = evaluate_health(group)
        rows.append({"strategy_id": strategy_id, "timeframe": keys[0], "asset_class": keys[1],
                     "boundary": keys[2], "direction": keys[3], "cohort_key": cohort_key(*keys),
                     **health})
    return pd.DataFrame(rows)


def health_for(timeframe: str, asset_class: str | None, boundary: str,
               direction: str | None = None, strategy_id: int | None = None) -> dict[str, Any]:
    direction = direction or ("LONG" if boundary == "Lower" else "SHORT")
    report = all_health(strategy_id)
    if report.empty:
        return {"state": "Research only", "reasons": ["No completed strategy trades exist yet."],
                "recent": {"trades": 0, "win_rate": None, "average_r": None}}
    matched = report[
        report.timeframe.eq(timeframe) & report.asset_class.eq(asset_class or "unknown") &
        report.boundary.eq(boundary) & report.direction.eq(direction)
    ]
    if matched.empty:
        return {"state": "Research only", "reasons": ["This exact setup has no completed baseline yet."],
                "recent": {"trades": 0, "win_rate": None, "average_r": None}}
    return matched.iloc[0].to_dict()


def record_daily_health(strategy_id: int | None = None) -> int:
    strategy_id = strategy_id or ensure_core_strategy()
    report = all_health(strategy_id)
    if report.empty:
        return 0
    now = datetime.now(timezone.utc)
    local_day = now.astimezone(LOCAL_ZONE).date().isoformat()
    written = 0
    with _connect() as conn:
        for row in report.itertuples():
            stats = {"overall": row.overall, "recent": row.recent, "earlier": row.earlier,
                     "breakeven_win_rate": row.breakeven_win_rate,
                     "feature_differences": row.feature_differences}
            conn.execute(
                """INSERT OR REPLACE INTO strategy_health_history
                   (strategy_id,cohort_key,measured_date,measured_at,state,stats_json,reasons_json)
                   VALUES (?,?,?,?,?,?,?)""",
                (strategy_id, row.cohort_key, local_day, now.isoformat(), row.state,
                 json.dumps(stats), json.dumps(row.reasons)),
            )
            written += 1
    return written
