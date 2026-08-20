import pandas as pd

import journal
import telegram_alerts


class Response:
    def __init__(self, payload, status=200): self.payload, self.status_code = payload, status
    def raise_for_status(self):
        if self.status_code >= 400: raise RuntimeError(self.status_code)
    def json(self): return self.payload


def test_chat_id_is_discovered_from_recent_bot_message(monkeypatch):
    replies = iter([Response({"ok": True}), Response({"result": [{"message": {"chat": {"id": 456}}}]})])
    monkeypatch.setattr(telegram_alerts.requests, "get", lambda *args, **kwargs: next(replies))
    assert telegram_alerts.discover_chat_id("123:token") == "456"


def test_alert_rule_sends_once_and_can_be_disabled(tmp_path, monkeypatch):
    monkeypatch.setattr(journal, "DB_PATH", tmp_path / "alerts.db")
    monkeypatch.setattr(telegram_alerts, "ENV_PATH", tmp_path / ".env")
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
    journal.init_db()
    telegram_alerts.save_credentials("token", "123")
    rule_id = telegram_alerts.add_rule("Lower bounce", {
        "timeframe": "15m", "boundary": "Lower", "assets": [], "asset_classes": ["crypto"],
        "channel_directions": ["Rising"], "liquidity": [], "cvd": "Positive", "oi": "Any",
        "minimum_projection": .7,
    })
    sent = []
    monkeypatch.setattr(telegram_alerts, "send_message", lambda text, token, chat: sent.append(text))
    opportunities = pd.DataFrame([{
        "_Event ID": 9, "Asset": "BTC", "Timeframe": "15m", "Boundary": "Lower", "Bias": "Bounce",
        "Direction": "Long", "Projection": .75, "Distance (ATR)": .1, "Comparable events": 40,
            "_Asset Class": "crypto", "_Liquidity Group": "high", "_Channel Direction": "Rising",
            "_CVD": .2, "_OI Change": -.1,
            "_Entry Price": 100.0, "_ATR": 2.0, "_Zone Low": 99.5, "_Zone High": 100.5,
            "Last checked": pd.Timestamp("2026-01-01", tz="UTC"),
        }])
    assert telegram_alerts.process_alerts(opportunities) == 1
    assert telegram_alerts.process_alerts(opportunities) == 0
    telegram_alerts.update_rule(rule_id, enabled=False)
    assert not bool(telegram_alerts.alert_rules().iloc[0].enabled)


def test_fade_alert_rejects_breakthrough_bias():
    row = pd.Series({
        "Timeframe": "15m", "Boundary": "Upper", "Bias": "Breakout", "Projection": .8,
        "Asset": "BTC", "_Asset Class": "crypto", "_Channel Direction": "Rising",
        "_Liquidity Group": "high", "_CVD": .2, "_OI Change": .1,
    })
    rule = {"timeframe": "15m", "boundary": "Upper", "minimum_projection": None}
    assert not telegram_alerts._matches(row, rule)

    row["Bias"] = "Rejection"
    assert telegram_alerts._matches(row, rule)


def test_alert_trade_levels_use_boundary_atr_and_rr():
    upper = pd.Series({"Boundary": "Upper", "_Entry Price": 100, "_Zone High": 100.5,
                       "_Zone Low": 99.5, "_ATR": 2})
    assert telegram_alerts.trade_levels(upper, {"stop_atr": .5, "rr_ratio": 1.5}) == (100, 101, 98.5)
    lower = pd.Series({"Boundary": "Lower", "_Entry Price": 100, "_Zone High": 100.5,
                       "_Zone Low": 99.5, "_ATR": 2})
    assert telegram_alerts.trade_levels(lower, {"stop_atr": .5, "rr_ratio": 1.5}) == (100, 99, 101.5)


def test_alert_can_target_opposite_channel_boundary():
    lower = pd.Series({"Boundary": "Lower", "_Entry Price": 100, "_Zone Center": 100,
                       "_Zone High": 100.5, "_Zone Low": 99.5, "_ATR": 2,
                       "_Opposite Offset": 8})
    assert telegram_alerts.trade_levels(lower, {
        "stop_atr": .5, "rr_ratio": 1.5, "target_mode": "Opposite channel boundary",
    }) == (100, 99, 108)
