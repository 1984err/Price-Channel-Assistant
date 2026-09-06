from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any, Iterable

import numpy as np
import pandas as pd

import journal
from study_modules import (engine_keys, get_study_module, historical_engine_keys,
                           prospective_engine_keys)


SPEC_VERSION = 2
ALLOWED_ENGINES = engine_keys()
PROSPECTIVE_ONLY_ENGINES = prospective_engine_keys()
HISTORICAL_UNIVERSAL_ENGINES = historical_engine_keys()
ALLOWED_TIMEFRAMES = {"15m", "1h", "4h", "8h", "1d", "Multiple timeframes"}
VERDICTS = {"No evidence", "Weak evidence", "Promising but unconfirmed", "Prospectively supported"}


@dataclass(frozen=True)
class StudySpecification:
    study_key: str
    name: str
    family_key: str
    thesis: str
    engine: str
    markets: tuple[str, ...]
    timeframe: str
    event: dict[str, Any]
    conditions: tuple[dict[str, Any], ...]
    outcome: dict[str, Any]
    control: dict[str, Any]
    costs: dict[str, float]
    discovery_fraction: float = 0.67
    minimum_events: int = 100
    minimum_market_days: int = 20
    maximum_family_tests: int = 12
    stopping_rules: dict[str, Any] = field(default_factory=dict)
    independent_evidence_unit: str = "asset_class_time_block"
    cluster_window: str = "4h"
    missing_data_policy: str = "reject_event"
    validation_scheme: dict[str, Any] = field(default_factory=lambda: {
        "method": "anchored_walk_forward", "folds": 3, "embargo_bars": 1,
    })
    specification_version: int = SPEC_VERSION

    def canonical(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["markets"] = list(self.markets)
        payload["conditions"] = list(self.conditions)
        return payload

    @property
    def fingerprint(self) -> str:
        raw = json.dumps(self.canonical(), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def init_workflow_db() -> None:
    journal.init_db()
    with journal._connect() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS study_specifications (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT NOT NULL,
                study_key TEXT NOT NULL,
                family_key TEXT NOT NULL,
                version INTEGER NOT NULL,
                fingerprint TEXT NOT NULL UNIQUE,
                specification_json TEXT NOT NULL,
                source_proposal_id INTEGER,
                UNIQUE(study_key, version)
            );
            CREATE TABLE IF NOT EXISTS study_state_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT NOT NULL,
                specification_id INTEGER NOT NULL,
                state TEXT NOT NULL,
                reason TEXT NOT NULL,
                actor TEXT NOT NULL,
                FOREIGN KEY(specification_id) REFERENCES study_specifications(id)
            );
            CREATE TABLE IF NOT EXISTS experiment_ledger (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT NOT NULL,
                specification_id INTEGER NOT NULL,
                stage TEXT NOT NULL,
                run_fingerprint TEXT NOT NULL UNIQUE,
                result_json TEXT NOT NULL,
                verdict TEXT NOT NULL,
                FOREIGN KEY(specification_id) REFERENCES study_specifications(id)
            );
            CREATE TABLE IF NOT EXISTS feature_search_ledger (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                specification_id INTEGER NOT NULL,
                search_fingerprint TEXT NOT NULL UNIQUE,
                purpose TEXT NOT NULL,
                features_json TEXT NOT NULL,
                search_budget INTEGER NOT NULL,
                status TEXT NOT NULL,
                result_json TEXT NOT NULL DEFAULT '{}',
                touched_holdout INTEGER NOT NULL DEFAULT 0,
                FOREIGN KEY(specification_id) REFERENCES study_specifications(id)
            );
            CREATE TABLE IF NOT EXISTS market_universe_snapshots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                captured_at TEXT NOT NULL,
                market TEXT NOT NULL,
                asset_class TEXT,
                day_volume REAL,
                eligible INTEGER NOT NULL,
                UNIQUE(captured_at, market)
            );
            CREATE TABLE IF NOT EXISTS live_validation_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT NOT NULL,
                specification_id INTEGER NOT NULL,
                signal_key TEXT NOT NULL,
                event_type TEXT NOT NULL,
                source TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                UNIQUE(signal_key, event_type, created_at),
                FOREIGN KEY(specification_id) REFERENCES study_specifications(id)
            );
            CREATE TABLE IF NOT EXISTS workflow_jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                specification_id INTEGER NOT NULL,
                status TEXT NOT NULL,
                pid INTEGER,
                message TEXT NOT NULL DEFAULT '',
                FOREIGN KEY(specification_id) REFERENCES study_specifications(id)
            );
            CREATE TABLE IF NOT EXISTS prospective_flow_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT NOT NULL,
                specification_id INTEGER NOT NULL,
                event_key TEXT NOT NULL UNIQUE,
                market TEXT NOT NULL,
                event_kind TEXT NOT NULL,
                opened_at TEXT NOT NULL,
                due_at TEXT NOT NULL,
                direction TEXT NOT NULL,
                entry_price REAL NOT NULL,
                trigger_value REAL,
                context_json TEXT NOT NULL,
                FOREIGN KEY(specification_id) REFERENCES study_specifications(id)
            );
            CREATE TABLE IF NOT EXISTS prospective_flow_observations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT NOT NULL,
                event_id INTEGER NOT NULL,
                observed_at TEXT NOT NULL,
                price REAL NOT NULL,
                directional_return_bps REAL NOT NULL,
                is_final INTEGER NOT NULL DEFAULT 0,
                features_json TEXT NOT NULL,
                UNIQUE(event_id, observed_at),
                FOREIGN KEY(event_id) REFERENCES prospective_flow_events(id)
            );
            CREATE TABLE IF NOT EXISTS prospective_flow_event_summaries (
                event_id INTEGER PRIMARY KEY,
                summarized_at TEXT NOT NULL,
                observation_count INTEGER NOT NULL,
                first_observed_at TEXT,
                last_observed_at TEXT,
                first_price REAL,
                last_price REAL,
                best_move_bps REAL,
                worst_move_bps REAL,
                final_return_bps REAL,
                completed INTEGER NOT NULL DEFAULT 0,
                return_5m_bps REAL,
                return_15m_bps REAL,
                return_30m_bps REAL,
                return_60m_bps REAL,
                path_json TEXT NOT NULL DEFAULT '[]',
                FOREIGN KEY(event_id) REFERENCES prospective_flow_events(id)
            );
            CREATE INDEX IF NOT EXISTS idx_spec_family ON study_specifications(family_key, id);
            CREATE INDEX IF NOT EXISTS idx_state_spec ON study_state_events(specification_id, id);
            CREATE INDEX IF NOT EXISTS idx_experiment_spec ON experiment_ledger(specification_id, id);
            CREATE INDEX IF NOT EXISTS idx_feature_search_spec ON feature_search_ledger(specification_id, id);
            CREATE INDEX IF NOT EXISTS idx_live_signal ON live_validation_events(signal_key, id);
            CREATE INDEX IF NOT EXISTS idx_flow_event_spec ON prospective_flow_events(specification_id, opened_at);
            CREATE INDEX IF NOT EXISTS idx_flow_obs_event ON prospective_flow_observations(event_id, id);
            """
        )


def validate_specification(spec: StudySpecification) -> list[str]:
    errors: list[str] = []
    def number(value: Any, default: float) -> float:
        try:
            return float(value)
        except (TypeError, ValueError):
            return default
    module = get_study_module(spec.engine)
    if module is None:
        errors.append("The requested research engine is not supported.")
    if spec.timeframe not in ALLOWED_TIMEFRAMES:
        errors.append("The timeframe is not supported.")
    if spec.timeframe == "Multiple timeframes" and module and module.accepts_new_studies:
        errors.append("Reusable price engines require one frozen timeframe per specification.")
    if not spec.study_key.strip() or not spec.family_key.strip() or not spec.name.strip():
        errors.append("Study name, key and experiment family are required.")
    if len(spec.thesis.strip()) < 20:
        errors.append("The thesis is not precise enough to freeze.")
    if not spec.markets:
        errors.append("At least one market or the ALL_ELIGIBLE marker is required.")
    if not spec.event:
        errors.append("A machine-readable event definition is required.")
    supported_operators = {">", ">=", "<", "<=", "=", "==", "eq", "between"}
    if any(not isinstance(getattr(spec, name), dict) for name in ('event', 'outcome', 'control', 'costs', 'validation_scheme')):
        return errors + ["Event, outcome, comparison, costs and validation must be structured objects."]
    if not isinstance(spec.conditions, (tuple, list)) or any(not isinstance(c, dict) for c in spec.conditions):
        return errors + ["Conditions must be a list of field/operator/value objects; clarify the proposal before freezing."]
    if module:
        errors.extend(module.validate(spec))
    for condition in spec.conditions:
        if not condition.get("field") or str(condition.get("operator") or "").lower() not in supported_operators:
            errors.append("Every condition requires an available field and supported comparison operator.")
        if "value" not in condition:
            errors.append("Every condition requires an explicit comparison value.")
    if (module is None or module.execution_mode != "prospective") and not spec.outcome.get("horizon_bars"):
        errors.append("The outcome must define a positive time horizon.")
    if module and module.execution_mode == "historical":
        for field_name, label in (("horizon_bars", "horizon"), ("target_atr", "target"),
                                  ("stop_atr", "stop")):
            if number(spec.outcome.get(field_name, 0), 0) <= 0:
                errors.append(f"Historical studies require a positive frozen {label}.")
    if not spec.control:
        errors.append("A matched-control definition is required.")
    if not 0.5 <= spec.discovery_fraction <= 0.8:
        errors.append("Discovery allocation must be between 50% and 80%.")
    if spec.minimum_events < 30 or spec.minimum_market_days < 5:
        errors.append("Minimum evidence is below the research floor.")
    if spec.maximum_family_tests < 1:
        errors.append("The experiment family must have a positive test budget.")
    if spec.independent_evidence_unit != "asset_class_time_block":
        errors.append("Independent evidence must use market-wide asset-class time blocks.")
    try:
        if pd.Timedelta(spec.cluster_window) < pd.Timedelta("1h"):
            errors.append("The correlation-cluster window must be at least one hour.")
    except (TypeError, ValueError):
        errors.append("The correlation-cluster window is invalid.")
    if spec.missing_data_policy not in {"reject_event", "block_study"}:
        errors.append("Missing required evidence must reject the event or block the study.")
    scheme = spec.validation_scheme or {}
    if scheme.get("method") != "anchored_walk_forward":
        errors.append("Validation must use anchored walk-forward testing.")
    try:
        folds = int(scheme.get("folds", 0))
        embargo = int(scheme.get("embargo_bars", -1))
        if folds < 2 or folds > 6:
            errors.append("Walk-forward validation requires two to six chronological folds.")
        if embargo < 1:
            errors.append("Walk-forward validation requires at least one embargo bar.")
    except (TypeError, ValueError):
        errors.append("Walk-forward folds and embargo must be whole numbers.")
    for name in ("fee_bps", "slippage_bps", "funding_bps"):
        if name == "funding_bps" and name not in spec.costs:
            continue
        if number(spec.costs.get(name, -1), -1) < 0:
            errors.append(f"{name.replace('_', ' ').title()} must be explicitly defined and non-negative.")
    return errors


def save_frozen_specification(spec: StudySpecification, source_proposal_id: int | None = None,
                              actor: str = "User confirmation") -> int:
    errors = validate_specification(spec)
    if errors:
        raise ValueError(" ".join(errors))
    init_workflow_db()
    with journal._connect() as conn:
        family_count = int(conn.execute(
            "SELECT COUNT(*) FROM study_specifications WHERE family_key=?", (spec.family_key,)
        ).fetchone()[0])
        search_count = int(conn.execute(
            """SELECT COALESCE(SUM(f.search_budget),0)
               FROM feature_search_ledger f JOIN study_specifications s ON s.id=f.specification_id
               WHERE s.family_key=?""", (spec.family_key,),
        ).fetchone()[0])
        if family_count + search_count >= spec.maximum_family_tests:
            raise ValueError("This experiment family has reached its predefined testing budget.")
        next_version = int(conn.execute(
            "SELECT COALESCE(MAX(version),0)+1 FROM study_specifications WHERE study_key=?", (spec.study_key,)
        ).fetchone()[0])
        payload = spec.canonical()
        payload["version"] = next_version
        cursor = conn.execute(
            """INSERT INTO study_specifications
               (created_at,study_key,family_key,version,fingerprint,specification_json,source_proposal_id)
               VALUES (?,?,?,?,?,?,?)""",
            (datetime.now(timezone.utc).isoformat(), spec.study_key, spec.family_key, next_version,
             spec.fingerprint, json.dumps(payload, sort_keys=True), source_proposal_id),
        )
        spec_id = int(cursor.lastrowid)
        conn.execute(
            """INSERT INTO study_state_events
               (created_at,specification_id,state,reason,actor) VALUES (?,?,?,?,?)""",
            (datetime.now(timezone.utc).isoformat(), spec_id, "Frozen",
             "The definition passed deterministic validation and was confirmed before testing.", actor),
        )
    return spec_id


def latest_state(specification_id: int) -> str:
    init_workflow_db()
    with journal._connect() as conn:
        row = conn.execute(
            "SELECT state FROM study_state_events WHERE specification_id=? ORDER BY id DESC LIMIT 1",
            (int(specification_id),),
        ).fetchone()
    return str(row[0]) if row else "Unknown"


def append_state(specification_id: int, state: str, reason: str, actor: str = "Research system") -> int:
    allowed = {"Frozen", "Data blocked", "Historical research", "Prospective collection",
               "Stopped", "Live validation", "Retired"}
    if state not in allowed or not reason.strip():
        raise ValueError("A supported state and reason are required.")
    init_workflow_db()
    with journal._connect() as conn:
        cursor = conn.execute(
            "INSERT INTO study_state_events(created_at,specification_id,state,reason,actor) VALUES (?,?,?,?,?)",
            (datetime.now(timezone.utc).isoformat(), int(specification_id), state, reason.strip(), actor),
        )
    return int(cursor.lastrowid)


def assess_data_readiness(spec: StudySpecification, coverage: dict[str, Any]) -> dict[str, Any]:
    fields = set(coverage.get("fields") or [])
    required = set(spec.event.get("required_fields") or ["open", "high", "low", "close", "volume"])
    required.update(item.get("field") for item in spec.conditions if item.get("field"))
    required.discard(None)
    missing = sorted(required.difference(fields))
    start, end = coverage.get("start"), coverage.get("end")
    bars = int(coverage.get("bars") or 0)
    missing_pct = float(coverage.get("missing_percent") or 0)
    aligned = bool(coverage.get("timestamps_aligned", False))
    estimated_events = int(coverage.get("estimated_events") or 0)
    historical_orderflow = bool(coverage.get("historical_orderflow", False))
    needs_flow = bool(required.intersection({"orderflow", "book_depth", "taker_imbalance"}))
    blockers = []
    if missing:
        blockers.append("Missing required fields: " + ", ".join(missing))
    if bars < max(spec.minimum_events * 3, 200):
        blockers.append("Historical coverage is too short for the minimum event target.")
    if missing_pct > 2:
        blockers.append("More than 2% of the expected candles are missing.")
    if not aligned:
        blockers.append("Market timestamps have not passed alignment checks.")
    if needs_flow and not historical_orderflow:
        blockers.append("The thesis requires order flow that is available only prospectively.")
    if estimated_events and estimated_events < spec.minimum_events:
        blockers.append("The estimated event count is below the frozen minimum.")
    mode = "Prospective only" if needs_flow and not historical_orderflow else "Historical and prospective"
    return {"ready": not blockers, "mode": mode, "blockers": blockers, "required_fields": sorted(required),
            "available_fields": sorted(fields), "period": {"start": start, "end": end}, "bars": bars,
            "missing_percent": missing_pct, "timestamps_aligned": aligned,
            "estimated_events": estimated_events}


def record_universe_snapshot(markets: Iterable[dict[str, Any]], captured_at: str | None = None) -> int:
    init_workflow_db()
    captured = captured_at or datetime.now(timezone.utc).replace(second=0, microsecond=0).isoformat()
    rows = [(captured, str(item["symbol"]), item.get("asset_class"),
             float(item.get("day_notional_volume") or 0), int(bool(item.get("eligible", True)))) for item in markets]
    with journal._connect() as conn:
        conn.executemany(
            """INSERT OR IGNORE INTO market_universe_snapshots
               (captured_at,market,asset_class,day_volume,eligible) VALUES (?,?,?,?,?)""", rows,
        )
    return len(rows)


def benjamini_hochberg(p_values: Iterable[float]) -> list[float]:
    values = np.asarray(list(p_values), dtype=float)
    if len(values) == 0:
        return []
    order = np.argsort(values)
    ranked = values[order]
    adjusted = ranked * len(values) / np.arange(1, len(values) + 1)
    adjusted = np.minimum.accumulate(adjusted[::-1])[::-1].clip(0, 1)
    result = np.empty_like(adjusted)
    result[order] = adjusted
    return result.tolist()


def cluster_independent_events(events: pd.DataFrame, window: str = "4h") -> pd.DataFrame:
    if events.empty:
        return events.copy()
    frame = events.copy()
    times = pd.to_datetime(frame["event_at"], utc=True, errors="coerce")
    frame = frame.loc[times.notna()].copy()
    times = times.loc[times.notna()]
    frame["cluster_at"] = times.dt.floor(window)
    if "asset_class" not in frame:
        frame["asset_class"] = "unknown"
    frame["independence_cluster"] = frame.asset_class.astype(str) + "|" + frame.cluster_at.astype(str)
    return frame


def chronological_split(events: pd.DataFrame, discovery_fraction: float) -> tuple[pd.DataFrame, pd.DataFrame]:
    if events.empty:
        return events.copy(), events.copy()
    frame = events.copy()
    frame["event_at"] = pd.to_datetime(frame.event_at, utc=True, errors="coerce")
    frame = frame.dropna(subset=["event_at"]).sort_values("event_at")
    unique_days = pd.Series(frame.event_at.dt.floor("D").unique()).sort_values().tolist()
    cut_index = min(max(int(len(unique_days) * discovery_fraction), 1), max(len(unique_days) - 1, 1))
    cutoff = unique_days[cut_index] if len(unique_days) > 1 else frame.event_at.max()
    return frame[frame.event_at < cutoff].copy(), frame[frame.event_at >= cutoff].copy()


def study_verdict(summary: dict[str, Any], spec: StudySpecification) -> tuple[str, str, str]:
    validation = summary.get("validation") or {}
    control = summary.get("control") or {}
    trades = int(validation.get("events") or 0)
    days = int(validation.get("market_days") or 0)
    net = validation.get("cluster_average_net_return", validation.get("average_net_return"))
    control_net = control.get("cluster_average_net_return", control.get("average_net_return"))
    adjusted_p = validation.get("adjusted_p_value")
    if summary.get("data_blockers"):
        return "No evidence", "Stop", "The required data did not pass the readiness gate."
    if trades < spec.minimum_events or days < spec.minimum_market_days:
        return "Weak evidence", "Continue collecting", "The untouched sample has not reached the frozen evidence minimum."
    clusters = validation.get("independent_clusters")
    minimum_clusters = max(5, min(spec.minimum_market_days, 10))
    if clusters is not None and int(clusters) < minimum_clusters:
        return "Weak evidence", "Continue collecting", "Too many results came from the same market periods to count as independent evidence."
    if net is None or control_net is None:
        return "No evidence", "Stop", "The test could not calculate comparable net outcomes."
    if net <= 0:
        return "No evidence", "Stop", "The untouched result was not positive after modeled costs."
    if net <= control_net:
        return "No evidence", "Stop", "The setup did not improve on comparable ordinary market behavior."
    if adjusted_p is None or float(adjusted_p) > .10:
        return "Weak evidence", "Stop or redesign", "The apparent improvement did not survive the experiment-family penalty."
    confidence_high = validation.get("cluster_confidence_high")
    confidence_low = validation.get("cluster_confidence_low")
    if confidence_high is not None and float(confidence_high) <= 0:
        return "No evidence", "Stop", "The uncertainty range remained at or below break-even after costs."
    if confidence_low is not None and float(confidence_low) <= 0:
        return "Weak evidence", "Continue collecting", "The result was positive, but its independent-period uncertainty range still included no advantage."
    folds = summary.get("walk_forward") or []
    if len(folds) >= 2:
        positive = 0
        for fold in folds:
            event_fold, control_fold = fold.get("validation") or {}, fold.get("control") or {}
            event_net = event_fold.get("cluster_average_net_return", event_fold.get("average_net_return"))
            ordinary_net = control_fold.get("cluster_average_net_return", control_fold.get("average_net_return"))
            if event_net is not None and ordinary_net is not None and float(event_net) > float(ordinary_net):
                positive += 1
        if positive * 2 <= len(folds):
            return "Weak evidence", "Stop or redesign", "The apparent advantage did not repeat across most later time periods."
    if summary.get("exposure_blockers"):
        return "Weak evidence", "Redesign on fresh data", "This period was already inspected in related research. It cannot be called untouched confirmation."
    prospective = summary.get("prospective") or {}
    if prospective:
        return "Weak evidence", "Review a forward contract", "Live paper averages alone cannot confirm this relationship. Use a frozen comparison with controls, a useful difference, missing-data checks and a scheduled decision."
    return "Promising but unconfirmed", "Begin live validation", "The setup beat its control in untouched history but still needs live paper evidence."


def plain_language_report(summary: dict[str, Any], spec: StudySpecification) -> dict[str, str]:
    verdict, decision, reason = study_verdict(summary, spec)
    validation, control = summary.get("validation") or {}, summary.get("control") or {}
    average = validation.get("cluster_average_net_return", validation.get("average_net_return"))
    control_average = control.get("cluster_average_net_return", control.get("average_net_return"))
    low, high = validation.get("cluster_confidence_low"), validation.get("cluster_confidence_high")
    range_text = ("Not enough independent periods yet" if low is None or high is None else
                  f"The plausible average range was {low * 100:+.2f}% to {high * 100:+.2f}% per event.")
    performance = ("Unavailable" if average is None else f"{average * 100:+.2f}% average after modeled costs")
    comparison = ("Unavailable" if average is None or control_average is None else
                  f"{(average - control_average) * 100:+.2f}% versus comparable ordinary periods")
    folds = summary.get("walk_forward") or []
    positive_folds = 0
    for fold in folds:
        event_fold, control_fold = fold.get("validation") or {}, fold.get("control") or {}
        event_net = event_fold.get("cluster_average_net_return", event_fold.get("average_net_return"))
        ordinary_net = control_fold.get("cluster_average_net_return", control_fold.get("average_net_return"))
        if event_net is not None and ordinary_net is not None and float(event_net) > float(ordinary_net):
            positive_folds += 1
    return {
        "What was tested": spec.thesis,
        "What happened": (f"The later test contained {int(validation.get('events') or 0)} events across "
                          f"{int(validation.get('market_days') or 0)} market days, representing "
                          f"{int(validation.get('independent_clusters') or 0)} independent market periods."),
        "Performance after costs": performance,
        "Difference from ordinary behavior": comparison,
        "Uncertainty": range_text,
        "Stability over time": (f"Beat ordinary behavior in {positive_folds} of {len(folds)} later chronological periods."
                                if folds else "Walk-forward periods were not available."),
        "Did it beat ordinary behavior?": "Yes" if (average is not None and control_average is not None and average > control_average) else "No clear improvement",
        "Did costs remove it?": "No" if float(average or 0) > 0 else "Yes or the result was inconclusive",
        "How dependable is it?": verdict,
        "Decision": decision,
        "Why": reason,
        "What would change the decision": str(spec.stopping_rules.get("evidence_to_advance") or "More untouched independent evidence that beats the frozen control after costs."),
    }


def record_experiment(specification_id: int, stage: str, result: dict[str, Any], verdict: str) -> int:
    if verdict not in VERDICTS:
        raise ValueError("Unsupported experiment verdict")
    init_workflow_db()
    raw = json.dumps({"specification_id": specification_id, "stage": stage, "result": result},
                     sort_keys=True, default=str)
    fingerprint = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    with journal._connect() as conn:
        cursor = conn.execute(
            """INSERT INTO experiment_ledger
               (created_at,specification_id,stage,run_fingerprint,result_json,verdict)
               VALUES (?,?,?,?,?,?)""",
            (datetime.now(timezone.utc).isoformat(), int(specification_id), stage, fingerprint,
             json.dumps(result, sort_keys=True, default=str), verdict),
        )
    return int(cursor.lastrowid)


def register_feature_search(specification_id: int, purpose: str, features: Iterable[str],
                            search_budget: int) -> int:
    """Freeze a bounded discovery search before it is allowed to inspect outcomes."""
    if not purpose.strip() or search_budget < 1:
        raise ValueError("A search purpose and positive comparison budget are required.")
    selected = tuple(sorted({str(feature).strip() for feature in features if str(feature).strip()}))
    if not selected:
        raise ValueError("At least one eligible causal feature is required.")
    spec = load_specification(specification_id)
    init_workflow_db()
    with journal._connect() as conn:
        family_versions = int(conn.execute(
            "SELECT COUNT(*) FROM study_specifications WHERE family_key=?", (spec.family_key,),
        ).fetchone()[0])
        used = int(conn.execute(
            """SELECT COALESCE(SUM(f.search_budget),0)
               FROM feature_search_ledger f JOIN study_specifications s ON s.id=f.specification_id
               WHERE s.family_key=?""", (spec.family_key,),
        ).fetchone()[0])
        if family_versions + used + int(search_budget) > spec.maximum_family_tests:
            raise ValueError("This study's frozen feature-search budget would be exceeded.")
        # Purpose text cannot make an already-attempted feature family look new.
        payload = {"specification_id": int(specification_id), "features": selected,
                   "method": "bounded_causal_discovery_v1"}
        fingerprint = hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()
        if conn.execute("SELECT 1 FROM feature_search_ledger WHERE search_fingerprint=?", (fingerprint,)).fetchone():
            raise ValueError("This exact measurement search has already been recorded for the frozen study.")
        now = datetime.now(timezone.utc).isoformat()
        cursor = conn.execute(
            """INSERT INTO feature_search_ledger
               (created_at,updated_at,specification_id,search_fingerprint,purpose,features_json,
                search_budget,status,result_json,touched_holdout)
               VALUES (?,?,?,?,?,?,?,'Frozen','{}',0)""",
            (now, now, int(specification_id), fingerprint, purpose.strip(), json.dumps(selected),
             int(search_budget)),
        )
    return int(cursor.lastrowid)


def finish_feature_search(search_id: int, status: str, result: dict[str, Any], *,
                          touched_holdout: bool = False) -> None:
    if status not in {"Rejected", "Candidate hypothesis", "Inconclusive"}:
        raise ValueError("Unsupported feature-search result.")
    if touched_holdout:
        raise ValueError("Discovery searches cannot inspect or modify future holdout evidence.")
    init_workflow_db()
    with journal._connect() as conn:
        row = conn.execute("SELECT status FROM feature_search_ledger WHERE id=?", (int(search_id),)).fetchone()
        if not row or row[0] != "Frozen":
            raise ValueError("The frozen search was not found or was already completed.")
        conn.execute(
            """UPDATE feature_search_ledger SET updated_at=?,status=?,result_json=?,touched_holdout=0
               WHERE id=?""",
            (datetime.now(timezone.utc).isoformat(), status,
             json.dumps(result, sort_keys=True, default=str), int(search_id)),
        )


def feature_searches_frame(specification_id: int | None = None) -> pd.DataFrame:
    init_workflow_db()
    with journal._connect() as conn:
        if specification_id is None:
            return pd.read_sql_query("SELECT * FROM feature_search_ledger ORDER BY id DESC", conn)
        return pd.read_sql_query(
            "SELECT * FROM feature_search_ledger WHERE specification_id=? ORDER BY id DESC",
            conn, params=(int(specification_id),),
        )


def record_live_signal(specification_id: int, signal_key: str, source: str,
                       payload: dict[str, Any]) -> int:
    if source not in {"automatic", "manual"}:
        raise ValueError("Live paper source must be automatic or manual")
    required = {"market", "timeframe", "direction", "signal_at", "entry", "stop", "target", "expires_at"}
    missing = sorted(required.difference(payload))
    if missing:
        raise ValueError("Missing live paper fields: " + ", ".join(missing))
    try:
        signal_time, expires_time = pd.Timestamp(payload['signal_at']), pd.Timestamp(payload['expires_at'])
        valid_times = signal_time.tzinfo is not None and expires_time.tzinfo is not None and expires_time > signal_time
        prices = [float(payload[k]) for k in ('entry','stop','target')]
    except (ValueError,TypeError):
        raise ValueError('Paper entries require valid timezone-aware timestamps and positive prices.') from None
    if not valid_times or not all(np.isfinite(p) and p>0 for p in prices) or payload['direction'] not in {'long','short'}:
        raise ValueError('Paper entries require an expiry after entry, positive prices and a long/short direction.')
    if latest_state(specification_id) != "Live validation":
        raise ValueError("The frozen study has not been approved for live validation.")
    init_workflow_db()
    with journal._connect() as conn:
        cursor = conn.execute(
            """INSERT INTO live_validation_events
               (created_at,specification_id,signal_key,event_type,source,payload_json)
               VALUES (?,?,?,?,?,?)""",
            (datetime.now(timezone.utc).isoformat(), int(specification_id), signal_key, "Signal recorded",
             source, json.dumps(payload, sort_keys=True, default=str)),
        )
    return int(cursor.lastrowid)


def append_live_outcome(specification_id: int, signal_key: str, source: str,
                        outcome: dict[str, Any]) -> int:
    if source not in {"automatic", "manual"}:
        raise ValueError("Live paper source must be automatic or manual")
    init_workflow_db()
    with journal._connect() as conn:
        signal = conn.execute(
            """SELECT payload_json FROM live_validation_events WHERE specification_id=? AND signal_key=?
               AND event_type='Signal recorded' AND source=?""", (specification_id, signal_key, source)
        ).fetchone()
        if not signal:
            raise ValueError("The original live paper signal was not found.")
        definition = json.loads(signal[0])
        if outcome.get("exit_at") is not None:
            try:
                exit_at = pd.Timestamp(outcome["exit_at"])
            except (TypeError,ValueError):
                raise ValueError('The exit requires a valid timezone-aware timestamp.') from None
            if exit_at.tzinfo is None or pd.isna(exit_at):
                raise ValueError('The exit requires a valid timezone-aware timestamp.')
            if not pd.Timestamp(definition["signal_at"]) <= exit_at <= pd.Timestamp(definition["expires_at"]):
                raise ValueError("An outcome cannot use a price outside the declared signal interval.")
        elif outcome.get("net_return") is not None:
            raise ValueError("A measured return requires an in-window exit timestamp.")
        if outcome.get('net_return') is not None and not np.isfinite(float(outcome['net_return'])):
            raise ValueError('A measured return must be finite; missing is not zero.')
        cursor = conn.execute(
            """INSERT INTO live_validation_events
               (created_at,specification_id,signal_key,event_type,source,payload_json)
               VALUES (?,?,?,?,?,?)""",
            (datetime.now(timezone.utc).isoformat(), int(specification_id), signal_key, "Outcome recorded",
             source, json.dumps(outcome, sort_keys=True, default=str)),
        )
    return int(cursor.lastrowid)


def specifications_frame() -> pd.DataFrame:
    init_workflow_db()
    with journal._connect() as conn:
        return pd.read_sql_query(
            """SELECT s.*, (SELECT state FROM study_state_events e WHERE e.specification_id=s.id
               ORDER BY e.id DESC LIMIT 1) AS current_state
               FROM study_specifications s ORDER BY s.id DESC""", conn)


def load_specification(specification_id: int) -> StudySpecification:
    init_workflow_db()
    with journal._connect() as conn:
        row = conn.execute("SELECT specification_json FROM study_specifications WHERE id=?",
                           (int(specification_id),)).fetchone()
    if not row:
        raise ValueError("The frozen study specification was not found.")
    payload = json.loads(row[0])
    payload.pop("version", None)
    payload["markets"] = tuple(payload.get("markets") or [])
    payload["conditions"] = tuple(payload.get("conditions") or [])
    return StudySpecification(**payload)


def experiments_frame(specification_id: int | None = None) -> pd.DataFrame:
    init_workflow_db()
    with journal._connect() as conn:
        if specification_id is None:
            return pd.read_sql_query("SELECT * FROM experiment_ledger ORDER BY id DESC", conn)
        return pd.read_sql_query("SELECT * FROM experiment_ledger WHERE specification_id=? ORDER BY id DESC",
                                 conn, params=(int(specification_id),))


def start_historical_job(specification_id: int) -> tuple[bool, str]:
    spec = load_specification(specification_id)
    module = get_study_module(spec.engine)
    if module is None or module.execution_mode != "historical":
        return False, "This study module is not connected to the shared historical runner."
    init_workflow_db()
    with journal._connect() as conn:
        active = conn.execute(
            "SELECT id,pid FROM workflow_jobs WHERE specification_id=? AND status IN ('Queued','Running') ORDER BY id DESC LIMIT 1",
            (int(specification_id),)).fetchone()
        if active and active["pid"]:
            from research_service import _pid_alive
            if _pid_alive(int(active["pid"])):
                return False, "Historical research is already running for this frozen version."
            else:
                conn.execute("UPDATE workflow_jobs SET status='Interrupted',updated_at=?,message=? WHERE id=?",
                             (datetime.now(timezone.utc).isoformat(), "The worker process ended before recording a result.", int(active["id"])))
        now = datetime.now(timezone.utc).isoformat()
        cursor = conn.execute(
            "INSERT INTO workflow_jobs(created_at,updated_at,specification_id,status) VALUES (?,?,?,'Queued')",
            (now, now, int(specification_id)))
        job_id = int(cursor.lastrowid)
    root = Path(__file__).resolve().parent
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    process = subprocess.Popen(
        [sys.executable, str(root / "workflow_runner.py"), str(specification_id), str(job_id)],
        cwd=str(root), creationflags=flags, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    with journal._connect() as conn:
        conn.execute("UPDATE workflow_jobs SET status='Running',pid=?,updated_at=? WHERE id=?",
                     (process.pid, datetime.now(timezone.utc).isoformat(), job_id))
    return True, f"Historical research started as job #{job_id}."


def finish_workflow_job(job_id: int, status: str, message: str) -> None:
    if status not in {"Complete", "Blocked", "Failed", "Interrupted"}:
        raise ValueError("Unsupported workflow job status")
    init_workflow_db()
    with journal._connect() as conn:
        conn.execute("UPDATE workflow_jobs SET status=?,updated_at=?,message=? WHERE id=?",
                     (status, datetime.now(timezone.utc).isoformat(), message, int(job_id)))


def workflow_jobs_frame(specification_id: int | None = None) -> pd.DataFrame:
    init_workflow_db()
    with journal._connect() as conn:
        if specification_id is None:
            return pd.read_sql_query("SELECT * FROM workflow_jobs ORDER BY id DESC", conn)
        return pd.read_sql_query("SELECT * FROM workflow_jobs WHERE specification_id=? ORDER BY id DESC", conn,
                                 params=(int(specification_id),))


def live_validation_frame(specification_id: int | None = None) -> pd.DataFrame:
    init_workflow_db()
    with journal._connect() as conn:
        if specification_id is None:
            return pd.read_sql_query("SELECT * FROM live_validation_events ORDER BY id DESC", conn)
        return pd.read_sql_query(
            "SELECT * FROM live_validation_events WHERE specification_id=? ORDER BY id DESC", conn,
            params=(int(specification_id),))
