from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from typing import Any

import numpy as np
import pandas as pd

import journal
from analysis_engine import prepare


STUDY_VERSION = "frozen-vwap-zone-v1-prospective"
LOOKBACK = 20
ENTRY_DEPTHS_ATR = (1.0, 1.75, 2.5)
FAILURE_DEPTH_ATR = 5.0
MAX_HOURS = 12
CONTEXT_KEYS = {
    "mark_price", "funding_rate", "open_interest", "open_interest_change_pct",
    "oracle_basis_bps", "spread_bps", "book_imbalance", "recent_taker_buy_sell_ratio",
    "day_notional_volume", "liquidity_group", "volume_percentile", "asset_class",
}


def init_db() -> None:
    journal.init_db()
    with journal._connect() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS vwap_zone_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                fingerprint TEXT NOT NULL UNIQUE,
                study_version TEXT NOT NULL,
                ticker TEXT NOT NULL,
                timeframe TEXT NOT NULL DEFAULT '15m',
                crossed_at TEXT NOT NULL,
                detected_at TEXT NOT NULL,
                frozen_vwap REAL NOT NULL,
                frozen_lower_band REAL NOT NULL,
                frozen_atr REAL NOT NULL,
                entry1 REAL NOT NULL,
                entry2 REAL NOT NULL,
                entry3 REAL NOT NULL,
                failure_price REAL NOT NULL,
                status TEXT NOT NULL DEFAULT 'watching_zone',
                result TEXT,
                resolved_at TEXT,
                deepest_atr REAL NOT NULL DEFAULT 0,
                deepest_price REAL,
                filled_tranches INTEGER NOT NULL DEFAULT 0,
                lower_band_reclaimed INTEGER NOT NULL DEFAULT 0,
                midpoint_reclaimed INTEGER NOT NULL DEFAULT 0,
                vwap_reclaimed INTEGER NOT NULL DEFAULT 0,
                source TEXT NOT NULL DEFAULT 'live'
            );
            CREATE INDEX IF NOT EXISTS idx_vwap_zone_active
                ON vwap_zone_events(status,ticker,crossed_at);
            CREATE TABLE IF NOT EXISTS vwap_zone_observations (
                event_id INTEGER NOT NULL,
                captured_minute TEXT NOT NULL,
                captured_at TEXT NOT NULL,
                price REAL NOT NULL,
                depth_atr REAL NOT NULL,
                phase TEXT NOT NULL,
                context_json TEXT NOT NULL DEFAULT '{}',
                snapshot_id TEXT,
                PRIMARY KEY(event_id,captured_minute),
                FOREIGN KEY(event_id) REFERENCES vwap_zone_events(id)
            );
            """
        )
        observation_columns = {str(row["name"]) for row in conn.execute(
            "PRAGMA table_info(vwap_zone_observations)"
        ).fetchall()}
        if "snapshot_id" not in observation_columns:
            conn.execute("ALTER TABLE vwap_zone_observations ADD COLUMN snapshot_id TEXT")


def levels(candles: pd.DataFrame) -> dict[str, Any] | None:
    frame = prepare(candles).sort_values("time").reset_index(drop=True)
    if len(frame) < LOOKBACK + 2:
        return None
    typical = (frame.high.astype(float) + frame.low.astype(float) + frame.close.astype(float)) / 3
    volume = frame.volume.astype(float)
    weight = volume.rolling(LOOKBACK).sum().replace(0, np.nan)
    vwap = typical.mul(volume).rolling(LOOKBACK).sum() / weight
    second = typical.pow(2).mul(volume).rolling(LOOKBACK).sum() / weight
    deviation = (second - vwap.pow(2)).clip(lower=0).pow(.5)
    lower = vwap - deviation
    if pd.isna(lower.iloc[-1]) or pd.isna(lower.iloc[-2]):
        return None
    crossed = float(frame.iloc[-2].close) >= float(lower.iloc[-2]) and float(frame.iloc[-1].close) < float(lower.iloc[-1])
    return {
        "crossed": crossed, "crossed_at": pd.to_datetime(frame.iloc[-1].time, utc=True).isoformat(),
        "vwap": float(vwap.iloc[-1]), "lower_band": float(lower.iloc[-1]),
        "atr": max(float(frame.iloc[-1].atr), 1e-12),
    }


def _compact_context(context: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in context.items()
            if key in CONTEXT_KEYS or key.startswith(("of_", "binance_", "coinalyze_"))}


def _phase(depth: float, price: float, band: float, midpoint: float, vwap: float) -> str:
    if price >= vwap:
        return "VWAP reclaimed"
    if price >= midpoint:
        return "Above midpoint"
    if price >= band:
        return "Lower band reclaimed"
    if depth >= ENTRY_DEPTHS_ATR[-1]:
        return "Deep entry area"
    if depth >= ENTRY_DEPTHS_ATR[0]:
        return "Entry area"
    return "Between band and entry area"


def _observe_active(ticker: str, price: float, context: dict[str, Any], now: datetime,
                    snapshot_id: str | None = None) -> int:
    completed = 0
    with journal._connect() as conn:
        events = conn.execute(
            """SELECT * FROM vwap_zone_events WHERE ticker=? AND study_version=?
               AND status IN ('watching_zone','in_zone') ORDER BY crossed_at""",
            (ticker.upper(), STUDY_VERSION),
        ).fetchall()
        for event in events:
            atr, band, vwap = float(event["frozen_atr"]), float(event["frozen_lower_band"]), float(event["frozen_vwap"])
            midpoint = band + (vwap - band) / 2
            depth = (band - float(price)) / atr
            deepest = max(float(event["deepest_atr"]), depth)
            filled = sum(depth >= value for value in ENTRY_DEPTHS_ATR)
            prior_filled = int(event["filled_tranches"])
            lower_reclaimed = bool(event["lower_band_reclaimed"])
            middle_reclaimed = bool(event["midpoint_reclaimed"])
            vwap_reclaimed = bool(event["vwap_reclaimed"])
            if max(filled, prior_filled) > 0:
                lower_reclaimed |= float(price) >= band
                middle_reclaimed |= float(price) >= midpoint
                vwap_reclaimed |= float(price) >= vwap
            status, result, resolved_at = ("in_zone" if max(filled, prior_filled) else "watching_zone"), None, None
            if depth >= FAILURE_DEPTH_ATR:
                status, result, resolved_at = "complete", "Hard failure", now.isoformat()
            elif vwap_reclaimed:
                status, result, resolved_at = "complete", "Returned to frozen VWAP", now.isoformat()
            elif now - pd.to_datetime(event["crossed_at"], utc=True).to_pydatetime() >= pd.Timedelta(hours=MAX_HOURS):
                status, result, resolved_at = "complete", "Timed out after 12 hours", now.isoformat()
            phase = _phase(depth, float(price), band, midpoint, vwap)
            minute = now.replace(second=0, microsecond=0).isoformat()
            conn.execute(
                """INSERT OR REPLACE INTO vwap_zone_observations
                   (event_id,captured_minute,captured_at,price,depth_atr,phase,context_json,snapshot_id)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (int(event["id"]), minute, now.isoformat(), float(price), depth, phase,
                 json.dumps({} if snapshot_id else _compact_context(context)), snapshot_id),
            )
            conn.execute(
                """UPDATE vwap_zone_events SET status=?,result=?,resolved_at=?,deepest_atr=?,deepest_price=?,
                   filled_tranches=?,lower_band_reclaimed=?,midpoint_reclaimed=?,vwap_reclaimed=? WHERE id=?""",
                (status, result, resolved_at, deepest,
                 float(price) if depth >= float(event["deepest_atr"]) else event["deepest_price"],
                 max(filled, prior_filled), int(lower_reclaimed), int(middle_reclaimed), int(vwap_reclaimed), int(event["id"])),
            )
            completed += int(status == "complete")
    return completed


