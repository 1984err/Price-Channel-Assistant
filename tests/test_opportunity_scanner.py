import pandas as pd

from opportunity_scanner import build_opportunities


def test_opportunity_uses_guidance_and_deduplicates_closest_zone():
    current = pd.DataFrame([
        {"ticker": "ETH", "timeframes": "15m", "zone_side": "Upper", "directions": "Rising",
         "distance_atr": .2, "captured_at": "2026-01-01T00:00:00Z", "asset_class": "crypto",
         "liquidity_group": "high"},
        {"ticker": "ETH", "timeframes": "15m", "zone_side": "Upper", "directions": "Rising",
         "distance_atr": .1, "captured_at": "2026-01-01T00:00:00Z", "asset_class": "crypto",
         "liquidity_group": "high"},
    ])
    research = pd.DataFrame([
        {"event_id": i, "ticker": "ETH", "timeframes": "15m", "zone_side": "Upper",
         "directions": "Rising", "outcome": "strong rejection" if i < 7 else "strong breakthrough",
         "source": "price_backfill", "distance_atr": .1}
        for i in range(10)
    ])
    result = build_opportunities(current, research)
    assert len(result) == 1
    assert result.iloc[0]["Bias"] == "Rejection"
    assert result.iloc[0]["Distance (ATR)"] == .1
