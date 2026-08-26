from pathlib import Path

import focused_alerts
import journal


def test_focused_alert_settings_are_persistent_and_independent_of_collection(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(journal, "DATA_DIR", tmp_path)
    monkeypatch.setattr(journal, "DB_PATH", tmp_path / "focused-alerts.db")
    focused_alerts.save_alert_settings({
        "enabled": False, "boundary_alerts": True, "confirmation_alerts": False,
        "require_orderflow": True, "assets": ["btc", "ETH", "btc"],
    })
    settings = focused_alerts.alert_settings()
    assert settings["enabled"] is False
    assert settings["require_orderflow"] is True
    assert settings["assets"] == ["BTC", "ETH"]


def test_orderflow_completeness_filter_does_not_score_direction():
    settings = {"minimum_orderflow_seconds": 120}
    assert focused_alerts._orderflow_ready({
        "orderflow_stream_connected": True, "orderflow_stream_history_seconds": 121,
    }, settings)
    assert not focused_alerts._orderflow_ready({
        "orderflow_stream_connected": True, "orderflow_stream_history_seconds": 90,
    }, settings)


def test_orderflow_summary_labels_absorption_as_possible_only():
    summary = focused_alerts._orderflow_summary({
        "orderflow_stream_connected": True,
        "of_30s_sell_share": .70,
        "of_30s_trade_price_change_bps": -.5,
        "of_30s_bid_depth_25bps_change_pct": 8,
    })
    assert "possible selling absorption" in summary
