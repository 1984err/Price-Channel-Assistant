from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd


ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
DB_PATH = DATA_DIR / "channel_edge.db"
SCREENSHOT_DIR = DATA_DIR / "screenshots"
HORIZONS = (5, 10, 20)


def _connect() -> sqlite3.Connection:
    DATA_DIR.mkdir(exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


def init_db() -> None:
    with _connect() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS setups (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                fingerprint TEXT NOT NULL UNIQUE,
                created_at TEXT NOT NULL,
                signal_time TEXT NOT NULL,
                ticker TEXT NOT NULL,
                market TEXT NOT NULL,
                interval TEXT NOT NULL,
                line_role TEXT NOT NULL,
                line_price REAL NOT NULL,
                price REAL NOT NULL,
                atr REAL NOT NULL,
                verdict TEXT NOT NULL,
                score INTEGER NOT NULL,
                confidence INTEGER NOT NULL,
                eligible INTEGER NOT NULL,
                regime TEXT NOT NULL,
                trigger REAL,
                invalidation REAL,
                target1 REAL,
                target2 REAL,
                evidence_json TEXT NOT NULL,
                extras_json TEXT NOT NULL,
                screenshot_path TEXT,
                model_version TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS outcomes (
                setup_id INTEGER NOT NULL,
                horizon INTEGER NOT NULL,
                evaluated_at TEXT NOT NULL,
                end_price REAL NOT NULL,
                mfe_r REAL NOT NULL,
                mae_r REAL NOT NULL,
                realized_r REAL NOT NULL,
                target_hit INTEGER NOT NULL,
                stop_hit INTEGER NOT NULL,
                PRIMARY KEY (setup_id, horizon),
                FOREIGN KEY (setup_id) REFERENCES setups(id)
            );
            CREATE TABLE IF NOT EXISTS market_snapshots (
                ticker TEXT NOT NULL,
                captured_minute TEXT NOT NULL,
                captured_at TEXT NOT NULL,
                mark_price REAL,
                open_interest REAL,
                funding_rate REAL,
                oracle_basis_bps REAL,
                spread_bps REAL,
                book_imbalance REAL,
                taker_ratio REAL,
                extras_json TEXT NOT NULL,
                PRIMARY KEY (ticker, captured_minute)
            );
            CREATE TABLE IF NOT EXISTS favorite_markets (
                ticker TEXT PRIMARY KEY,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS passive_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                fingerprint TEXT NOT NULL UNIQUE,
                ticker TEXT NOT NULL,
                started_at TEXT NOT NULL,
                last_seen TEXT NOT NULL,
                zone_side TEXT NOT NULL,
                zone_low REAL NOT NULL,
                zone_high REAL NOT NULL,
                zone_center REAL NOT NULL,
                reference_atr REAL NOT NULL,
                agreement INTEGER NOT NULL,
                timeframes TEXT NOT NULL,
                directions TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'active',
                outcome TEXT,
                outcome_at TEXT,
                source TEXT NOT NULL DEFAULT 'live'
            );
            CREATE TABLE IF NOT EXISTS passive_event_observations (
                event_id INTEGER NOT NULL,
                captured_minute TEXT NOT NULL,
                captured_at TEXT NOT NULL,
                price REAL NOT NULL,
                distance_atr REAL NOT NULL,
                funding_rate REAL,
                open_interest REAL,
                open_interest_change_pct REAL,
                cvd_share REAL,
                book_imbalance REAL,
                spread_bps REAL,
                oracle_basis_bps REAL,
                context_json TEXT NOT NULL,
                PRIMARY KEY (event_id, captured_minute),
                FOREIGN KEY (event_id) REFERENCES passive_events(id)
            );
            CREATE TABLE IF NOT EXISTS passive_event_summaries (
                event_id INTEGER PRIMARY KEY,
                summarized_at TEXT NOT NULL,
                summary_json TEXT NOT NULL,
                FOREIGN KEY (event_id) REFERENCES passive_events(id)
            );
            CREATE TABLE IF NOT EXISTS simulated_trades (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_id INTEGER NOT NULL,
                opened_at TEXT NOT NULL,
                closed_at TEXT,
                ticker TEXT NOT NULL,
                timeframe TEXT NOT NULL,
                boundary TEXT NOT NULL,
                bias TEXT NOT NULL,
                direction TEXT NOT NULL,
                entry_price REAL NOT NULL,
                stop_price REAL NOT NULL,
                target_price REAL NOT NULL,
                trade_value REAL NOT NULL,
                rr_ratio REAL NOT NULL,
                projection REAL,
                comparable_events INTEGER NOT NULL,
                research_tier TEXT NOT NULL,
                setup_score REAL NOT NULL,
                status TEXT NOT NULL DEFAULT 'open',
                exit_price REAL,
                pnl REAL,
                r_multiple REAL,
                result TEXT,
                UNIQUE(event_id, opened_at)
            );
            CREATE TABLE IF NOT EXISTS telegram_alert_rules (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                created_at TEXT NOT NULL,
                enabled INTEGER NOT NULL DEFAULT 1,
                rule_json TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS telegram_alert_deliveries (
                rule_id INTEGER NOT NULL,
                event_id INTEGER NOT NULL,
                sent_at TEXT NOT NULL,
                PRIMARY KEY (rule_id,event_id),
                FOREIGN KEY (rule_id) REFERENCES telegram_alert_rules(id) ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS validation_cases (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                fingerprint TEXT NOT NULL UNIQUE,
                passive_event_id INTEGER,
                case_type TEXT NOT NULL,
                ticker TEXT NOT NULL,
                timeframe TEXT NOT NULL,
                boundary TEXT NOT NULL,
                entry_variant TEXT NOT NULL,
                started_at TEXT NOT NULL,
                entry_time TEXT,
                entry_price REAL,
                reference_atr REAL NOT NULL,
                stop_atr REAL NOT NULL DEFAULT 0.5,
                rr_ratio REAL NOT NULL DEFAULT 1.0,
                stop_price REAL,
                target_price REAL,
                status TEXT NOT NULL DEFAULT 'pending_entry',
                result TEXT,
                resolved_at TEXT,
                gross_r REAL,
                fee_r REAL,
                net_r REAL,
                ambiguous INTEGER NOT NULL DEFAULT 0,
                overlap_excluded INTEGER NOT NULL DEFAULT 0,
                exclusion_reason TEXT,
                channel_json TEXT,
                regime_json TEXT NOT NULL DEFAULT '{}',
                source TEXT NOT NULL DEFAULT 'live',
                FOREIGN KEY (passive_event_id) REFERENCES passive_events(id)
            );
            CREATE INDEX IF NOT EXISTS idx_validation_open
                ON validation_cases(ticker, timeframe, status);
            CREATE INDEX IF NOT EXISTS idx_validation_setup
                ON validation_cases(case_type, timeframe, boundary, entry_variant, result);
            CREATE TABLE IF NOT EXISTS saved_strategy_studies (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                created_at TEXT NOT NULL,
                rule_json TEXT NOT NULL,
                last_updated TEXT,
                result_json TEXT NOT NULL DEFAULT '{}',
                enabled INTEGER NOT NULL DEFAULT 1
            );
            CREATE TABLE IF NOT EXISTS canonical_boundary_trades (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                passive_event_id INTEGER NOT NULL UNIQUE,
                ticker TEXT NOT NULL,
                asset_class TEXT,
                timeframe TEXT NOT NULL,
                boundary TEXT NOT NULL,
                direction TEXT NOT NULL,
                signal_time TEXT NOT NULL,
                evaluation_start TEXT NOT NULL,
                entry_price REAL NOT NULL,
                target_price REAL NOT NULL,
                stop_price REAL NOT NULL,
                target_return_pct REAL NOT NULL DEFAULT 2.0,
                stop_return_pct REAL NOT NULL DEFAULT 1.0,
                status TEXT NOT NULL DEFAULT 'open',
                result TEXT,
                resolved_at TEXT,
                gross_r REAL,
                gross_roi_pct REAL,
                ambiguous INTEGER NOT NULL DEFAULT 0,
                independent INTEGER NOT NULL DEFAULT 1,
                exclusion_reason TEXT,
                market_episode TEXT,
                regime_json TEXT NOT NULL DEFAULT '{}',
                source TEXT NOT NULL DEFAULT 'live',
                FOREIGN KEY (passive_event_id) REFERENCES passive_events(id)
            );
            CREATE INDEX IF NOT EXISTS idx_canonical_open
                ON canonical_boundary_trades(ticker,status,timeframe);
            CREATE INDEX IF NOT EXISTS idx_canonical_research
                ON canonical_boundary_trades(timeframe,asset_class,boundary,result,independent);
            CREATE TABLE IF NOT EXISTS research_hypotheses (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                fingerprint TEXT NOT NULL UNIQUE,
                name TEXT NOT NULL,
                created_at TEXT NOT NULL,
                definition_json TEXT NOT NULL,
                discovery_end TEXT NOT NULL,
                discovery_json TEXT NOT NULL DEFAULT '{}',
                forward_json TEXT NOT NULL DEFAULT '{}',
                status TEXT NOT NULL DEFAULT 'collecting',
                last_updated TEXT
            );
            CREATE TABLE IF NOT EXISTS strategy_definitions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                strategy_key TEXT NOT NULL,
                version INTEGER NOT NULL,
                name TEXT NOT NULL,
                created_at TEXT NOT NULL,
                active INTEGER NOT NULL DEFAULT 1,
                config_json TEXT NOT NULL,
                UNIQUE(strategy_key,version)
            );
            CREATE TABLE IF NOT EXISTS strategy_trials (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                strategy_id INTEGER NOT NULL,
                passive_event_id INTEGER NOT NULL,
                ticker TEXT NOT NULL,
                asset_class TEXT,
                timeframe TEXT NOT NULL,
                boundary TEXT NOT NULL,
                direction TEXT NOT NULL,
                signal_time TEXT NOT NULL,
                evaluation_start TEXT NOT NULL,
                entry_price REAL NOT NULL,
                target_price REAL NOT NULL,
                stop_price REAL NOT NULL,
                status TEXT NOT NULL DEFAULT 'open',
                result TEXT,
                resolved_at TEXT,
                gross_r REAL,
                gross_roi_pct REAL,
                ambiguous INTEGER NOT NULL DEFAULT 0,
                independent INTEGER NOT NULL DEFAULT 1,
                exclusion_reason TEXT,
                market_episode TEXT,
                regime_json TEXT NOT NULL DEFAULT '{}',
                source TEXT NOT NULL DEFAULT 'live',
                UNIQUE(strategy_id,passive_event_id),
                FOREIGN KEY (strategy_id) REFERENCES strategy_definitions(id),
                FOREIGN KEY (passive_event_id) REFERENCES passive_events(id)
            );
            CREATE INDEX IF NOT EXISTS idx_strategy_trials_open
                ON strategy_trials(ticker,status,strategy_id);
            CREATE INDEX IF NOT EXISTS idx_strategy_trials_research
                ON strategy_trials(strategy_id,timeframe,asset_class,boundary,result,independent);
            CREATE TABLE IF NOT EXISTS strategy_health_history (
                strategy_id INTEGER NOT NULL,
                cohort_key TEXT NOT NULL,
                measured_date TEXT NOT NULL,
                measured_at TEXT NOT NULL,
                state TEXT NOT NULL,
                stats_json TEXT NOT NULL,
                reasons_json TEXT NOT NULL,
                PRIMARY KEY (strategy_id,cohort_key,measured_date),
                FOREIGN KEY (strategy_id) REFERENCES strategy_definitions(id)
            );
            CREATE TABLE IF NOT EXISTS strategy_health_notifications (
                strategy_id INTEGER NOT NULL,
                cohort_key TEXT NOT NULL,
                last_state TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (strategy_id,cohort_key),
                FOREIGN KEY (strategy_id) REFERENCES strategy_definitions(id)
            );
            CREATE TABLE IF NOT EXISTS strategy_ai_reviews (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                strategy_id INTEGER NOT NULL,
                cohort_key TEXT NOT NULL,
                reviewed_date TEXT NOT NULL,
                created_at TEXT NOT NULL,
                state TEXT NOT NULL,
                evidence_json TEXT NOT NULL,
                review_text TEXT NOT NULL,
                UNIQUE(strategy_id,cohort_key,reviewed_date),
                FOREIGN KEY (strategy_id) REFERENCES strategy_definitions(id)
            );
            """
        )
        existing = {row["name"] for row in conn.execute("PRAGMA table_info(setups)").fetchall()}
        migrations = {
            "lane_position": "TEXT",
            "anchor1_time": "TEXT",
            "anchor1_price": "REAL",
            "anchor2_time": "TEXT",
            "anchor2_price": "REAL",
            "opposite_offset": "REAL",
            "event_json": "TEXT",
        }
        for column, kind in migrations.items():
            if column not in existing:
                conn.execute(f"ALTER TABLE setups ADD COLUMN {column} {kind}")
        outcome_existing = {row["name"] for row in conn.execute("PRAGMA table_info(outcomes)").fetchall()}
        if "first_hit_r" not in outcome_existing:
            conn.execute("ALTER TABLE outcomes ADD COLUMN first_hit_r REAL")
        if "event_outcome" not in outcome_existing:
            conn.execute("ALTER TABLE outcomes ADD COLUMN event_outcome TEXT")
        passive_existing = {row["name"] for row in conn.execute("PRAGMA table_info(passive_events)").fetchall()}
        for column, kind in {
            "asset_class": "TEXT", "liquidity_group": "TEXT", "volume_percentile": "REAL",
            "nearby_timeframes": "TEXT", "nearby_directions": "TEXT", "channel_json": "TEXT",
        }.items():
            if column not in passive_existing:
                conn.execute(f"ALTER TABLE passive_events ADD COLUMN {column} {kind}")
        observation_existing = {row["name"] for row in conn.execute("PRAGMA table_info(passive_event_observations)").fetchall()}
        if "phase" not in observation_existing:
            conn.execute("ALTER TABLE passive_event_observations ADD COLUMN phase TEXT")


def favorite_markets() -> set[str]:
    with _connect() as conn:
        rows = conn.execute("SELECT ticker FROM favorite_markets").fetchall()
    return {str(row["ticker"]) for row in rows}


def set_market_favorite(ticker: str, enabled: bool) -> None:
    with _connect() as conn:
        if enabled:
            conn.execute(
                "INSERT OR IGNORE INTO favorite_markets (ticker, created_at) VALUES (?, ?)",
                (ticker, datetime.now(timezone.utc).isoformat()),
            )
        else:
            conn.execute("DELETE FROM favorite_markets WHERE ticker=?", (ticker,))


def record_passive_event(ticker: str, zone: dict[str, Any], price: float, atr: float,
                         extras: dict[str, Any], source: str = "live") -> tuple[int, bool]:
    now = datetime.now(timezone.utc)
    center = (float(zone["Zone low"]) + float(zone["Zone high"])) / 2
    side = str(zone["Side"])
    with _connect() as conn:
        cooldown = (now - pd.Timedelta(hours=72)).isoformat()
        recent_complete = conn.execute(
            """SELECT id FROM passive_events
               WHERE ticker=? AND zone_side=? AND timeframes=? AND status='complete' AND started_at>=?
                 AND ABS(zone_center-?) <= ? ORDER BY started_at DESC LIMIT 1""",
            (ticker.upper(), side, str(zone["Timeframes"]), cooldown, center, max(float(atr), 1e-12)),
        ).fetchone()
        if recent_complete:
            return int(recent_complete["id"]), False
        existing = conn.execute(
            """SELECT id FROM passive_events
               WHERE ticker=? AND zone_side=? AND timeframes=? AND status='active'
                 AND ABS(zone_center-?) <= ? ORDER BY started_at DESC LIMIT 1""",
            (ticker.upper(), side, str(zone["Timeframes"]), center, max(float(atr), 1e-12)),
        ).fetchone()
        created = existing is None
        if created:
            fingerprint = hashlib.sha256(
                f"{ticker.upper()}|{side}|{center:.8f}|{now.isoformat()}".encode()
            ).hexdigest()
            cursor = conn.execute(
                """INSERT INTO passive_events
                   (fingerprint,ticker,started_at,last_seen,zone_side,zone_low,zone_high,zone_center,
                    reference_atr,agreement,timeframes,directions,status,source,asset_class,
                    liquidity_group,volume_percentile,nearby_timeframes,nearby_directions,channel_json)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (fingerprint, ticker.upper(), now.isoformat(), now.isoformat(), side,
                 float(zone["Zone low"]), float(zone["Zone high"]), center, float(atr),
                 int(zone["Agreement"]), str(zone["Timeframes"]), str(zone["Directions"]), "active", source,
                 extras.get("asset_class"), extras.get("liquidity_group"), extras.get("volume_percentile"),
                 zone.get("Nearby timeframes", ""), zone.get("Nearby directions", ""),
                 json.dumps(zone.get("Channel")) if zone.get("Channel") else None),
            )
            event_id = int(cursor.lastrowid)
        else:
            event_id = int(existing["id"])
            conn.execute(
                "UPDATE passive_events SET last_seen=?, channel_json=COALESCE(?,channel_json) WHERE id=?",
                (now.isoformat(), json.dumps(zone.get("Channel")) if zone.get("Channel") else None, event_id),
            )
        minute = now.replace(second=0, microsecond=0).isoformat()
        distance = 0.0 if float(zone["Zone low"]) <= price <= float(zone["Zone high"]) else min(
            abs(price - float(zone["Zone low"])), abs(price - float(zone["Zone high"]))
        ) / max(float(atr), 1e-12)
        ratio = extras.get("recent_taker_buy_sell_ratio")
        cvd_share = None if ratio is None else (float(ratio) - 1) / max(float(ratio) + 1, 1e-12)
        conn.execute(
            """INSERT OR REPLACE INTO passive_event_observations
               (event_id,captured_minute,captured_at,price,distance_atr,funding_rate,open_interest,
                open_interest_change_pct,cvd_share,book_imbalance,spread_bps,oracle_basis_bps,context_json,phase)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (event_id, minute, now.isoformat(), float(price), distance, extras.get("funding_rate"),
             extras.get("open_interest"), extras.get("open_interest_change_pct"), cvd_share,
             extras.get("book_imbalance"), extras.get("spread_bps"), extras.get("oracle_basis_bps"),
             json.dumps(extras), "contact" if float(zone["Zone low"]) <= price <= float(zone["Zone high"]) else "approach"),
        )
    return event_id, created


def observe_active_events(ticker: str, price: float, extras: dict[str, Any]) -> int:
    """Record after-contact context even after price moves away from the activation zone."""
    now = datetime.now(timezone.utc)
    minute = now.replace(second=0, microsecond=0).isoformat()
    written = 0
    with _connect() as conn:
        events = conn.execute(
            "SELECT * FROM passive_events WHERE ticker=? AND status='active'", (ticker.upper(),)
        ).fetchall()
        for event in events:
            low, high, atr = float(event["zone_low"]), float(event["zone_high"]), max(float(event["reference_atr"]), 1e-12)
            distance = 0.0 if low <= price <= high else min(abs(price - low), abs(price - high)) / atr
            phase = "contact" if low <= price <= high else "approach" if distance <= .75 else "after"
            ratio = extras.get("recent_taker_buy_sell_ratio")
            cvd_share = None if ratio is None else (float(ratio) - 1) / max(float(ratio) + 1, 1e-12)
            conn.execute(
                """INSERT OR REPLACE INTO passive_event_observations
                   (event_id,captured_minute,captured_at,price,distance_atr,funding_rate,open_interest,
                    open_interest_change_pct,cvd_share,book_imbalance,spread_bps,oracle_basis_bps,
                    context_json,phase)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (event["id"], minute, now.isoformat(), float(price), distance, extras.get("funding_rate"),
                 extras.get("open_interest"), extras.get("open_interest_change_pct"), cvd_share,
                 extras.get("book_imbalance"), extras.get("spread_bps"), extras.get("oracle_basis_bps"),
                 json.dumps(extras), phase),
            )
            written += 1
    return written


def active_event_timeframes(ticker: str) -> set[str]:
    """Return only timeframes that currently need outcome monitoring."""
    init_db()
    with _connect() as conn:
        rows = conn.execute(
            "SELECT DISTINCT timeframes FROM passive_events WHERE ticker=? AND status='active'",
            (ticker.upper(),),
        ).fetchall()
    return {str(row["timeframes"]).split(",")[0].strip() for row in rows}


def update_passive_outcomes(ticker: str, candles: pd.DataFrame,
                            allowed_timeframes: set[str] | None = None) -> int:
    frame = candles.copy().sort_values("time").reset_index(drop=True)
    frame["time"] = pd.to_datetime(frame.time, utc=True)
    completed = 0
    with _connect() as conn:
        events = conn.execute(
            "SELECT * FROM passive_events WHERE ticker=? AND status='active'", (ticker.upper(),)
        ).fetchall()
        for event in events:
            primary_timeframe = str(event["timeframes"]).split(",")[0].strip()
            if allowed_timeframes is not None and primary_timeframe not in allowed_timeframes:
                continue
            future = frame[frame.time >= pd.Timestamp(event["started_at"])]
            if future.empty:
                continue
            side, atr = event["zone_side"], max(float(event["reference_atr"]), 1e-12)
            max_hours = {"15m": 12, "4h": 24 * 7, "1d": 24 * 30}.get(primary_timeframe, 72)
            crossed, outside_closes, outcome, outcome_at = False, 0, None, None
            for candle in future.itertuples():
                if side == "Upper":
                    crossed = crossed or float(candle.high) >= float(event["zone_high"]) + .5 * atr
                    outside_closes = outside_closes + 1 if float(candle.close) >= float(event["zone_high"]) + .5 * atr else 0
                    returned = float(candle.low) <= float(event["zone_low"]) - atr
                    broke = outside_closes >= 2 and float(candle.high) >= float(event["zone_high"]) + atr
                else:
                    crossed = crossed or float(candle.low) <= float(event["zone_low"]) - .5 * atr
                    outside_closes = outside_closes + 1 if float(candle.close) <= float(event["zone_low"]) - .5 * atr else 0
                    returned = float(candle.high) >= float(event["zone_high"]) + atr
                    broke = outside_closes >= 2 and float(candle.low) <= float(event["zone_low"]) - atr
                if returned and broke:
                    continue
                if returned:
                    outcome = "break then rejected" if crossed else "strong rejection"
                    outcome_at = pd.Timestamp(candle.time).isoformat()
                    break
                if broke:
                    outcome, outcome_at = "strong breakthrough", pd.Timestamp(candle.time).isoformat()
                    break
            elapsed = pd.Timestamp(frame.iloc[-1].time) - pd.Timestamp(event["started_at"])
            if outcome is None and elapsed >= pd.Timedelta(hours=max_hours):
                outcome, outcome_at = "chop/control", pd.Timestamp(frame.iloc[-1].time).isoformat()
            if outcome:
                conn.execute(
                    "UPDATE passive_events SET status='complete', outcome=?, outcome_at=? WHERE id=?",
                    (outcome, outcome_at, event["id"]),
                )
                completed += 1
    return completed


def passive_events_frame(limit: int = 1000) -> pd.DataFrame:
    with _connect() as conn:
        return pd.read_sql_query(
            """SELECT e.*, COUNT(o.captured_minute) observations
               FROM passive_events e LEFT JOIN passive_event_observations o ON o.event_id=e.id
               GROUP BY e.id ORDER BY e.id DESC LIMIT ?""", conn, params=(limit,),
        )


def current_boundary_events(max_distance_atr: float = .75, freshness_minutes: int = 45) -> pd.DataFrame:
    """Active opportunities whose channel was freshly redetected and remains nearby.

    ``last_seen`` is refreshed only when the current scan redetects a matching
    moving channel. Observations alone must not resurrect an old diagonal line
    merely because price revisits its formerly stored price zone.
    """
    now = datetime.now(timezone.utc)
    cutoff = (now - pd.Timedelta(minutes=freshness_minutes)).isoformat()
    short_cutoff = (now - pd.Timedelta(minutes=min(freshness_minutes, 12))).isoformat()
    with _connect() as conn:
        return pd.read_sql_query(
            """SELECT e.id event_id, e.ticker, e.zone_side, e.zone_low, e.zone_high,
                      e.zone_center, e.reference_atr, e.timeframes, e.directions,
                      e.asset_class, e.liquidity_group, e.volume_percentile, e.channel_json,
                      o.captured_at, o.price, o.distance_atr, o.phase,
                      o.open_interest_change_pct, o.cvd_share, o.book_imbalance, o.spread_bps
               FROM passive_events e
               JOIN passive_event_observations o ON o.event_id=e.id
               WHERE e.status='active'
                 AND e.last_seen>=CASE WHEN e.timeframes='15m' THEN ? ELSE ? END
                 AND o.captured_at=(
                   SELECT MAX(latest.captured_at) FROM passive_event_observations latest
                   WHERE latest.event_id=e.id
               ) AND o.captured_at>=? AND o.distance_atr<=?
               ORDER BY o.distance_atr ASC""",
            conn, params=(short_cutoff, cutoff, cutoff, max_distance_atr),
        )


def passive_event_details(event_id: int) -> dict[str, Any] | None:
    """Load the exact market, timeframe, and saved channel for an opportunity link."""
    with _connect() as conn:
        row = conn.execute(
            """SELECT e.id, e.ticker, e.timeframes, e.channel_json, e.zone_side, e.directions,
                      e.asset_class, e.liquidity_group, o.captured_at, o.distance_atr,
                      o.cvd_share, o.open_interest_change_pct, o.book_imbalance, o.spread_bps
               FROM passive_events e
               LEFT JOIN passive_event_observations o ON o.event_id=e.id AND o.captured_at=(
                   SELECT MAX(captured_at) FROM passive_event_observations WHERE event_id=e.id
               )
               WHERE e.id=?""",
            (int(event_id),),
        ).fetchone()
    if not row:
        return None
    channel = None
    try:
        channel = json.loads(row["channel_json"]) if row["channel_json"] else None
    except (json.JSONDecodeError, TypeError):
        pass
    return {
        "event_id": int(row["id"]), "ticker": str(row["ticker"]),
        "interval": str(row["timeframes"]).split(",")[0].strip(), "proposal": channel,
        "side": row["zone_side"], "direction": row["directions"],
        "asset_class": row["asset_class"], "liquidity_group": row["liquidity_group"],
        "captured_at": row["captured_at"], "distance_atr": row["distance_atr"],
        "current_features": {key: row[key] for key in (
            "cvd_share", "open_interest_change_pct", "book_imbalance", "spread_bps"
        )},
    }


def passive_research_dataset(limit: int = 10000) -> pd.DataFrame:
    with _connect() as conn:
        return pd.read_sql_query(
            """SELECT e.id event_id, e.ticker, e.started_at, e.zone_side, e.zone_low, e.zone_high,
                      e.zone_center,
                      e.reference_atr, e.agreement, e.timeframes, e.directions, e.status, e.outcome,
                      e.outcome_at, e.source, e.asset_class, e.liquidity_group, e.volume_percentile,
                      e.nearby_timeframes, e.nearby_directions, e.channel_json,
                      o.captured_at, o.price, o.distance_atr, o.phase,
                      o.funding_rate, o.open_interest, o.open_interest_change_pct, o.cvd_share,
                      o.book_imbalance, o.spread_bps, o.oracle_basis_bps
               FROM passive_events e
               LEFT JOIN passive_event_observations o ON o.event_id=e.id
               WHERE NOT EXISTS (SELECT 1 FROM passive_event_summaries s WHERE s.event_id=e.id)
               ORDER BY e.id DESC, o.captured_at ASC LIMIT ?""", conn, params=(limit,),
        )


def passive_event_dataset(limit: int = 1_000_000) -> pd.DataFrame:
    """Return one permanent research row per event, combining summaries and recent raw data."""
    from pattern_dataset import compact_pattern_dataset

    recent = compact_pattern_dataset(passive_research_dataset(limit=limit))
    with _connect() as conn:
        stored = conn.execute(
            "SELECT summary_json FROM passive_event_summaries ORDER BY event_id DESC LIMIT ?", (limit,)
        ).fetchall()
    summaries = pd.DataFrame([json.loads(row["summary_json"]) for row in stored]) if stored else pd.DataFrame()
    if summaries.empty:
        return recent
    if recent.empty:
        return summaries
    combined = pd.concat([recent, summaries], ignore_index=True, sort=False)
    return combined.drop_duplicates("event_id", keep="first")


def _json_safe(value: Any) -> Any:
    if value is None:
        return None
    try:
        if bool(pd.isna(value)):
            return None
    except (TypeError, ValueError):
        pass
    if isinstance(value, pd.Timestamp):
        return value.isoformat()
    if hasattr(value, "item"):
        value = value.item()
    return value


def compact_passive_observations(raw_days: int = 30) -> dict[str, int]:
    """Preserve completed events as compact rows, then remove their old raw observations."""
    from pattern_dataset import compact_pattern_dataset

    cutoff = (datetime.now(timezone.utc) - pd.Timedelta(days=raw_days)).isoformat()
    with _connect() as conn:
        ids = [int(row["id"]) for row in conn.execute(
            """SELECT e.id FROM passive_events e
               LEFT JOIN passive_event_summaries s ON s.event_id=e.id
               WHERE e.status='complete' AND e.outcome_at < ? AND s.event_id IS NULL""",
            (cutoff,),
        ).fetchall()]
    summarized = deleted = 0
    for event_id in ids:
        with _connect() as conn:
            observations = pd.read_sql_query(
                """SELECT e.id event_id, e.ticker, e.started_at, e.zone_side, e.zone_low, e.zone_high,
                          e.zone_center, e.reference_atr, e.agreement, e.timeframes, e.directions,
                          e.status, e.outcome, e.outcome_at, e.source, e.asset_class, e.liquidity_group,
                          e.volume_percentile, e.nearby_timeframes, e.nearby_directions, e.channel_json,
                          o.captured_at, o.price, o.distance_atr, o.phase, o.funding_rate,
                          o.open_interest, o.open_interest_change_pct, o.cvd_share,
                          o.book_imbalance, o.spread_bps, o.oracle_basis_bps
                   FROM passive_events e LEFT JOIN passive_event_observations o ON o.event_id=e.id
                   WHERE e.id=? ORDER BY o.captured_at""",
                conn, params=(event_id,),
            )
            compact = compact_pattern_dataset(observations)
            if compact.empty:
                continue
            payload = {key: _json_safe(value) for key, value in compact.iloc[0].to_dict().items()}
            conn.execute(
                "INSERT OR REPLACE INTO passive_event_summaries (event_id,summarized_at,summary_json) VALUES (?,?,?)",
                (event_id, datetime.now(timezone.utc).isoformat(), json.dumps(payload)),
            )
            deleted += conn.execute(
                "DELETE FROM passive_event_observations WHERE event_id=?", (event_id,)
            ).rowcount
            summarized += 1
    return {"events_summarized": summarized, "observations_deleted": int(deleted)}


def save_backfill_event(ticker: str, event: dict[str, Any]) -> bool:
    from taxonomy import asset_class
    fingerprint = hashlib.sha256(
        f"backfill|{ticker.upper()}|{event['timeframe']}|{event['side']}|{event['event_time']}|{event['zone_low']:.8f}".encode()
    ).hexdigest()
    center = (float(event["zone_low"]) + float(event["zone_high"])) / 2
    with _connect() as conn:
        cursor = conn.execute(
            """INSERT OR IGNORE INTO passive_events
               (fingerprint,ticker,started_at,last_seen,zone_side,zone_low,zone_high,zone_center,
                reference_atr,agreement,timeframes,directions,status,outcome,outcome_at,source,asset_class)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (fingerprint, ticker.upper(), event["event_time"], event["event_time"], event["side"],
             event["zone_low"], event["zone_high"], center, event["atr"], 1,
             event["timeframe"], event["direction"], "complete", event["outcome"],
             event["outcome_time"], "price_backfill", asset_class(ticker)),
        )
        if cursor.rowcount != 1:
            return False
        event_id = int(cursor.lastrowid)
        context = {key: event.get(key) for key in ("fit_score", "touches", "volume_z")}
        conn.execute(
            """INSERT INTO passive_event_observations
               (event_id,captured_minute,captured_at,price,distance_atr,context_json)
               VALUES (?,?,?,?,?,?)""",
            (event_id, event["event_time"], event["event_time"], event["price"],
             event["distance_atr"], json.dumps(context)),
        )
    return True


def save_screenshot(content: bytes | None, suffix: str = ".png") -> str | None:
    if not content:
        return None
    SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(content).hexdigest()[:20]
    path = SCREENSHOT_DIR / f"{digest}{suffix.lower()}"
    if not path.exists():
        path.write_bytes(content)
    return str(path.relative_to(ROOT))


def save_setup(result: dict[str, Any], meta: dict[str, Any], screenshot_path: str | None = None) -> tuple[int, bool]:
    signal_time = result.get("event_time") or pd.Timestamp(result["data"].iloc[-1].time).isoformat()
    fingerprint_text = "|".join([
        meta["ticker"].upper(), meta["interval"], signal_time, meta["line_role"],
        f"{float(meta['line_price']):.8f}", result["model_version"],
    ])
    fingerprint = hashlib.sha256(fingerprint_text.encode()).hexdigest()
    targets = result.get("targets") or []
    values = (
        fingerprint, datetime.now(timezone.utc).isoformat(), signal_time, meta["ticker"].upper(),
        meta["market"], meta["interval"], meta["line_role"], float(meta["line_price"]),
        result["price"], result["atr"], result["verdict"], result["score"], result["confidence"],
        int(result["eligible"]), result["regime"], result.get("trigger"), result.get("invalidation"),
        targets[0] if len(targets) > 0 else None, targets[1] if len(targets) > 1 else None,
        json.dumps(result["evidence"]), json.dumps(meta.get("extras", {})), screenshot_path,
        result["model_version"],
    )
    with _connect() as conn:
        cursor = conn.execute(
            """INSERT OR IGNORE INTO setups (
                fingerprint, created_at, signal_time, ticker, market, interval, line_role, line_price,
                price, atr, verdict, score, confidence, eligible, regime, trigger, invalidation,
                target1, target2, evidence_json, extras_json, screenshot_path, model_version
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", values,
        )
        created = cursor.rowcount == 1
        row = conn.execute("SELECT id FROM setups WHERE fingerprint=?", (fingerprint,)).fetchone()
        conn.execute(
            """UPDATE setups SET lane_position=?, anchor1_time=?, anchor1_price=?,
                      anchor2_time=?, anchor2_price=?, opposite_offset=?, event_json=? WHERE id=?""",
            (result.get("lane_position"), result.get("anchor1_time"), result.get("anchor1_price"),
             result.get("anchor2_time"), result.get("anchor2_price"), result.get("opposite_offset"),
             json.dumps({key: result.get(key) for key in (
                 "event_time", "event_state", "event_price", "event_boundary_price", "event_atr",
                 "event_candles_observed", "closed_inside", "sweep", "accepted_outside",
                 "max_inward_atr", "penetration_atr", "pressure_failure", "touch_count",
             )}), row["id"]),
        )
        return int(row["id"]), created


def evaluate_pending(ticker: str, interval: str, candles: pd.DataFrame) -> int:
    frame = candles.copy().sort_values("time").reset_index(drop=True)
    frame["time"] = pd.to_datetime(frame["time"], utc=True)
    written = 0
    with _connect() as conn:
        setups = conn.execute(
            """SELECT * FROM setups WHERE ticker=? AND interval=?
               AND event_json IS NOT NULL AND verdict <> 'NO BOUNDARY EVENT'""",
            (ticker.upper(), interval),
        ).fetchall()
        for setup in setups:
            future = frame[frame.time > pd.Timestamp(setup["signal_time"])].reset_index(drop=True)
            direction = 1 if setup["line_role"] == "Bottom of lane" else -1
            event = json.loads(setup["event_json"] or "{}")
            entry = float(event.get("event_price") or setup["price"])
            boundary = float(event.get("event_boundary_price") or setup["line_price"])
            risk = float(event.get("event_atr") or setup["atr"])
            if risk <= 0 or not event.get("event_time"):
                continue
            for horizon in HORIZONS:
                if len(future) < horizon:
                    continue
                exists = conn.execute("SELECT 1 FROM outcomes WHERE setup_id=? AND horizon=?", (setup["id"], horizon)).fetchone()
                if exists:
                    continue
                window = future.iloc[:horizon]
                if direction == 1:
                    mfe = (float(window.high.max()) - entry) / risk
                    mae = (float(window.low.min()) - entry) / risk
                else:
                    mfe = (entry - float(window.low.min())) / risk
                    mae = (entry - float(window.high.max())) / risk
                realized = direction * (float(window.iloc[-1].close) - entry) / risk
                first_hit_r = None
                event_outcome = "unresolved"
                target = entry + direction * risk
                outside_stop = boundary - .5 * risk if direction == 1 else boundary + .5 * risk
                for _, candle in window.iterrows():
                    outside_hit = float(candle.low) <= outside_stop if direction == 1 else float(candle.high) >= outside_stop
                    return_hit = float(candle.high) >= target if direction == 1 else float(candle.low) <= target
                    if outside_hit:
                        first_hit_r, event_outcome = -.5, "accepted outside"
                        break
                    if return_hit:
                        first_hit_r, event_outcome = 1.0, "returned inside"
                        break
                conn.execute(
                    """INSERT INTO outcomes
                       (setup_id,horizon,evaluated_at,end_price,mfe_r,mae_r,realized_r,target_hit,stop_hit,first_hit_r,event_outcome)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                    (setup["id"], horizon, datetime.now(timezone.utc).isoformat(), float(window.iloc[-1].close),
                     mfe, mae, realized, int(event_outcome == "returned inside"),
                     int(event_outcome == "accepted outside"), first_hit_r, event_outcome),
                )
                written += 1
    return written


def comparable_stats(interval: str, line_role: str, regime: str, horizon: int = 10) -> dict[str, Any]:
    with _connect() as conn:
        row = conn.execute(
            """SELECT COUNT(*) n, AVG(o.first_hit_r) expected_r,
                      AVG(CASE WHEN o.event_outcome='returned inside' THEN 1.0
                               WHEN o.event_outcome='accepted outside' THEN 0.0 END) win_rate,
                      AVG(o.target_hit) target_rate, AVG(o.stop_hit) stop_rate
               FROM outcomes o JOIN setups s ON s.id=o.setup_id
               WHERE o.horizon=? AND s.interval=? AND s.line_role=? AND s.regime=?""",
            (horizon, interval, line_role, regime),
        ).fetchone()
    return {k: row[k] for k in row.keys()}


def journal_frame(limit: int = 500) -> pd.DataFrame:
    with _connect() as conn:
        frame = pd.read_sql_query(
            """SELECT s.id, s.created_at, s.ticker, s.interval, s.lane_position, s.line_price,
                      s.verdict, s.score, s.regime, s.eligible,
                      o.event_outcome AS outcome_10, o.mfe_r AS inward_mfe_10,
                      o.mae_r AS outward_mae_10, s.event_json, s.extras_json
               FROM setups s LEFT JOIN outcomes o ON o.setup_id=s.id AND o.horizon=10
               ORDER BY s.id DESC LIMIT ?""", conn, params=(limit,),
        )
    if frame.empty:
        return frame
    event_fields = ("event_time", "event_state", "event_price", "event_boundary_price", "event_atr",
                    "event_candles_observed", "closed_inside", "sweep", "accepted_outside",
                    "max_inward_atr", "penetration_atr", "pressure_failure", "touch_count")
    context_fields = ("funding_rate", "open_interest", "open_interest_change_pct",
                      "recent_taker_buy_sell_ratio", "book_imbalance", "spread_bps",
                      "oracle_basis_bps", "underlying_session")
    def parsed(value: Any) -> dict[str, Any]:
        if not isinstance(value, (str, bytes, bytearray)) or not value:
            return {}
        try:
            return json.loads(value)
        except (json.JSONDecodeError, TypeError):
            return {}

    event_rows = frame.event_json.map(parsed)
    context_rows = frame.extras_json.map(parsed)
    for field in event_fields:
        frame[field] = event_rows.map(lambda row: row.get(field))
    for field in context_fields:
        frame[field] = context_rows.map(lambda row: row.get(field))
    return frame.drop(columns=["event_json", "extras_json", "score", "eligible", "regime"])


def compact_market_snapshots(dense_days: int = 14, sparse_days: int = 180) -> int:
    """Keep recent minute data, then 15-minute samples, and remove stale raw snapshots."""
    now = datetime.now(timezone.utc)
    dense_cutoff = pd.Timestamp(now - pd.Timedelta(days=dense_days)).isoformat()
    sparse_cutoff = pd.Timestamp(now - pd.Timedelta(days=sparse_days)).isoformat()
    with _connect() as conn:
        old = conn.execute("DELETE FROM market_snapshots WHERE captured_at < ?", (sparse_cutoff,)).rowcount
        thinned = conn.execute(
            """DELETE FROM market_snapshots
               WHERE captured_at < ?
                 AND (CAST(strftime('%M', captured_at) AS INTEGER) % 15) <> 0""",
            (dense_cutoff,),
        ).rowcount
    return int(old + thinned)


def record_market_snapshot(ticker: str, extras: dict[str, Any]) -> dict[str, Any]:
    """Persist public market context and return changes from the previous captured snapshot."""
    now = datetime.now(timezone.utc)
    minute = now.replace(second=0, microsecond=0).isoformat()
    enriched = dict(extras)
    with _connect() as conn:
        previous = conn.execute(
            "SELECT * FROM market_snapshots WHERE ticker=? ORDER BY captured_at DESC LIMIT 1", (ticker.upper(),)
        ).fetchone()
        conn.execute(
            """INSERT OR REPLACE INTO market_snapshots
               (ticker,captured_minute,captured_at,mark_price,open_interest,funding_rate,oracle_basis_bps,
                spread_bps,book_imbalance,taker_ratio,extras_json)
               VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (ticker.upper(), minute, now.isoformat(), extras.get("mark_price"), extras.get("open_interest"),
             extras.get("funding_rate"), extras.get("oracle_basis_bps"), extras.get("spread_bps"),
             extras.get("book_imbalance"), extras.get("recent_taker_buy_sell_ratio"), json.dumps(extras)),
        )
    if previous:
        prior_oi = previous["open_interest"]
        if prior_oi and extras.get("open_interest") is not None:
            enriched["open_interest_change_pct"] = (float(extras["open_interest"]) / float(prior_oi) - 1) * 100
        prior_mark = previous["mark_price"]
        if prior_mark and extras.get("mark_price") is not None:
            enriched["mark_price_change_pct"] = (float(extras["mark_price"]) / float(prior_mark) - 1) * 100
        enriched["snapshot_comparison_time"] = previous["captured_at"]
    return enriched


init_db()
