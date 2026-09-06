from __future__ import annotations

from datetime import datetime, timedelta, timezone
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import threading
from typing import Any, Iterable

import duckdb
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

import journal


STORE_ROOT = journal.DATA_DIR / "market_store"
DUCKDB_PATH = journal.DATA_DIR / "research.duckdb"
DEFAULT_CAP_GB = 10.0
DEFAULT_RETENTION_DAYS = 45
SNAPSHOT_SECONDS = 30
_LOCK = threading.RLock()
_LAST_MAINTENANCE: datetime | None = None
_INITIALIZED_FOR: tuple[str, str] | None = None
_SOURCE_HEARTBEATS: dict[str, datetime] = {}

NORMALIZED_FIELDS = (
    "mark_price", "open_interest", "funding_rate", "oracle_basis_bps", "spread_bps",
    "book_imbalance", "recent_taker_buy_sell_ratio", "day_notional_volume",
    "orderflow_mid_price", "orderflow_stream_age_seconds",
    "of_30s_trade_notional", "of_30s_taker_imbalance", "of_30s_trade_count",
    "of_30s_largest_trade", "of_30s_spread_last_bps",
    "of_30s_bid_depth_10bps_change_pct", "of_30s_ask_depth_10bps_change_pct",
)

CROSS_EXCHANGE_SOURCES = ("hyperliquid_ws", "binance_spot_ws", "binance_futures_ws")


class StorageLimitError(RuntimeError):
    pass


def _safe_number(value: Any) -> float | None:
    try:
        result = float(value)
        return result if pd.notna(result) else None
    except (TypeError, ValueError):
        return None


def _utc(value: str | datetime | pd.Timestamp | None = None) -> datetime:
    stamp = pd.Timestamp(value if value is not None else datetime.now(timezone.utc))
    if stamp.tzinfo is None:
        stamp = stamp.tz_localize("UTC")
    return stamp.tz_convert("UTC").to_pydatetime()


def _bucket(value: datetime, seconds: int = SNAPSHOT_SECONDS) -> datetime:
    epoch = int(value.timestamp())
    return datetime.fromtimestamp(epoch - epoch % seconds, tz=timezone.utc)


