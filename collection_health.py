"""Collection expectations, ongoing outage visibility, rollups and growth samples."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import math
import os

import pandas as pd

import journal


def init_health_db():
    journal.init_db()
    with journal._connect() as conn:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS collection_expectations (
                source TEXT NOT NULL,symbol TEXT NOT NULL,started_at TEXT NOT NULL,
                ended_at TEXT,interval_seconds INTEGER NOT NULL,
                PRIMARY KEY(source,symbol,started_at));
            CREATE TABLE IF NOT EXISTS storage_samples (
                sampled_at TEXT PRIMARY KEY,sqlite_bytes INTEGER NOT NULL,
                parquet_bytes INTEGER NOT NULL,context_bytes INTEGER NOT NULL,total_bytes INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS retention_pins (
                study_key TEXT NOT NULL,parquet_path TEXT NOT NULL,
                PRIMARY KEY(study_key,parquet_path));
            CREATE TABLE IF NOT EXISTS market_partition_summaries (
                parquet_path TEXT NOT NULL,source TEXT NOT NULL,symbol TEXT NOT NULL,
                day TEXT NOT NULL,samples INTEGER NOT NULL,price_samples INTEGER NOT NULL,
                minimum_sampled_price REAL,maximum_sampled_price REAL,average_sampled_price REAL,
                average_open_interest REAL,average_funding_rate REAL,average_spread_bps REAL,
                PRIMARY KEY(parquet_path,symbol));
        """)


def set_expectations(source: str, symbols: list[str], interval: int, now=None):
    init_health_db()
    stamp = pd.Timestamp(now or datetime.now(timezone.utc)).isoformat()
    with journal._connect() as conn:
        old = {r["symbol"]: r for r in conn.execute(
            "SELECT * FROM collection_expectations WHERE source=? AND ended_at IS NULL", (source,))}
        for symbol, row in old.items():
            if symbol not in symbols or row["interval_seconds"] != interval:
                conn.execute("UPDATE collection_expectations SET ended_at=? WHERE source=? AND symbol=? AND ended_at IS NULL",
                             (stamp, source, symbol))
        for symbol in symbols:
            if symbol not in old or old[symbol]["interval_seconds"] != interval:
                conn.execute("INSERT INTO collection_expectations VALUES (?,?,?,NULL,?)", (source, symbol, stamp, interval))


def coverage_frame(hours=24, now=None) -> pd.DataFrame:
    """Expected slots include outages; alignment among stored rows is not uptime."""
    init_health_db()
    end = pd.Timestamp(now or datetime.now(timezone.utc))
    start = end - pd.Timedelta(hours=hours)
    result = []
    with journal._connect() as conn:
        exists = conn.execute("SELECT 1 FROM sqlite_master WHERE name='canonical_market_snapshots'").fetchone()
        if not exists:
            return pd.DataFrame()
        rows = conn.execute("SELECT * FROM collection_expectations WHERE started_at<? AND (ended_at IS NULL OR ended_at>?)",
                            (end.isoformat(), start.isoformat())).fetchall()
        for row in rows:
            begin = max(start, pd.Timestamp(row["started_at"]))
            finish = min(end, pd.Timestamp(row["ended_at"])) if row["ended_at"] else end
            interval = row["interval_seconds"]
            expected = max(0, math.floor((finish - begin).total_seconds() / interval))
            completed_until = begin + pd.Timedelta(seconds=expected * interval)
            slots = conn.execute("""SELECT COUNT(DISTINCT CAST((julianday(received_at)-julianday(?))*86400/? AS INTEGER)) n,
                MAX(received_at) latest FROM canonical_market_snapshots
                WHERE source=? AND canonical_symbol=? AND received_at>=? AND received_at<? AND migrated=0""",
                (begin.isoformat(), interval, row["source"], row["symbol"], begin.isoformat(), completed_until.isoformat())).fetchone()
            latest = conn.execute("SELECT MAX(received_at) FROM canonical_market_snapshots WHERE source=? AND canonical_symbol=? AND migrated=0",
                                  (row["source"], row["symbol"])).fetchone()[0]
            age = None if latest is None else (end-pd.Timestamp(latest)).total_seconds()
            result.append({"Source": row["source"], "Market": row["symbol"], "Expected slots": expected,
                           "Received slots": min(expected, slots["n"]),
                           "Coverage %": round(min(1,slots["n"]/expected)*100,1) if expected else None,
                           "Last observation": latest,
                           "State": "Ended" if row["ended_at"] else "Missing" if age is None or age>interval*2.5 else "Current",
                           "Gap minutes": round(age/60,1) if age is not None and age>interval*2.5 else None})
    return pd.DataFrame(result)


