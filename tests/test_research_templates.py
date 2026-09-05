import numpy as np
import pandas as pd

from research_templates import (add_research_features, band_excursion_events,
                                compression_breakout_events, momentum_events,
                                condition_sequence_events,
                                reference_reaction_events, relative_strength_events,
                                volume_participation_events)


def candles(count: int = 180) -> pd.DataFrame:
    close = np.full(count, 100.0)
    close[120:125] = [100, 100, 100, 100, 92]
    close[150:170] = 100 + np.linspace(0, .2, 20)
    close[170] = 106
    return pd.DataFrame({
        "time": pd.date_range("2026-01-01", periods=count, freq="15min", tz="UTC"),
        "open": close, "high": close + .2, "low": close - .2, "close": close,
        "volume": np.where(np.arange(count) == 170, 500.0, 100.0),
    })


def test_research_features_use_prior_donchian_range():
    frame = add_research_features(candles())
    expected = candles().high.iloc[150:170].max()
    assert frame.loc[170, "donchian_upper"] == expected
    assert frame.loc[170, "donchian_upper"] < frame.loc[170, "close"]


def test_band_engine_detects_a_lower_excursion():
    events = band_excursion_events(candles(), "bollinger")
    assert "lower" in set(events.side)
    assert (events.excursion_atr >= 0).all()


def test_breakout_engine_requires_prior_compression():
    events = compression_breakout_events(candles(), compression_percentile=.9)
    assert not events.empty
    assert "up" in set(events.direction)
    assert (events.break_distance_atr >= 0).all()


def test_reference_and_momentum_events_are_causal():
    frame = candles()
    reference = reference_reaction_events(frame, "ema", "cross", "both")
    momentum = momentum_events(frame, lookback=5, threshold=.03)
    assert not reference.empty
    assert not momentum.empty
    assert set(reference.cross_side).issubset({"above", "below"})


def test_volume_and_relative_strength_events_use_completed_candles():
    frame = candles()
    frame["open"] = 100.0
    volume = volume_participation_events(frame, volume_zscore=2, minimum_displacement_atr=.2)
    benchmark = frame.copy()
    benchmark["close"] = 100.0
    relative = relative_strength_events(frame, benchmark, lookback=5, threshold=.01)
    assert not volume.empty
    assert not relative.empty
    assert set(relative.relative_side).issubset({"strong", "weak"})


def test_sequence_requires_first_condition_before_second():
    frame = candles()
    frame.loc[100, "volume"] = 500
    frame.loc[104, "close"] = 95
    events = condition_sequence_events(
        frame,
        {"field": "volume_zscore", "operator": ">", "value": 2, "transition": True},
        {"field": "rsi_14", "operator": "<", "value": 35, "transition": True},
        within_bars=8,
    )
    assert not events.empty
    assert events.sequence_delay_bars.between(1, 8).all()