def snapshot_id(source: str, symbol: str, received_at: str | datetime | pd.Timestamp,
                resolution_seconds: int = SNAPSHOT_SECONDS) -> str:
    bucket = _bucket(_utc(received_at), resolution_seconds)
    raw = f"{source.lower()}|{symbol.upper()}|{bucket.isoformat()}|{resolution_seconds}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def init_store() -> None:
    global _INITIALIZED_FOR
    key = (str(journal.DB_PATH), str(STORE_ROOT))
    if _INITIALIZED_FOR == key:
        return
    with _LOCK:
        if _INITIALIZED_FOR == key:
            return
        journal.init_db()
        STORE_ROOT.mkdir(parents=True, exist_ok=True)
        with journal._connect() as conn:
            conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS canonical_symbol_mappings (
                source TEXT NOT NULL,
                source_symbol TEXT NOT NULL,
                canonical_symbol TEXT NOT NULL,
                instrument_kind TEXT NOT NULL,
                valid_from TEXT NOT NULL,
                valid_to TEXT,
                PRIMARY KEY(source,source_symbol,valid_from)
            );
            CREATE TABLE IF NOT EXISTS canonical_market_snapshots (
                snapshot_id TEXT PRIMARY KEY,
                source TEXT NOT NULL,
                source_symbol TEXT NOT NULL,
                canonical_symbol TEXT NOT NULL,
                bucket_at TEXT NOT NULL,
                exchange_at TEXT,
                received_at TEXT NOT NULL,
                resolution_seconds INTEGER NOT NULL,
                latency_ms REAL,
                mark_price REAL,
                open_interest REAL,
                funding_rate REAL,
                oracle_basis_bps REAL,
                spread_bps REAL,
                book_imbalance REAL,
                taker_ratio REAL,
                parquet_path TEXT NOT NULL,
                migrated INTEGER NOT NULL DEFAULT 0,
                UNIQUE(source,source_symbol,bucket_at,resolution_seconds)
            );
            CREATE INDEX IF NOT EXISTS idx_canonical_snapshot_market
                ON canonical_market_snapshots(source,canonical_symbol,bucket_at);
            CREATE TABLE IF NOT EXISTS data_quality_gaps (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source TEXT NOT NULL,
                canonical_symbol TEXT,
                started_at TEXT NOT NULL,
                ended_at TEXT NOT NULL,
                expected_interval_seconds REAL,
                observed_gap_seconds REAL NOT NULL,
                reason TEXT NOT NULL,
                detected_at TEXT NOT NULL,
                UNIQUE(source,canonical_symbol,started_at,ended_at,reason)
            );
            CREATE TABLE IF NOT EXISTS storage_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT NOT NULL,
                event_type TEXT NOT NULL,
                total_bytes INTEGER NOT NULL,
                limit_bytes INTEGER,
                details TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS source_collection_state (
                source TEXT PRIMARY KEY,
                first_seen_at TEXT NOT NULL,
                last_heartbeat_at TEXT NOT NULL,
                expected_interval_seconds REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS cross_exchange_buckets (
                canonical_symbol TEXT NOT NULL,
                bucket_at TEXT NOT NULL,
                hyperliquid_snapshot_id TEXT,
                binance_spot_snapshot_id TEXT,
                binance_futures_snapshot_id TEXT,
                aligned INTEGER NOT NULL,
                missing_sources_json TEXT NOT NULL,
                exchange_time_skew_ms REAL,
                max_latency_ms REAL,
                hl_vs_spot_mid_bps REAL,
                hl_vs_futures_mid_bps REAL,
                futures_vs_spot_basis_bps REAL,
                hl_minus_spot_taker_imbalance REAL,
                hl_minus_futures_taker_imbalance REAL,
                futures_minus_spot_taker_imbalance REAL,
                created_at TEXT NOT NULL,
                PRIMARY KEY(canonical_symbol,bucket_at)
            );
            CREATE INDEX IF NOT EXISTS idx_cross_exchange_bucket_time
                ON cross_exchange_buckets(bucket_at,aligned);
            """
        )
            # Phase 1 originally recorded the same symbol mapping at every snapshot.
            # Keep one canonical mapping; effective history is represented by snapshot rows.
            conn.execute(
                """DELETE FROM canonical_symbol_mappings WHERE rowid NOT IN (
                       SELECT MIN(rowid) FROM canonical_symbol_mappings
                       GROUP BY source,source_symbol,canonical_symbol,instrument_kind
                   )"""
            )
            conn.execute(
                """CREATE UNIQUE INDEX IF NOT EXISTS idx_canonical_mapping_identity
                   ON canonical_symbol_mappings(source,source_symbol,canonical_symbol,instrument_kind)"""
            )
            for table in ("lower_channel_observations", "vwap_zone_observations",
                          "passive_event_observations", "market_snapshots"):
                columns = {str(row["name"]) for row in conn.execute(f"PRAGMA table_info({table})")}
                if columns and "snapshot_id" not in columns:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN snapshot_id TEXT")
            conn.execute(
                """INSERT OR IGNORE INTO canonical_symbol_mappings
                   (source,source_symbol,canonical_symbol,instrument_kind,valid_from)
                   VALUES ('hyperliquid','*','*','perpetual',?)""",
                (datetime.now(timezone.utc).isoformat(),),
            )
        recover_incomplete_writes()
        _INITIALIZED_FOR = key


def _store_bytes() -> int:
    parquet = sum(path.stat().st_size for path in STORE_ROOT.rglob("*.parquet")) if STORE_ROOT.exists() else 0
    database = journal.DB_PATH.stat().st_size if journal.DB_PATH.exists() else 0
    duck = DUCKDB_PATH.stat().st_size if DUCKDB_PATH.exists() else 0
    extra = sum(p.stat().st_size for p in journal.DATA_DIR.glob("context.db*") if p.is_file())
    extra += sum(p.stat().st_size for p in journal.DATA_DIR.glob(journal.DB_PATH.name + "-*") if p.is_file())
    return int(parquet + database + duck + extra)


def storage_cap_bytes() -> int:
    value = max(.25, float(os.getenv("RESEARCH_STORAGE_CAP_GB", str(DEFAULT_CAP_GB))))
    return int(value * 1024 ** 3)


def storage_budget_available() -> bool:
    if _store_bytes() >= storage_cap_bytes():
        enforce_retention()
    return _store_bytes() < storage_cap_bytes()


def record_source_heartbeat(source: str, observed_at: str | datetime | pd.Timestamp | None = None,
                            expected_interval_seconds: int = 300) -> None:
    init_store()
    moment_value = _utc(observed_at)
    source_key = source.lower()
    previous_call = _SOURCE_HEARTBEATS.get(source_key)
    if previous_call and moment_value - previous_call < timedelta(seconds=30):
        return
    _SOURCE_HEARTBEATS[source_key] = moment_value
    moment = moment_value.isoformat()
    with journal._connect() as conn:
        previous = conn.execute(
            "SELECT last_heartbeat_at,expected_interval_seconds FROM source_collection_state WHERE source=?",
            (source_key,),
        ).fetchone()
        if previous:
            gap = (_utc(moment) - _utc(previous["last_heartbeat_at"])).total_seconds()
            expected = float(previous["expected_interval_seconds"] or expected_interval_seconds)
            if gap > expected * 2.5:
                conn.execute(
                    """INSERT OR IGNORE INTO data_quality_gaps
                       (source,canonical_symbol,started_at,ended_at,expected_interval_seconds,
                        observed_gap_seconds,reason,detected_at) VALUES (?,?,?,?,?,?,?,?)""",
                    (source_key, None, previous["last_heartbeat_at"], moment, expected, gap,
                     "The central collector did not report a heartbeat during this interval.", moment),
                )
            conn.execute(
                """UPDATE source_collection_state SET last_heartbeat_at=?,expected_interval_seconds=?
                   WHERE source=?""",
                (moment, float(expected_interval_seconds), source_key),
            )
        else:
            conn.execute(
                """INSERT INTO source_collection_state
                   (source,first_seen_at,last_heartbeat_at,expected_interval_seconds) VALUES (?,?,?,?)""",
                (source_key, moment, moment, float(expected_interval_seconds)),
            )


def storage_status() -> dict[str, Any]:
    init_store()
    parquet_bytes = sum(path.stat().st_size for path in STORE_ROOT.rglob("*.parquet"))
    database_bytes = journal.DB_PATH.stat().st_size if journal.DB_PATH.exists() else 0
    total = _store_bytes()
    cap = storage_cap_bytes()
    with journal._connect() as conn:
        snapshots = int(conn.execute("SELECT COUNT(*) FROM canonical_market_snapshots").fetchone()[0])
        gaps = int(conn.execute("SELECT COUNT(*) FROM data_quality_gaps").fetchone()[0])
        latest = conn.execute("SELECT MAX(received_at) FROM canonical_market_snapshots").fetchone()[0]
    return {"total_bytes": total, "database_bytes": database_bytes, "parquet_bytes": parquet_bytes,
            "cap_bytes": cap, "percent_used": total / cap * 100 if cap else 0,
            "snapshots": snapshots, "gaps": gaps, "latest_snapshot": latest}


def data_quality_frame(limit: int = 100) -> pd.DataFrame:
    init_store()
    with journal._connect() as conn:
        return pd.read_sql_query(
            """SELECT source,canonical_symbol,started_at,ended_at,expected_interval_seconds,
                      observed_gap_seconds,reason,detected_at
               FROM data_quality_gaps ORDER BY ended_at DESC LIMIT ?""",
            conn, params=(int(limit),),
        )


def register_symbol_mappings(mappings: Iterable[Any]) -> int:
    """Register explicit venue symbols; wildcard or multiplier guesses are never created here."""
    init_store()
    rows = list(mappings)
    now = datetime.now(timezone.utc).isoformat()
    with journal._connect() as conn:
        before = conn.total_changes
        for item in rows:
            source = str(getattr(item, "source", None) or item["source"]).lower()
            source_symbol = str(getattr(item, "source_symbol", None) or item["source_symbol"]).upper()
            canonical = str(getattr(item, "canonical_symbol", None) or item["canonical_symbol"]).upper()
            kind = str(getattr(item, "instrument_kind", None) or item["instrument_kind"])
            conn.execute(
                """INSERT OR IGNORE INTO canonical_symbol_mappings
                   (source,source_symbol,canonical_symbol,instrument_kind,valid_from)
                   VALUES (?,?,?,?,?)""",
                (source, source_symbol, canonical, kind, now),
            )
        return conn.total_changes - before


def symbol_mapping_frame() -> pd.DataFrame:
    init_store()
    with journal._connect() as conn:
        return pd.read_sql_query(
            """SELECT source AS Source,source_symbol AS "Venue symbol",
                      canonical_symbol AS Market,instrument_kind AS Instrument,
                      valid_from AS "Verified from"
               FROM canonical_symbol_mappings WHERE source <> 'hyperliquid' OR source_symbol <> '*'
               ORDER BY Market,Source""",
            conn,
        )


def recover_incomplete_writes() -> int:
    removed = 0
    if not STORE_ROOT.exists():
        return removed
    for path in STORE_ROOT.rglob("*.tmp"):
        try:
            path.unlink()
            removed += 1
        except OSError:
            pass
    return removed


def enforce_retention(now: datetime | None = None) -> dict[str, int]:
    global _LAST_MAINTENANCE
    moment = now or datetime.now(timezone.utc)
    if _LAST_MAINTENANCE and moment - _LAST_MAINTENANCE < timedelta(hours=1):
        return {"files_removed": 0, "bytes_removed": 0}
    _LAST_MAINTENANCE = moment
    # Dedicated raw policy replaces the old one-size-fits-all snapshot setting.
    days = max(7, int(os.getenv("RESEARCH_RAW_RETENTION_DAYS", str(DEFAULT_RETENTION_DAYS))))
    cutoff = (moment - timedelta(days=days)).date().isoformat()
    removed = reclaimed = 0
    from collection_health import init_health_db, summarize_partition
    init_health_db()
    with journal._connect() as conn:
        pinned = {r[0] for r in conn.execute("SELECT DISTINCT parquet_path FROM retention_pins")}
    paths = sorted(STORE_ROOT.rglob("*.parquet")) if STORE_ROOT.exists() else []
    raw_bytes = sum(p.stat().st_size for p in paths)
    raw_cap = raw_storage_cap_bytes()
    recent = (moment - timedelta(days=2)).date().isoformat()
    if STORE_ROOT.exists():
        for path in sorted(paths, key=lambda p: next((s for s in p.parts if s.startswith("date=")), "")):
            date_part = next((part.split("=", 1)[1] for part in path.parts if part.startswith("date=")), None)
            relative = path.relative_to(STORE_ROOT).as_posix()
            if relative in pinned:
                continue
            if date_part and (date_part < cutoff or (raw_bytes > raw_cap and date_part < recent)):
                if not path.resolve().is_relative_to(STORE_ROOT.resolve()) or path.is_symlink():
                    raise ValueError("Retention target is outside the market store")
                summarize_partition(relative)
                size = path.stat().st_size
                path.unlink()
                with journal._connect() as conn:
                    conn.execute("DELETE FROM canonical_market_snapshots WHERE parquet_path=?", (relative,))
                removed += 1
                reclaimed += size
                raw_bytes -= size
    with journal._connect() as conn:
        conn.execute("DELETE FROM cross_exchange_buckets WHERE substr(bucket_at,1,10) < ?", (cutoff,))
        if removed:
            conn.execute(
                "INSERT INTO storage_events(created_at,event_type,total_bytes,limit_bytes,details) VALUES (?,?,?,?,?)",
                (moment.isoformat(), "retention", _store_bytes(), storage_cap_bytes(),
                 f"Removed {removed} expired Parquet partitions."),
            )
    return {"files_removed": removed, "bytes_removed": int(reclaimed)}


def raw_storage_cap_bytes() -> int:
    return int(max(.1, float(os.getenv("RESEARCH_RAW_STORAGE_CAP_GB", "4"))) * 1024 ** 3)


def _row(source: str, symbol: str, received_at: str | datetime | pd.Timestamp,
         features: dict[str, Any], *, exchange_at: str | datetime | pd.Timestamp | None = None,
         resolution_seconds: int = SNAPSHOT_SECONDS, migrated: bool = False) -> dict[str, Any]:
    received = _utc(received_at)
    bucket = _bucket(received, resolution_seconds)
    exchange = _utc(exchange_at) if exchange_at is not None else None
    latency = (received - exchange).total_seconds() * 1000 if exchange is not None else None
    stream_age = _safe_number(features.get("orderflow_stream_age_seconds"))
    if latency is None and stream_age is not None:
        latency = stream_age * 1000
    serializable = {key: value for key, value in features.items()
                    if value is None or isinstance(value, (str, int, float, bool))}
    identifier = snapshot_id(source, symbol, received, resolution_seconds)
    day, hour = bucket.date().isoformat(), f"{bucket.hour:02d}"
    relative = Path(f"source={source.lower()}") / f"date={day}" / f"hour={hour}" / "snapshots.parquet"
    row = {
        "snapshot_id": identifier, "source": source.lower(),
        "source_symbol": str(features.get("source_symbol") or symbol).upper(),
        "canonical_symbol": symbol.upper(), "bucket_at": bucket.isoformat(),
        "exchange_at": exchange.isoformat() if exchange else None, "received_at": received.isoformat(),
        "resolution_seconds": int(resolution_seconds), "latency_ms": latency,
        "parquet_path": relative.as_posix(), "migrated": int(migrated),
        "features_json": json.dumps(serializable, sort_keys=True, separators=(",", ":")),
        "instrument_kind": str(features.get("instrument_kind") or "perpetual"),
    }
    for field in NORMALIZED_FIELDS:
        row[field] = _safe_number(features.get(field))
    return row


def _write_partition(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    frame = pd.DataFrame(rows)
    if path.exists():
        existing = pq.ParquetFile(path).read().to_pandas()
        frame = pd.concat([existing, frame], ignore_index=True, sort=False)
    frame = frame.drop_duplicates("snapshot_id", keep="first")
    incoming = pa.Table.from_pandas(frame, preserve_index=False)
    temporary = path.with_suffix(path.suffix + f".{os.getpid()}.{threading.get_ident()}.tmp")
    pq.write_table(incoming, temporary, compression="zstd", use_dictionary=True)
    os.replace(temporary, path)


def write_snapshots(rows: Iterable[dict[str, Any]], *, detect_gaps: bool = False,
                    expected_interval_seconds: int = 300) -> list[str]:
    init_store()
    enforce_retention()
    prepared = list(rows)
    if not prepared:
        return []
    current = _store_bytes()
    cap = storage_cap_bytes()
    if current >= cap:
        with journal._connect() as conn:
            conn.execute(
                "INSERT INTO storage_events(created_at,event_type,total_bytes,limit_bytes,details) VALUES (?,?,?,?,?)",
                (datetime.now(timezone.utc).isoformat(), "hard_cap", current, cap,
                 "Canonical snapshot writes stopped at the configured storage cap."),
            )
        raise StorageLimitError("Research storage reached its configured cap; no new evidence was accepted.")
    groups: dict[str, list[dict[str, Any]]] = {}
    for row in prepared:
        groups.setdefault(str(row["parquet_path"]), []).append(row)
    with _LOCK:
        for relative, group in groups.items():
            if sum(p.stat().st_size for p in STORE_ROOT.rglob("*.parquet")) >= raw_storage_cap_bytes():
                raise StorageLimitError("Raw snapshot budget reached; pinned/recent evidence retained. Review retention or budget.")
            _write_partition(STORE_ROOT / relative, group)
        with journal._connect() as conn:
            for row in prepared:
                if detect_gaps:
                    previous = conn.execute(
                        """SELECT received_at FROM canonical_market_snapshots
                           WHERE source=? AND canonical_symbol=? ORDER BY received_at DESC LIMIT 1""",
                        (row["source"], row["canonical_symbol"]),
                    ).fetchone()
                    if previous:
                        gap = (_utc(row["received_at"]) - _utc(previous["received_at"])).total_seconds()
                        if gap > expected_interval_seconds * 2.5:
                            conn.execute(
                                """INSERT OR IGNORE INTO data_quality_gaps
                                   (source,canonical_symbol,started_at,ended_at,expected_interval_seconds,
                                    observed_gap_seconds,reason,detected_at) VALUES (?,?,?,?,?,?,?,?)""",
                                (row["source"], row["canonical_symbol"], previous["received_at"],
                                 row["received_at"], expected_interval_seconds, gap,
                                 "No canonical snapshots were recorded during this interval.",
                                 datetime.now(timezone.utc).isoformat()),
                            )
                conn.execute(
                    """INSERT OR IGNORE INTO canonical_market_snapshots
                       (snapshot_id,source,source_symbol,canonical_symbol,bucket_at,exchange_at,received_at,
                        resolution_seconds,latency_ms,mark_price,open_interest,funding_rate,oracle_basis_bps,
                        spread_bps,book_imbalance,taker_ratio,parquet_path,migrated)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (row["snapshot_id"], row["source"], row["source_symbol"], row["canonical_symbol"],
                     row["bucket_at"], row["exchange_at"], row["received_at"], row["resolution_seconds"],
                     row["latency_ms"], row["mark_price"], row["open_interest"], row["funding_rate"],
                     row["oracle_basis_bps"], row["spread_bps"], row["book_imbalance"],
                     row["recent_taker_buy_sell_ratio"], row["parquet_path"], row["migrated"]),
                )
                conn.execute(
                    """INSERT OR IGNORE INTO canonical_symbol_mappings
                       (source,source_symbol,canonical_symbol,instrument_kind,valid_from)
                       VALUES (?,?,?,?,?)""",
                    (row["source"], row["source_symbol"], row["canonical_symbol"], row["instrument_kind"],
                     row["bucket_at"]),
                )
    _load_features.cache_clear()
    return [str(row["snapshot_id"]) for row in prepared]


