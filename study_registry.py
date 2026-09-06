from __future__ import annotations

from datetime import datetime, timezone
import json
import re
from typing import Any, Callable

import pandas as pd

import journal
from hermes_adapter import critique_strategy_thesis
from market_data import list_hyperliquid_markets
from study_modules import get_study_module, proposal_engine_catalog


DATA_CATALOG = {
    "Price and candles": "Hyperliquid OHLCV, returns, ATR, volatility and supported technical indicators.",
    "VWAP and TWAP": "Rolling price/volume references and frozen event-time levels.",
    "Market order flow": "Hyperliquid taker imbalance, traded notional, price response and largest trades while the collector is live.",
    "Order book": "Spread, visible imbalance, depth changes and bid liquidity added or removed while live.",
    "Derivatives": "Hyperliquid funding, open interest and oracle basis; Binance references where symbols map.",
    "External derivatives": "Optional Coinalyze OI, liquidations, positioning and taker flow within its available retention.",
    "Market context": "Liquidity, volume ranking, UTC session, momentum and trend regime.",
    "Derived candle indicators": "Bollinger and Keltner Bands, Donchian Channels, EMA/SMA, RSI, MACD, ADX, stochastic, realized volatility, volume z-scores and swing structure can be calculated on demand without another API.",
    "Cross-sectional measurements": "Relative return, volume, volatility and liquidity ranks can be calculated across the monitored universe.",
}

UNAVAILABLE_CATALOG = {
    "Historical full-depth order book": "Not retained; only compact live snapshots are stored.",
    "Historical rich order flow before collection": "Cannot be reconstructed from candles.",
    "Guaranteed fills": "Limit-order queue position and private execution are unavailable.",
    "Private exchange accounts": "No wallet, order-placement or private-account data is used.",
    "Universal equities history": "HIP-3 availability differs from conventional consolidated-market data.",
}

STATUS_ORDER = {"Primary lead": 0, "Prospective": 1, "Validating": 2,
                "Preliminary": 3, "Needs capability": 4, "Retired": 5}

BUILTIN_RETIREMENTS = {
    "vwap-return-zone": "Ended during the research-workspace rebuild: the forward test lacks a matched ordinary-price comparison and reliable gap handling. Existing observations are exploratory, not confirmation of a VWAP advantage.",
    "channel-incremental-value": "Ended before its planned evidence minimum during the research-workspace rebuild. Early matched results were unfavorable; the incomplete test does not establish that channels have no value. Further collection is not a current research priority.",
}


def builtin_collection_enabled(study_key: str) -> bool:
    """The retired built-in versions cannot resume through collector startup."""
    return study_key not in BUILTIN_RETIREMENTS


def retire_builtin_studies() -> dict[str, int]:
    """Apply the user-authorized retirement, without inventing missing outcomes."""
    init_db()
    now = datetime.now(timezone.utc).isoformat()
    with journal._connect() as conn:
        for key, reason in BUILTIN_RETIREMENTS.items():
            conn.execute(
                "UPDATE research_study_registry SET status='Retired',notes=?,updated_at=? WHERE study_key=?",
                (reason, now, key),
            )
        unresolved = conn.execute(
            """UPDATE vwap_zone_events SET status='discontinued',
               result='Unresolved at study retirement',resolved_at=?
               WHERE study_version='frozen-vwap-zone-v1-prospective'
               AND status IN ('watching_zone','in_zone')""", (now,),
        ).rowcount
    return {"retired_studies": len(BUILTIN_RETIREMENTS), "unresolved_vwap_events_closed": unresolved}


def available_market_catalog() -> list[dict[str, Any]]:
    """Return the collector's current API snapshot without blocking page navigation."""
    journal.init_db()
    with journal._connect() as conn:
        table = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='market_universe_snapshots'"
        ).fetchone()
        rows = [] if not table else conn.execute(
            """SELECT market,asset_class,day_volume FROM market_universe_snapshots
               WHERE captured_at=(SELECT MAX(captured_at) FROM market_universe_snapshots)
               ORDER BY asset_class,day_volume DESC,market"""
        ).fetchall()
    if rows:
        return [{"symbol": str(row[0]), "asset_class": row[1] or "market",
                 "day_notional_volume": row[2]} for row in rows]
    try:
        catalog = list_hyperliquid_markets()
        if catalog:
            return sorted(catalog, key=lambda item: (
                str(item.get("asset_class") or ""), -float(item.get("day_notional_volume") or 0),
                str(item.get("symbol") or ""),
            ))
    except Exception:
        pass
    init_db()
    with journal._connect() as conn:
        rows = conn.execute(
            """SELECT ticker FROM market_snapshots UNION SELECT ticker FROM passive_events
               ORDER BY ticker"""
        ).fetchall()
    return [{"symbol": str(row[0]), "asset_class": "stored market",
             "day_notional_volume": None} for row in rows]


