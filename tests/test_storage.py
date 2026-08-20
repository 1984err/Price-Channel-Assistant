from datetime import datetime, timedelta, timezone

import journal


def test_snapshot_compaction_keeps_recent_and_quarter_hour_history(tmp_path, monkeypatch):
    monkeypatch.setattr(journal, "DB_PATH", tmp_path / "research.db")
    journal.init_db()
    now = datetime.now(timezone.utc)
    rows = [
        (now - timedelta(days=1)).replace(minute=7, second=0, microsecond=0),
        (now - timedelta(days=20)).replace(minute=15, second=0, microsecond=0),
        (now - timedelta(days=20)).replace(minute=16, second=0, microsecond=0),
        (now - timedelta(days=200)).replace(minute=15, second=0, microsecond=0),
    ]
    with journal._connect() as conn:
        for stamp in rows:
            conn.execute(
                """INSERT INTO market_snapshots
                   (ticker,captured_minute,captured_at,extras_json) VALUES (?,?,?,?)""",
                ("BTC", stamp.isoformat(), stamp.isoformat(), "{}"),
            )
    removed = journal.compact_market_snapshots()
    with journal._connect() as conn:
        remaining = [row["captured_at"] for row in conn.execute(
            "SELECT captured_at FROM market_snapshots ORDER BY captured_at"
        ).fetchall()]
    assert removed == 2
    assert len(remaining) == 2
    assert any(":15:00" in value for value in remaining)


def test_passive_event_stores_taxonomy_and_phase_sequence(tmp_path, monkeypatch):
    monkeypatch.setattr(journal, "DB_PATH", tmp_path / "events.db")
    journal.init_db()
    zone = {"Side": "Upper", "Zone low": 99.5, "Zone high": 100.5, "Agreement": 1,
            "Timeframes": "15m", "Directions": "Rising", "Nearby timeframes": "4h",
            "Nearby directions": "Falling", "Channel": {"anchor1_time": "2026-01-01T00:00:00Z"}}
    extras = {"asset_class": "crypto", "liquidity_group": "high", "volume_percentile": .95,
              "recent_taker_buy_sell_ratio": 1.2, "open_interest": 1000}
    event_id, created = journal.record_passive_event("BTC", zone, 100, 2, extras)
    assert created
    journal.observe_active_events("BTC", 103, extras)
    with journal._connect() as conn:
        event = conn.execute("SELECT * FROM passive_events WHERE id=?", (event_id,)).fetchone()
        phases = [row["phase"] for row in conn.execute(
            "SELECT phase FROM passive_event_observations WHERE event_id=? ORDER BY captured_at", (event_id,)
        ).fetchall()]
    assert event["asset_class"] == "crypto"
    assert event["nearby_timeframes"] == "4h"
    assert "anchor1_time" in event["channel_json"]
    assert "after" in phases
    details = journal.passive_event_details(event_id)
    assert details["ticker"] == "BTC"
    assert details["interval"] == "15m"
    assert details["proposal"]["anchor1_time"] == "2026-01-01T00:00:00Z"


def test_old_completed_observations_are_compacted_without_losing_event(tmp_path, monkeypatch):
    monkeypatch.setattr(journal, "DB_PATH", tmp_path / "compact.db")
    journal.init_db()
    zone = {"Side": "Upper", "Zone low": 99.5, "Zone high": 100.5, "Agreement": 1,
            "Timeframes": "15m", "Directions": "Rising"}
    event_id, _ = journal.record_passive_event("BTC", zone, 100, 2, {"asset_class": "crypto"})
    old = (datetime.now(timezone.utc) - timedelta(days=40)).isoformat()
    older = (datetime.now(timezone.utc) - timedelta(days=41)).isoformat()
    with journal._connect() as conn:
        conn.execute("UPDATE passive_events SET status='complete', outcome='strong rejection', started_at=?, outcome_at=? WHERE id=?",
                     (older, old, event_id))
        conn.execute(
            """INSERT INTO passive_event_observations
               (event_id,captured_minute,captured_at,price,distance_atr,context_json,phase)
               VALUES (?,?,?,?,?,?,?)""",
            (event_id, old, old, 97, 1.25, "{}", "after"),
        )
    result = journal.compact_passive_observations(raw_days=30)
    with journal._connect() as conn:
        raw = conn.execute("SELECT COUNT(*) FROM passive_event_observations WHERE event_id=?", (event_id,)).fetchone()[0]
        summaries = conn.execute("SELECT COUNT(*) FROM passive_event_summaries WHERE event_id=?", (event_id,)).fetchone()[0]
    events = journal.passive_event_dataset()
    assert result["events_summarized"] == 1
    assert raw == 0 and summaries == 1
    assert int(events.iloc[0].event_id) == event_id
    assert events.iloc[0].outcome == "strong rejection"
    assert events.iloc[0].max_inward_move_atr > 1


def test_old_channel_is_not_resurrected_by_a_fresh_price_observation(tmp_path, monkeypatch):
    monkeypatch.setattr(journal, "DB_PATH", tmp_path / "stale.db")
    journal.init_db()
    zone = {"Side": "Lower", "Zone low": 99.5, "Zone high": 100.5, "Agreement": 1,
            "Timeframes": "15m", "Directions": "Rising",
            "Channel": {"anchor1_time": "2026-01-01T00:00:00Z"}}
    event_id, _ = journal.record_passive_event("BNB", zone, 100, 2, {})
    stale = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
    with journal._connect() as conn:
        conn.execute("UPDATE passive_events SET last_seen=? WHERE id=?", (stale, event_id))
    journal.observe_active_events("BNB", 100, {})
    assert journal.current_boundary_events().empty

    with journal._connect() as conn:
        conn.execute("UPDATE passive_events SET last_seen=? WHERE id=?",
                     (datetime.now(timezone.utc).isoformat(), event_id))
    assert len(journal.current_boundary_events()) == 1


def test_15m_opportunity_has_shorter_freshness_than_slow_timeframe(tmp_path, monkeypatch):
    monkeypatch.setattr(journal, "DB_PATH", tmp_path / "freshness.db")
    journal.init_db()
    observed = (datetime.now(timezone.utc) - timedelta(minutes=20)).isoformat()
    for timeframe in ("15m", "4h"):
        zone = {"Side": "Upper", "Zone low": 99.5, "Zone high": 100.5, "Agreement": 1,
                "Timeframes": timeframe, "Directions": "Rising"}
        event_id, _ = journal.record_passive_event(f"TEST{timeframe}", zone, 100, 2, {})
        with journal._connect() as conn:
            conn.execute("UPDATE passive_events SET last_seen=? WHERE id=?", (observed, event_id))
    current = journal.current_boundary_events()
    assert "TEST4H" in set(current.ticker)
    assert "TEST15M" not in set(current.ticker)
