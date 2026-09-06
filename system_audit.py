from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any

import journal


CUTOVER_KEY = "strategy-designer-phase-7"
ROOT = Path(__file__).resolve().parent

# These tables are evidence, not product features.  Retired tables stay in the
# database so a failed or superseded study cannot disappear from the record.
EVIDENCE_CATALOG: dict[str, tuple[str, str]] = {
    "research_question_links": ("Active", "Distinct follow-up questions linked to prior library evidence."),
    "forward_contracts": ("Active", "Immutable behavior contracts and frozen decision rules."),
    "forward_states": ("Active", "Forward lifecycle and terminal reasons."),
    "forward_slots": ("Active", "Scheduled opportunities, missingness and captured entry inputs."),
    "forward_pairs": ("Active", "Outcome-independent control matches with no reuse."),
    "forward_outcomes": ("Active", "In-window outcomes and compact reproducible paths."),
    "forward_decisions": ("Active", "Single final decisions and evidence hashes."),
    "forward_runtime": ("Active", "Forward worker freshness and processing errors."),
    "research_data_exposure": ("Active", "Viewed intervals shared with legacy research."),
    "research_questions": ("Active", "Original neutral research questions."),
    "research_question_messages": ("Active", "Question-scoped clarification history."),
    "research_question_drafts": ("Active", "Append-only reviewed exploration interpretations."),
    "exploration_runs": ("Active", "Exploration results, compact input evidence and calculation hashes."),
    "exploration_exposure": ("Active", "Viewed periods that must not become untouched confirmation."),
    "research_forward_outlines": ("Active", "Draft forward-test outlines; not active studies."),
    "collection_expectations": ("Active", "Source/market observation schedules including outages."),
    "storage_samples": ("Active", "Measured storage growth."),
    "retention_pins": ("Active", "Explicit raw-evidence retention references."),
    "market_partition_summaries": ("Active", "Compact summaries retained before raw expiry."),
    "canonical_market_snapshots": ("Active", "Shared market measurements referenced by every study."),
    "canonical_symbol_mappings": ("Active", "Verified source-to-canonical market mappings."),
    "cross_exchange_buckets": ("Active", "Synchronized Hyperliquid and Binance flow comparisons."),
    "data_quality_gaps": ("Active", "Explicit missing or delayed collection intervals."),
    "market_universe_snapshots": ("Active", "Markets actually available to the collector at each scan."),
    "source_collection_state": ("Active", "Latest heartbeat for each market-data source."),
    "storage_events": ("Active", "Storage-cap and retention audit events."),
    "vwap_zone_events": ("Active", "Frozen VWAP excursion events."),
    "vwap_zone_observations": ("Active", "Prospective paths for open and completed VWAP events."),
    "lower_channel_candidates": ("Active", "Mechanically detected channel contacts."),
    "lower_channel_observations": ("Active", "Prospective channel-contact measurements."),
    "lower_channel_results": ("Active", "Completed channel-contact outcomes."),
    "lower_channel_evidence": ("Active", "Optional external evidence attached to channel contacts."),
    "focused_alert_deliveries": ("Active", "Clearly labeled channel observation message history."),
    "focused_alert_settings": ("Active", "Channel observation message preferences."),
    "matched_boundary_controls": ("Active", "Ordinary-price controls matched to channel contacts."),
    "matched_pair_results": ("Active", "Completed channel-versus-control comparisons."),
    "ordinary_price_controls": ("Active", "Ordinary-price events used for channel comparison."),
    "ordinary_price_observations": ("Active", "Forward paths for ordinary-price comparison events."),
    "research_study_registry": ("Active", "Registered specialized studies and lifecycle labels."),
    "research_thesis_proposals": ("Active", "Every submitted thesis and Hermes intake decision."),
    "study_specifications": ("Active", "Immutable user study versions."),
    "study_state_events": ("Active", "Append-only study lifecycle decisions."),
    "experiment_ledger": ("Active", "Completed shared-standard experiments."),
    "feature_search_ledger": ("Active", "Permanent multiple-testing and discovery-search record."),
    "live_validation_events": ("Active", "Automatic and manual paper-validation records."),
    "study_notification_deliveries": ("Active", "Study-specific paper alert delivery record."),
    "study_notification_settings": ("Active", "Per-study paper alert preferences."),
    "workflow_jobs": ("Active", "Background workflow execution ledger."),
    "ai_research_reviews": ("Active", "Study-specific Hermes research memory."),
    "passive_events": ("Archived", "Earlier broad boundary-event collection retained for audit."),
    "passive_event_observations": ("Archived", "Earlier raw boundary paths pending normal compaction."),
    "passive_event_summaries": ("Archived", "Compact outcomes from the earlier broad collector."),
    "market_snapshots": ("Archived", "Earlier duplicated market snapshots retained for audit compatibility."),
    "favorite_markets": ("Archived", "Earlier dashboard market preferences."),
    "strategy_trials": ("Archived", "Earlier fixed-R boundary simulations retained as failed/superseded evidence."),
    "canonical_boundary_trades": ("Archived", "Earlier normalized boundary trade records."),
    "setups": ("Archived", "Earlier boundary setup definitions."),
    "outcomes": ("Archived", "Earlier setup outcomes."),
    "validation_cases": ("Archived", "Earlier boundary-case classifications retained for reproducibility."),
    "research_hypotheses": ("Archived", "Earlier automatically generated boundary hypotheses."),
    "saved_strategy_studies": ("Archived", "Earlier frozen simulator configurations."),
    "strategy_definitions": ("Archived", "Earlier fixed-risk strategy definitions."),
    "strategy_health_history": ("Archived", "Earlier rolling strategy-health snapshots."),
    "strategy_health_notifications": ("Archived", "Earlier strategy-health message states."),
    "simulated_trades": ("Archived", "Earlier simulated trade outputs."),
    "strategy_ai_reviews": ("Archived", "Earlier strategy-specific AI review records."),
    "lower_channel_alerts": ("Archived", "First-generation lower-channel alert history."),
    "telegram_alert_rules": ("Archived", "Retired generic opportunity-alert definitions; never executed."),
    "telegram_alert_deliveries": ("Archived", "Delivery history from the retired generic alert system."),
    "prospective_flow_events": ("Archived", "Stopped first order-flow-transition experiment."),
    "prospective_flow_observations": ("Archived", "Temporary paths from the stopped flow experiment."),
    "prospective_flow_event_summaries": ("Archived", "Compact outcomes from the stopped flow experiment."),
}