def init_db() -> None:
    journal.init_db()
    with journal._connect() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS research_study_registry (
                study_key TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                thesis TEXT NOT NULL,
                engine TEXT NOT NULL,
                status TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                version INTEGER NOT NULL DEFAULT 1,
                page_path TEXT,
                notes TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS research_thesis_proposals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT NOT NULL,
                thesis TEXT NOT NULL,
                requested_markets TEXT NOT NULL,
                requested_timeframe TEXT NOT NULL,
                decision TEXT NOT NULL,
                study_name TEXT,
                supported_engine TEXT NOT NULL DEFAULT 'unsupported',
                critique_json TEXT NOT NULL,
                raw_review TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'Reviewed'
            );
            """
        )
        now = datetime.now(timezone.utc).isoformat()
        builtins = (
            ("vwap-return-zone", "VWAP Return Zone",
             "Deep 15-minute excursions below a frozen lower VWAP band may offer positive mean-reversion expectancy when risk and partial exits are controlled.",
             "frozen_vwap_zone", "Retired", "pages/VWAP_Return_Zone.py",
             BUILTIN_RETIREMENTS["vwap-return-zone"]),
            ("channel-incremental-value", "Channel Incremental Value",
             "Mechanically detected channel contacts may add recovery information beyond matched ordinary-price behavior.",
             "channel_reaction", "Retired", "pages/Secondary_Research.py",
             BUILTIN_RETIREMENTS["channel-incremental-value"]),
        )
        for key, name, thesis, engine, status, page, notes in builtins:
            conn.execute(
                """INSERT INTO research_study_registry
                   (study_key,name,thesis,engine,status,created_at,updated_at,page_path,notes)
                   VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(study_key) DO NOTHING""",
                (key, name, thesis, engine, status, now, now, page, notes),
            )


def _study_metrics(engine: str) -> dict[str, Any]:
    module = get_study_module(engine)
    if module is None:
        return {"evidence": "No registered study module", "result": "Needs capability",
                "forward_events": 0, "forward_completed": 0}
    return module.current_summary()


def studies_frame() -> pd.DataFrame:
    init_db()
    with journal._connect() as conn:
        frame = pd.read_sql_query("SELECT * FROM research_study_registry", conn)
    if frame.empty:
        return frame
    metrics = frame.engine.map(_study_metrics)
    for key in sorted({item for value in metrics for item in value.keys()}):
        frame[key] = metrics.map(lambda value, k=key: value.get(k))
    frame["status_rank"] = frame.status.map(STATUS_ORDER).fillna(99)
    return frame.sort_values(["status_rank", "updated_at"], ascending=[True, False])


def _parse_json_review(raw: str) -> dict[str, Any]:
    text = str(raw or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.IGNORECASE | re.DOTALL)
    try:
        payload = json.loads(text)
        return payload if isinstance(payload, dict) else {}
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", text, flags=re.DOTALL)
        if match:
            try:
                payload = json.loads(match.group(0))
                return payload if isinstance(payload, dict) else {}
            except json.JSONDecodeError:
                pass
    return {"decision": "NEEDS NEW CAPABILITY", "study_name": "Unparsed proposal",
            "strongest_flaw": "Hermes did not return a machine-readable study definition.",
            "supported_engine": "unsupported", "missing_data": [], "required_data": [],
            "recommended_measurements": [],
            "frozen_test": "Requires human research design.", "evidence_needed": "A valid structured review."}


def submit_thesis(thesis: str, markets: str, timeframe: str,
                  reviewer: Callable[[dict[str, Any]], str] = critique_strategy_thesis) -> int:
    init_db()
    payload = {"proposed_thesis": thesis.strip(), "requested_markets": markets,
               "requested_timeframe": timeframe, "available_data": DATA_CATALOG,
               "known_unavailable_data": UNAVAILABLE_CATALOG,
               "supported_engines": proposal_engine_catalog(),
               "governance": "Every test is versioned; discovery and validation are separated; costs, correlation, failed studies and prospective evidence remain visible."}
    raw = reviewer(payload)
    critique = _parse_json_review(raw)
    decision = str(critique.get("decision") or "NEEDS NEW CAPABILITY").upper()
    engine = str(critique.get("supported_engine") or "unsupported")
    module = get_study_module(engine)
    if module is None or not module.accepts_new_studies:
        engine = "unsupported"
    with journal._connect() as conn:
        cursor = conn.execute(
            """INSERT INTO research_thesis_proposals
               (created_at,thesis,requested_markets,requested_timeframe,decision,study_name,
                supported_engine,critique_json,raw_review,status)
               VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (datetime.now(timezone.utc).isoformat(), thesis.strip(), markets, timeframe, decision,
             critique.get("study_name"), engine, json.dumps(critique), raw,
             "Ready for human review" if decision in {"READY FOR BACKFILL", "READY FOR PROSPECTIVE"} else "Reviewed"),
        )
        return int(cursor.lastrowid)


