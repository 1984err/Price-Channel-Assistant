import pandas as pd

from vwap_twap_audit import calculate_locations, summarize


def test_location_is_measured_from_inside_of_each_boundary():
    candles = pd.DataFrame({
        "time": pd.date_range("2026-01-01", periods=20, freq="15min", tz="UTC"),
        "close_time": [int((item + pd.Timedelta(minutes=15)).timestamp() * 1000)
                       for item in pd.date_range("2026-01-01", periods=20, freq="15min", tz="UTC")],
        "open": [101.0] * 20, "high": [102.0] * 20, "low": [100.0] * 20,
        "close": [101.0] * 20, "volume": [10.0] * 20, "atr": [2.0] * 20,
    })
    events = pd.DataFrame([
        {"trial_id": 1, "ticker": "TEST", "asset_class": "crypto", "timeframe": "15m",
         "boundary": "Lower", "signal_time": "2026-01-01T05:00:00+00:00", "zone_center": 99,
         "reference_atr": 2, "outcome": "strong rejection"},
        {"trial_id": 2, "ticker": "TEST", "asset_class": "crypto", "timeframe": "15m",
         "boundary": "Upper", "signal_time": "2026-01-01T05:00:00+00:00", "zone_center": 103,
         "reference_atr": 2, "outcome": "strong breakthrough"},
    ])
    locations = calculate_locations(events, {("TEST", "15m"): candles})
    assert locations.vwap_inside_channel.tolist() == [True, True]
    assert locations.reaction.tolist() == ["Bounce", "Break"]
    assert len(summarize(locations)) == 2
