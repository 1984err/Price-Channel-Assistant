from collector import select_research_universe


def test_research_universe_uses_volume_threshold_and_cap():
    catalog = [
        {"symbol": "LOW", "day_notional_volume": 10},
        {"symbol": "MID", "day_notional_volume": 2_000_000},
        {"symbol": "HIGH", "day_notional_volume": 9_000_000},
    ]
    assert select_research_universe(catalog, max_assets=1, min_daily_volume=1_000_000) == ["HIGH"]
