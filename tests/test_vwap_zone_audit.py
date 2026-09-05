import pandas as pd

from vwap_zone_audit import frozen_events, simulate


def _frame(rows: int = 60) -> pd.DataFrame:
    times = pd.date_range("2026-01-01", periods=rows, freq="15min", tz="UTC")
    return pd.DataFrame({
        "time": times, "open": [100.0] * rows, "high": [100.2] * rows,
        "low": [99.8] * rows, "close": [100.0] * rows, "atr": [1.0] * rows,
        "vwap": [100.0] * rows, "lower_band": [99.0] * rows,
    })


def test_frozen_event_requires_close_cross_and_cooldown():
    frame = _frame(100)
    frame.loc[20, "close"] = 98.9
    frame.loc[40, "close"] = 98.9
    events = frozen_events(frame, "TEST")
    assert [event["index"] for event in events] == [20, 40]


def test_staggered_trade_can_profit_without_full_vwap_return():
    frame = _frame()
    event = {"ticker": "TEST", "index": 20, "event_at": frame.iloc[20].time.isoformat(),
             "vwap": 100.0, "lower_band": 99.0, "atr": 1.0}
    frame.loc[21, ["low", "high", "close"]] = [98.4, 99.2, 99.0]
    frame.loc[22:59, ["low", "high", "close"]] = [98.8, 99.4, 99.2]
    result = simulate(frame, event, (0.5, 1.0, 1.5), 3.0)
    assert result is not None
    assert result["win"]
    assert not result["full_vwap"]


def test_stop_is_conservative_when_same_bar_reaches_target():
    frame = _frame()
    event = {"ticker": "TEST", "index": 20, "event_at": frame.iloc[20].time.isoformat(),
             "vwap": 100.0, "lower_band": 99.0, "atr": 1.0}
    frame.loc[21, ["low", "high", "close"]] = [95.0, 100.5, 98.0]
    result = simulate(frame, event, (0.5, 1.0, 1.5), 3.0)
    assert result is not None
    assert result["failure"]
    assert not result["win"]
