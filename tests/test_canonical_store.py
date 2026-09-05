from datetime import datetime, timedelta, timezone

import journal
import canonical_store as store
import pytest


def _temporary_store(monkeypatch, tmp_path):
    monkeypatch.setattr(journal, "DATA_DIR", tmp_path)
    monkeypatch.setattr(journal, "DB_PATH", tmp_path / "research.db")
    monkeypatch.setattr(store, "STORE_ROOT", tmp_path / "market_store")
    monkeypatch.setattr(store, "DUCKDB_PATH", tmp_path / "research.duckdb")
    store._load_features.cache_clear()
    store._LAST_MAINTENANCE = None
    store._INITIALIZED_FOR = None
    store._SOURCE_HEARTBEATS.clear()


def test_snapshot_is_deduplicated_and_queryable(monkeypatch, tmp_path):
    _temporary_store(monkeypatch, tmp_path)
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    first = store.record_snapshot("hyperliquid", "BTC", {"mark_price": 100, "book_imbalance": .2},
                                  received_at=now)
    second = store.record_snapshot("hyperliquid", "BTC", {"mark_price": 101},
                                   received_at=now + timedelta(seconds=10))
    assert first == second
    with journal._connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM canonical_market_snapshots").fetchone()[0] == 1
    assert store.load_snapshot_features(first)["mark_price"] == 100
    duck = store.duckdb_connection()
    assert duck.execute("SELECT COUNT(*) FROM market_snapshots").fetchone()[0] == 1
    duck.close()


def test_gap_and_latency_are_recorded(monkeypatch, tmp_path):
    _temporary_store(monkeypatch, tmp_path)
    opened = datetime(2026, 1, 1, tzinfo=timezone.utc)
    store.record_snapshot("hyperliquid", "ETH", {"mark_price": 100}, received_at=opened,
                          exchange_at=opened - timedelta(milliseconds=250), expected_interval_seconds=60)
    store.record_snapshot("hyperliquid", "ETH", {"mark_price": 101},
                          received_at=opened + timedelta(minutes=4), expected_interval_seconds=60)
    with journal._connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM data_quality_gaps").fetchone()[0] == 1
        latency = conn.execute("SELECT latency_ms FROM canonical_market_snapshots ORDER BY received_at LIMIT 1").fetchone()[0]
    assert latency == 250


def test_bulk_hydration_restores_referenced_context(monkeypatch, tmp_path):
    _temporary_store(monkeypatch, tmp_path)
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    identifier = store.record_snapshot("hyperliquid", "BTC", {"mark_price": 100, "spread_bps": 1.2},
                                       received_at=now)
    import pandas as pd
    frame = pd.DataFrame([{"snapshot_id": identifier, "context_json": "{}"}])
    hydrated = store.hydrate_context_frame(frame)
    assert "spread_bps" in hydrated.iloc[0].context_json


def test_snapshot_batch_writes_one_partition_without_duplicates(monkeypatch, tmp_path):
    _temporary_store(monkeypatch, tmp_path)
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    identifiers = store.record_snapshot_batch(
        "hyperliquid_ws", {"BTC": {"orderflow_mid_price": 100},
                           "ETH": {"orderflow_mid_price": 50}},
        received_at=now,
    )
    assert len(set(identifiers)) == 2
    with journal._connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM canonical_market_snapshots").fetchone()[0] == 2


def test_incomplete_parquet_writes_are_recovered(monkeypatch, tmp_path):
    _temporary_store(monkeypatch, tmp_path)
    abandoned = store.STORE_ROOT / "source=x" / "date=2026-01-01" / "part.parquet.1.tmp"
    abandoned.parent.mkdir(parents=True)
    abandoned.write_bytes(b"unfinished")
    assert store.recover_incomplete_writes() == 1
    assert not abandoned.exists()


def test_source_heartbeat_records_restart_gap(monkeypatch, tmp_path):
    _temporary_store(monkeypatch, tmp_path)
    opened = datetime(2026, 1, 1, tzinfo=timezone.utc)
    store.record_source_heartbeat("hyperliquid", opened, expected_interval_seconds=60)
    store.record_source_heartbeat("hyperliquid", opened + timedelta(minutes=5), expected_interval_seconds=60)
    with journal._connect() as conn:
        row = conn.execute("SELECT canonical_symbol,reason FROM data_quality_gaps").fetchone()
    assert row["canonical_symbol"] is None
    assert "heartbeat" in row["reason"]


def test_storage_cap_rejects_new_evidence(monkeypatch, tmp_path):
    _temporary_store(monkeypatch, tmp_path)
    store.init_store()
    monkeypatch.setattr(store, "storage_cap_bytes", lambda: 1)
    with pytest.raises(store.StorageLimitError):
        store.record_snapshot("hyperliquid", "BTC", {"mark_price": 100})
    with journal._connect() as conn:
        assert conn.execute("SELECT event_type FROM storage_events").fetchone()[0] == "hard_cap"


def test_cross_exchange_bucket_requires_all_sources_and_aligned_timestamps(monkeypatch, tmp_path):
    _temporary_store(monkeypatch, tmp_path)
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    sources = ("hyperliquid_ws", "binance_spot_ws", "binance_futures_ws")
    feature_sets = {}
    identifiers = {}
    for index, source in enumerate(sources):
        features = {
            "orderflow_stream_connected": True, "orderflow_stream_age_seconds": 1,
            "orderflow_mid_price": 100 + index, "of_30s_taker_imbalance": index / 10,
            "orderflow_exchange_at": (now - timedelta(milliseconds=index * 100)).isoformat(),
        }
        feature_sets[source] = {"BTC": features}
        snapshot_ids = store.record_snapshot_batch(source, {"BTC": features}, received_at=now)
        identifiers[source] = {"BTC": snapshot_ids[0]}
    assert store.record_cross_exchange_buckets(now, ["BTC"], feature_sets, identifiers) == 1
    with journal._connect() as conn:
        row = conn.execute("SELECT * FROM cross_exchange_buckets").fetchone()
    assert row["aligned"] == 1
    assert row["futures_vs_spot_basis_bps"] > 0
    assert store.load_snapshot_features(
        store.snapshot_id("cross_exchange", "BTC", now)
    )["sources_present"] == 3


def test_cross_exchange_bucket_reports_missing_source(monkeypatch, tmp_path):
    _temporary_store(monkeypatch, tmp_path)
    now = datetime.now(timezone.utc)
    features = {"orderflow_stream_connected": True, "orderflow_stream_age_seconds": 1,
                "orderflow_mid_price": 100, "orderflow_exchange_at": now.isoformat()}
    feature_sets = {"hyperliquid_ws": {"ETH": features},
                    "binance_spot_ws": {"ETH": features}, "binance_futures_ws": {"ETH": {}}}
    identifiers = {"hyperliquid_ws": {"ETH": "a"}, "binance_spot_ws": {"ETH": "b"},
                   "binance_futures_ws": {}}
    assert store.record_cross_exchange_buckets(now, ["ETH"], feature_sets, identifiers) == 0
    status = store.cross_exchange_status()
    assert status["aligned"] == 0
    assert status["missing"]["binance_futures_ws"] == 1
