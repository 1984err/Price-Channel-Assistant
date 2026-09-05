import pandas as pd

from barrier_reclaim_audit import _evaluate


def test_lower_barrier_reclaim_is_measured_before_outward_failure():
    frame = pd.DataFrame({
        "close": [99.0, 99.4, 100.1], "atr": [2.0, 2.0, 2.0],
    })
    frame.attrs["timeframe"] = "15m"
    result, bars = _evaluate(frame, 0, "Lower", lambda index: 100.0)
    assert result == "Reclaimed"
    assert bars == 2


def test_upper_barrier_continuation_is_measured_before_reclaim():
    frame = pd.DataFrame({
        "close": [101.0, 102.2, 99.9], "atr": [2.0, 2.0, 2.0],
    })
    frame.attrs["timeframe"] = "15m"
    result, bars = _evaluate(frame, 0, "Upper", lambda index: 100.0)
    assert result == "Continued outward"
    assert bars == 1
