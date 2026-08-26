from pathlib import Path

import journal
from focused_channels import (LowerChannel, boundary_alert_candidates, live_channels, recent_channels,
                              record_channel, update_focused_outcomes)


def channel(phase: str = "At boundary") -> LowerChannel:
    return LowerChannel(
        ticker="TEST", anchor1_time="2026-01-01T00:00:00+00:00", anchor1_price=90,
        anchor2_time="2026-01-02T00:00:00+00:00", anchor2_price=95,
        boundary_time="2026-01-03T00:00:00+00:00", boundary_price=100, atr=10,
        quality=82, touches=4, violations=0, age_bars=100, median_error_atr=.1,
        projection_stability_atr=.1, held_out_error_atr=.1, parallel_width_stability=.2,
        fake_line_percentile=.9, distance_atr=.1, phase=phase,
    )


def test_contact_waits_for_inward_confirmation(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(journal, "DATA_DIR", tmp_path)
    monkeypatch.setattr(journal, "DB_PATH", tmp_path / "focused.db")
    candidate_id, created, phase = record_channel(channel(), 100)
    assert created and phase == "Waiting for confirmation"
    _, created_again, phase = record_channel(channel(), 103)
    assert not created_again and phase == "Confirmed"
    frame = live_channels()
    assert int(frame.iloc[0].id) == candidate_id
    assert frame.iloc[0].phase == "Confirmed"
    record_channel(channel(), 111)
    assert update_focused_outcomes() == 1
    result = recent_channels().iloc[0]
    assert result.result == "Moved at least 1 ATR inside"


def test_questionable_geometry_remains_observed(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(journal, "DATA_DIR", tmp_path)
    monkeypatch.setattr(journal, "DB_PATH", tmp_path / "focused.db")
    weak = channel()
    weak.fake_line_percentile = .4
    candidate_id, _, phase = record_channel(weak, 100)
    assert phase == "Waiting for confirmation"
    live = live_channels()
    assert int(live.iloc[0].id) == candidate_id
    assert int(live.iloc[0].qualified) == 0
    alerts = boundary_alert_candidates()
    assert len(alerts) == 1
    assert int(alerts.iloc[0].qualified) == 0
    record_channel(weak, 103)
    record_channel(weak, 111)
    assert update_focused_outcomes() == 1
    result = recent_channels().iloc[0]
    assert result.result == "Moved at least 1 ATR inside"


def test_two_contact_line_is_collected_without_trade_qualification(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(journal, "DATA_DIR", tmp_path)
    monkeypatch.setattr(journal, "DB_PATH", tmp_path / "focused.db")
    two_contact = channel()
    two_contact.touches = 2
    two_contact.quality = 25
    two_contact.fake_line_percentile = .1
    record_channel(two_contact, 100)
    alerts = boundary_alert_candidates()
    assert len(alerts) == 1
    assert int(alerts.iloc[0].qualified) == 0