REQUIRED_FILES = (
    "app.py", "collector.py", "canonical_store.py", "quant_workflow.py",
    "study_modules.py", "experiment_runner.py", "workflow_runner.py",
    "pages/New_Study.py", "pages/Research_Inbox.py", "pages/Settings.py",
    "pages/Ask_Explore.py", "question_workflow.py", "proposal_conversion.py", "context_data.py",
    "pages/Forward_Tests.py", "forward_tests.py", "forward_statistics.py", "research_exposure.py",
    "pages/Research_Library.py", "research_library.py",
)


def _table_exists(conn, name: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone() is not None


def _initialize_current_schema() -> None:
    journal.init_db()
    from canonical_store import init_store
    from quant_workflow import init_workflow_db
    from study_registry import init_db as init_study_registry
    from study_notifications import init_notification_db
    from question_workflow import init_db as init_questions
    from forward_tests import init_db as init_forward
    from research_library import init_db as init_library

    init_store()
    init_workflow_db()
    init_study_registry()
    init_notification_db()
    init_questions()
    init_forward()
    init_library()


def _link_existing_canonical_snapshots(conn) -> int:
    """Finish old reference migration when the canonical row already exists.

    This changes only the reference and clears the duplicated feature payload;
    it never creates, replaces, or deletes market evidence.
    """
    from canonical_store import make_migration_row

    linked = 0
    queries = (
        (
            ("vwap_zone_observations", "vwap_zone_events"),
            """SELECT o.event_id,o.captured_minute,o.captured_at,e.ticker,o.context_json features_json
               FROM vwap_zone_observations o JOIN vwap_zone_events e ON e.id=o.event_id
               WHERE o.snapshot_id IS NULL""",
            """UPDATE vwap_zone_observations SET snapshot_id=?,context_json='{}'
               WHERE event_id=? AND captured_minute=?""",
            ("event_id", "captured_minute"),
        ),
        (
            ("lower_channel_observations", "lower_channel_candidates"),
            """SELECT o.candidate_id,o.captured_minute,o.captured_at,c.ticker,o.context_json features_json
               FROM lower_channel_observations o JOIN lower_channel_candidates c ON c.id=o.candidate_id
               WHERE o.snapshot_id IS NULL""",
            """UPDATE lower_channel_observations SET snapshot_id=?,context_json='{}'
               WHERE candidate_id=? AND captured_minute=?""",
            ("candidate_id", "captured_minute"),
        ),
    )
    for required_tables, query, update, keys in queries:
        if not all(_table_exists(conn, table_name) for table_name in required_tables):
            continue
        for row in conn.execute(query).fetchall():
            try:
                features = json.loads(row["features_json"] or "{}")
            except (json.JSONDecodeError, TypeError):
                features = {}
            snapshot = make_migration_row("hyperliquid", str(row["ticker"]), str(row["captured_at"]), features)
            identifier = str(snapshot["snapshot_id"])
            if not conn.execute(
                "SELECT 1 FROM canonical_market_snapshots WHERE snapshot_id=?", (identifier,)
            ).fetchone():
                continue
            conn.execute(update, (identifier, *(row[key] for key in keys)))
            linked += 1
    return linked


def apply_cutover(*, verify: bool = True) -> dict[str, Any]:
    """Finalize the Market Research Hub cutover without deleting research evidence."""
    _initialize_current_schema()
    now = datetime.now(timezone.utc).isoformat()
    with journal._connect() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS system_migrations (
                migration_key TEXT PRIMARY KEY,
                applied_at TEXT NOT NULL,
                details_json TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS evidence_catalog (
                table_name TEXT PRIMARY KEY,
                lifecycle TEXT NOT NULL,
                description TEXT NOT NULL,
                row_count INTEGER NOT NULL,
                checked_at TEXT NOT NULL
            );
            """
        )
        linked_references = _link_existing_canonical_snapshots(conn)
        already_applied = conn.execute(
            "SELECT 1 FROM system_migrations WHERE migration_key=?", (CUTOVER_KEY,)
        ).fetchone() is not None
        retired_rules = 0
        if not already_applied and _table_exists(conn, "telegram_alert_rules"):
            retired_rules = int(conn.execute(
                "UPDATE telegram_alert_rules SET enabled=0 WHERE enabled<>0"
            ).rowcount)
        inventory: dict[str, int] = {}
        for table_name, (lifecycle, description) in EVIDENCE_CATALOG.items():
            count = int(conn.execute(f'SELECT COUNT(*) FROM "{table_name}"').fetchone()[0]) \
                if _table_exists(conn, table_name) else 0
            inventory[table_name] = count
            conn.execute(
                """INSERT INTO evidence_catalog(table_name,lifecycle,description,row_count,checked_at)
                   VALUES (?,?,?,?,?) ON CONFLICT(table_name) DO UPDATE SET
                   lifecycle=excluded.lifecycle,description=excluded.description,
                   row_count=excluded.row_count,checked_at=excluded.checked_at""",
                (table_name, lifecycle, description, count, now),
            )
        details = {
            "schema_phase": 7,
            "product": "Market Research Hub",
            "legacy_generic_alert_rules_retired": retired_rules,
            "existing_canonical_references_linked": linked_references,
            "evidence_policy": "preserved",
            "catalogued_tables": len(EVIDENCE_CATALOG),
        }
        conn.execute(
            """INSERT OR IGNORE INTO system_migrations(migration_key,applied_at,details_json)
               VALUES (?,?,?)""",
            (CUTOVER_KEY, now, json.dumps(details, sort_keys=True)),
        )
    return finalization_report() if verify else {"cutover_applied": True}


def ensure_cutover() -> None:
    """Apply the final migration once without rescanning the evidence on every UI session."""
    journal.init_db()
    with journal._connect() as conn:
        applied = _table_exists(conn, "system_migrations") and conn.execute(
            "SELECT 1 FROM system_migrations WHERE migration_key=?", (CUTOVER_KEY,)
        ).fetchone() is not None
    if not applied:
        apply_cutover(verify=False)


def finalization_report() -> dict[str, Any]:
    _initialize_current_schema()
    missing_files = [name for name in REQUIRED_FILES if not (ROOT / name).exists()]
    with journal._connect() as conn:
        quick_check = str(conn.execute("PRAGMA quick_check").fetchone()[0])
        applied = _table_exists(conn, "system_migrations") and conn.execute(
            "SELECT 1 FROM system_migrations WHERE migration_key=?", (CUTOVER_KEY,)
        ).fetchone() is not None
        catalogued = int(conn.execute("SELECT COUNT(*) FROM evidence_catalog").fetchone()[0]) \
            if _table_exists(conn, "evidence_catalog") else 0
        archived_rows = int(conn.execute(
            "SELECT COALESCE(SUM(row_count),0) FROM evidence_catalog WHERE lifecycle='Archived'"
        ).fetchone()[0]) if _table_exists(conn, "evidence_catalog") else 0
        active_rows = int(conn.execute(
            "SELECT COALESCE(SUM(row_count),0) FROM evidence_catalog WHERE lifecycle='Active'"
        ).fetchone()[0]) if _table_exists(conn, "evidence_catalog") else 0
        enabled_legacy_rules = int(conn.execute(
            "SELECT COUNT(*) FROM telegram_alert_rules WHERE enabled<>0"
        ).fetchone()[0]) if _table_exists(conn, "telegram_alert_rules") else 0
        unlinked_references = 0
        for table_name in ("vwap_zone_observations", "lower_channel_observations"):
            if _table_exists(conn, table_name):
                unlinked_references += int(conn.execute(
                    f'SELECT COUNT(*) FROM "{table_name}" WHERE snapshot_id IS NULL'
                ).fetchone()[0])
    return {
        "ready": bool(applied and quick_check == "ok" and not missing_files and
                      not enabled_legacy_rules and not unlinked_references),
        "cutover_applied": bool(applied),
        "database_integrity": quick_check,
        "missing_required_files": missing_files,
        "catalogued_evidence_tables": catalogued,
        "active_evidence_rows": active_rows,
        "archived_evidence_rows": archived_rows,
        "enabled_legacy_alert_rules": enabled_legacy_rules,
        "unlinked_canonical_references": unlinked_references,
    }


if __name__ == "__main__":
    print(json.dumps(apply_cutover(), indent=2))
