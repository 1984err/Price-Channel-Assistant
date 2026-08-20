from __future__ import annotations

import json
from datetime import datetime, timezone

import pandas as pd

from journal import _connect, init_db, passive_event_dataset
from trade_simulator import chronological_validation, historical_events, performance, simulate_history


def save_study(name: str, rule: dict, initial_result: dict | None = None) -> int:
    init_db()
    with _connect() as conn:
        cursor = conn.execute(
            "INSERT INTO saved_strategy_studies(name,created_at,rule_json,last_updated,result_json) VALUES(?,?,?,?,?)",
            (name.strip(), datetime.now(timezone.utc).isoformat(), json.dumps(rule),
             datetime.now(timezone.utc).isoformat(), json.dumps(initial_result or {})),
        )
        study_id = int(cursor.lastrowid)
    return study_id


def delete_study(study_id: int) -> None:
    with _connect() as conn:
        conn.execute("DELETE FROM saved_strategy_studies WHERE id=?", (study_id,))


def studies_frame() -> pd.DataFrame:
    init_db()
    with _connect() as conn:
        rows = conn.execute("SELECT * FROM saved_strategy_studies WHERE enabled=1 ORDER BY created_at DESC").fetchall()
    records = []
    for row in rows:
        record = dict(row)
        record["rule"] = json.loads(record.pop("rule_json"))
        record["result"] = json.loads(record.pop("result_json") or "{}")
        records.append(record)
    return pd.DataFrame(records)


def _filter(events: pd.DataFrame, rule: dict) -> pd.DataFrame:
    selected = events[events.timeframe.eq(rule["timeframe"]) & events.zone_side.eq(rule["boundary"])].copy()
    for column, key in (("asset_class", "asset_classes"), ("ticker", "assets"),
                        ("directions", "channel_directions"), ("liquidity_group", "liquidity")):
        values = rule.get(key) or []
        if values: selected = selected[selected[column].astype(str).isin(values)]
    for column, key in (("contact_cvd_share_median", "cvd"), ("contact_open_interest_change_pct_median", "oi")):
        choice = rule.get(key, "Any")
        if choice != "Any" and column in selected:
            values = pd.to_numeric(selected[column], errors="coerce")
            selected = selected[values.gt(0) if choice == "Positive" else values.lt(0)]
    return selected


def refresh_studies(only_id: int | None = None) -> int:
    """Re-run frozen definitions without changing their filters."""
    studies = studies_frame()
    if only_id is not None and not studies.empty: studies = studies[studies.id.eq(only_id)]
    if studies.empty: return 0
    events = historical_events(passive_event_dataset())
    updated = 0
    for row in studies.itertuples():
        rule = row.rule; selected = _filter(events, rule)
        trades = simulate_history(selected, stop_atr=float(rule["stop_atr"]), rr_ratio=float(rule["rr_ratio"]),
                                  trade_value=float(rule.get("trade_value", 1000)), target_mode=rule["target_mode"])
        overall = performance(trades); _, later = chronological_validation(trades)
        result = {"trades": overall["trades"], "win_rate": overall["win_rate"],
                  "expectancy_r": overall["expectancy_r"], "pnl": overall["pnl"],
                  "max_drawdown": overall["max_drawdown"], "later_trades": later["trades"],
                  "later_win_rate": later["win_rate"], "later_expectancy_r": later["expectancy_r"]}
        with _connect() as conn:
            conn.execute("UPDATE saved_strategy_studies SET last_updated=?,result_json=? WHERE id=?",
                         (datetime.now(timezone.utc).isoformat(), json.dumps(result), int(row.id)))
        updated += 1
    return updated
