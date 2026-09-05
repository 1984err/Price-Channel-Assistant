import pandas as pd
import pytest

import journal
from discovery_search import (available_search_features, run_controlled_search,
                              save_discovery_artifact)
from quant_workflow import (StudySpecification, feature_searches_frame, record_experiment,
                            save_frozen_specification)


def specification() -> StudySpecification:
    return StudySpecification(
        study_key="discovery-test", name="Discovery test", family_key="discovery-test",
        thesis="A fixed event may contain a causal measurement that separates later net outcomes.",
        engine="band_mean_reversion", markets=("BTC",), timeframe="15m",
        event={"reference": "bollinger"}, conditions=(),
        outcome={"horizon_bars": 8, "target_atr": 1, "stop_atr": 1},
        control={"same_session": True}, costs={"fee_bps": 2, "slippage_bps": 1},
        minimum_events=30, minimum_market_days=5, maximum_family_tests=12,
    )


def discovery_records(count: int = 40) -> list[dict]:
    start = pd.Timestamp("2026-01-01T00:00:00Z")
    rows = []
    for number in range(count):
        at = start + pd.Timedelta(hours=4 * number)
        high = number % 2 == 0
        rows.append({
            "event_at": at, "outcome_at": at + pd.Timedelta(hours=1), "market": "BTC",
            "asset_class": "crypto", "net_return": .02 if high else -.01,
            "research_stage": "discovery", "volume_zscore": 3.0 if high else -1.0,
            "ema_slope_atr": .2 if high else -.2,
        })
    return rows


def install_artifact(monkeypatch, tmp_path):
    monkeypatch.setattr(journal, "DATA_DIR", tmp_path)
    monkeypatch.setattr(journal, "DB_PATH", tmp_path / "workflow.db")
    spec = specification()
    spec_id = save_frozen_specification(spec)
    artifact = save_discovery_artifact(spec_id, spec, discovery_records(), "2026-02-01T00:00:00Z")
    record_experiment(spec_id, "Historical validation", {"discovery_artifact": artifact}, "Weak evidence")
    return spec_id


def test_controlled_search_uses_discovery_only_and_records_every_attempt(monkeypatch, tmp_path):
    spec_id = install_artifact(monkeypatch, tmp_path)
    assert "volume_zscore" in available_search_features(spec_id)
    search_id, result = run_controlled_search(
        spec_id, "Check whether participation separates outcomes", ["volume_zscore"],
    )
    assert result["holdout_inspected"] is False
    assert result["comparisons_charged"] == 1
    assert result["independent_clusters"] == 40
    assert len(result["attempts"]) == 1
    ledger = feature_searches_frame(spec_id)
    assert int(ledger.iloc[0].id) == search_id
    assert ledger.iloc[0].status == "Candidate hypothesis"


def test_same_measurement_search_cannot_be_repeated_under_new_purpose(monkeypatch, tmp_path):
    spec_id = install_artifact(monkeypatch, tmp_path)
    run_controlled_search(spec_id, "First wording", ["volume_zscore"])
    with pytest.raises(ValueError, match="already been recorded"):
        run_controlled_search(spec_id, "Different wording", ["volume_zscore"])


def test_artifact_rejects_any_non_discovery_row(monkeypatch, tmp_path):
    monkeypatch.setattr(journal, "DATA_DIR", tmp_path)
    monkeypatch.setattr(journal, "DB_PATH", tmp_path / "workflow.db")
    spec = specification()
    spec_id = save_frozen_specification(spec)
    records = discovery_records()
    records[-1]["research_stage"] = "validation"
    with pytest.raises(ValueError, match="non-discovery"):
        save_discovery_artifact(spec_id, spec, records, "2026-02-01T00:00:00Z")


def test_two_measurements_charge_all_four_joint_quadrants(monkeypatch, tmp_path):
    spec_id = install_artifact(monkeypatch, tmp_path)
    _, result = run_controlled_search(
        spec_id, "Bounded two-measurement interaction", ["volume_zscore", "ema_slope_atr"],
    )
    assert result["comparisons_charged"] == 6
    assert len(result["attempts"]) == 6
