from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from journal import _connect, init_db
from strategy_engine import ensure_core_strategy, trials_frame


LOCAL_ZONE = ZoneInfo("Asia/Bangkok")
BREAKEVEN_WIN_RATE = 1 / 3


def _stats(frame: pd.DataFrame) -> dict[str, Any]:
    decided = frame[frame.result.isin(["Win", "Loss"])]
    wins = int(decided.result.eq("Win").sum())
    count = len(decided)
    return {
        "trades": count,
        "wins": wins,
        "win_rate": wins / count if count else None,
        "average_r": float(decided.gross_r.mean()) if count else None,
    }


def cohort_report() -> pd.DataFrame:
    frame = trials_frame(ensure_core_strategy(), independent_only=True)
    if frame.empty:
        return pd.DataFrame()
    frame = frame[frame.result.isin(["Win", "Loss"])].copy()
    rows = []
    for keys, group in frame.groupby(["timeframe", "asset_class", "boundary", "direction"], dropna=False):
        result = _stats(group)
        rows.append({"Timeframe": keys[0], "Market type": keys[1] or "unknown",
                     "Boundary": keys[2], "Trade": keys[3], "Finished trades": result["trades"],
                     "Win rate": result["win_rate"], "Average result": result["average_r"]})
    return pd.DataFrame(rows).sort_values(["Timeframe", "Market type", "Boundary"])


def daily_report(days: int = 7) -> pd.DataFrame:
    frame = trials_frame(ensure_core_strategy(), independent_only=True)
    if frame.empty:
        return pd.DataFrame()
    frame = frame[frame.result.isin(["Win", "Loss"])].copy()
    frame["Day"] = pd.to_datetime(frame.signal_time, utc=True, format="mixed").dt.tz_convert(LOCAL_ZONE).dt.date.astype(str)
    wanted = sorted(frame.Day.unique())[-days:]
    rows = []
    for keys, group in frame[frame.Day.isin(wanted)].groupby(
            ["Day", "timeframe", "asset_class", "boundary", "direction"], dropna=False):
        result = _stats(group)
        rows.append({"Day": keys[0], "Timeframe": keys[1], "Market type": keys[2] or "unknown",
                     "Boundary": keys[3], "Trade": keys[4], "Trades": result["trades"],
                     "Win rate": result["win_rate"], "Average result": result["average_r"]})
    return pd.DataFrame(rows).sort_values(["Day", "Timeframe", "Market type", "Boundary"], ascending=[False, True, True, True])


