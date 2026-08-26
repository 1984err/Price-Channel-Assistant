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


def migrate_existing_alert_strategies() -> int:
    """Recover frozen setups that predate the Strategy Report table.

    Alert deliveries are deliberately ignored; only the immutable rule that
    originally produced the alert is transferred.
    """
    init_db()
    with _connect() as conn:
        existing_rows = conn.execute("SELECT rule_json FROM saved_strategy_studies").fetchall()
        existing_ids = {json.loads(row[0]).get("legacy_alert_rule_id") for row in existing_rows}
        alerts = conn.execute("SELECT id,name,created_at,rule_json FROM telegram_alert_rules").fetchall()
        inserted = 0
        for alert in alerts:
            if int(alert["id"]) in existing_ids:
                continue
            rule = json.loads(alert["rule_json"])
            rule.setdefault("target_mode", "Fixed ATR target")
            rule.setdefault("trade_value", 1000.0)
            rule["legacy_alert_rule_id"] = int(alert["id"])
            inserted += conn.execute(
                """INSERT INTO saved_strategy_studies
                   (name,created_at,rule_json,last_updated,result_json) VALUES(?,?,?,?,?)""",
                (alert["name"], alert["created_at"], json.dumps(rule), None, "{}"),
            ).rowcount
    return inserted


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
        started = pd.to_datetime(selected.get("started_at"), utc=True, errors="coerce")
        forward_events = selected[started.ge(pd.to_datetime(row.created_at, utc=True))] if started is not None else selected.iloc[0:0]
        forward_trades = simulate_history(
            forward_events, stop_atr=float(rule["stop_atr"]), rr_ratio=float(rule["rr_ratio"]),
            trade_value=float(rule.get("trade_value", 1000)), target_mode=rule.get("target_mode", "Fixed ATR target"),
        )
        forward = performance(forward_trades)
        result = {"trades": overall["trades"], "win_rate": overall["win_rate"],
                  "expectancy_r": overall["expectancy_r"], "pnl": overall["pnl"],
                  "max_drawdown": overall["max_drawdown"], "later_trades": later["trades"],
                  "later_win_rate": later["win_rate"], "later_expectancy_r": later["expectancy_r"],
                  "forward_trades": forward["trades"], "forward_win_rate": forward["win_rate"],
                  "forward_expectancy_r": forward["expectancy_r"], "forward_pnl": forward["pnl"],
                  "forward_ambiguous": forward["ambiguous"], "forward_unresolved": forward["unresolved"]}
        with _connect() as conn:
            conn.execute("UPDATE saved_strategy_studies SET last_updated=?,result_json=? WHERE id=?",
                         (datetime.now(timezone.utc).isoformat(), json.dumps(result), int(row.id)))
        updated += 1
    return updated
