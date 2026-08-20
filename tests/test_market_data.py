from market_data import normalize_hyperliquid_symbol


def test_hyperliquid_dex_prefix_restores_exchange_casing():
    assert normalize_hyperliquid_symbol("XYZ:SNDK") == "xyz:SNDK"
    assert normalize_hyperliquid_symbol("XYZ:XYZ100") == "xyz:XYZ100"
    assert normalize_hyperliquid_symbol("BTC") == "BTC"
