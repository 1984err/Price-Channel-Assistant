import pandas as pd

from pattern_research import developing_patterns, evidence_label, summarize_events


def sample_events(count=40):
    return pd.DataFrame({
        "status": ["complete"] * count,
        "outcome": ["strong rejection"] * 26 + ["strong breakthrough"] * 10 + ["chop/control"] * 4,
        "timeframes": ["4h"] * count,
        "zone_side": ["Upper"] * count,
        "asset_class": ["crypto"] * count,
        "liquidity_group": ["high"] * count,
        "max_inward_move_atr": [1.2] * count,
        "resolution_hours": [8.0] * count,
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


def test_patterns_require_repeated_conditions():
    patterns = developing_patterns(sample_events(), minimum_sample=10)
    assert patterns
    assert patterns[0]["sample"] == 40
