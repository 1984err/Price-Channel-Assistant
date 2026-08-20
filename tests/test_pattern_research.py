import pandas as pd

from pattern_research import developing_patterns, evidence_label, summarize_events


def sample_events(count=40):
    outcomes = (["strong rejection"] * int(count * .65)
                + ["strong breakthrough"] * (count - int(count * .65)))
    return pd.DataFrame({
        "status": ["complete"] * count, "outcome": outcomes,
        "timeframes": ["4h"] * count, "zone_side": ["Upper"] * count,
        "asset_class": ["crypto"] * count, "liquidity_group": ["high"] * count,
        "max_inward_move_atr": [1.2] * count, "resolution_hours": [8.0] * count,
        "ticker": [f"ASSET{i % 8}" for i in range(count)], "source": ["live"] * count,
        "outcome_at": pd.date_range("2026-01-01", periods=count, freq="h", tz="UTC"),
    })


def test_summary_is_plain_experiment_result():
    result = summarize_events(sample_events())
    assert result["sample"] == 40
    assert result["dominant"] == "Moved back into channel"
    assert result["dominant_share"] == 0.65
    assert result["evidence"] == "Developing"


def test_evidence_thresholds():
    assert evidence_label(9, .8) == "Too little data"
    assert evidence_label(20, .4) == "Unreliable"
    assert evidence_label(20, .6) == "Early"
    assert evidence_label(100, .6) == "Established"


def test_later_sample_must_repeat_lead():
    lead = sample_events(100)
    lead["outcome"] = ["strong rejection"] * 70 + ["strong rejection"] * 24 + ["strong breakthrough"] * 6
    control = sample_events(100)
    control["liquidity_group"] = "low"
    control["outcome"] = ["strong breakthrough"] * 70 + ["strong breakthrough"] * 24 + ["strong rejection"] * 6
    control["outcome_at"] = pd.date_range("2026-01-01 00:30", periods=100, freq="h", tz="UTC")
    events = pd.concat([lead, control], ignore_index=True)
    patterns = developing_patterns(events, confirmed_only=True)
    assert patterns
    assert patterns[0]["sample"] == 100
    assert patterns[0]["confirmed"]


def test_small_single_market_noise_is_hidden():
    events = sample_events(40)
    events["ticker"] = "BTC"
    assert developing_patterns(events, confirmed_only=True) == []


def test_nested_versions_of_same_finding_are_collapsed():
    events = sample_events(100)
    events["outcome"] = ["strong rejection"] * 94 + ["strong breakthrough"] * 6
    control = sample_events(100)
    control["zone_side"] = "Lower"
    control["outcome"] = ["strong breakthrough"] * 94 + ["strong rejection"] * 6
    control["outcome_at"] = pd.date_range("2026-01-01 00:30", periods=100, freq="h", tz="UTC")
    patterns = developing_patterns(pd.concat([events, control], ignore_index=True), confirmed_only=True)
    upper_rejection = [p for p in patterns if p["dominant"] == "Moved back into channel" and p["conditions"].get("zone_side") == "Upper"]
    assert len(upper_rejection) == 1