def record_scan(ticker: str, candles: pd.DataFrame, price: float,
                context: dict[str, Any] | None = None,
                snapshot_id: str | None = None) -> tuple[bool, int]:
    init_db()
    now = datetime.now(timezone.utc)
    context = context or {}
    completed = _observe_active(ticker, price, context, now, snapshot_id)
    calculated = levels(candles)
    if not calculated or not calculated["crossed"]:
        return False, completed
    fingerprint = hashlib.sha256(
        f"{ticker.upper()}|{calculated['crossed_at']}|{STUDY_VERSION}".encode()
    ).hexdigest()
    atr, band, vwap = calculated["atr"], calculated["lower_band"], calculated["vwap"]
    entries = [band - depth * atr for depth in ENTRY_DEPTHS_ATR]
    failure = band - FAILURE_DEPTH_ATR * atr
    with journal._connect() as conn:
        recent = conn.execute(
            """SELECT crossed_at,status FROM vwap_zone_events
               WHERE ticker=? AND study_version=? ORDER BY crossed_at DESC LIMIT 1""",
            (ticker.upper(), STUDY_VERSION),
        ).fetchone()
        if recent:
            elapsed = pd.to_datetime(calculated["crossed_at"], utc=True) - pd.to_datetime(recent["crossed_at"], utc=True)
            if recent["status"] in ("watching_zone", "in_zone") or elapsed < pd.Timedelta(hours=4):
                return False, completed
        cursor = conn.execute(
            """INSERT OR IGNORE INTO vwap_zone_events
               (fingerprint,study_version,ticker,crossed_at,detected_at,frozen_vwap,frozen_lower_band,
                frozen_atr,entry1,entry2,entry3,failure_price,deepest_price)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (fingerprint, STUDY_VERSION, ticker.upper(), calculated["crossed_at"], now.isoformat(),
             vwap, band, atr, *entries, failure, float(price)),
        )
        created = cursor.rowcount > 0
    if created:
        _observe_active(ticker, price, context, now)
    return created, completed


def active_tickers() -> list[str]:
    init_db()
    with journal._connect() as conn:
        rows = conn.execute(
            """SELECT DISTINCT ticker FROM vwap_zone_events
               WHERE study_version=? AND status IN ('watching_zone','in_zone')""",
            (STUDY_VERSION,),
        ).fetchall()
    return [str(row[0]) for row in rows]


def study_summary() -> dict[str, Any]:
    init_db()
    with journal._connect() as conn:
        row = conn.execute(
            """SELECT COUNT(*) events,COUNT(DISTINCT ticker) markets,
                      SUM(status='complete') completed,SUM(result='Returned to frozen VWAP') returns,
                      SUM(result='Hard failure') failures,SUM(result='Timed out after 12 hours') timeouts,
                      SUM(status IN ('watching_zone','in_zone')) active
               FROM vwap_zone_events WHERE study_version=?""", (STUDY_VERSION,),
        ).fetchone()
        observations = conn.execute(
            """SELECT COUNT(*) n FROM vwap_zone_observations o JOIN vwap_zone_events e ON e.id=o.event_id
               WHERE e.study_version=?""", (STUDY_VERSION,),
        ).fetchone()["n"]
    return {key: int(row[key] or 0) for key in row.keys()} | {"observations": int(observations)}
