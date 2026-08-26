from datetime import datetime, timedelta, timezone
from pathlib import Path

import journal
from focused_channels import LowerChannel, record_channel
from matched_control_study import (experiment_summary, match_unpaired_contacts,
                                   observe_ordinary_events, record_ordinary_event,
                                   update_pair_results)


FEATURES = {
    "return_1h_bps": 12.0,
    "return_4h_bps": 30.0,
    "volatility_4h_bps": 18.0,
    "atr_pct": .01,
    "log_daily_volume": 8.0,
    "spread_bps": 1.2,
    "liquidity_group": "High",
    "utc_block": 2,
}


def _channel() -> LowerChannel:
    return LowerChannel(
        ticker="TEST", anchor1_time="2026-01-01T00:00:00+00:00", anchor1_price=90,
        anchor2_time="2026-01-02T00:00:00+00:00", anchor2_price=95,
        boundary_time="2026-01-03T00:00:00+00:00", boundary_price=100, atr=10,
        quality=50, touches=2, violations=0, age_bars=50, median_error_atr=.2,
        projection_stability_atr=.2, held_out_error_atr=.2, parallel_width_stability=None,
        fake_line_percentile=.5, distance_atr=.1, phase="At boundary",
    )


def test_completed_contact_is_compared_with_outcome_blind_ordinary_event(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(journal, "DATA_DIR", tmp_path)
    monkeypatch.setattr(journal, "DB_PATH", tmp_path / "matched.db")
    prior = datetime.now(timezone.utc) - timedelta(days=1)
    assert record_ordinary_event("TEST", 100, 10, 1.5, FEATURES, prior)
    observe_ordinary_events("TEST", 100, prior + timedelta(minutes=5))
    observe_ordinary_events("TEST", 111, prior + timedelta(minutes=10))

    context = {"matched_control_features": FEATURES}
    candidate_id, _, _ = record_channel(_channel(), 100, context)
    with journal._connect() as conn:
        contact = conn.execute(
            "SELECT contact_at FROM lower_channel_candidates WHERE id=?", (candidate_id,)
        ).fetchone()["contact_at"]
        started = datetime.fromisoformat(contact)
        for minutes, price in ((5, 100), (10, 111)):
            when = started + timedelta(minutes=minutes)
            conn.execute(
                """INSERT INTO lower_channel_observations
                   (candidate_id,captured_minute,captured_at,price,boundary_price,distance_atr,phase,context_json)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (candidate_id, when.replace(second=0, microsecond=0).isoformat(), when.isoformat(), price,
                 100, (price - 100) / 10, "Confirmed", "{}"),
            )
    assert match_unpaired_contacts() == 1
    update_pair_results()

    summary = experiment_summary()
    assert summary["matched_pairs"] == 1
    assert summary["completed_pairs"] == 1
    assert summary["boundary_rate"] == 1.0
    assert summary["control_rate"] == 1.0


def test_control_is_not_created_near_boundary(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(journal, "DATA_DIR", tmp_path)
    monkeypatch.setattr(journal, "DB_PATH", tmp_path / "matched.db")
    assert record_ordinary_event("TEST", 100, 10, .5, FEATURES) is None
    assert experiment_summary()["ordinary_events"] == 0
