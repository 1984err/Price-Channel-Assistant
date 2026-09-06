from __future__ import annotations

from datetime import datetime, timezone
import json
from typing import Any, Callable

import pandas as pd

import journal
from canonical_store import hydrate_context_frame
from hermes_adapter import configured, review_research_director
from research_service import service_status
from focused_channels import STUDY_VERSION
from matched_control_study import experiment_summary
from vwap_twap_audit import latest_report as latest_vwap_twap_report
from barrier_reclaim_audit import latest_report as latest_barrier_reclaim_report
from vwap_zone_audit import latest_report as latest_vwap_zone_report
from vwap_zone_study import study_summary as prospective_vwap_zone_summary
from study_registry import DATA_CATALOG, studies_frame
from study_modules import proposal_engine_catalog
from quant_workflow import (experiments_frame, feature_searches_frame, init_workflow_db,
                            specifications_frame, workflow_jobs_frame)


RESEARCH_MISSION = (
    "Act as an independent quantitative research committee evaluating whether any economically tradable edge exists "
    "in any registered Market Research Hub thesis. The committee owes no loyalty to an indicator, market narrative, existing code, "
    "past effort, or the researcher's preferred explanation. Treat every event definition, outcome, dataset, control, order-flow "
    "features, alert timing, and statistical method as potentially invalid. Identify fatal flaws plainly; distinguish a bad "
    "idea from a testable but poorly designed one; stop low-value work; and propose the smallest rigorous experiment that "
    "could disprove or rescue a worthwhile lead. Only incremental information beyond matched non-boundary behavior that "
    "survives untouched forward testing, realistic costs, latency, and regime changes may be called edge. Treat each "
    "study as a separate mandate: preserve its own prior decisions and controlled-search ledger, do not import another "
    "study's conclusion, and never recommend repeating an already recorded search unless genuinely new evidence changes it."
)
MISSION_VERSION = 6


