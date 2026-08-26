from datetime import datetime, timezone

import coinalyze_data


def test_hyperliquid_crypto_maps_to_binance_perpetual():
    assert coinalyze_data.coinalyze_symbol("BTC") == "BTCUSDT_PERP.A"
    assert coinalyze_data.coinalyze_symbol("KPEPE") == "1000PEPEUSDT_PERP.A"
    assert coinalyze_data.coinalyze_symbol("xyz:XYZ100") is None


def test_boundary_context_calculates_cross_exchange_features(monkeypatch):
    monkeypatch.setattr(coinalyze_data, "configured", lambda: True)
    monkeypatch.setattr(coinalyze_data, "_history", lambda path, symbol, start, end: {
        "open-interest-history": [{"c": 100}, {"c": 110}],
        "liquidation-history": [{"l": 20, "s": 5}],
        "long-short-ratio-history": [{"r": 1.2, "l": .55, "s": .45}],
        "ohlcv-history": [{"v": 1000, "bv": 600, "tx": 50}],
    }[path])
    data = coinalyze_data.boundary_context(
        "BTC", datetime(2026, 1, 1, tzinfo=timezone.utc), use_cache=False,
    )
    assert round(data["coinalyze_oi_change_pct"], 3) == 10
    assert data["coinalyze_taker_buy_share"] == .6
    assert data["coinalyze_long_liquidations_usd"] == 20