def record_snapshot(source: str, symbol: str, features: dict[str, Any], *,
                    received_at: str | datetime | pd.Timestamp | None = None,
                    exchange_at: str | datetime | pd.Timestamp | None = None,
                    expected_interval_seconds: int = 300) -> str:
    row = _row(source, symbol, received_at or datetime.now(timezone.utc), features,
               exchange_at=exchange_at, migrated=False)
    write_snapshots([row], detect_gaps=True, expected_interval_seconds=expected_interval_seconds)
    return str(row["snapshot_id"])


def record_snapshot_batch(source: str, market_features: dict[str, dict[str, Any]], *,
                          received_at: str | datetime | pd.Timestamp | None = None,
                          expected_interval_seconds: int = 30) -> list[str]:
    moment = received_at or datetime.now(timezone.utc)
    rows = [
        _row(source, symbol, moment, features, exchange_at=features.get("orderflow_exchange_at"),
             resolution_seconds=expected_interval_seconds, migrated=False)
        for symbol, features in market_features.items()
    ]
    return write_snapshots(rows, detect_gaps=True, expected_interval_seconds=expected_interval_seconds)


def _bps(left: float | None, right: float | None) -> float | None:
    return (left / right - 1) * 10_000 if left is not None and right not in (None, 0) else None


