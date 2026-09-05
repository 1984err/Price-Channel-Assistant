import numpy as np
import pandas as pd

from experiment_runner import run_price_research
from quant_workflow import StudySpecification


def spec():
    return StudySpecification(
        study_key="bands", name="Bands", family_key="bands", thesis="Band excursions may revert.",
        engine="band_mean_reversion", markets=("BTC",), timeframe="15m",
        event={"reference": "bollinger"}, conditions=(), outcome={"horizon_bars": 8, "target_atr": 1, "stop_atr": 1},
        control={"same_session": True}, costs={"fee_bps": 2, "slippage_bps": 2},
        minimum_events=30, minimum_market_days=5,
    )


def history():
    count = 1500
    rng = np.random.default_rng(7)
    close = 100 + np.cumsum(rng.normal(0, .15, count))
    for index in range(120, count - 20, 45):
        close[index] -= 2.5
        close[index + 1:index + 5] = np.linspace(close[index] + .5, close[index] + 2, 4)
    return pd.DataFrame({"time": pd.date_range("2025-01-01", periods=count, freq="15min", tz="UTC"),
                         "open": close, "high": close + .2, "low": close - .2,
                         "close": close, "volume": rng.uniform(50, 200, count)})


def test_shared_runner_produces_controls_holdout_and_execution_ranges():
    result = run_price_research(spec(), {"BTC": history()})
    assert result["events_detected"] > 0
    assert set(result["execution_scenarios"]) == {"conservative", "standard", "favorable"}
    assert "validation" in result and "control" in result
    assert "independent_clusters" in result["validation"]
    assert len(result["walk_forward"]) == 3
    assert result["temporal_integrity"]["events_excluded_by_embargo"] > 0
    assert result["temporal_integrity"]["controls_kept_inside_research_stage"] is True
    assert result["_discovery_records"]
    assert {row["research_stage"] for row in result["_discovery_records"]} == {"discovery"}
    assert result["errors"] == []


def test_conditions_are_applied_before_outcomes():
    base = spec()
    filtered = StudySpecification(**{**base.__dict__, "conditions": ({"field": "volume_zscore", "operator": ">", "value": 100},)})
    result = run_price_research(filtered, {"BTC": history()})
    assert result["events_detected"] == 0


def test_momentum_and_relative_strength_use_the_shared_pipeline():
    base = spec()
    momentum = StudySpecification(**{
        **base.__dict__, "engine": "momentum_continuation",
        "event": {"lookback_bars": 5, "return_threshold": .01, "side": "both", "intent": "continuation"},
    })
    momentum_result = run_price_research(momentum, {"BTC": history()})
    assert momentum_result["events_detected"] > 0
    alt = history().copy()
    alt["close"] = alt.close * (1 + np.sin(np.arange(len(alt)) / 30) * .02)
    relative = StudySpecification(**{
        **base.__dict__, "engine": "relative_strength", "markets": ("ALT", "BTC"),
        "event": {"benchmark": "BTC", "lookback_bars": 5, "relative_return_threshold": .001,
                  "side": "both", "intent": "continuation"},
    })
    relative_result = run_price_research(relative, {"ALT": alt, "BTC": history()})
    assert relative_result["events_detected"] > 0