def proposals_frame(limit: int = 50) -> pd.DataFrame:
    init_db()
    with journal._connect() as conn:
        return pd.read_sql_query(
            "SELECT * FROM research_thesis_proposals ORDER BY id DESC LIMIT ?", conn, params=(int(limit),)
        )


def proposal_specification(proposal_id: int):
    """Translate Hermes's structured proposal into a deterministically validated draft."""
    from quant_workflow import StudySpecification
    from proposal_conversion import normalize_conditions

    init_db()
    with journal._connect() as conn:
        row = conn.execute("SELECT * FROM research_thesis_proposals WHERE id=?", (int(proposal_id),)).fetchone()
    if not row:
        raise ValueError("The proposal was not found.")
    proposal = dict(row)
    critique = json.loads(proposal.get("critique_json") or "{}")
    if str(proposal.get("decision")) not in {"READY FOR BACKFILL", "READY FOR PROSPECTIVE"}:
        raise ValueError("Hermes did not find this thesis ready for a frozen test.")
    definition = critique.get("study_specification")
    if not isinstance(definition, dict):
        raise ValueError("This proposal does not contain a complete machine-readable study definition.")
    module = get_study_module(str(proposal["supported_engine"]))
    if module is None or not module.accepts_new_studies:
        raise ValueError("This proposal does not map to an executable reusable study module.")
    markets_text = str(proposal.get("requested_markets") or "")
    markets = (("ALL_ELIGIBLE",) if markets_text.startswith("All eligible") else
               tuple(item.strip() for item in markets_text.split(",") if item.strip()))
    name = str(critique.get("study_name") or "Untitled study").strip()
    key = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or f"proposal-{proposal_id}"
    return StudySpecification(
        study_key=key, name=name,
        family_key=str(definition.get("family_key") or key), thesis=str(critique.get("falsifiable_thesis") or proposal["thesis"]),
        engine=str(proposal["supported_engine"]), markets=markets,
        timeframe=str(proposal["requested_timeframe"]), event=dict(definition.get("event") or {}),
        conditions=normalize_conditions(definition.get("conditions")), outcome=dict(definition.get("outcome") or {}),
        control=dict(definition.get("control") or {}), costs=dict(definition.get("costs") or {}),
        discovery_fraction=float(definition.get("discovery_fraction", .67)),
        minimum_events=int(definition.get("minimum_events", 100)),
        minimum_market_days=int(definition.get("minimum_market_days", 20)),
        maximum_family_tests=int(definition.get("maximum_family_tests", 12)),
        stopping_rules=dict(definition.get("stopping_rules") or {}),
        independent_evidence_unit=definition.get("independent_evidence_unit", "asset_class_time_block"),
        cluster_window=definition.get("cluster_window", "4h"),
        missing_data_policy=definition.get("missing_data_policy", "reject_event"),
        validation_scheme=definition.get("validation_scheme", {"method": "anchored_walk_forward", "folds": 3, "embargo_bars": 1}),
    )
