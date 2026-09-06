import json

import pandas as pd
import pytest

import journal
from quant_workflow import (StudySpecification, append_live_outcome, append_state,
                            assess_data_readiness, benjamini_hochberg, live_validation_frame,
                            feature_searches_frame, finish_feature_search,
                            plain_language_report, record_experiment, record_live_signal,
                            register_feature_search, save_frozen_specification,
                            specifications_frame)


def specification(**changes):
    values = dict(
        study_key="band-test", name="Band test", family_key="band-reversion",
        thesis="Completed lower-band excursions may revert more often than matched ordinary periods.",
        engine="band_mean_reversion", markets=("BTC",), timeframe="15m",
        event={"reference": "bollinger", "required_fields": ["open", "high", "low", "close", "volume"]},
        conditions=(), outcome={"horizon_bars": 16, "target_atr": 1, "stop_atr": 1},
        control={"same_session": True, "same_volatility_group": True},
        costs={"fee_bps": 3.5, "slippage_bps": 2.0}, minimum_events=30, minimum_market_days=5,
        maximum_family_tests=2, stopping_rules={"evidence_to_advance": "Positive later results."},
    )
    values.update(changes)
    return StudySpecification(**values)


def test_frozen_specs_are_versioned_and_family_budget_is_enforced(monkeypatch, tmp_path):
    monkeypatch.setattr(journal, "DATA_DIR", tmp_path)
    monkeypatch.setattr(journal, "DB_PATH", tmp_path / "workflow.db")
    first = save_frozen_specification(specification())
    second = save_frozen_specification(specification(study_key="band-test-2", thesis="A distinct threshold version tests the same band reversion family."))
    assert list(specifications_frame().id) == [second, first]
    with pytest.raises(ValueError, match="testing budget"):
        save_frozen_specification(specification(study_key="band-test-3", thesis="A third family search must be refused by the frozen budget."))


def test_data_gate_distinguishes_prospective_orderflow():
    spec = specification(conditions=({"field": "orderflow", "operator": ">", "value": 0},))
    readiness = assess_data_readiness(spec, {
        "fields": ["open", "high", "low", "close", "volume", "orderflow"], "bars": 1000,
        "missing_percent": 0, "timestamps_aligned": True, "estimated_events": 50,
        "historical_orderflow": False,
    })
    assert readiness["ready"] is False
    assert readiness["mode"] == "Prospective only"


def test_live_manual_and_automatic_records_remain_separate(monkeypatch, tmp_path):
    monkeypatch.setattr(journal, "DATA_DIR", tmp_path)
    monkeypatch.setattr(journal, "DB_PATH", tmp_path / "workflow.db")
    spec_id = save_frozen_specification(specification())
    append_state(spec_id, "Live validation", "Historical requirements passed.")
    payload = {"market": "BTC", "timeframe": "15m", "direction": "long",
               "signal_at": "2026-01-01T00:00:00Z", "entry": 100, "stop": 99,
               "target": 102, "expires_at": "2026-01-01T04:00:00Z"}
    record_live_signal(spec_id, "automatic-1", "automatic", payload)
    record_live_signal(spec_id, "manual-1", "manual", payload)
    append_live_outcome(spec_id, "automatic-1", "automatic", {"result": "Stop", "net_return": -.01, "exit_at":"2026-01-01T01:00:00Z"})
    frame = live_validation_frame(spec_id)
    assert set(frame.source) == {"automatic", "manual"}
    assert len(frame) == 3


def test_statistical_adjustment_and_plain_report():
    adjusted = benjamini_hochberg([.01, .04, .20])
    assert adjusted[0] <= adjusted[1] <= adjusted[2]
    spec = specification()
    summary = {"validation": {"events": 40, "market_days": 8, "average_net_return": .01,
                               "adjusted_p_value": .04},
               "control": {"average_net_return": 0}}
    report = plain_language_report(summary, spec)
    assert report["How dependable is it?"] == "Promising but unconfirmed"
    assert "quant" not in " ".join(report.values()).lower()


