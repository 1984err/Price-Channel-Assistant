from __future__ import annotations

import json
from typing import Any

import pandas as pd

from quant_workflow import (experiments_frame, live_validation_frame, specifications_frame)
from study_notifications import notification_enabled, trade_definition_status
from study_registry import studies_frame


def _paper_summary(specification_id: int) -> dict[str, Any]:
    records = live_validation_frame(specification_id)
    if records.empty:
        return {"signals": 0, "completed": 0, "open": 0, "wins": 0,
                "win_rate": None, "average_net_return": None, "market_days": 0, "measured":0,"unresolved":0}
    signals = records[(records.event_type == "Signal recorded") & (records.source == "automatic")].copy()
    outcomes = records[(records.event_type == "Outcome recorded") & (records.source == "automatic")].copy()
    parsed_outcomes = []
    for row in outcomes.itertuples():
        payload = json.loads(row.payload_json or "{}")
        parsed_outcomes.append({"signal_key": row.signal_key, "result": payload.get("result"),
                                "net_return": payload.get("net_return")})
    outcome_frame = pd.DataFrame(parsed_outcomes)
    completed_keys = set(outcome_frame.signal_key) if not outcome_frame.empty else set()
    returns = (pd.to_numeric(outcome_frame.net_return, errors="coerce").dropna()
               if not outcome_frame.empty else pd.Series(dtype=float))
    signal_days = []
    for row in signals.itertuples():
        payload = json.loads(row.payload_json or "{}")
        stamp = pd.to_datetime(payload.get("signal_at"), utc=True, errors="coerce")
        if pd.notna(stamp):
            signal_days.append(stamp.date())
    return {
        "signals": int(len(signals)), "completed": int(len(completed_keys)),
        "measured":int(len(returns)),"unresolved":int(len(completed_keys)-len(returns)),
        "open": int(len(set(signals.signal_key).difference(completed_keys))),
        "wins": int((returns > 0).sum()),
        "win_rate": None if returns.empty else float((returns > 0).mean()),
        "average_net_return": None if returns.empty else float(returns.mean()),
        "market_days": len(set(signal_days)),
    }


def _paper_text(summary: dict[str, Any]) -> str:
    if not summary["signals"]:
        return "No automatic paper signals have been recorded yet."
    if not summary["completed"]:
        return f"{summary['signals']} paper signal(s) recorded; {summary['open']} remain open."
    if summary['average_net_return'] is None:
        return f"No measured paper outcomes. {summary['unresolved']} ended without a measured return; {summary['open']} remain open."
    return (f"{summary['measured']} measured paper outcomes · {summary['win_rate']:.0%} positive · "
            f"{summary['average_net_return'] * 100:+.2f}% average after modeled costs · "
            f"{summary['unresolved']} without measured returns · {summary['open']} open. Descriptive paper results; no forward confirmation claim.")


def research_board_records() -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    specialized = studies_frame()
    for row in specialized.itertuples():
        decision = ("Continue prospective testing" if row.status == "Primary lead" else
                    "Stop" if row.status == "Retired" else "Continue collecting")
        records.append({
            "key": row.study_key, "name": row.name, "kind": "Built-in research",
            "thesis": row.thesis, "state": row.status,
            "answer": "Ended — no further observations" if row.status == "Retired" else row.result,
            "evidence": row.evidence,
            "performance": "Not reported under the shared study standard",
            "comparison": "See the dedicated study report",
            "stability": "Still being measured prospectively",
            "decision": decision, "reason": row.notes,
            "paper": "See the dedicated study page", "alert": "No trade-alert preset",
            "page_path": row.page_path,
        })
    frozen = specifications_frame()
    all_experiments = experiments_frame()
    for row in frozen.itertuples():
        definition = json.loads(row.specification_json)
        runs = all_experiments[all_experiments.specification_id == int(row.id)]
        result = json.loads(runs.iloc[0].result_json) if not runs.empty else {}
        report = result.get("plain_language_report") or {}
        paper = _paper_summary(int(row.id))
        alert_allowed, alert_reason = trade_definition_status(int(row.id))
        records.append({
            "key": f"spec-{int(row.id)}", "name": definition.get("name", "Unnamed study"),
            "kind": f"Frozen version #{int(row.id)}", "thesis": definition.get("thesis", ""),
            "state": row.current_state or "Frozen",
            "answer": report.get("How dependable is it?", "Not evaluated yet"),
            "evidence": report.get("What happened", "No completed historical report yet."),
            "performance": report.get("Performance after costs", "Not available"),
            "comparison": report.get("Difference from ordinary behavior", "Not available"),
            "stability": report.get("Stability over time", "Not available"),
            "decision": report.get("Decision", "Run the frozen test"),
            "reason": report.get("Why", result.get("decision_reason", "Waiting for a completed report.")),
            "paper": _paper_text(paper),
            "alert": ("Enabled" if notification_enabled(int(row.id)) else "Available but off")
                     if alert_allowed else alert_reason,
            "page_path": "pages/New_Study.py", "specification_id": int(row.id),
            "paper_summary": paper,
        })
    order = {"Live validation": 0, "Primary lead": 1, "Historical research": 2,
             "Frozen": 3, "Validating": 4, "Prospective collection": 5,
             "Preliminary": 6, "Stopped": 7, "Retired": 8, "Data blocked": 9}
    return sorted(records, key=lambda item: (order.get(str(item["state"]), 20), item["name"]))