def recent_shift_report(window: int = 10) -> pd.DataFrame:
    """Compare the latest independent trades with the immediately preceding block."""
    frame = trials_frame(ensure_core_strategy(), independent_only=True)
    if frame.empty:
        return pd.DataFrame()
    frame = frame[
        frame.result.isin(["Win", "Loss"]) & frame.asset_class.isin(["crypto", "equity"])
    ].copy()
    rows = []
    for keys, group in frame.groupby(["timeframe", "asset_class", "boundary", "direction"]):
        ordered = group.sort_values("signal_time")
        recent = ordered.tail(window)
        previous = ordered.iloc[-2 * window:-window]
        current, earlier = _stats(recent), _stats(previous)
        if current["trades"] < window or earlier["trades"] < max(5, window // 2):
            change = "Building baseline"
        else:
            delta_r = float(current["average_r"] - earlier["average_r"])
            if current["average_r"] <= 0 < earlier["average_r"]:
                change = "Turned unprofitable"
            elif current["average_r"] <= 0 and earlier["average_r"] <= 0 and delta_r < .30:
                change = "Still unprofitable"
            elif delta_r >= .60:
                change = "Strong improvement"
            elif delta_r >= .30:
                change = "Improving"
            elif delta_r <= -.60:
                change = "Cooling quickly"
            elif delta_r <= -.30:
                change = "Cooling"
            else:
                change = "Mostly unchanged"
        rows.append({
            "Timeframe": keys[0], "Market type": keys[1], "Boundary": keys[2], "Trade": keys[3],
            "Latest trades": current["trades"], "Latest wins": current["wins"],
            "Latest win rate": current["win_rate"], "Latest average": current["average_r"],
            "Previous trades": earlier["trades"], "Previous wins": earlier["wins"],
            "Previous win rate": earlier["win_rate"], "Previous average": earlier["average_r"],
            "Change": change,
        })
    return pd.DataFrame(rows).sort_values(["Market type", "Timeframe", "Boundary"])


def _condition_candidates(frame: pd.DataFrame) -> list[tuple[str, str, str, float, pd.Series]]:
    candidates: list[tuple[str, str, str, float, pd.Series]] = []
    numeric = {
        "asset_return_4h_pct": "asset was rising over four hours",
        "asset_return_24h_pct": "asset was rising over 24 hours",
        "benchmark_return_4h_pct": "the broader market was rising over four hours",
        "benchmark_return_24h_pct": "the broader market was rising over 24 hours",
        "relative_strength_4h_pct": "the asset was outperforming its market over four hours",
        "momentum_acceleration_pct": "short-term momentum was accelerating",
        "volume_z": "volume was unusually high",
        "extension_ema20_atr": "price was above its short-term average",
        "channel_fit": "channel fit was stronger than usual",
        "taker_buy_sell_ratio": "market buying outweighed selling",
        "book_imbalance": "the visible book favored buyers",
    }
    for column, positive_name in numeric.items():
        if column not in frame or frame[column].notna().sum() < 20:
            continue
        median = frame[column].median()
        candidates.append((f"{column}_high", positive_name, column, float(median), frame[column] >= median))
        candidates.append((f"{column}_low", positive_name.replace("was ", "was not ", 1), column, float(median), frame[column] < median))
    return candidates


def refresh_hypotheses() -> int:
    """Discover on earlier days and score only later trades against frozen rules."""
    init_db()
    strategy_id = ensure_core_strategy()
    frame = trials_frame(strategy_id, independent_only=True)
    frame = frame[frame.result.isin(["Win", "Loss"])].copy() if not frame.empty else frame
    if len(frame) < 30:
        return 0
    frame["day"] = pd.to_datetime(frame.signal_time, utc=True, format="mixed").dt.tz_convert(LOCAL_ZONE).dt.date.astype(str)
    frame["asset_class"] = frame.asset_class.fillna("unknown")
    days = sorted(frame.day.unique())
    if len(days) < 2:
        return 0
    discovery_end = days[-2]
    discovery = frame[frame.day <= discovery_end]
    inserted = 0
    with _connect() as conn:
        for cohort_keys, cohort in discovery.groupby(["timeframe", "asset_class", "boundary", "direction"], dropna=False):
            if len(cohort) < 15:
                continue
            full_cohort = frame[
                frame.timeframe.eq(cohort_keys[0]) & frame.asset_class.eq(cohort_keys[1]) &
                frame.boundary.eq(cohort_keys[2]) & frame.direction.eq(cohort_keys[3])
            ]
            baseline = _stats(cohort)
            for key, description, column, threshold, mask in _condition_candidates(cohort):
                selected = cohort[mask]
                stats = _stats(selected)
                if stats["trades"] < 8 or stats["win_rate"] is None or baseline["win_rate"] is None:
                    continue
                improvement = stats["win_rate"] - baseline["win_rate"]
                if improvement < .08 or stats["average_r"] <= 0:
                    continue
                definition = {"strategy_id": strategy_id, "timeframe": cohort_keys[0], "asset_class": cohort_keys[1],
                              "boundary": cohort_keys[2], "direction": cohort_keys[3], "condition": key,
                              "column": column, "threshold": threshold,
                              "operator": ">=" if key.endswith("_high") else "<"}
                fingerprint = hashlib.sha256(json.dumps(definition, sort_keys=True).encode()).hexdigest()
                later = full_cohort[full_cohort.day > discovery_end]
                later_mask = (later[column] >= threshold) if key.endswith("_high") else (later[column] < threshold)
                forward = _stats(later[later_mask.fillna(False)])
                status = "promising" if forward["trades"] >= 10 and forward["average_r"] > 0 else "failing" if forward["trades"] >= 10 else "collecting"
                name = f"{cohort_keys[0]} {cohort_keys[1]} {cohort_keys[3].lower()}s when {description}"
                cursor = conn.execute(
                    """INSERT OR IGNORE INTO research_hypotheses
                       (fingerprint,name,created_at,definition_json,discovery_end,discovery_json,
                        forward_json,status,last_updated) VALUES (?,?,?,?,?,?,?,?,?)""",
                    (fingerprint, name, datetime.now(timezone.utc).isoformat(), json.dumps(definition),
                     discovery_end, json.dumps({**stats, "baseline_win_rate": baseline["win_rate"]}),
                     json.dumps(forward), status, datetime.now(timezone.utc).isoformat()),
                )
                if cursor.rowcount:
                    inserted += 1
                else:
                    conn.execute(
                        "UPDATE research_hypotheses SET forward_json=?,status=?,last_updated=? WHERE fingerprint=?",
                        (json.dumps(forward), status, datetime.now(timezone.utc).isoformat(), fingerprint),
                    )
    return inserted


def hypotheses_frame() -> pd.DataFrame:
    init_db()
    with _connect() as conn:
        rows = conn.execute("SELECT * FROM research_hypotheses ORDER BY created_at DESC").fetchall()
    values = []
    for row in rows:
        values.append({"Name": row["name"], "Status": row["status"],
                       "Discovery": json.loads(row["discovery_json"]),
                       "New results": json.loads(row["forward_json"]),
                       "Frozen after": row["discovery_end"]})
    return pd.DataFrame(values)