def record_cross_exchange_buckets(
    received_at: str | datetime | pd.Timestamp,
    symbols: Iterable[str],
    feature_sets: dict[str, dict[str, dict[str, Any]]],
    identifiers: dict[str, dict[str, str]],
    *,
    max_age_seconds: float = 60,
    max_exchange_skew_ms: float = 5_000,
) -> int:
    """Persist one validity-gated comparison per symbol and shared UTC bucket."""
    init_store()
    moment = _utc(received_at)
    bucket = _bucket(moment, SNAPSHOT_SECONDS).isoformat()
    created = datetime.now(timezone.utc).isoformat()
    derived: dict[str, dict[str, Any]] = {}
    rows: list[tuple[Any, ...]] = []
    for raw_symbol in symbols:
        symbol = str(raw_symbol).upper()
        by_source = {source: feature_sets.get(source, {}).get(symbol, {}) for source in CROSS_EXCHANGE_SOURCES}
        missing: list[str] = []
        exchange_times: list[datetime] = []
        latencies: list[float] = []
        mids: dict[str, float | None] = {}
        imbalances: dict[str, float | None] = {}
        for source, features in by_source.items():
            identifier = identifiers.get(source, {}).get(symbol)
            age = _safe_number(features.get("orderflow_stream_age_seconds"))
            mid = _safe_number(features.get("orderflow_mid_price"))
            if not identifier or not features.get("orderflow_stream_connected") or age is None or age > max_age_seconds or mid is None:
                missing.append(source)
            alignment_at = features.get("orderflow_alignment_at") or features.get("orderflow_exchange_at")
            if alignment_at:
                exchange = _utc(alignment_at)
                exchange_times.append(exchange)
                latencies.append((moment - exchange).total_seconds() * 1000)
            mids[source] = mid
            imbalances[source] = _safe_number(features.get("of_30s_taker_imbalance"))
        skew = ((max(exchange_times) - min(exchange_times)).total_seconds() * 1000
                if len(exchange_times) == len(CROSS_EXCHANGE_SOURCES) else None)
        aligned = not missing and skew is not None and skew <= max_exchange_skew_ms
        if not missing and skew is None:
            missing.append("exchange_timestamps")
        if not missing and skew is not None and skew > max_exchange_skew_ms:
            missing.append("timestamp_alignment")
        metrics = {
            "hl_vs_spot_mid_bps": _bps(mids["hyperliquid_ws"], mids["binance_spot_ws"]),
            "hl_vs_futures_mid_bps": _bps(mids["hyperliquid_ws"], mids["binance_futures_ws"]),
            "futures_vs_spot_basis_bps": _bps(mids["binance_futures_ws"], mids["binance_spot_ws"]),
            "hl_minus_spot_taker_imbalance": (
                imbalances["hyperliquid_ws"] - imbalances["binance_spot_ws"]
                if imbalances["hyperliquid_ws"] is not None and imbalances["binance_spot_ws"] is not None else None
            ),
            "hl_minus_futures_taker_imbalance": (
                imbalances["hyperliquid_ws"] - imbalances["binance_futures_ws"]
                if imbalances["hyperliquid_ws"] is not None and imbalances["binance_futures_ws"] is not None else None
            ),
            "futures_minus_spot_taker_imbalance": (
                imbalances["binance_futures_ws"] - imbalances["binance_spot_ws"]
                if imbalances["binance_futures_ws"] is not None and imbalances["binance_spot_ws"] is not None else None
            ),
        }
        rows.append((
            symbol, bucket,
            identifiers.get("hyperliquid_ws", {}).get(symbol),
            identifiers.get("binance_spot_ws", {}).get(symbol),
            identifiers.get("binance_futures_ws", {}).get(symbol),
            int(aligned), json.dumps(missing), skew, max(latencies) if latencies else None,
            metrics["hl_vs_spot_mid_bps"], metrics["hl_vs_futures_mid_bps"],
            metrics["futures_vs_spot_basis_bps"], metrics["hl_minus_spot_taker_imbalance"],
            metrics["hl_minus_futures_taker_imbalance"], metrics["futures_minus_spot_taker_imbalance"],
            created,
        ))
        if aligned:
            derived[symbol] = {
                **metrics, "instrument_kind": "cross_exchange", "sources_present": 3,
                "exchange_time_skew_ms": skew, "max_source_latency_ms": max(latencies) if latencies else None,
                "orderflow_mid_price": mids["hyperliquid_ws"],
                "orderflow_exchange_at": max(exchange_times).isoformat(),
            }
    with journal._connect() as conn:
        conn.executemany(
            """INSERT OR REPLACE INTO cross_exchange_buckets
               (canonical_symbol,bucket_at,hyperliquid_snapshot_id,binance_spot_snapshot_id,
                binance_futures_snapshot_id,aligned,missing_sources_json,exchange_time_skew_ms,
                max_latency_ms,hl_vs_spot_mid_bps,hl_vs_futures_mid_bps,futures_vs_spot_basis_bps,
                hl_minus_spot_taker_imbalance,hl_minus_futures_taker_imbalance,
                futures_minus_spot_taker_imbalance,created_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            rows,
        )
    if derived:
        record_snapshot_batch("cross_exchange", derived, received_at=moment,
                              expected_interval_seconds=SNAPSHOT_SECONDS)
    return sum(1 for row in rows if row[5])


def cross_exchange_status(hours: int = 24) -> dict[str, Any]:
    init_store()
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=max(1, int(hours)))).isoformat()
    with journal._connect() as conn:
        rows = conn.execute(
            """SELECT aligned,missing_sources_json,exchange_time_skew_ms,max_latency_ms,bucket_at
               FROM cross_exchange_buckets WHERE bucket_at >= ?""", (cutoff,),
        ).fetchall()
        mappings = conn.execute(
            """SELECT canonical_symbol,COUNT(DISTINCT source) AS sources
               FROM canonical_symbol_mappings
               WHERE source IN ('binance_spot_ws','binance_futures_ws')
               GROUP BY canonical_symbol HAVING sources=2"""
        ).fetchall()
    missing_counts: dict[str, int] = {}
    for row in rows:
        for source in json.loads(row["missing_sources_json"] or "[]"):
            missing_counts[source] = missing_counts.get(source, 0) + 1
    aligned = sum(int(row["aligned"]) for row in rows)
    skews = sorted(float(row["exchange_time_skew_ms"]) for row in rows
                   if row["exchange_time_skew_ms"] is not None)
    latest = max((row["bucket_at"] for row in rows), default=None)
    latest_rows = [row for row in rows if row["bucket_at"] == latest]
    return {
        "rows": len(rows), "aligned": aligned,
        "aligned_percent": aligned / len(rows) * 100 if rows else None,
        "eligible_markets": len(mappings), "missing": missing_counts,
        "latest_bucket": latest, "latest_rows": len(latest_rows),
        "latest_aligned": sum(int(row["aligned"]) for row in latest_rows),
        "p95_exchange_skew_ms": skews[min(len(skews) - 1, int(len(skews) * .95))] if skews else None,
    }


@lru_cache(maxsize=4096)
def _load_features(identifier: str) -> dict[str, Any]:
    init_store()
    with journal._connect() as conn:
        row = conn.execute(
            "SELECT parquet_path FROM canonical_market_snapshots WHERE snapshot_id=?", (identifier,)
        ).fetchone()
    if not row:
        return {}
    path = STORE_ROOT / str(row["parquet_path"])
    if not path.exists():
        return {}
    table = pq.ParquetFile(path).read()
    frame = table.to_pandas()
    selected = frame[frame.snapshot_id.eq(identifier)]
    if selected.empty:
        return {}
    try:
        return json.loads(str(selected.iloc[0].features_json) or "{}")
    except (json.JSONDecodeError, TypeError):
        return {}


def load_snapshot_features(identifier: str | None, legacy_json: str | None = None) -> dict[str, Any]:
    context = dict(_load_features(str(identifier))) if identifier else {}
    try:
        context.update(json.loads(legacy_json or "{}"))
    except (json.JSONDecodeError, TypeError):
        pass
    return context


def load_snapshot_features_many(identifiers: Iterable[str | None]) -> dict[str, dict[str, Any]]:
    wanted = sorted({str(value) for value in identifiers if value and pd.notna(value)})
    if not wanted:
        return {}
    paths: dict[str, list[str]] = {}
    with journal._connect() as conn:
        for start in range(0, len(wanted), 500):
            batch = wanted[start:start + 500]
            placeholders = ",".join("?" for _ in batch)
            for row in conn.execute(
                f"SELECT snapshot_id,parquet_path FROM canonical_market_snapshots WHERE snapshot_id IN ({placeholders})",
                batch,
            ).fetchall():
                paths.setdefault(str(row["parquet_path"]), []).append(str(row["snapshot_id"]))
    result: dict[str, dict[str, Any]] = {}
    for relative, identifiers_in_file in paths.items():
        path = STORE_ROOT / relative
        if not path.exists():
            continue
        frame = pq.ParquetFile(path).read(columns=["snapshot_id", "features_json"]).to_pandas()
        selected = frame[frame.snapshot_id.isin(identifiers_in_file)]
        for row in selected.itertuples():
            try:
                result[str(row.snapshot_id)] = json.loads(str(row.features_json) or "{}")
            except (json.JSONDecodeError, TypeError):
                result[str(row.snapshot_id)] = {}
    return result


def hydrate_context_frame(frame: pd.DataFrame, snapshot_column: str = "snapshot_id",
                          context_column: str = "context_json") -> pd.DataFrame:
    result = frame.copy()
    if result.empty:
        return result
    identifiers = result[snapshot_column] if snapshot_column in result else pd.Series([None] * len(result))
    legacy = result[context_column] if context_column in result else pd.Series(["{}"] * len(result))
    snapshots = load_snapshot_features_many(identifiers)
    hydrated = []
    for identifier, old in zip(identifiers, legacy):
        context = dict(snapshots.get(str(identifier), {})) if identifier and pd.notna(identifier) else {}
        try:
            context.update(json.loads(old or "{}"))
        except (json.JSONDecodeError, TypeError):
            pass
        hydrated.append(json.dumps(context))
    result[context_column] = hydrated
    return result


def duckdb_connection(read_only: bool = False) -> duckdb.DuckDBPyConnection:
    init_store()
    connection = duckdb.connect(str(DUCKDB_PATH), read_only=read_only)
    files = list(STORE_ROOT.rglob("*.parquet"))
    if files:
        pattern = (STORE_ROOT / "**" / "*.parquet").as_posix().replace("'", "''")
        connection.execute(
            f"CREATE OR REPLACE VIEW market_snapshots AS SELECT * FROM read_parquet('{pattern}', union_by_name=true, hive_partitioning=true)"
        )
    return connection


def make_migration_row(source: str, symbol: str, captured_at: str, features: dict[str, Any]) -> dict[str, Any]:
    return _row(source, symbol, captured_at, features, migrated=True)
