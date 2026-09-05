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
