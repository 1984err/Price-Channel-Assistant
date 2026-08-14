import pandas as pd

from pattern_dataset import compact_pattern_dataset
from taxonomy import asset_class, enrich_catalog


def test_compact_dataset_preserves_phases_and_changes():
    observations = pd.DataFrame([
        {"event_id": 1, "ticker": "BTC", "captured_at": "2026-01-01T00:00:00Z", "phase": "approach",
         "cvd_share": .1, "open_interest": 100, "distance_atr": .5, "outcome": "strong rejection"},
        {"event_id": 1, "ticker": "BTC", "captured_at": "2026-01-01T00:05:00Z", "phase": "contact",
         "cvd_share": .4, "open_interest": 110, "distance_atr": 0, "outcome": "strong rejection"},
        {"event_id": 1, "ticker": "BTC", "captured_at": "2026-01-01T00:10:00Z", "phase": "after",
         "cvd_share": -.2, "open_interest": 105, "distance_atr": 1, "outcome": "strong rejection"},
    ])
    compact = compact_pattern_dataset(observations)
    assert len(compact) == 1
    assert abs(compact.iloc[0].contact_change_cvd_share - .3) < 1e-9
    assert abs(compact.iloc[0].after_change_open_interest + 5) < 1e-9


def test_taxonomy_and_liquidity_groups_are_deterministic():
    catalog = enrich_catalog([
        {"symbol": "BTC", "day_notional_volume": 100},
        {"symbol": "xyz:GOLD", "day_notional_volume": 50},
        {"symbol": "xyz:NVDA", "day_notional_volume": 10},
    ])
    assert asset_class("BTC") == "crypto"
    assert asset_class("xyz:GOLD") == "commodity"
    assert asset_class("xyz:NVDA") == "equity"
    assert catalog[0]["liquidity_group"] == "high"
