from __future__ import annotations

import time

from binance_stream import (BinanceVenueFlow, SymbolMapping,
                            discover_symbol_mappings)


class _Response:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self.payload


def test_discovery_keeps_only_exact_trading_usdt_contracts():
    def getter(url, timeout):
        if "fapi" in url:
            return _Response({"symbols": [
                {"symbol": "BTCUSDT", "baseAsset": "BTC", "quoteAsset": "USDT",
                 "status": "TRADING", "contractType": "PERPETUAL"},
                {"symbol": "1000PEPEUSDT", "baseAsset": "1000PEPE", "quoteAsset": "USDT",
                 "status": "TRADING", "contractType": "PERPETUAL"},
            ]})
        return _Response({"symbols": [
            {"symbol": "BTCUSDT", "baseAsset": "BTC", "quoteAsset": "USDT", "status": "TRADING"},
            {"symbol": "ETHBTC", "baseAsset": "ETH", "quoteAsset": "BTC", "status": "TRADING"},
        ]})

    result = discover_symbol_mappings(["BTC", "ETH", "KPEPE"], getter)
    assert list(result["spot"]) == ["BTC"]
    assert list(result["futures"]) == ["BTC"]
    assert result["futures"]["BTC"].source_symbol == "BTCUSDT"


def test_trade_and_book_events_create_research_features(monkeypatch):
    mapping = SymbolMapping("BTC", "BTCUSDT", "binance_spot_ws", "spot")
    flow = BinanceVenueFlow("spot", {"BTC": mapping})
    flow.connected = True
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now)
    event_ms = int(now * 1000)
    flow.handle_message({"e": "aggTrade", "E": event_ms, "s": "BTCUSDT", "p": "100",
                         "q": "2", "m": False}, now)
    flow.handle_message({"e": "aggTrade", "E": event_ms, "s": "BTCUSDT", "p": "99",
                         "q": "1", "m": True}, now)
    flow.handle_message({"s": "BTCUSDT", "b": "99", "B": "3", "a": "101", "A": "2"}, now)
    features = flow.features("BTC")
    assert features["source_symbol"] == "BTCUSDT"
    assert features["orderflow_mid_price"] == 100
    assert features["of_30s_trade_notional"] == 299
    assert features["of_30s_taker_imbalance"] > 0
    assert features["of_30s_trade_count"] == 2


def test_futures_merged_stream_ignores_coin_m_events():
    mapping = SymbolMapping("BTC", "BTCUSDT", "binance_futures_ws", "perpetual")
    flow = BinanceVenueFlow("futures", {"BTC": mapping})
    flow.connected = True
    flow.handle_message({"e": "aggTrade", "E": int(time.time() * 1000), "s": "BTCUSDT",
                         "p": "100", "q": "1", "m": False, "st": 2})
    assert flow.features("BTC").get("of_30s_trade_count") is None
