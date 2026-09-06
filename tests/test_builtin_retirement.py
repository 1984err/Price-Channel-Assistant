from types import SimpleNamespace

import pandas as pd

import collector
import focused_alerts
import journal
import secondary_collector
import study_registry
import vwap_zone_study


def test_retired_scans_keep_shared_measurements_without_study_work(monkeypatch):
    writes = []
    monkeypatch.setattr(collector, "fetch_hyperliquid", lambda *a, **kw: SimpleNamespace(
        extras={"mark_price": 100}, candles=pd.DataFrame({"close": [100]})))
    monkeypatch.setattr(collector, "orderflow_features", lambda *a: {})
    monkeypatch.setattr(collector, "record_snapshot", lambda *a, **kw: writes.append(a) or "snapshot")
    monkeypatch.setattr(collector, "record_source_heartbeat", lambda *a, **kw: None)
    monkeypatch.setattr(collector, "resolve_automatic_study_signals", lambda *a: 0)
    monkeypatch.setattr(collector, "record_automatic_study_signals", lambda *a: 0)

    def forbidden(*args, **kwargs):
        raise AssertionError("Retired study work was invoked")

    for name in ("record_vwap_scan", "assess_lower_channel", "monitored_tickers",
                 "active_vwap_tickers", "update_focused_outcomes"):
        monkeypatch.setattr(collector, name, forbidden)
    assert collector.scan_asset("BTC") == (0, 0)
    assert len(writes) == 1
    collector.focused_watch_loop()
    monkeypatch.setattr(secondary_collector, "fetch_hyperliquid_candles", forbidden)
    assert secondary_collector.collect_secondary_once([])["state"] == "Retired"
    secondary_collector.secondary_collection_loop([])
    monkeypatch.setattr(focused_alerts, "credentials", forbidden)
    assert focused_alerts.send_confirmed_lower_channels() == 0


def test_retirement_closes_unresolved_events_without_creating_success(monkeypatch, tmp_path):
    monkeypatch.setattr(journal, "DATA_DIR", tmp_path)
    monkeypatch.setattr(journal, "DB_PATH", tmp_path / "retirement.db")
    vwap_zone_study.init_db()
    study_registry.init_db()
    with journal._connect() as conn:
        conn.execute("""INSERT INTO vwap_zone_events
            (fingerprint,study_version,ticker,crossed_at,detected_at,frozen_vwap,
             frozen_lower_band,frozen_atr,entry1,entry2,entry3,failure_price,status)
            VALUES ('audit','frozen-vwap-zone-v1-prospective','BTC','2026-01-01',
                    '2026-01-01',100,99,1,98,97,96,94,'in_zone')""")
        conn.execute("UPDATE research_study_registry SET status='Primary lead'")
    assert study_registry.retire_builtin_studies()["unresolved_vwap_events_closed"] == 1
    assert study_registry.retire_builtin_studies()["unresolved_vwap_events_closed"] == 0
    study_registry.init_db()
    with journal._connect() as conn:
        assert {r[0] for r in conn.execute("SELECT status FROM research_study_registry")} == {"Retired"}
        event = conn.execute("SELECT status,result FROM vwap_zone_events").fetchone()
        assert tuple(event) == ("discontinued", "Unresolved at study retirement")
    assert vwap_zone_study.study_summary()["completed"] == 0


def test_registry_reads_preserve_lifecycle_reason(monkeypatch, tmp_path):
    monkeypatch.setattr(journal, "DATA_DIR", tmp_path)
    monkeypatch.setattr(journal, "DB_PATH", tmp_path / "registry.db")
    study_registry.init_db()
    with journal._connect() as conn:
        conn.execute("UPDATE research_study_registry SET notes='User research decision',updated_at='2026-01-01'")
    study_registry.init_db()
    with journal._connect() as conn:
        assert tuple(conn.execute("SELECT notes,updated_at FROM research_study_registry LIMIT 1").fetchone()) == (
            "User research decision", "2026-01-01")