def test_positive_live_mean_cannot_promote_without_forward_contract():
    from quant_workflow import study_verdict
    summary={'validation':{'events':1000,'market_days':100,'average_net_return':.1,'adjusted_p_value':.001},
             'control':{'average_net_return':0.},'prospective':{'events':10000,'average_net_return':.1}}
    verdict,_,reason=study_verdict(summary,specification())
    assert verdict=='Weak evidence' and 'averages alone' in reason
    summary.pop('prospective'); summary['exposure_blockers']=[{'origin':'Related exploration'}]
    assert 'already inspected' in study_verdict(summary,specification())[2]


def test_manual_outcome_requires_an_in_window_timestamp(monkeypatch,tmp_path):
    monkeypatch.setattr(journal,'DATA_DIR',tmp_path)
    monkeypatch.setattr(journal,'DB_PATH',tmp_path/'expiry.db')
    spec_id=save_frozen_specification(specification()); append_state(spec_id,'Live validation','Fixture')
    record_live_signal(spec_id,'manual-expiry','manual',{'market':'BTC','timeframe':'15m','direction':'long',
        'signal_at':'2026-01-01T00:00:00Z','expires_at':'2026-01-01T01:00:00Z','entry':100.,'stop':90.,'target':105.})
    for outcome in ({'result':'Target','net_return':.05},
                    {'result':'Target','net_return':.05,'exit_at':'2026-01-01T01:01:00Z'}):
        with pytest.raises(ValueError): append_live_outcome(spec_id,'manual-expiry','manual',outcome)
    append_live_outcome(spec_id,'manual-expiry','manual',{'result':'Unresolved','net_return':None})


def test_experiment_ledger_rejects_duplicate_run(monkeypatch, tmp_path):
    monkeypatch.setattr(journal, "DATA_DIR", tmp_path)
    monkeypatch.setattr(journal, "DB_PATH", tmp_path / "workflow.db")
    spec_id = save_frozen_specification(specification())
    record_experiment(spec_id, "Historical validation", {"events": 30}, "Weak evidence")
    with pytest.raises(Exception):
        record_experiment(spec_id, "Historical validation", {"events": 30}, "Weak evidence")


def test_new_engine_schema_rejects_vague_event_parameters():
    invalid = specification(
        engine="relative_strength",
        event={"benchmark": "", "relative_return_threshold": "maybe"},
    )
    errors = __import__("quant_workflow").validate_specification(invalid)
    assert any("benchmark" in error.lower() for error in errors)


def test_sequence_schema_requires_two_fixed_steps():
    invalid = specification(engine="condition_sequence", event={"within_bars": 0})
    errors = __import__("quant_workflow").validate_specification(invalid)
    assert any("sequence" in error.lower() for error in errors)


def test_feature_search_is_frozen_bounded_and_cannot_touch_holdout(monkeypatch, tmp_path):
    monkeypatch.setattr(journal, "DATA_DIR", tmp_path)
    monkeypatch.setattr(journal, "DB_PATH", tmp_path / "workflow.db")
    spec_id = save_frozen_specification(specification(maximum_family_tests=2))
    search_id = register_feature_search(spec_id, "Find one causal discriminator", ["volume_zscore"], 1)
    with pytest.raises(ValueError, match="holdout"):
        finish_feature_search(search_id, "Candidate hypothesis", {"score": .1}, touched_holdout=True)
    finish_feature_search(search_id, "Candidate hypothesis", {"score": .1})
    assert feature_searches_frame(spec_id).iloc[0].status == "Candidate hypothesis"
    with pytest.raises(ValueError, match="budget"):
        register_feature_search(spec_id, "An oversized second search", ["ema_slope_atr"], 2)


def test_data_gate_rejects_excessive_missingness():
    readiness = assess_data_readiness(specification(), {
        "fields": ["open", "high", "low", "close", "volume"], "bars": 1000,
        "missing_percent": 3.0, "timestamps_aligned": True, "estimated_events": 50,
        "historical_orderflow": False,
    })
    assert readiness["ready"] is False
    assert any("missing" in blocker.lower() for blocker in readiness["blockers"])
