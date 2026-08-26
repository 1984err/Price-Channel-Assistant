from __future__ import annotations

import pandas as pd

from strategy_health import evaluate_health


def results(wins: int, losses: int, start="2026-08-01") -> pd.DataFrame:
    values = (["Win"] * wins) + (["Loss"] * losses)
    return pd.DataFrame({
        "signal_time": pd.date_range(start, periods=len(values), freq="h", tz="UTC").astype(str),
        "result": values,
        "gross_r": [2.0 if value == "Win" else -1.0 for value in values],
    })


def test_profitable_recent_strategy_is_active():
    health = evaluate_health(results(14, 6))
    assert health["state"] == "Active"
    assert health["recent"]["win_rate"] == .7


def test_unprofitable_recent_strategy_is_paused():
    health = evaluate_health(results(2, 18))
    assert health["state"] == "Paused"
    assert health["recent"]["average_r"] < 0


def test_small_sample_remains_research_only():
    assert evaluate_health(results(5, 4))["state"] == "Research only"
