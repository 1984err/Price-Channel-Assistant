import numpy as np
import pandas as pd

from research_engine import (current_timeframe_map, historical_price_events,
                             independent_timeframe_zones, walk_forward_timeframe)


def synthetic_channel(freq: str, count: int = 520) -> pd.DataFrame:
    times = pd.date_range("2024-01-01", periods=count, freq=freq, tz="UTC")
    index = np.arange(count)
    center = 100 + index * .04 + np.sin(index / 7) * 2.2
    return pd.DataFrame({
        "time": times, "open": center - .10, "high": center + .55,
        "low": center - .55, "close": center, "volume": 100 + index % 13,
    })


def test_current_map_counts_each_timeframe_once():
    frames = {interval: synthetic_channel(freq) for interval, freq in {
        "1h": "1h", "4h": "4h", "8h": "8h", "1d": "1D",
    }.items()}
    location_map, zones, counts = current_timeframe_map(frames)
    assert len(location_map) == 4
    assert counts["top"] + counts["bottom"] + counts["nowhere"] == 4
    assert not zones.empty


def test_walk_forward_study_returns_auditable_counts():
    result = walk_forward_timeframe(synthetic_channel("4h"), "4h", max_scans=8)
    assert result["Scans"] > 0
    assert result["Top"] + result["Bottom"] + result["Nowhere"] == result["Scans"]
    assert result["Returned inside"] + result["Accepted outside"] + result["Unresolved"] == result["Reaction events"]


def test_price_backfill_events_have_only_past_constructed_features():
    frame = synthetic_channel("4h", 420)
    events = historical_price_events(frame, "4h", max_scans=12)
    for event in events:
        assert event["outcome"] in {"strong rejection", "strong breakthrough", "chop/control"}
        assert pd.Timestamp(event["outcome_time"]) > pd.Timestamp(event["event_time"])
        assert event["atr"] > 0


def test_live_zones_preserve_exact_channel_geometry():
    zones = independent_timeframe_zones({"15m": synthetic_channel("15min")})
    assert zones
    channel = zones[0]["Channel"]
    assert channel["anchor1_time"] != channel["anchor2_time"]
    assert "opposite_offset" in channel
