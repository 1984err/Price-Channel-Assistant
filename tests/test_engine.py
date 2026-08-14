import pandas as pd

from analysis_engine import analyze_lane, project_boundary
from lane_detection import propose_neutral_lanes


def lane_candles(position="top", count=240):
    times = pd.date_range("2025-01-01", periods=count, freq="h", tz="UTC")
    boundary = [100 + i * .10 for i in range(count)]
    if position == "top":
        close = [value - 1.0 for value in boundary]
    else:
        close = [value + 1.0 for value in boundary]
    frame = pd.DataFrame({
        "time": times, "open": close, "high": [x + .25 for x in close],
        "low": [x - .25 for x in close], "close": close,
        "volume": [100 + i % 9 for i in range(count)],
    })
    if position == "top":
        frame.loc[count - 1, ["open", "high", "low", "close"]] = [boundary[-1] - .1, boundary[-1] + .2, boundary[-1] - .6, boundary[-1] - .4]
    else:
        frame.loc[count - 1, ["open", "high", "low", "close"]] = [boundary[-1] + .1, boundary[-1] + .6, boundary[-1] - .2, boundary[-1] + .4]
    return frame, boundary


def test_diagonal_projection():
    times = pd.Series(pd.date_range("2025-01-01", periods=3, freq="h", tz="UTC"))
    projected = project_boundary(times, times.iloc[0], 100, times.iloc[2], 110)
    assert projected.tolist() == [100, 105, 110]


def test_top_contact_is_recognized_as_reaction():
    frame, boundary = lane_candles("top")
    result = analyze_lane(frame, "Top of lane", frame.time.iloc[0], boundary[0], frame.time.iloc[-10], boundary[-10], {})
    assert result["eligible"]
    assert result["line_price"] > boundary[-1] - .001
    assert result["verdict"] == "UPPER REJECTION CONFIRMED"


def test_bottom_contact_is_recognized_as_reaction():
    frame, boundary = lane_candles("bottom")
    result = analyze_lane(frame, "Bottom of lane", frame.time.iloc[0], boundary[0], frame.time.iloc[-10], boundary[-10], {})
    assert result["eligible"]
    assert result["verdict"] == "LOWER BOUNCE CONFIRMED"


def test_score_is_bounded():
    frame, boundary = lane_candles("top")
    result = analyze_lane(frame, "Top of lane", frame.time.iloc[0], boundary[0], frame.time.iloc[-10], boundary[-10], {
        "funding_rate": .2, "fear_greed": 99, "taker_buy_sell_ratio": 4,
    })
    assert 0 <= result["score"] <= 100


def test_general_context_cannot_override_confirmed_boundary_reaction():
    frame, boundary = lane_candles("top")
    neutral = analyze_lane(frame, "Top of lane", frame.time.iloc[0], boundary[0], frame.time.iloc[-10], boundary[-10], {})
    extreme = analyze_lane(frame, "Top of lane", frame.time.iloc[0], boundary[0], frame.time.iloc[-10], boundary[-10], {
        "funding_rate": -1, "open_interest_change_pct": 500, "fear_greed": 100,
        "book_imbalance": 1, "oracle_basis_bps": 500,
    })
    assert neutral["verdict"] == extreme["verdict"] == "UPPER REJECTION CONFIRMED"


def test_two_outside_closes_are_accepted_breakout():
    frame, boundary = lane_candles("top")
    frame.loc[len(frame) - 2, ["open", "high", "low", "close"]] = [boundary[-2] - .1, boundary[-2] + .7, boundary[-2] - .1, boundary[-2] + .2]
    frame.loc[len(frame) - 1, ["open", "high", "low", "close"]] = [boundary[-1] + .2, boundary[-1] + .8, boundary[-1] + .1, boundary[-1] + .3]
    result = analyze_lane(frame, "Top of lane", frame.time.iloc[0], boundary[0], frame.time.iloc[-10], boundary[-10], {})
    assert result["verdict"] == "BREAKOUT ACCEPTED"
    assert not result["eligible"]


def test_neutral_proposals_do_not_require_trade_direction():
    import numpy as np
    count = 240
    times = pd.date_range("2025-01-01", periods=count, freq="h", tz="UTC")
    center = np.array([100 + index * .10 + np.sin(index / 6) * 2 for index in range(count)])
    frame = pd.DataFrame({
        "time": times, "open": center - .1, "high": center + .5,
        "low": center - .5, "close": center, "volume": [100 + i % 11 for i in range(count)],
    })
    proposals = propose_neutral_lanes(frame)
    assert proposals
    assert proposals[0]["channel_direction"] in {"Rising", "Falling", "Flat"}
    assert proposals[0]["detected_position"] in {"Top boundary", "Bottom boundary", "Middle / away from boundary"}
