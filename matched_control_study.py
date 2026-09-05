from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import math
from typing import Any

import pandas as pd

import journal
from canonical_store import load_snapshot_features
from analysis_engine import prepare
from focused_channels import INVALIDATION_DISTANCE_ATR, STUDY_VERSION, init_focused_db


EXPERIMENT_VERSION = "matched-placebo-v2-frozen"
CONTROL_DISTANCE_ATR = 1.0
CONTROL_BLOCK_HOURS = 6
OUTCOME_HOURS = 12
TARGET_INWARD_ATR = 1.0
MIN_FINAL_PAIRS = 100
MIN_FINAL_DAYS = 20
MAX_INCONCLUSIVE_PAIRS = 200
MAX_INCONCLUSIVE_DAYS = 40
MIN_USEFUL_LIFT = .05
MAX_MATCH_AGE_DAYS = 14
MAX_MATCH_SCORE = 1.0
MIN_MATCHED_DIMENSIONS = 6
ROUND_TRIP_COST_BPS = 13.0


def init_matched_control_db() -> None:
    init_focused_db()
    with journal._connect() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS ordinary_price_controls (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                fingerprint TEXT NOT NULL UNIQUE,
                experiment_version TEXT NOT NULL,
                ticker TEXT NOT NULL,
                event_at TEXT NOT NULL,
                market_day TEXT NOT NULL,
                entry_price REAL NOT NULL,
                reference_atr REAL NOT NULL,
                distance_atr REAL NOT NULL,
                features_json TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'Observing',
                result TEXT,
                resolved_at TEXT,
                max_inward_atr REAL NOT NULL DEFAULT 0,
                max_outward_atr REAL NOT NULL DEFAULT 0,
                observations INTEGER NOT NULL DEFAULT 0
            );
            CREATE INDEX IF NOT EXISTS idx_ordinary_controls_open
                ON ordinary_price_controls(ticker,status,event_at);
            CREATE TABLE IF NOT EXISTS ordinary_price_observations (
                control_id INTEGER NOT NULL,
                captured_minute TEXT NOT NULL,
                captured_at TEXT NOT NULL,
                price REAL NOT NULL,
                PRIMARY KEY(control_id,captured_minute),
                FOREIGN KEY(control_id) REFERENCES ordinary_price_controls(id)
            );
            CREATE TABLE IF NOT EXISTS matched_boundary_controls (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                experiment_version TEXT NOT NULL,
                candidate_id INTEGER NOT NULL UNIQUE,
                control_id INTEGER NOT NULL UNIQUE,
                matched_at TEXT NOT NULL,
                match_score REAL NOT NULL,
                match_details_json TEXT NOT NULL,
                FOREIGN KEY(candidate_id) REFERENCES lower_channel_candidates(id),
                FOREIGN KEY(control_id) REFERENCES ordinary_price_controls(id)
            );
            CREATE TABLE IF NOT EXISTS matched_pair_results (
                pair_id INTEGER PRIMARY KEY,
                experiment_version TEXT NOT NULL,
                evaluated_at TEXT NOT NULL,
                status TEXT NOT NULL,
                boundary_result TEXT,
                control_result TEXT,
                boundary_net_r REAL,
                control_net_r REAL,
                boundary_observations INTEGER NOT NULL DEFAULT 0,
                control_observations INTEGER NOT NULL DEFAULT 0,
                FOREIGN KEY(pair_id) REFERENCES matched_boundary_controls(id)
            );
            """
        )


def pre_event_features(candles: pd.DataFrame, context: dict[str, Any]) -> dict[str, Any]:
    """Freeze a small, predeclared set of matching variables available before the outcome."""
    frame = prepare(candles).tail(20).copy()
    close = pd.to_numeric(frame.close, errors="coerce")
    returns = close.pct_change()

    def change(bars: int) -> float | None:
        if len(close) <= bars or not close.iloc[-bars - 1] or pd.isna(close.iloc[-bars - 1]):
            return None
        return float((close.iloc[-1] / close.iloc[-bars - 1] - 1) * 10_000)

    price = float(close.iloc[-1]) if len(close) else 0.0
    atr = float(frame.atr.iloc[-1]) if "atr" in frame and len(frame) else 0.0
    volume = context.get("day_notional_volume")
    spread = context.get("spread_bps")
    return_4h = change(16)
    if return_4h is None:
        regime = "Unknown"
    elif return_4h > 25:
        regime = "Rising"
    elif return_4h < -25:
        regime = "Falling"
    else:
        regime = "Flat"
    four_hour = close.tail(16)
    distance_traveled = ((float(four_hour.max()) - float(four_hour.iloc[-1])) / max(atr, 1e-12)
                         if len(four_hour) else None)
    return {
        "return_1h_bps": change(4),
        "return_4h_bps": return_4h,
        "volatility_4h_bps": float(returns.tail(16).std() * 10_000) if returns.tail(16).notna().sum() >= 8 else None,
        "downward_distance_4h_atr": distance_traveled,
        "atr_pct": atr / max(price, 1e-12),
        "log_daily_volume": math.log10(max(float(volume or 0), 1.0)),
        "spread_bps": None if spread is None else float(spread),
        "liquidity_group": str(context.get("liquidity_group") or "Unknown"),
        "utc_block": int(pd.Timestamp.now(tz="UTC").hour // 4),
        "trend_regime": regime,
    }


def record_ordinary_event(ticker: str, price: float, atr: float, distance_atr: float,
                          features: dict[str, Any], captured_at: datetime | None = None) -> int | None:
    """Freeze an ordinary-price event only when price is clearly away from the detected boundary."""
    if distance_atr < CONTROL_DISTANCE_ATR or atr <= 0 or price <= 0:
        return None
    init_matched_control_db()
    now = captured_at or datetime.now(timezone.utc)
    block = int(now.timestamp() // (CONTROL_BLOCK_HOURS * 3600))
    fingerprint = f"{EXPERIMENT_VERSION}|{ticker.upper()}|{block}"
    with journal._connect() as conn:
        cursor = conn.execute(
            """INSERT OR IGNORE INTO ordinary_price_controls
               (fingerprint,experiment_version,ticker,event_at,market_day,entry_price,reference_atr,
                distance_atr,features_json) VALUES (?,?,?,?,?,?,?,?,?)""",
            (fingerprint, EXPERIMENT_VERSION, ticker.upper(), now.isoformat(), now.date().isoformat(),
             float(price), float(atr), float(distance_atr), json.dumps(features)),
        )
        row = conn.execute("SELECT id FROM ordinary_price_controls WHERE fingerprint=?", (fingerprint,)).fetchone()
        control_id = int(row["id"])
        minute = now.replace(second=0, microsecond=0).isoformat()
        conn.execute(
            """INSERT OR IGNORE INTO ordinary_price_observations
               (control_id,captured_minute,captured_at,price) VALUES (?,?,?,?)""",
            (control_id, minute, now.isoformat(), float(price)),
        )
    return control_id if cursor.rowcount else None


def observe_ordinary_events(ticker: str, price: float, captured_at: datetime | None = None) -> int:
    init_matched_control_db()
    now = captured_at or datetime.now(timezone.utc)
    changed = 0
    with journal._connect() as conn:
        rows = conn.execute(
            """SELECT * FROM ordinary_price_controls
               WHERE experiment_version=? AND ticker=? AND status='Observing'""",
            (EXPERIMENT_VERSION, ticker.upper()),
        ).fetchall()
        for event in rows:
            minute = now.replace(second=0, microsecond=0).isoformat()
            conn.execute(
                """INSERT OR IGNORE INTO ordinary_price_observations
                   (control_id,captured_minute,captured_at,price) VALUES (?,?,?,?)""",
                (int(event["id"]), minute, now.isoformat(), float(price)),
            )
            observations = conn.execute(
                "SELECT * FROM ordinary_price_observations WHERE control_id=? ORDER BY captured_at",
                (int(event["id"]),),
            ).fetchall()
            atr = max(float(event["reference_atr"]), 1e-12)
            inward = [max(0.0, (float(row["price"]) - float(event["entry_price"])) / atr) for row in observations]
            outward = [max(0.0, (float(event["entry_price"]) - float(row["price"])) / atr) for row in observations]
            result = None
            resolved_at = None
            for row, inside, outside in zip(observations, inward, outward):
                if inside >= TARGET_INWARD_ATR:
                    result, resolved_at = "Moved at least 1 ATR upward", row["captured_at"]
                    break
                if outside >= INVALIDATION_DISTANCE_ATR:
                    result, resolved_at = "Moved at least 0.55 ATR downward", row["captured_at"]
                    break
            expired = now - pd.to_datetime(event["event_at"], utc=True).to_pydatetime() >= timedelta(hours=OUTCOME_HOURS)
            if expired and result is None:
                result, resolved_at = "No decisive reaction within 12 hours", now.isoformat()
            status = "Complete" if result else "Observing"
            conn.execute(
                """UPDATE ordinary_price_controls SET status=?,result=?,resolved_at=?,max_inward_atr=?,
                   max_outward_atr=?,observations=? WHERE id=?""",
                (status, result, resolved_at, max(inward), max(outward), len(observations), int(event["id"])),
            )
            changed += int(status == "Complete" and event["status"] != "Complete")
    update_pair_results()
    return changed


def _contact_features(conn: Any, candidate_id: int) -> dict[str, Any]:
    row = conn.execute(
        """SELECT o.context_json,o.snapshot_id FROM lower_channel_observations o
           JOIN lower_channel_candidates c ON c.id=o.candidate_id
           WHERE o.candidate_id=? AND o.captured_at>=c.contact_at ORDER BY o.captured_at LIMIT 1""",
        (candidate_id,),
    ).fetchone()
    if not row:
        return {}
    try:
        context = load_snapshot_features(row["snapshot_id"], row["context_json"])
        return dict(context.get("matched_control_features") or {})
    except (json.JSONDecodeError, TypeError):
        return {}


def _score(contact: dict[str, Any], control: dict[str, Any]) -> tuple[float, dict[str, float]]:
    scales = {
        "return_1h_bps": 25.0,
        "return_4h_bps": 75.0,
        "volatility_4h_bps": 20.0,
        "downward_distance_4h_atr": .75,
        "atr_pct": .005,
        "log_daily_volume": 1.0,
        "spread_bps": 3.0,
        "utc_block": 1.0,
    }
    parts: dict[str, float] = {}
    for key, scale in scales.items():
        left, right = contact.get(key), control.get(key)
        if left is None or right is None:
            continue
        parts[key] = abs(float(left) - float(right)) / scale
    if contact.get("liquidity_group") and control.get("liquidity_group"):
        parts["liquidity_group"] = 0.0 if contact["liquidity_group"] == control["liquidity_group"] else 1.0
    return (sum(parts.values()) / max(len(parts), 1), parts)


def match_unpaired_contacts() -> int:
    """Pair contacts outcome-blind; result columns are deliberately absent from selection SQL."""
    init_matched_control_db()
    now = datetime.now(timezone.utc)
    matched = 0
    with journal._connect() as conn:
        contacts = conn.execute(
            """SELECT c.id,c.ticker,c.contact_at FROM lower_channel_candidates c
               LEFT JOIN matched_boundary_controls m ON m.candidate_id=c.id
               WHERE c.study_version=? AND c.contact_at IS NOT NULL AND m.id IS NULL
               ORDER BY c.contact_at""",
            (STUDY_VERSION,),
        ).fetchall()
        for contact in contacts:
            features = _contact_features(conn, int(contact["id"]))
            if not features:
                continue
            earliest = (pd.to_datetime(contact["contact_at"], utc=True) - pd.Timedelta(days=MAX_MATCH_AGE_DAYS)).isoformat()
            controls = conn.execute(
                """SELECT id,event_at,features_json FROM ordinary_price_controls
                   WHERE experiment_version=? AND ticker=? AND event_at<? AND event_at>=?
                     AND id NOT IN (SELECT control_id FROM matched_boundary_controls)""",
                (EXPERIMENT_VERSION, contact["ticker"], contact["contact_at"], earliest),
            ).fetchall()
            best = None
            for control in controls:
                try:
                    control_features = json.loads(control["features_json"] or "{}")
                except (json.JSONDecodeError, TypeError):
                    continue
                if features.get("trend_regime") != control_features.get("trend_regime"):
                    continue
                if features.get("utc_block") != control_features.get("utc_block"):
                    continue
                if (features.get("liquidity_group") not in {None, "Unknown"}
                        and features.get("liquidity_group") != control_features.get("liquidity_group")):
                    continue
                score, details = _score(features, control_features)
                if len(details) < MIN_MATCHED_DIMENSIONS:
                    continue
                age_days = abs((pd.to_datetime(contact["contact_at"], utc=True)
                                - pd.to_datetime(control["event_at"], utc=True)).total_seconds()) / 86400
                details["age_days"] = age_days
                score += .25 * age_days / MAX_MATCH_AGE_DAYS
                if score > MAX_MATCH_SCORE:
                    continue
                candidate = (score, int(control["id"]), details)
                if best is None or candidate[0] < best[0]:
                    best = candidate
            if best is None:
                continue
            conn.execute(
                """INSERT OR IGNORE INTO matched_boundary_controls
                   (experiment_version,candidate_id,control_id,matched_at,match_score,match_details_json)
                   VALUES (?,?,?,?,?,?)""",
                (EXPERIMENT_VERSION, int(contact["id"]), best[1], now.isoformat(), best[0], json.dumps(best[2])),
            )
            matched += 1
    update_pair_results()
    return matched


def _five_minute_path(rows: list[Any], event_at: Any) -> list[tuple[pd.Timestamp, float]]:
    start = pd.to_datetime(event_at, utc=True)
    buckets: dict[int, tuple[pd.Timestamp, float]] = {}
    for row in rows:
        when = pd.to_datetime(row["captured_at"], utc=True)
        bucket = int((when - start).total_seconds() // 300)
        if bucket < 1 or bucket > OUTCOME_HOURS * 12:
            continue
        buckets[bucket] = (when, float(row["price"]))
    return [buckets[key] for key in sorted(buckets)]


def _fixed_outcome(rows: list[Any], event_at: Any, atr: float, now: datetime) -> dict[str, Any]:
    path = _five_minute_path(rows, event_at)
    expired = now - pd.to_datetime(event_at, utc=True).to_pydatetime() >= timedelta(hours=OUTCOME_HOURS)
    if not path:
        return {"status": "Complete" if expired else "Observing", "result": "Insufficient observations" if expired else None,
                "net_r": None, "observations": 0}
    entry = path[0][1]
    risk = INVALIDATION_DISTANCE_ATR * max(float(atr), 1e-12)
    target = entry + TARGET_INWARD_ATR * float(atr)
    stop = entry - risk
    result = None
    net_r = None
    costs_r = entry * (ROUND_TRIP_COST_BPS / 10_000) / max(risk, 1e-12)
    for _, price in path[1:]:
        if price >= target:
            result, net_r = "Recovery", TARGET_INWARD_ATR / INVALIDATION_DISTANCE_ATR - costs_r
            break
        if price <= stop:
            result, net_r = "Failure", -1.0 - costs_r
            break
    if result is None and expired:
        result = "No decisive reaction"
        net_r = (path[-1][1] - entry) / max(risk, 1e-12) - costs_r
    return {"status": "Complete" if result else "Observing", "result": result,
            "net_r": net_r, "observations": len(path)}


def update_pair_results() -> int:
    """Evaluate both sides on the same five-minute grid and frozen economic assumptions."""
    init_matched_control_db()
    now = datetime.now(timezone.utc)
    changed = 0
    with journal._connect() as conn:
        pairs = conn.execute(
            """SELECT m.id pair_id,c.id candidate_id,c.contact_at,c.reference_atr,
                      o.id control_id,o.event_at control_at,o.reference_atr control_atr
               FROM matched_boundary_controls m
               JOIN lower_channel_candidates c ON c.id=m.candidate_id
               JOIN ordinary_price_controls o ON o.id=m.control_id
               WHERE m.experiment_version=?""", (EXPERIMENT_VERSION,),
        ).fetchall()
        for pair in pairs:
            boundary_rows = conn.execute(
                """SELECT captured_at,price FROM lower_channel_observations
                   WHERE candidate_id=? AND captured_at>=? ORDER BY captured_at""",
                (int(pair["candidate_id"]), pair["contact_at"]),
            ).fetchall()
            control_rows = conn.execute(
                """SELECT captured_at,price FROM ordinary_price_observations
                   WHERE control_id=? AND captured_at>=? ORDER BY captured_at""",
                (int(pair["control_id"]), pair["control_at"]),
            ).fetchall()
            boundary = _fixed_outcome(boundary_rows, pair["contact_at"], pair["reference_atr"], now)
            control = _fixed_outcome(control_rows, pair["control_at"], pair["control_atr"], now)
            status = "Complete" if boundary["status"] == control["status"] == "Complete" else "Observing"
            prior = conn.execute("SELECT status FROM matched_pair_results WHERE pair_id=?", (int(pair["pair_id"]),)).fetchone()
            conn.execute(
                """INSERT INTO matched_pair_results
                   (pair_id,experiment_version,evaluated_at,status,boundary_result,control_result,
                    boundary_net_r,control_net_r,boundary_observations,control_observations)
                   VALUES (?,?,?,?,?,?,?,?,?,?) ON CONFLICT(pair_id) DO UPDATE SET
                   evaluated_at=excluded.evaluated_at,status=excluded.status,
                   boundary_result=excluded.boundary_result,control_result=excluded.control_result,
                   boundary_net_r=excluded.boundary_net_r,control_net_r=excluded.control_net_r,
                   boundary_observations=excluded.boundary_observations,
                   control_observations=excluded.control_observations""",
                (int(pair["pair_id"]), EXPERIMENT_VERSION, now.isoformat(), status,
                 boundary["result"], control["result"], boundary["net_r"], control["net_r"],
                 boundary["observations"], control["observations"]),
            )
            changed += int(status == "Complete" and (prior is None or prior["status"] != "Complete"))
    return changed


def experiment_summary() -> dict[str, Any]:
    init_matched_control_db()
    with journal._connect() as conn:
        controls = conn.execute(
            "SELECT COUNT(*) n FROM ordinary_price_controls WHERE experiment_version=?", (EXPERIMENT_VERSION,)
        ).fetchone()["n"]
        rows = pd.read_sql_query(
            """SELECT m.match_score,c.ticker,c.contact_at,p.status,
                      p.boundary_result,p.control_result,p.boundary_net_r,p.control_net_r
               FROM matched_boundary_controls m
               JOIN lower_channel_candidates c ON c.id=m.candidate_id
               LEFT JOIN matched_pair_results p ON p.pair_id=m.id
               WHERE m.experiment_version=?""",
            conn, params=(EXPERIMENT_VERSION,),
        )
    completed = rows[rows.status.eq("Complete")].copy() if not rows.empty else rows
    if not completed.empty:
        completed["boundary_recovery"] = completed.boundary_result.astype(str).eq("Recovery")
        completed["control_recovery"] = completed.control_result.astype(str).eq("Recovery")
        completed["contact_day"] = pd.to_datetime(
            completed.contact_at, utc=True, errors="coerce"
        ).dt.date
        completed["pair_difference"] = (
            completed.boundary_recovery.astype(float) - completed.control_recovery.astype(float)
        )
        boundary_rate = float(completed.boundary_recovery.mean())
        control_rate = float(completed.control_recovery.mean())
        daily = completed.groupby("contact_day").pair_difference.mean()
        days = int(len(daily))
        if days >= 5:
            standard_error = float(daily.std(ddof=1) / math.sqrt(days))
            cluster_low = float(daily.mean() - 1.96 * standard_error)
            cluster_high = float(daily.mean() + 1.96 * standard_error)
        else:
            cluster_low = cluster_high = None
    else:
        boundary_rate = control_rate = None
        days = 0
        cluster_low = cluster_high = None
    boundary_net = float(completed.boundary_net_r.dropna().mean()) if not completed.empty and completed.boundary_net_r.notna().any() else None
    control_net = float(completed.control_net_r.dropna().mean()) if not completed.empty and completed.control_net_r.notna().any() else None
    pairs = len(completed)
    if pairs >= MIN_FINAL_PAIRS and days >= MIN_FINAL_DAYS and cluster_low is not None:
        if cluster_low > 0 and boundary_net is not None and control_net is not None and boundary_net > control_net:
            verdict = "Promising line effect - ready for untouched validation"
        elif cluster_high < MIN_USEFUL_LIFT:
            verdict = "No economically useful line advantage detected"
        elif pairs >= MAX_INCONCLUSIVE_PAIRS and days >= MAX_INCONCLUSIVE_DAYS:
            verdict = "Final review required - retire the line thesis if still inconclusive"
        else:
            verdict = "Inconclusive - continue to the maximum checkpoint"
    elif pairs == 0:
        verdict = "Building matched comparisons"
    else:
        verdict = "Collecting—not enough independent evidence"
    return {
        "version": EXPERIMENT_VERSION,
        "ordinary_events": int(controls),
        "matched_pairs": int(len(rows)),
        "completed_pairs": int(pairs),
        "market_days": days,
        "markets": int(completed.ticker.nunique()) if not completed.empty else 0,
        "boundary_rate": boundary_rate,
        "control_rate": control_rate,
        "difference": None if boundary_rate is None else boundary_rate - control_rate,
        "boundary_net_r": boundary_net,
        "control_net_r": control_net,
        "cluster_low": cluster_low,
        "cluster_high": cluster_high,
        "cost_bps": ROUND_TRIP_COST_BPS,
        "max_match_score": MAX_MATCH_SCORE,
        "verdict": verdict,
        "target_pairs": MIN_FINAL_PAIRS,
        "target_days": MIN_FINAL_DAYS,
        "maximum_pairs": MAX_INCONCLUSIVE_PAIRS,
        "maximum_days": MAX_INCONCLUSIVE_DAYS,
    }
