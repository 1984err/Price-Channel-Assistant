from datetime import datetime,timedelta,timezone

import canonical_store as store
import collection_health as health
import journal
from test_canonical_store import _temporary_store


def test_coverage_includes_ongoing_outage_and_deduplicates_slots(monkeypatch,tmp_path):
    _temporary_store(monkeypatch,tmp_path)
    begin=datetime(2026,1,1,tzinfo=timezone.utc)
    health.set_expectations('hyperliquid',['BTC'],60,begin)
    store.record_snapshot('hyperliquid','BTC',{'mark_price':100},received_at=begin)
    store.record_snapshot('hyperliquid','BTC',{'mark_price':101},received_at=begin+timedelta(seconds=30))
    r=health.coverage_frame(hours=1,now=begin+timedelta(minutes=10)).iloc[0]
    assert r['Expected slots']==10 and r['Received slots']==1
    assert r['State']=='Missing' and r['Coverage %']==10


def test_incomplete_slot_cannot_replace_a_missing_completed_slot(monkeypatch,tmp_path):
    _temporary_store(monkeypatch,tmp_path)
    begin=datetime(2026,1,1,tzinfo=timezone.utc)
    health.set_expectations('hyperliquid',['BTC'],60,begin)
    store.record_snapshot('hyperliquid','BTC',{'mark_price':100},received_at=begin+timedelta(seconds=125))
    r=health.coverage_frame(now=begin+timedelta(seconds=130)).iloc[0]
    assert r['Expected slots']==2 and r['Received slots']==0


def test_retention_summarizes_expired_raw_data_and_respects_pins(monkeypatch,tmp_path):
    _temporary_store(monkeypatch,tmp_path)
    opened=datetime(2026,1,1,tzinfo=timezone.utc)
    old=store.record_snapshot('hyperliquid','BTC',{'mark_price':100,'funding_rate':.01},received_at=opened)
    pinned=store.record_snapshot('hyperliquid','ETH',{'mark_price':50},received_at=opened+timedelta(hours=1))
    health.pin_snapshots('valuable-test',[pinned])
    store._LAST_MAINTENANCE=None
    result=store.enforce_retention(opened+timedelta(days=60))
    assert result['files_removed']==1
    with journal._connect() as conn:
        assert conn.execute('SELECT COUNT(*) FROM canonical_market_snapshots WHERE snapshot_id=?',(old,)).fetchone()[0]==0
        r=conn.execute('SELECT * FROM market_partition_summaries').fetchone()
        assert r['samples']==1 and r['average_sampled_price']==100
    assert store.load_snapshot_features(pinned)['mark_price']==50


def test_growth_does_not_extrapolate_a_few_minutes(monkeypatch,tmp_path):
    _temporary_store(monkeypatch,tmp_path)
    store.init_store()
    begin=datetime(2026,1,1,tzinfo=timezone.utc)
    health.sample_storage(begin)
    health.sample_storage(begin+timedelta(hours=1))
    assert health.growth_summary()['daily_growth_bytes'] is None
    health.sample_storage(begin+timedelta(hours=25))
    assert health.growth_summary()['daily_growth_bytes'] is not None
