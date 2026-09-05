from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import hashlib
import json
from typing import Any

import numpy as np
import pandas as pd

import journal
from analysis_engine import prepare


TIMEFRAME = "15m"
# Geometry describes how clearly a line can be located. It is never a trade
# filter or evidence that the next contact will hold.
MIN_QUALITY = 0.0
WATCH_DISTANCE_ATR = 1.0
CONTACT_DISTANCE_ATR = 0.20
INVALIDATION_DISTANCE_ATR = 0.55
STUDY_VERSION = "boundary-v4-open-contacts"
QUALIFICATION_VERSION = "line-clarity-only-v1"
MIN_COMPLETED_PER_GROUP = 30
MIN_UNIQUE_MARKETS = 10
MIN_CONTACT_DAYS = 10


@dataclass
class LowerChannel:
    ticker: str
    anchor1_time: str
    anchor1_price: float
    anchor2_time: str
    anchor2_price: float
    boundary_time: str
    boundary_price: float
    atr: float
    quality: float
    touches: int
    violations: int
    age_bars: int
    median_error_atr: float
    projection_stability_atr: float
    held_out_error_atr: float
    parallel_width_stability: float | None
    fake_line_percentile: float
    distance_atr: float
    phase: str


def init_focused_db() -> None:
    journal.init_db()
    with journal._connect() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS lower_channel_candidates (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                fingerprint TEXT NOT NULL UNIQUE,
                ticker TEXT NOT NULL,
                timeframe TEXT NOT NULL DEFAULT '15m',
                detected_at TEXT NOT NULL,
                last_seen TEXT NOT NULL,
                anchor1_time TEXT NOT NULL,
                anchor1_price REAL NOT NULL,
                anchor2_time TEXT NOT NULL,
                anchor2_price REAL NOT NULL,
                boundary_time TEXT NOT NULL,
                boundary_price REAL NOT NULL,
                reference_atr REAL NOT NULL,
                quality REAL NOT NULL,
                touches INTEGER NOT NULL,
                violations INTEGER NOT NULL,
                age_bars INTEGER NOT NULL,
                median_error_atr REAL NOT NULL,
                projection_stability_atr REAL NOT NULL,
                held_out_error_atr REAL NOT NULL,
                parallel_width_stability REAL,
                fake_line_percentile REAL NOT NULL DEFAULT 0,
                distance_atr REAL NOT NULL,
                phase TEXT NOT NULL,
                contact_at TEXT,
                confirmed_at TEXT,
                invalidated_at TEXT,
                stale_at TEXT,
                qualified_at_detection INTEGER NOT NULL DEFAULT 0,
                study_version TEXT NOT NULL DEFAULT 'legacy-v1',
                qualification_version TEXT NOT NULL DEFAULT 'legacy-dynamic',
                detected_quality REAL,
                detected_touches INTEGER,
                detected_fake_line_percentile REAL,
                metadata_json TEXT NOT NULL DEFAULT '{}'
            );
            CREATE INDEX IF NOT EXISTS idx_lower_channel_live
                ON lower_channel_candidates(phase,last_seen,ticker);
            CREATE TABLE IF NOT EXISTS lower_channel_observations (
                candidate_id INTEGER NOT NULL,
                captured_minute TEXT NOT NULL,
                captured_at TEXT NOT NULL,
                price REAL NOT NULL,
                boundary_price REAL NOT NULL,
                distance_atr REAL NOT NULL,
                phase TEXT NOT NULL,
                context_json TEXT NOT NULL DEFAULT '{}',
                snapshot_id TEXT,
                PRIMARY KEY(candidate_id,captured_minute),
                FOREIGN KEY(candidate_id) REFERENCES lower_channel_candidates(id)
            );
            CREATE TABLE IF NOT EXISTS lower_channel_alerts (
                candidate_id INTEGER PRIMARY KEY,
                sent_at TEXT NOT NULL,
                FOREIGN KEY(candidate_id) REFERENCES lower_channel_candidates(id)
            );
            CREATE TABLE IF NOT EXISTS focused_alert_deliveries (
                candidate_id INTEGER NOT NULL,
                alert_type TEXT NOT NULL,
                sent_at TEXT NOT NULL,
                PRIMARY KEY(candidate_id,alert_type),
                FOREIGN KEY(candidate_id) REFERENCES lower_channel_candidates(id)
            );
            CREATE TABLE IF NOT EXISTS lower_channel_results (
                candidate_id INTEGER PRIMARY KEY,
                evaluated_at TEXT NOT NULL,
                status TEXT NOT NULL,
                result TEXT,
                resolved_at TEXT,
                max_inward_atr REAL NOT NULL DEFAULT 0,
                max_outward_atr REAL NOT NULL DEFAULT 0,
                observations INTEGER NOT NULL DEFAULT 0,
                FOREIGN KEY(candidate_id) REFERENCES lower_channel_candidates(id)
            );
            CREATE TABLE IF NOT EXISTS lower_channel_evidence (
                candidate_id INTEGER NOT NULL,
                source TEXT NOT NULL,
                captured_at TEXT NOT NULL,
                evidence_json TEXT NOT NULL,
                PRIMARY KEY(candidate_id,source),
                FOREIGN KEY(candidate_id) REFERENCES lower_channel_candidates(id)
            );
            """
        )
        observation_columns = {str(row["name"]) for row in conn.execute(
            "PRAGMA table_info(lower_channel_observations)"
        ).fetchall()}
        if "snapshot_id" not in observation_columns:
            conn.execute("ALTER TABLE lower_channel_observations ADD COLUMN snapshot_id TEXT")
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(lower_channel_candidates)").fetchall()}
        if "fake_line_percentile" not in columns:
            conn.execute("ALTER TABLE lower_channel_candidates ADD COLUMN fake_line_percentile REAL NOT NULL DEFAULT 0")
        if "qualified_at_detection" not in columns:
            conn.execute("ALTER TABLE lower_channel_candidates ADD COLUMN qualified_at_detection INTEGER NOT NULL DEFAULT 0")
        if "study_version" not in columns:
            conn.execute("ALTER TABLE lower_channel_candidates ADD COLUMN study_version TEXT NOT NULL DEFAULT 'legacy-v1'")
        if "qualification_version" not in columns:
            conn.execute("ALTER TABLE lower_channel_candidates ADD COLUMN qualification_version TEXT NOT NULL DEFAULT 'legacy-dynamic'")
        if "detected_quality" not in columns:
            conn.execute("ALTER TABLE lower_channel_candidates ADD COLUMN detected_quality REAL")
        if "detected_touches" not in columns:
            conn.execute("ALTER TABLE lower_channel_candidates ADD COLUMN detected_touches INTEGER")
        if "detected_fake_line_percentile" not in columns:
            conn.execute("ALTER TABLE lower_channel_candidates ADD COLUMN detected_fake_line_percentile REAL")


def _pivot_indices(values: np.ndarray, window: int = 3, high: bool = False) -> list[int]:
    found = []
    for index in range(window, len(values) - window):
        segment = values[index - window:index + window + 1]
        if values[index] >= segment.max() if high else values[index] <= segment.min():
            found.append(index)
    return found


def _line(slope: float, intercept: float, x: np.ndarray) -> np.ndarray:
    return slope * x + intercept


def assess_lower_channel(ticker: str, candles: pd.DataFrame, lookback: int = 240) -> LowerChannel | None:
    """Score a lower channel without allowing the current contact to improve its quality."""
    full = prepare(candles).tail(lookback).reset_index(drop=True)
    if len(full) < 80:
        return None
    # The final two bars are reserved for approach/contact observation. Channel
    # quality is frozen using information that existed before that interaction.
    history = full.iloc[:-2].copy()
    lows = history.low.to_numpy(float)
    atrs = history.atr.to_numpy(float)
    pivots = _pivot_indices(lows, 3, high=False)[-24:]
    if len(pivots) < 2:
        return None

    x_all = np.arange(len(full), dtype=float)
    best: tuple[float, dict[str, Any]] | None = None
    for left_pos, first in enumerate(pivots[:-1]):
        for second in pivots[left_pos + 1:]:
            if second - first < 12:
                continue
            slope = (lows[second] - lows[first]) / (second - first)
            intercept = lows[first] - slope * first
            projected_history = _line(slope, intercept, np.arange(len(history), dtype=float))
            pivot_errors = np.abs((lows[pivots] - projected_history[pivots]) / np.maximum(atrs[pivots], 1e-12))
            contacts = [pivot for pivot, error in zip(pivots, pivot_errors) if pivot >= first and error <= .30]
            if len(contacts) < 2:
                continue

            # Refit through every independent contact instead of allowing two
            # hand-picked anchors to define the final line.
            fit_slope, fit_intercept = np.polyfit(np.asarray(contacts, float), lows[contacts], 1)
            projected = _line(float(fit_slope), float(fit_intercept), x_all)
            contact_errors = np.abs((lows[contacts] - projected[contacts]) / np.maximum(atrs[contacts], 1e-12))
            relevant = np.arange(contacts[0], len(history))
            violation_flags = lows[relevant] < projected[relevant] - .55 * atrs[relevant]
            violations = int(np.sum(violation_flags & ~np.r_[False, violation_flags[:-1]]))
            violation_share = float(np.mean(violation_flags))
            # A boundary already accepted below before the current approach is
            # historical decoration, not an active support candidate.
            history_index = len(history) - 1
            if float(history.close.iloc[-1]) < projected[history_index] - .55 * atrs[history_index]:
                continue

            loo_predictions = []
            if len(contacts) >= 4:
                for omitted in range(len(contacts)):
                    kept = contacts[:omitted] + contacts[omitted + 1:]
                    ls, li = np.polyfit(np.asarray(kept, float), lows[kept], 1)
                    loo_predictions.append(float(ls * x_all[-1] + li))
            stability = (float(np.std(loo_predictions)) / max(float(full.atr.iloc[-1]), 1e-12)
                         if loo_predictions else .50)

            prior, held_out = contacts[:-1], contacts[-1]
            if len(prior) >= 2:
                hs, hi = np.polyfit(np.asarray(prior, float), lows[prior], 1)
                held_error = abs(float(hs * held_out + hi) - lows[held_out]) / max(atrs[held_out], 1e-12)
            else:
                held_error = 1.0

            highs = history.high.to_numpy(float)
            high_pivots = [item for item in _pivot_indices(highs, 3, high=True) if item >= contacts[0]]
            widths = np.asarray([highs[item] - projected[item] for item in high_pivots], float)
            widths = widths[widths > 0]
            width_stability = None
            if len(widths) >= 3 and float(np.median(widths)) > 0:
                width_stability = float((np.quantile(widths, .75) - np.quantile(widths, .25)) / np.median(widths))

            age = len(history) - contacts[0]
            median_error = float(np.median(contact_errors))
            quality = (
                min(len(contacts) / 5, 1) * 30
                + min(age / 96, 1) * 15
                + max(0, 1 - median_error / .30) * 15
                + max(0, 1 - stability / .30) * 20
                + max(0, 1 - held_error / .40) * 10
                + (0 if width_stability is None else max(0, 1 - width_stability / .60) * 10)
                - min(violations * 5, 25)
                - min(violation_share * 50, 20)
            )
            # Compare the fitted boundary with deterministic perturbed lines.
            # This is stored prospectively; it prevents a visually convincing
            # line from being treated as special when similar fake lines fit as well.
            real_geometry = len(contacts) * 10 - violations * 12 - median_error * 10
            fake_scores = []
            base_atr = max(float(np.median(atrs[relevant])), 1e-12)
            span = max(contacts[-1] - contacts[0], 1)
            for slope_shift in (-.8, -.5, -.25, .25, .5, .8):
                for offset_atr in (-1.0, -.5, .5, 1.0):
                    fake_slope = float(fit_slope) + slope_shift * base_atr / span
                    fake_intercept = float(fit_intercept) + offset_atr * base_atr
                    fake_line = _line(fake_slope, fake_intercept, x_all)
                    fake_errors = np.abs((lows[pivots] - fake_line[pivots]) / np.maximum(atrs[pivots], 1e-12))
                    fake_contacts = [p for p, error in zip(pivots, fake_errors) if p >= contacts[0] and error <= .30]
                    fake_flags = lows[relevant] < fake_line[relevant] - .55 * atrs[relevant]
                    fake_violations = int(np.sum(fake_flags & ~np.r_[False, fake_flags[:-1]]))
                    fake_median = float(np.median(fake_errors)) if len(fake_errors) else 10.0
                    fake_scores.append(len(fake_contacts) * 10 - fake_violations * 12 - fake_median * 10)
            fake_percentile = float(np.mean(np.asarray(fake_scores) < real_geometry)) if fake_scores else 0.0
            details = {
                "contacts": contacts, "slope": float(fit_slope), "intercept": float(fit_intercept),
                "projected": projected, "violations": violations, "stability": stability,
                "held_error": held_error, "width_stability": width_stability, "age": age,
                "median_error": median_error,
                "fake_percentile": fake_percentile,
            }
            if best is None or quality > best[0]:
                best = (float(np.clip(quality, 0, 100)), details)

    if best is None:
        return None
    quality, details = best
    contacts = details["contacts"]
    boundary = float(details["projected"][-1])
    atr = max(float(full.atr.iloc[-1]), 1e-12)
    current_price = float(full.close.iloc[-1])
    current_low = float(full.low.iloc[-1])
    distance = max(0.0, (current_low - boundary) / atr) if current_low >= boundary else (current_low - boundary) / atr
    if distance < -INVALIDATION_DISTANCE_ATR:
        phase = "Broken"
    elif current_low <= boundary + CONTACT_DISTANCE_ATR * atr:
        phase = "At boundary"
    elif distance <= WATCH_DISTANCE_ATR:
        phase = "Approaching"
    else:
        phase = "Tracked"

    return LowerChannel(
        ticker=ticker.upper(),
        anchor1_time=pd.Timestamp(full.time.iloc[contacts[0]]).isoformat(),
        anchor1_price=float(details["projected"][contacts[0]]),
        anchor2_time=pd.Timestamp(full.time.iloc[contacts[-1]]).isoformat(),
        anchor2_price=float(details["projected"][contacts[-1]]),
        boundary_time=pd.Timestamp(full.time.iloc[-1]).isoformat(), boundary_price=boundary,
        atr=atr, quality=quality, touches=len(contacts), violations=details["violations"],
        age_bars=details["age"], median_error_atr=details["median_error"],
        projection_stability_atr=details["stability"], held_out_error_atr=details["held_error"],
        parallel_width_stability=details["width_stability"], distance_atr=float(distance), phase=phase,
        fake_line_percentile=details["fake_percentile"],
    )


def _fingerprint(channel: LowerChannel) -> str:
    raw = f"{channel.ticker}|{channel.anchor1_time}|{channel.anchor2_time}|{STUDY_VERSION}"
    return hashlib.sha256(raw.encode()).hexdigest()


def record_channel(channel: LowerChannel, price: float, context: dict[str, Any] | None = None,
                   snapshot_id: str | None = None) -> tuple[int, bool, str]:
    init_focused_db()
    now = datetime.now(timezone.utc)
    fingerprint = _fingerprint(channel)
    # This legacy column is retained for database compatibility. Version 4 does
    # not qualify reactions from line geometry; every detected contact is studied.
    qualified = False
    phase = "Invalidated" if channel.phase == "Broken" else channel.phase
    if phase == "At boundary":
        phase = "Waiting for confirmation"
    context = context or {}
    with journal._connect() as conn:
        existing = conn.execute("SELECT * FROM lower_channel_candidates WHERE fingerprint=?", (fingerprint,)).fetchone()
        created = existing is None
        if created:
            cursor = conn.execute(
                """INSERT INTO lower_channel_candidates
                   (fingerprint,ticker,detected_at,last_seen,anchor1_time,anchor1_price,anchor2_time,anchor2_price,
                    boundary_time,boundary_price,reference_atr,quality,touches,violations,age_bars,
                    median_error_atr,projection_stability_atr,held_out_error_atr,parallel_width_stability,fake_line_percentile,
                    distance_atr,phase,qualified_at_detection,study_version,qualification_version,
                    detected_quality,detected_touches,detected_fake_line_percentile,metadata_json)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (fingerprint, channel.ticker, now.isoformat(), now.isoformat(), channel.anchor1_time,
                 channel.anchor1_price, channel.anchor2_time, channel.anchor2_price, channel.boundary_time,
                 channel.boundary_price, channel.atr, channel.quality, channel.touches, channel.violations,
                 channel.age_bars, channel.median_error_atr, channel.projection_stability_atr,
                 channel.held_out_error_atr, channel.parallel_width_stability, channel.fake_line_percentile,
                 channel.distance_atr, phase, int(qualified), STUDY_VERSION, QUALIFICATION_VERSION,
                 channel.quality, channel.touches, channel.fake_line_percentile, json.dumps(context)),
            )
            candidate_id = int(cursor.lastrowid)
            prior_phase = None
            if phase == "Waiting for confirmation":
                conn.execute("UPDATE lower_channel_candidates SET contact_at=? WHERE id=?", (now.isoformat(), candidate_id))
            elif phase == "Invalidated":
                conn.execute("UPDATE lower_channel_candidates SET invalidated_at=? WHERE id=?", (now.isoformat(), candidate_id))
        else:
            candidate_id, prior_phase = int(existing["id"]), str(existing["phase"])
            if prior_phase in {"Confirmed", "Invalidated", "Stale", "Rejected"}:
                phase = prior_phase
            elif float(price) < channel.boundary_price - INVALIDATION_DISTANCE_ATR * channel.atr:
                phase = "Invalidated"
            elif prior_phase in {"At boundary", "Waiting for confirmation"} and float(price) >= channel.boundary_price + CONTACT_DISTANCE_ATR * channel.atr:
                phase = "Confirmed"
            elif channel.phase == "At boundary":
                phase = "Waiting for confirmation"
            conn.execute(
                """UPDATE lower_channel_candidates SET last_seen=?,boundary_time=?,boundary_price=?,reference_atr=?,
                   quality=?,touches=?,violations=?,age_bars=?,median_error_atr=?,projection_stability_atr=?,
                   held_out_error_atr=?,parallel_width_stability=?,fake_line_percentile=?,distance_atr=?,phase=?,metadata_json=?,
                   contact_at=CASE WHEN ?='Waiting for confirmation' THEN COALESCE(contact_at,?) ELSE contact_at END,
                   confirmed_at=CASE WHEN ?='Confirmed' THEN COALESCE(confirmed_at,?) ELSE confirmed_at END,
                   invalidated_at=CASE WHEN ?='Invalidated' THEN COALESCE(invalidated_at,?) ELSE invalidated_at END
                   WHERE id=?""",
                (now.isoformat(), channel.boundary_time, channel.boundary_price, channel.atr, channel.quality,
                 channel.touches, channel.violations, channel.age_bars, channel.median_error_atr,
                 channel.projection_stability_atr, channel.held_out_error_atr, channel.parallel_width_stability,
                 channel.fake_line_percentile, channel.distance_atr, phase, json.dumps(context), phase, now.isoformat(), phase,
                 now.isoformat(), phase, now.isoformat(), candidate_id),
            )
        minute = now.replace(second=0, microsecond=0).isoformat()
        conn.execute(
            """INSERT OR REPLACE INTO lower_channel_observations
               (candidate_id,captured_minute,captured_at,price,boundary_price,distance_atr,phase,
                context_json,snapshot_id)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (candidate_id, minute, now.isoformat(), float(price), channel.boundary_price,
             channel.distance_atr, phase, json.dumps({} if snapshot_id else context), snapshot_id),
        )
        external = {key: value for key, value in context.items()
                    if key.startswith("coinalyze_") or key.startswith("binance_")}
        if external:
            conn.execute(
                """INSERT INTO lower_channel_evidence(candidate_id,source,captured_at,evidence_json)
                   VALUES (?,?,?,?) ON CONFLICT(candidate_id,source) DO UPDATE SET
                   captured_at=excluded.captured_at,evidence_json=excluded.evidence_json""",
                (candidate_id, "cross-exchange derivatives", now.isoformat(), json.dumps(external)),
            )
        conn.execute(
            """UPDATE lower_channel_candidates SET phase='Stale',stale_at=COALESCE(stale_at,?)
               WHERE ticker=? AND id<>? AND phase IN ('Tracked','Approaching','At boundary','Waiting for confirmation')""",
            (now.isoformat(), channel.ticker, candidate_id),
        )
    return candidate_id, created, phase


def update_focused_outcomes() -> int:
    """Resolve direct post-contact reactions without imposing a trade target or stop."""
    init_focused_db()
    now = datetime.now(timezone.utc)
    resolved = 0
    with journal._connect() as conn:
        candidates = conn.execute(
            """SELECT c.* FROM lower_channel_candidates c
               WHERE c.contact_at IS NOT NULL AND c.study_version=? AND c.phase<>'Rejected'""",
            (STUDY_VERSION,),
        ).fetchall()
        for candidate in candidates:
            observations = conn.execute(
                """SELECT * FROM lower_channel_observations
                   WHERE candidate_id=? AND captured_at>=? ORDER BY captured_at""",
                (int(candidate["id"]), candidate["contact_at"]),
            ).fetchall()
            if not observations:
                continue
            atr = max(float(candidate["reference_atr"]), 1e-12)
            inward = [max(0.0, (float(row["price"]) - float(row["boundary_price"])) / atr) for row in observations]
            outward = [max(0.0, (float(row["boundary_price"]) - float(row["price"])) / atr) for row in observations]
            result, resolved_at = None, None
            for row, inward_move, outward_move in zip(observations, inward, outward):
                if inward_move >= 1.0:
                    result, resolved_at = "Moved at least 1 ATR inside", row["captured_at"]
                    break
                if outward_move >= INVALIDATION_DISTANCE_ATR:
                    result, resolved_at = "Accepted below the boundary", row["captured_at"]
                    break
            contact_time = pd.to_datetime(candidate["contact_at"], utc=True)
            expired = now - contact_time.to_pydatetime() >= pd.Timedelta(hours=12)
            status = "Complete" if result or expired else "Observing"
            if expired and result is None:
                result, resolved_at = "No decisive reaction within 12 hours", now.isoformat()
            prior = conn.execute("SELECT status FROM lower_channel_results WHERE candidate_id=?", (int(candidate["id"]),)).fetchone()
            conn.execute(
                """INSERT INTO lower_channel_results
                   (candidate_id,evaluated_at,status,result,resolved_at,max_inward_atr,max_outward_atr,observations)
                   VALUES (?,?,?,?,?,?,?,?)
                   ON CONFLICT(candidate_id) DO UPDATE SET evaluated_at=excluded.evaluated_at,status=excluded.status,
                   result=excluded.result,resolved_at=excluded.resolved_at,max_inward_atr=excluded.max_inward_atr,
                   max_outward_atr=excluded.max_outward_atr,observations=excluded.observations""",
                (int(candidate["id"]), now.isoformat(), status, result, resolved_at, max(inward), max(outward), len(observations)),
            )
            resolved += int(status == "Complete" and (prior is None or prior["status"] != "Complete"))
    return resolved


def live_channels() -> pd.DataFrame:
    init_focused_db()
    with journal._connect() as conn:
        return pd.read_sql_query(
            """SELECT *, qualified_at_detection AS qualified
               FROM lower_channel_candidates
               WHERE study_version=? AND phase IN ('Tracked','Approaching','At boundary','Waiting for confirmation','Confirmed')
               ORDER BY CASE phase WHEN 'Confirmed' THEN 0 WHEN 'Waiting for confirmation' THEN 1
                    WHEN 'At boundary' THEN 2 WHEN 'Approaching' THEN 3 ELSE 4 END, quality DESC""",
            conn, params=(STUDY_VERSION,),
        )


def recent_channels(limit: int = 100) -> pd.DataFrame:
    init_focused_db()
    with journal._connect() as conn:
        return pd.read_sql_query(
            """SELECT c.*,r.status AS result_status,r.result,r.max_inward_atr,r.max_outward_atr,r.observations
               FROM lower_channel_candidates c LEFT JOIN lower_channel_results r ON r.candidate_id=c.id
               WHERE c.study_version=? ORDER BY c.last_seen DESC LIMIT ?""",
            conn, params=(STUDY_VERSION, int(limit)),
        )


def save_external_evidence(candidate_id: int, source: str, captured_at: str,
                           evidence: dict[str, Any]) -> None:
    init_focused_db()
    with journal._connect() as conn:
        conn.execute(
            """INSERT INTO lower_channel_evidence(candidate_id,source,captured_at,evidence_json)
               VALUES (?,?,?,?) ON CONFLICT(candidate_id,source) DO UPDATE SET
               captured_at=excluded.captured_at,evidence_json=excluded.evidence_json""",
            (int(candidate_id), source, captured_at, json.dumps(evidence)),
        )


def evidence_coverage() -> dict[str, int]:
    init_focused_db()
    with journal._connect() as conn:
        total = conn.execute(
            "SELECT COUNT(*) AS n FROM lower_channel_candidates WHERE contact_at IS NOT NULL"
        ).fetchone()["n"]
        enriched = conn.execute(
            "SELECT COUNT(DISTINCT candidate_id) AS n FROM lower_channel_evidence"
        ).fetchone()["n"]
    return {"contacts": int(total), "enriched": int(enriched)}


def monitored_tickers() -> list[str]:
    frame = live_channels()
    if frame.empty:
        return []
    return frame[frame.phase.isin(["Approaching", "At boundary", "Waiting for confirmation"])].ticker.astype(str).drop_duplicates().tolist()


def mark_alert_sent(candidate_id: int) -> bool:
    now = datetime.now(timezone.utc).isoformat()
    with journal._connect() as conn:
        cursor = conn.execute(
            "INSERT OR IGNORE INTO lower_channel_alerts(candidate_id,sent_at) VALUES (?,?)", (int(candidate_id), now)
        )
    return cursor.rowcount > 0


def mark_focused_delivery(candidate_id: int, alert_type: str) -> bool:
    now = datetime.now(timezone.utc).isoformat()
    with journal._connect() as conn:
        cursor = conn.execute(
            "INSERT OR IGNORE INTO focused_alert_deliveries(candidate_id,alert_type,sent_at) VALUES (?,?,?)",
            (int(candidate_id), str(alert_type), now),
        )
    return cursor.rowcount > 0


def boundary_alert_candidates() -> pd.DataFrame:
    """Return every current mechanically detected boundary contact."""
    init_focused_db()
    cutoff = (datetime.now(timezone.utc) - pd.Timedelta(minutes=15)).isoformat()
    with journal._connect() as conn:
        return pd.read_sql_query(
            """SELECT c.*, c.qualified_at_detection AS qualified
               FROM lower_channel_candidates c
               LEFT JOIN focused_alert_deliveries d ON d.candidate_id=c.id AND d.alert_type='boundary'
               WHERE c.study_version=? AND c.touches>=2 AND c.distance_atr BETWEEN ? AND .75
                 AND c.last_seen>=? AND c.phase NOT IN ('Stale','Confirmed') AND d.candidate_id IS NULL""",
            conn, params=(STUDY_VERSION, -INVALIDATION_DISTANCE_ATR, cutoff),
        )


def confirmation_candidates() -> pd.DataFrame:
    init_focused_db()
    cutoff = (datetime.now(timezone.utc) - pd.Timedelta(minutes=15)).isoformat()
    with journal._connect() as conn:
        return pd.read_sql_query(
            """SELECT c.*, c.qualified_at_detection AS qualified FROM lower_channel_candidates c
               LEFT JOIN focused_alert_deliveries a ON a.candidate_id=c.id AND a.alert_type='confirmation'
               WHERE c.study_version=? AND c.phase='Confirmed' AND c.last_seen>=? AND a.candidate_id IS NULL""",
            conn, params=(STUDY_VERSION, cutoff),
        )
