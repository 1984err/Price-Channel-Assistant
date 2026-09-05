import journal
import study_notifications
from quant_workflow import (StudySpecification, append_state, record_live_signal,
                            save_frozen_specification)


def specification() -> StudySpecification:
    return StudySpecification(
        study_key="paper-alert", name="Paper alert", family_key="paper-alert",
        thesis="A completed band event may outperform matched ordinary behavior after costs.",
        engine="band_mean_reversion", markets=("BTC",), timeframe="15m",
        event={"reference": "bollinger"}, conditions=(),
        outcome={"horizon_bars": 8, "target_atr": 1, "stop_atr": 1},
        control={"same_session": True}, costs={"fee_bps": 2, "slippage_bps": 1},
        minimum_events=30, minimum_market_days=5,
    )


def test_alert_cannot_be_enabled_before_live_validation(monkeypatch, tmp_path):
    monkeypatch.setattr(journal, "DATA_DIR", tmp_path)
    monkeypatch.setattr(journal, "DB_PATH", tmp_path / "notifications.db")
    spec_id = save_frozen_specification(specification())
    monkeypatch.setattr(study_notifications, "credentials", lambda: ("token", "chat"))
    try:
        study_notifications.set_notification_enabled(spec_id, True)
        assert False, "Enabling should have failed"
    except ValueError as exc:
        assert "not qualified" in str(exc)


def test_only_automatic_frozen_paper_signal_is_sent_once(monkeypatch, tmp_path):
    monkeypatch.setattr(journal, "DATA_DIR", tmp_path)
    monkeypatch.setattr(journal, "DB_PATH", tmp_path / "notifications.db")
    spec_id = save_frozen_specification(specification())
    append_state(spec_id, "Live validation", "Historical validation passed.")
    monkeypatch.setattr(study_notifications, "credentials", lambda: ("token", "chat"))
    sent = []
    monkeypatch.setattr(study_notifications, "send_message", lambda text, token, chat: sent.append(text))
    study_notifications.set_notification_enabled(spec_id, True)
    payload = {"market": "BTC", "timeframe": "15m", "direction": "long",
               "signal_at": "2026-01-01T00:00:00Z", "entry": 100, "stop": 99,
               "target": 102, "expires_at": "2026-01-01T02:00:00Z", "modeled_cost_bps": 6}
    record_live_signal(spec_id, "automatic-one", "automatic", payload)
    record_live_signal(spec_id, "manual-one", "manual", payload)
    assert study_notifications.deliver_pending_study_alerts(spec_id) == 1
    assert study_notifications.deliver_pending_study_alerts(spec_id) == 0
    assert len(sent) == 1
    assert "Paper research only" in sent[0]
    assert "Stop 99.0000 · Target 102.0000" in sent[0]
