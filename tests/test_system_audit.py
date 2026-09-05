import journal
import system_audit


def test_final_cutover_is_idempotent_and_preserves_legacy_evidence(tmp_path, monkeypatch):
    monkeypatch.setattr(journal, "DB_PATH", tmp_path / "research.db")
    journal.init_db()
    with journal._connect() as conn:
        conn.execute(
            "INSERT INTO telegram_alert_rules(name,created_at,rule_json,enabled) VALUES (?,?,?,1)",
            ("Retired example", "2026-01-01T00:00:00+00:00", "{}"),
        )
        conn.execute(
            """INSERT INTO passive_events
               (fingerprint,ticker,started_at,last_seen,zone_side,zone_low,zone_high,zone_center,
                reference_atr,agreement,timeframes,directions,status,source)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            ("preserved", "BTC", "2026-01-01", "2026-01-01", "Lower", 99.0, 100.0,
             99.5, 1.0, 1, "15m", "Rising", "complete", "live"),
        )

    first = system_audit.apply_cutover()
    second = system_audit.apply_cutover()

    assert first["ready"] and second["ready"]
    assert first["enabled_legacy_alert_rules"] == 0
    with journal._connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM passive_events").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM system_migrations").fetchone()[0] == 1
        assert conn.execute(
            "SELECT lifecycle FROM evidence_catalog WHERE table_name='passive_events'"
        ).fetchone()[0] == "Archived"