def init_director_db() -> None:
    from focused_channels import init_focused_db

    init_focused_db()
    init_workflow_db()
    with journal._connect() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS ai_research_reviews (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT NOT NULL,
                evidence_cutoff TEXT NOT NULL,
                previous_cutoff TEXT,
                trigger_json TEXT NOT NULL,
                evidence_json TEXT NOT NULL,
                review_text TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'New',
                study_key TEXT NOT NULL DEFAULT 'portfolio'
            );
            CREATE INDEX IF NOT EXISTS idx_ai_research_reviews_created
                ON ai_research_reviews(created_at DESC);
            """
        )
        columns = {row[1] for row in conn.execute("PRAGMA table_info(ai_research_reviews)")}
        if "study_key" not in columns:
            conn.execute("ALTER TABLE ai_research_reviews ADD COLUMN study_key TEXT NOT NULL DEFAULT 'portfolio'")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_ai_research_reviews_study ON ai_research_reviews(study_key, id DESC)")


def _last_review(study_key: str = "portfolio") -> dict[str, Any] | None:
    init_director_db()
    with journal._connect() as conn:
        row = conn.execute(
            "SELECT * FROM ai_research_reviews WHERE study_key=? ORDER BY id DESC LIMIT 1", (study_key,)
        ).fetchone()
    return dict(row) if row else None


def _count_since(table: str, column: str, cutoff: str | None, where: str = "1=1") -> int:
    allowed = {
        ("lower_channel_candidates", "detected_at"),
        ("lower_channel_results", "evaluated_at"),
        ("passive_events", "started_at"),
    }
    if (table, column) not in allowed:
        raise ValueError("Unsupported research count")
    condition, params = where, []
    if cutoff:
        condition += f" AND {column}>?"
        params.append(cutoff)
    with journal._connect() as conn:
        row = conn.execute(f"SELECT COUNT(*) AS amount FROM {table} WHERE {condition}", params).fetchone()
    return int(row["amount"])


def _study_lifecycle_state(study_key: str) -> str:
    if study_key == "portfolio":
        return "Portfolio"
    registered = studies_frame()
    match = registered[registered.study_key.astype(str).eq(study_key)] if not registered.empty else registered
    if not match.empty:
        return str(match.iloc[0].status)
    frozen = specifications_frame()
    match = frozen[frozen.study_key.astype(str).eq(study_key)] if not frozen.empty else frozen
    if not match.empty:
        ordered = match.sort_values("id", ascending=False)
        return str(ordered.iloc[0].current_state or "Frozen")
    return "Unknown"


def review_readiness(study_key: str = "portfolio") -> dict[str, Any]:
    init_director_db()
    vwap_forward = prospective_vwap_zone_summary()
    last = _last_review(study_key)
    now = datetime.now(timezone.utc)
    with journal._connect() as conn:
        focused_days = int(conn.execute(
            """SELECT COUNT(DISTINCT date(c.contact_at)) FROM lower_channel_candidates c
               WHERE c.study_version=? AND c.contact_at IS NOT NULL""", (STUDY_VERSION,)
        ).fetchone()[0])
        vwap_days = int(conn.execute(
            """SELECT COUNT(DISTINCT date(crossed_at)) FROM vwap_zone_events
               WHERE study_version='frozen-vwap-zone-v1-prospective' AND status='complete'"""
        ).fetchone()[0])
        totals = {
            "focused_study_version": STUDY_VERSION,
            "focused_candidates": int(conn.execute(
                "SELECT COUNT(*) FROM lower_channel_candidates WHERE study_version=?", (STUDY_VERSION,)).fetchone()[0]),
            "focused_completed_outcomes": int(conn.execute(
                """SELECT COUNT(*) FROM lower_channel_results r JOIN lower_channel_candidates c ON c.id=r.candidate_id
                   WHERE r.status='Complete' AND c.study_version=?""", (STUDY_VERSION,)).fetchone()[0]),
            "secondary_price_observations": int(conn.execute(
                "SELECT COUNT(*) FROM passive_events WHERE source='price_backfill'").fetchone()[0]),
            "focused_contact_days": focused_days,
            "vwap_prospective_events": int(vwap_forward.get("events", 0)),
            "vwap_prospective_completed": int(vwap_forward.get("completed", 0)),
            "vwap_prospective_days": vwap_days,
            "workflow_completed_experiments": int(conn.execute(
                """SELECT COUNT(*) FROM experiment_ledger e JOIN study_specifications s
                   ON s.id=e.specification_id WHERE (?='portfolio' OR s.study_key=?)""",
                (study_key, study_key)).fetchone()[0]),
            "workflow_completed_searches": int(conn.execute(
                """SELECT COUNT(*) FROM feature_search_ledger f JOIN study_specifications s
                   ON s.id=f.specification_id WHERE f.status!='Frozen'
                   AND (?='portfolio' OR s.study_key=?)""", (study_key, study_key)).fetchone()[0]),
        }
    matched = experiment_summary()
    totals.update({
        "matched_experiment_version": matched["version"],
        "matched_completed_pairs": matched["completed_pairs"],
        "matched_market_days": matched["market_days"],
        "ordinary_control_events": matched["ordinary_events"],
    })
    previous_totals: dict[str, int] = {}
    if last:
        try:
            previous_totals = json.loads(last["evidence_json"]).get("database_totals", {})
        except (json.JSONDecodeError, TypeError):
            previous_totals = {}
    if previous_totals.get("focused_study_version") != STUDY_VERSION:
        previous_totals["focused_candidates"] = 0
        previous_totals["focused_completed_outcomes"] = 0
    new_candidates = max(0, totals["focused_candidates"] - int(previous_totals.get("focused_candidates", 0)))
    new_results = max(0, totals["focused_completed_outcomes"] - int(previous_totals.get("focused_completed_outcomes", 0)))
    secondary_events = max(0, totals["secondary_price_observations"] - int(previous_totals.get("secondary_price_observations", 0)))
    new_contact_days = max(0, totals["focused_contact_days"] - int(previous_totals.get("focused_contact_days", 0)))
    new_vwap_events = max(0, totals["vwap_prospective_events"] - int(previous_totals.get("vwap_prospective_events", 0)))
    new_vwap_results = max(0, totals["vwap_prospective_completed"] - int(previous_totals.get("vwap_prospective_completed", 0)))
    new_vwap_days = max(0, totals["vwap_prospective_days"] - int(previous_totals.get("vwap_prospective_days", 0)))
    new_workflow_results = max(0, totals["workflow_completed_experiments"] - int(previous_totals.get("workflow_completed_experiments", 0)))
    new_workflow_searches = max(0, totals["workflow_completed_searches"] - int(previous_totals.get("workflow_completed_searches", 0)))
    same_matched_version = previous_totals.get("matched_experiment_version") == totals["matched_experiment_version"]
    previous_pairs = int(previous_totals.get("matched_completed_pairs", 0)) if same_matched_version else 0
    previous_matched_days = int(previous_totals.get("matched_market_days", 0)) if same_matched_version else 0
    new_pairs = max(0, totals["matched_completed_pairs"] - previous_pairs)
    new_matched_days = max(0, totals["matched_market_days"] - previous_matched_days)
    study_state = _study_lifecycle_state(study_key)
    review_available = study_state not in {"Stopped", "Retired"}
    triggers: list[dict[str, str]] = []
    if not review_available:
        triggers.append({"level": "Closed", "reason":
                         f"This study is {study_state.lower()}. No routine AI review is scheduled."})
    if review_available and new_workflow_results:
        suffix = "are available for the first review" if last is None else "were completed since the previous review"
        triggers.append({"level": "Recommended", "reason":
                         f"{new_workflow_results} frozen experiment result(s) {suffix}."})
    if review_available and new_workflow_searches:
        suffix = "are available for the first review" if last is None else "completed since the previous review"
        triggers.append({"level": "Recommended", "reason":
                         f"{new_workflow_searches} controlled discovery search(es) {suffix}."})
    include_channel = study_key in {"portfolio", "channel-incremental-value"}
    include_vwap = study_key in {"portfolio", "vwap-return-zone"}
    if review_available and include_channel and new_pairs >= 10 and new_matched_days >= 3:
        suffix = "are available for the first review" if last is None else "completed since the previous review"
        triggers.append({"level": "Recommended", "reason":
                         f"{new_pairs} matched comparisons across {new_matched_days} market days {suffix}."})
    elif review_available and include_vwap and new_vwap_results >= 10 and new_vwap_days >= 3:
        suffix = "are available for the first review" if last is None else "completed since the previous review"
        triggers.append({"level": "Recommended", "reason":
                         f"{new_vwap_results} prospective VWAP outcomes across {new_vwap_days} market days {suffix}."})
    elif review_available and include_channel and new_results >= 10 and new_contact_days >= 3:
        suffix = "are available for the first review" if last is None else "completed since the previous review"
        triggers.append({"level": "Recommended", "reason":
                         f"{new_results} focused outcomes {suffix} across {new_contact_days} new contact days."})
    if review_available and last:
        created = pd.to_datetime(last["created_at"], utc=True)
        if (now - created.to_pydatetime() >= pd.Timedelta(days=7)
                and ((include_channel and new_pairs >= 5 and new_matched_days >= 2)
                     or (include_vwap and new_vwap_results >= 5 and new_vwap_days >= 2)
                     or (include_channel and new_results >= 5 and new_contact_days >= 2))):
            triggers.append({"level": "Recommended", "reason": "The weekly research review is due."})
    service = service_status()
    if not service.get("running") or service.get("last_error"):
        triggers.append({"level": "Operational", "reason": service.get("last_error") or "The collector is stopped."})
    return {
        "recommended": any(item["level"] == "Recommended" for item in triggers), "triggers": triggers, "last_review": last,
        "review_available": review_available, "study_state": study_state,
        "new_candidates": new_candidates, "new_results": new_results,
        "new_contact_days": new_contact_days, "new_pairs": new_pairs, "new_matched_days": new_matched_days,
        "new_vwap_events": new_vwap_events, "new_vwap_results": new_vwap_results,
        "new_vwap_days": new_vwap_days,
        "new_workflow_results": new_workflow_results,
        "new_workflow_searches": new_workflow_searches,
        "secondary_events": secondary_events, "database_totals": totals, "hermes_available": configured(),
    }


def _focused_evidence(study_version: str = STUDY_VERSION) -> dict[str, Any]:
    init_director_db()
    with journal._connect() as conn:
        candidates = pd.read_sql_query(
            """SELECT c.*,r.status AS result_status,r.result,r.max_inward_atr,r.max_outward_atr
               FROM lower_channel_candidates c
               LEFT JOIN lower_channel_results r ON r.candidate_id=c.id
               WHERE c.study_version=?""", conn, params=(study_version,))
        observations = pd.read_sql_query(
            """SELECT o.candidate_id,o.captured_at,c.contact_at,o.context_json,o.snapshot_id
               FROM lower_channel_observations o JOIN lower_channel_candidates c ON c.id=o.candidate_id
               WHERE c.study_version=? AND c.contact_at IS NOT NULL AND o.captured_at>=c.contact_at
               ORDER BY o.candidate_id,o.captured_at""", conn, params=(study_version,))
        external = pd.read_sql_query(
            """SELECT e.candidate_id,e.evidence_json FROM lower_channel_evidence e
               JOIN lower_channel_candidates c ON c.id=e.candidate_id WHERE c.study_version=?""",
            conn, params=(study_version,))
    observations = hydrate_context_frame(observations)
    if candidates.empty:
        return {"candidates": 0, "message": "The focused study has no recorded candidates yet."}
    completed = candidates[candidates.result_status.eq("Complete")].copy()
    completed["respected"] = completed.result.astype(str).str.startswith("Moved at least")
    contacts = candidates[candidates.contact_at.notna()].copy()
    contact_days = pd.to_datetime(contacts.contact_at, utc=True, errors="coerce").dt.date.nunique()
    conditions = _contact_conditions(observations, external)
    if not conditions.empty:
        completed = completed.merge(conditions, left_on="id", right_on="candidate_id", how="left")
    geometry = ["quality", "touches", "violations", "age_bars", "median_error_atr",
                "projection_stability_atr", "held_out_error_atr", "fake_line_percentile"]
    market = [column for column in completed.columns if column.startswith((
        "spread_", "book_", "depth_", "bid_depth_", "ask_depth_", "recent_taker_",
        "open_interest", "funding", "oracle_basis", "binance_", "coinalyze_", "of_",
    ))]
    return {
        "study_version": study_version,
        "candidates": len(candidates), "contacts": int(candidates.contact_at.notna().sum()),
        "completed_outcomes": len(completed), "outcomes": completed.result.value_counts().to_dict(),
        "unique_markets": int(completed.ticker.nunique()), "unique_contact_days": int(contact_days),
        "median_max_inward_atr": _median(completed.max_inward_atr),
        "median_max_outward_atr": _median(completed.max_outward_atr),
        "line_geometry_comparison_not_trade_filters": _feature_comparisons(completed, geometry),
        "conditions_at_contact_comparison": _feature_comparisons(completed, market),
        "interpretation_rule": (
            "Geometry only estimates line location. A relationship must separate respected from failed contacts, "
            "add information beyond matched non-boundary controls, and survive later untouched cases."
        ),
    }


def _contact_conditions(observations: pd.DataFrame, external: pd.DataFrame) -> pd.DataFrame:
    rows: dict[int, dict[str, Any]] = {}
    if not observations.empty:
        captured = pd.to_datetime(observations.captured_at, utc=True, errors="coerce")
        contacted = pd.to_datetime(observations.contact_at, utc=True, errors="coerce")
        observations = observations[(captured - contacted).dt.total_seconds().between(0, 120, inclusive="both")]
        first = observations.drop_duplicates("candidate_id", keep="first")
        for row in first.itertuples():
            try:
                rows[int(row.candidate_id)] = json.loads(row.context_json or "{}")
            except (json.JSONDecodeError, TypeError):
                rows[int(row.candidate_id)] = {}
    for row in external.itertuples():
        try:
            rows.setdefault(int(row.candidate_id), {}).update(json.loads(row.evidence_json or "{}"))
        except (json.JSONDecodeError, TypeError):
            continue
    records = [{"candidate_id": candidate_id, **values} for candidate_id, values in rows.items()]
    return pd.DataFrame(records)


def _feature_comparisons(frame: pd.DataFrame, features: list[str]) -> list[dict[str, Any]]:
    findings = []
    if frame.empty or "respected" not in frame:
        return findings
    for feature in dict.fromkeys(features):
        if feature not in frame:
            continue
        values = pd.to_numeric(frame[feature], errors="coerce")
        usable = frame.assign(_value=values).dropna(subset=["_value"])
        respected = usable[usable.respected]._value
        failed = usable[~usable.respected]._value
        if len(respected) < 3 or len(failed) < 3:
            continue
        findings.append({"feature": feature, "respected_n": len(respected), "failed_n": len(failed),
                         "respected_median": float(respected.median()), "failed_median": float(failed.median())})
    return findings


def _median(series: pd.Series) -> float | None:
    values = pd.to_numeric(series, errors="coerce").dropna()
    return None if values.empty else float(values.median())


def _secondary_evidence() -> list[dict[str, Any]]:
    from secondary_research import cohort_report

    report = cohort_report()
    if report.empty:
        return []
    fields = [
        "study", "status", "assessment", "observed_events", "inward_reaction_rate", "markets",
        "independent_cases", "fixed_outcome_rate", "early_lift", "later_lift", "reaction_lift",
    ]
    selected = report[report.status.isin(["Primary study", "Priority secondary"])].copy()
    return [{key: _json_safe(row.get(key)) for key in fields} for _, row in selected.iterrows()]


def _recent_shift_evidence() -> list[dict[str, Any]]:
    from learning_engine import recent_shift_report

    frame = recent_shift_report(window=10)
    if frame.empty:
        return []
    return [{str(key): _json_safe(value) for key, value in row.items()} for row in frame.to_dict("records")]


def _data_quality_evidence() -> dict[str, Any]:
    """Expose missingness and contact-time coverage so AI cannot silently ignore it."""
    with journal._connect() as conn:
        observations = pd.read_sql_query(
            """SELECT o.candidate_id,o.captured_at,o.context_json,o.snapshot_id,c.contact_at
               FROM lower_channel_observations o JOIN lower_channel_candidates c ON c.id=o.candidate_id
               WHERE c.study_version=? ORDER BY o.captured_at""", conn, params=(STUDY_VERSION,))
    observations = hydrate_context_frame(observations)
    if observations.empty:
        return {"observations": 0, "warning": "No current-study observations exist."}
    times = pd.to_datetime(observations.captured_at, utc=True, errors="coerce").dropna().drop_duplicates().sort_values()
    gaps = times.diff().dt.total_seconds().div(60)
    material = gaps[gaps.gt(3)]
    contacts = observations[observations.contact_at.notna()].copy()
    contact_candidates: set[int] = set()
    complete_flow_candidates: set[int] = set()
    for row in contacts.itertuples():
        contact_candidates.add(int(row.candidate_id))
        try:
            context = json.loads(row.context_json or "{}")
        except (json.JSONDecodeError, TypeError):
            context = {}
        latency = (pd.to_datetime(row.captured_at, utc=True) - pd.to_datetime(row.contact_at, utc=True)).total_seconds()
        if 0 <= latency <= 120 and float(context.get("orderflow_stream_history_seconds") or 0) >= 120:
            complete_flow_candidates.add(int(row.candidate_id))
    return {
        "observations": len(observations), "material_gaps_over_3_minutes": len(material),
        "largest_gap_minutes": None if material.empty else float(material.max()),
        "contact_candidates": len(contact_candidates),
        "contact_candidates_with_timely_complete_orderflow": len(complete_flow_candidates),
        "missingness_rule": "Delayed or insufficient order flow cannot be used as contact-time explanatory evidence.",
    }


def _review_history(study_key: str = "portfolio", limit: int = 8) -> list[dict[str, Any]]:
    """Supply bounded institutional memory without allowing old memos to outweigh new evidence."""
    history = reviews_frame(limit=limit, study_key=study_key)
    if history.empty:
        return []
    records = []
    for row in history.sort_values("id").itertuples():
        try:
            prior_evidence = json.loads(row.evidence_json or "{}")
        except (json.JSONDecodeError, TypeError):
            prior_evidence = {}
        records.append({
            "memo_id": int(row.id),
            "created_at": row.created_at,
            "status": row.status,
            "evidence_cutoff": row.evidence_cutoff,
            "database_totals_at_review": prior_evidence.get("database_totals", {}),
            "memo": str(row.review_text)[:4000],
        })
    return records


def _json_safe(value: Any) -> Any:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return None
    if isinstance(value, (str, int, float, bool)):
        return value
    if hasattr(value, "item"):
        return value.item()
    return str(value)


def _workflow_evidence(study_key: str) -> dict[str, Any]:
    specs = specifications_frame()
    if study_key != "portfolio":
        specs = specs[specs.study_key.eq(study_key)]
    if specs.empty:
        return {"frozen_versions": 0}
    records = []
    for row in specs.itertuples():
        experiments = experiments_frame(int(row.id))
        searches = feature_searches_frame(int(row.id))
        jobs = workflow_jobs_frame(int(row.id))
        records.append({
            "specification_id": int(row.id), "study_key": row.study_key,
            "version": int(row.version), "current_state": row.current_state,
            "definition": json.loads(row.specification_json),
            "latest_experiment": None if experiments.empty else {
                "stage": experiments.iloc[0].stage, "verdict": experiments.iloc[0].verdict,
                "result": json.loads(experiments.iloc[0].result_json),
            },
            "latest_job": None if jobs.empty else {
                "status": jobs.iloc[0].status, "message": jobs.iloc[0].message,
            },
            "controlled_discovery_searches": [
                {"search_id": int(search.id), "status": search.status, "purpose": search.purpose,
                 "features": json.loads(search.features_json or "[]"),
                 "result": json.loads(search.result_json or "{}")}
                for search in searches.itertuples()
            ],
        })
    return {"frozen_versions": len(records), "versions_newest_first": records}


def build_evidence(study_key: str = "portfolio") -> tuple[dict[str, Any], list[dict[str, str]], str | None, str]:
    readiness = review_readiness(study_key)
    previous = readiness["last_review"]
    now = datetime.now(timezone.utc).isoformat()
    evidence = {
        "mission": {"version": MISSION_VERSION, "statement": RESEARCH_MISSION},
        "study_scope": study_key,
        "available_measurements": DATA_CATALOG,
        "supported_research_engines": proposal_engine_catalog(),
        "frozen_user_study_evidence": _workflow_evidence(study_key),
        "evidence_cutoff": now,
        "new_since_previous_review": {
            "focused_candidates": readiness["new_candidates"],
            "focused_completed_outcomes": readiness["new_results"],
            "secondary_price_observations": readiness["secondary_events"],
            "matched_comparisons": readiness["new_pairs"],
            "matched_market_days": readiness["new_matched_days"],
            "prospective_vwap_events": readiness["new_vwap_events"],
            "prospective_vwap_outcomes": readiness["new_vwap_results"],
            "prospective_vwap_market_days": readiness["new_vwap_days"],
            "completed_frozen_experiments": readiness["new_workflow_results"],
            "completed_controlled_searches": readiness["new_workflow_searches"],
        },
        "database_totals": readiness["database_totals"],
        "registered_studies_ranked": [
            {key: _json_safe(getattr(row, key)) for key in
             ("study_key", "name", "thesis", "engine", "status", "evidence", "result", "notes")}
            for row in studies_frame().itertuples()
        ],
        "matched_control_experiment": experiment_summary(),
        "latest_vwap_twap_location_audit": latest_vwap_twap_report(),
        "latest_barrier_reclaim_audit": latest_barrier_reclaim_report(),
        "latest_frozen_vwap_zone_audit": latest_vwap_zone_report(),
        "prospective_frozen_vwap_zone_study": prospective_vwap_zone_summary(),
        "open_contact_15m_crypto_lower_study": _focused_evidence(),
        "legacy_contacts_reanalyzed_without_qualification_gate": _focused_evidence("lower-v3-prospective"),
        "primary_and_priority_secondary_cohorts": _secondary_evidence(),
        "latest_10_vs_previous_10_legacy_context": _recent_shift_evidence(),
        "data_quality_and_missingness": _data_quality_evidence(),
        "prior_research_memos_oldest_to_newest": _review_history(study_key),
        "operations": service_status(),
        "research_constraints": [
            "No study receives priority because it already exists in code or has an attractive in-sample result.",
            "Line clarity, touch count, age, and stability locate or describe a line; none qualifies a reaction or trade.",
            "VWAP's tendency to be revisited is not itself entry edge; depth, risk, execution, controls, and prospective results must be tested.",
            "Every mechanically detected contact must remain observable so failed and unclear lines are not selected out.",
            "Matched ordinary-price controls are required to test whether the line added information.",
            "Report economic usefulness after fees, slippage, latency, and alert delay—not statistical separation alone.",
            "Treat feature searches as multiple testing and demand untouched confirmation after any discovery.",
            "Explicitly test channel-definition endogeneity, look-ahead risk, repeated-market dependence, and regime concentration.",
            "Cohorts must remain separate by asset class, timeframe, and boundary.",
            "Observational associations cannot be described as causes.",
            "No recommendation may change code, alerts, thresholds, or studies automatically.",
            "Any proposed rule must be frozen and tested on later untouched observations.",
        ],
    }
    if study_key == "vwap-return-zone":
        keep = {"study_key", "name", "thesis", "engine", "status", "evidence", "result", "notes"}
        evidence["registered_studies_ranked"] = [
            {key: value for key, value in row.items() if key in keep}
            for row in evidence["registered_studies_ranked"] if row.get("study_key") == study_key
        ]
        for key in ("matched_control_experiment", "open_contact_15m_crypto_lower_study",
                    "legacy_contacts_reanalyzed_without_qualification_gate",
                    "primary_and_priority_secondary_cohorts", "latest_10_vs_previous_10_legacy_context"):
            evidence.pop(key, None)
    elif study_key == "channel-incremental-value":
        evidence["registered_studies_ranked"] = [
            row for row in evidence["registered_studies_ranked"] if row.get("study_key") == study_key
        ]
        for key in ("latest_vwap_twap_location_audit", "latest_barrier_reclaim_audit",
                    "latest_frozen_vwap_zone_audit", "prospective_frozen_vwap_zone_study"):
            evidence.pop(key, None)
    elif study_key != "portfolio":
        evidence["registered_studies_ranked"] = []
        for key in ("matched_control_experiment", "open_contact_15m_crypto_lower_study",
                    "legacy_contacts_reanalyzed_without_qualification_gate",
                    "primary_and_priority_secondary_cohorts", "latest_10_vs_previous_10_legacy_context",
                    "latest_vwap_twap_location_audit", "latest_barrier_reclaim_audit",
                    "latest_frozen_vwap_zone_audit", "prospective_frozen_vwap_zone_study"):
            evidence.pop(key, None)
    return evidence, readiness["triggers"], previous["evidence_cutoff"] if previous else None, now


def run_manual_review(reviewer: Callable[[dict[str, Any]], str] | None = None,
                      study_key: str = "portfolio") -> int:
    if reviewer is None and not configured():
        raise RuntimeError("Hermes is not available on this computer.")
    readiness = review_readiness(study_key)
    if not readiness["review_available"]:
        raise ValueError(
            f"This study is {readiness['study_state'].lower()}. Create a new frozen version before requesting another AI review."
        )
    evidence, triggers, previous_cutoff, cutoff = build_evidence(study_key)
    review = (reviewer or review_research_director)(evidence)
    with journal._connect() as conn:
        cursor = conn.execute(
            """INSERT INTO ai_research_reviews
               (created_at,evidence_cutoff,previous_cutoff,trigger_json,evidence_json,review_text,status,study_key)
               VALUES (?,?,?,?,?,?,?,?)""",
            (datetime.now(timezone.utc).isoformat(), cutoff, previous_cutoff, json.dumps(triggers),
             json.dumps(evidence, default=str), review, "Discuss", study_key),
        )
    return int(cursor.lastrowid)


def reviews_frame(limit: int = 50, study_key: str | None = None) -> pd.DataFrame:
    init_director_db()
    with journal._connect() as conn:
        if study_key is not None:
            return pd.read_sql_query(
                "SELECT * FROM ai_research_reviews WHERE study_key=? ORDER BY id DESC LIMIT ?",
                conn, params=(study_key, int(limit)))
        return pd.read_sql_query("SELECT * FROM ai_research_reviews ORDER BY id DESC LIMIT ?", conn,
                                 params=(int(limit),))


def update_review_status(review_id: int, status: str) -> None:
    allowed = {"New", "Keep watching", "Discuss", "Approved for test", "Rejected", "Archived"}
    if status not in allowed:
        raise ValueError("Unsupported review status")
    with journal._connect() as conn:
        conn.execute("UPDATE ai_research_reviews SET status=? WHERE id=?", (status, int(review_id)))