def source_freshness(now=None) -> pd.DataFrame:
    init_health_db()
    end=pd.Timestamp(now or datetime.now(timezone.utc))
    with journal._connect() as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='source_collection_state'").fetchone():
            return pd.DataFrame()
        rows=conn.execute("SELECT * FROM source_collection_state").fetchall()
    return pd.DataFrame([{"Source":r["source"],"Last observation":r["last_heartbeat_at"],
                          "State":"Missing" if (end-pd.Timestamp(r["last_heartbeat_at"])).total_seconds()>r["expected_interval_seconds"]*2.5 else "Current",
                          "Minutes since observation":round((end-pd.Timestamp(r["last_heartbeat_at"])).total_seconds()/60,1)} for r in rows])


def pin_snapshots(study_key: str, identifiers: list[str]):
    init_health_db()
    with journal._connect() as conn:
        for identifier in identifiers:
            row=conn.execute("SELECT parquet_path FROM canonical_market_snapshots WHERE snapshot_id=?",(identifier,)).fetchone()
            if not row:
                raise ValueError("Cannot pin missing snapshot")
            conn.execute("INSERT OR IGNORE INTO retention_pins VALUES (?,?)",(study_key,row[0]))


def summarize_partition(relative: str):
    init_health_db()
    with journal._connect() as conn:
        conn.execute("""INSERT OR REPLACE INTO market_partition_summaries
            SELECT parquet_path,source,canonical_symbol,substr(bucket_at,1,10),COUNT(*),
                COUNT(mark_price),MIN(mark_price),MAX(mark_price),AVG(mark_price),
                AVG(open_interest),AVG(funding_rate),AVG(spread_bps)
            FROM canonical_market_snapshots WHERE parquet_path=? GROUP BY parquet_path,source,canonical_symbol""",(relative,))


def sample_storage(now=None) -> dict:
    from canonical_store import STORE_ROOT, _store_bytes
    import context_data
    init_health_db()
    stamp=pd.Timestamp(now or datetime.now(timezone.utc)).floor("h").isoformat()
    sqlite_bytes=journal.DB_PATH.stat().st_size
    parquet_bytes=sum(p.stat().st_size for p in STORE_ROOT.rglob('*.parquet'))
    context_bytes=context_data.db_path().stat().st_size if context_data.db_path().exists() else 0
    total=_store_bytes()
    with journal._connect() as conn:
        conn.execute("INSERT OR IGNORE INTO storage_samples VALUES (?,?,?,?,?)",(stamp,sqlite_bytes,parquet_bytes,context_bytes,total))
        conn.execute("DELETE FROM storage_samples WHERE sampled_at<?",((pd.Timestamp(stamp)-pd.Timedelta(days=365)).isoformat(),))
    return {"total_bytes":total,"parquet_bytes":parquet_bytes,"sqlite_bytes":sqlite_bytes,"context_bytes":context_bytes}


def growth_summary() -> dict:
    init_health_db()
    with journal._connect() as conn:
        latest=conn.execute("SELECT * FROM storage_samples ORDER BY sampled_at DESC LIMIT 1").fetchone()
        if not latest:return {"measured_hours":0,"daily_growth_bytes":None}
        previous=conn.execute("SELECT * FROM storage_samples WHERE sampled_at>=? ORDER BY sampled_at LIMIT 1",
                              ((pd.Timestamp(latest['sampled_at'])-pd.Timedelta(days=7)).isoformat(),)).fetchone()
    hours=(pd.Timestamp(latest['sampled_at'])-pd.Timestamp(previous['sampled_at'])).total_seconds()/3600
    return {"measured_hours":hours,"daily_growth_bytes":(latest['total_bytes']-previous['total_bytes'])*24/hours if hours>=24 else None}
