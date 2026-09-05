import pandas as pd
import pytest

from research_standard import (add_independence_clusters, assert_temporal_integrity,
                               cluster_summary, paired_cluster_randomization,
                               purged_stage, round_trip_cost_bps)


def test_future_feature_timestamp_is_rejected():
    events = pd.DataFrame({
        "event_at": ["2026-01-01T00:00:00Z"],
        "feature_available_at": ["2026-01-01T00:01:00Z"],
    })
    with pytest.raises(ValueError, match="Future information"):
        assert_temporal_integrity(events)


def test_missing_or_invalid_decision_timestamp_is_rejected():
    with pytest.raises(ValueError, match="invalid decision timestamp"):
        assert_temporal_integrity(pd.DataFrame({"event_at": [None]}))


def test_correlated_market_burst_counts_as_one_independent_period():
    events = pd.DataFrame({
        "event_at": pd.to_datetime(["2026-01-01T00:05:00Z"] * 20),
        "asset_class": ["crypto"] * 20,
        "market": [f"COIN-{number}" for number in range(20)],
        "net_return": [.01] * 20,
        "ambiguous": [False] * 20,
    })
    summary = cluster_summary(events, "4h")
    assert summary["events"] == 20
    assert summary["independent_clusters"] == 1
    assert add_independence_clusters(events, "4h").independence_cluster.nunique() == 1


def test_embargo_removes_outcome_overlap_at_holdout_boundary():
    times = pd.Series(pd.to_datetime([
        "2026-01-01T18:00:00Z", "2026-01-01T23:00:00Z", "2026-01-02T00:00:00Z",
    ]))
    stages = purged_stage(times, pd.Timestamp("2026-01-02T00:00:00Z"), pd.Timedelta("2h"))
    assert stages.tolist() == ["discovery", "embargo", "validation"]


def test_cost_model_charges_entry_and_exit():
    assert round_trip_cost_bps({"fee_bps": 2, "slippage_bps": 1, "funding_bps": .5}) == 6.5


def test_paired_test_refuses_too_few_independent_periods():
    events = pd.DataFrame({
        "event_at": pd.to_datetime(["2026-01-01T00:00:00Z"] * 10),
        "asset_class": ["crypto"] * 10,
        "net_return": [.01] * 10,
    })
    controls = pd.DataFrame({
        "event_at": pd.to_datetime(["2026-01-01T08:00:00Z"] * 10),
        "matched_event_at": pd.to_datetime(["2026-01-01T00:00:00Z"] * 10),
        "asset_class": ["crypto"] * 10,
        "net_return": [0] * 10,
    })
    assert paired_cluster_randomization(events, controls, "4h") is None
