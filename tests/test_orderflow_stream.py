import time

from orderflow_stream import HyperliquidOrderFlow


def test_stream_reduces_trades_and_book_changes_to_research_features():
    stream = HyperliquidOrderFlow(["BTC"])
    now_ms = int(time.time() * 1000)
    stream._handle({"channel": "trades", "data": [
        {"coin": "BTC", "time": now_ms - 1000, "px": "100", "sz": "2", "side": "A"},
        {"coin": "BTC", "time": now_ms, "px": "99", "sz": "1", "side": "B"},
    ]})
    stream._handle({"channel": "l2Book", "data": {
        "coin": "BTC", "time": now_ms - 1000,
        "levels": [[{"px": "99.99", "sz": "10"}], [{"px": "100.01", "sz": "10"}]],
    }})
    stream._handle({"channel": "l2Book", "data": {
        "coin": "BTC", "time": now_ms,
        "levels": [[{"px": "99.99", "sz": "12"}], [{"px": "100.01", "sz": "8"}]],
    }})
    features = stream.features("BTC")
    assert features["of_30s_trade_notional"] == 299
    assert features["of_30s_sell_share"] > .66
    assert features["of_30s_bid_depth_25bps_change_pct"] > 0
    assert features["of_30s_bid_added_25bps"] > 0
    assert features["orderflow_mid_price"] == 100


def test_empty_stream_is_explicitly_unavailable():
    features = HyperliquidOrderFlow(["BTC"]).features("BTC")
    assert features["orderflow_stream_connected"] is False


def test_new_study_markets_are_retained_for_next_connection():
    stream = HyperliquidOrderFlow(["BTC"])
    assert stream.ensure_symbols(["ETH", "BTC"]) == ["ETH"]
    assert stream.symbols == ["BTC", "ETH"]
