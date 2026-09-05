import json

import journal
import study_registry
import matched_control_study
import vwap_zone_audit
import vwap_zone_study


def test_builtin_studies_are_registered(monkeypatch, tmp_path):
    monkeypatch.setattr(journal, "DATA_DIR", tmp_path)
    monkeypatch.setattr(journal, "DB_PATH", tmp_path / "registry.db")
    monkeypatch.setattr(vwap_zone_audit, "latest_report", lambda: {})
    monkeypatch.setattr(vwap_zone_study, "study_summary", lambda: {})
    monkeypatch.setattr(matched_control_study, "experiment_summary", lambda: {
        "completed_pairs": 0, "target_pairs": 100, "verdict": "Collecting", "difference": None,
    })
    studies = study_registry.studies_frame()
    assert set(studies.study_key) == {"vwap-return-zone", "channel-incremental-value"}
    assert studies.iloc[0].status == "Primary lead"


def test_thesis_review_is_saved_without_starting_a_study(monkeypatch, tmp_path):
    monkeypatch.setattr(journal, "DATA_DIR", tmp_path)
    monkeypatch.setattr(journal, "DB_PATH", tmp_path / "registry.db")
    review = {
        "decision": "NEEDS NEW DATA", "study_name": "Liquidation reversal",
        "falsifiable_thesis": "A liquidation spike precedes recovery.",
        "strongest_flaw": "Historical liquidation coverage is missing.",
        "required_data": ["liquidations"], "missing_data": ["historical liquidations"],
        "supported_engine": "unsupported", "frozen_test": "Do not run.",
        "evidence_needed": "Prospective liquidation records.",
    }
    proposal_id = study_registry.submit_thesis(
        "Liquidation spikes might identify reversals after a selloff.", "Crypto", "15m",
        reviewer=lambda payload: json.dumps(review),
    )
    proposals = study_registry.proposals_frame()
    assert proposal_id == int(proposals.iloc[0].id)
    assert proposals.iloc[0].decision == "NEEDS NEW DATA"
    assert proposals.iloc[0].supported_engine == "unsupported"
    with journal._connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM research_study_registry").fetchone()[0] == 2


def test_new_reusable_engine_is_accepted(monkeypatch, tmp_path):
    monkeypatch.setattr(journal, "DATA_DIR", tmp_path)
    monkeypatch.setattr(journal, "DB_PATH", tmp_path / "registry.db")
    review = {
        "decision": "READY FOR BACKFILL", "study_name": "Compressed range breakout",
        "falsifiable_thesis": "A compressed range break continues farther than its control.",
        "strongest_flaw": "Breakouts may merely select high volatility.",
        "required_data": ["candles", "volume"], "missing_data": [],
        "supported_engine": "compression_breakout",
        "recommended_measurements": [{"measurement": "volume z-score", "reason": "Tests participation", "control": "Breaks without excess volume"}],
        "frozen_test": "Freeze compression and outcome thresholds.", "evidence_needed": "Untouched market days",
    }
    study_registry.submit_thesis("Compressed ranges may create continuation after a breakout.", "BTC", "15m",
                                 reviewer=lambda payload: json.dumps(review))
    assert study_registry.proposals_frame().iloc[0].supported_engine == "compression_breakout"


def test_specialized_builtin_cannot_be_approved_as_a_new_workshop_engine(monkeypatch, tmp_path):
    monkeypatch.setattr(journal, "DATA_DIR", tmp_path)
    monkeypatch.setattr(journal, "DB_PATH", tmp_path / "registry.db")
    review = {
        "decision": "READY FOR BACKFILL", "study_name": "Duplicate VWAP study",
        "falsifiable_thesis": "A duplicate specialized evaluator should not enter the shared runner.",
        "strongest_flaw": "The selected engine is not reusable.", "required_data": [],
        "missing_data": [], "supported_engine": "frozen_vwap_zone", "frozen_test": "Do not run.",
        "evidence_needed": "A reusable module.", "study_specification": {},
    }
    study_registry.submit_thesis(
        "Create another version of the preserved specialized VWAP evaluator.", "BTC", "15m",
        reviewer=lambda payload: json.dumps(review),
    )
    assert study_registry.proposals_frame().iloc[0].supported_engine == "unsupported"


def test_ready_proposal_becomes_validated_draft_not_running_study(monkeypatch, tmp_path):
    monkeypatch.setattr(journal, "DATA_DIR", tmp_path)
    monkeypatch.setattr(journal, "DB_PATH", tmp_path / "registry.db")
    review = {
        "decision": "READY FOR BACKFILL", "study_name": "Band return",
        "falsifiable_thesis": "Lower Bollinger excursions revert more than matched ordinary periods.",
        "strongest_flaw": "Trend may explain the return.", "required_data": ["candles"], "missing_data": [],
        "supported_engine": "band_mean_reversion", "recommended_measurements": [],
        "frozen_test": "Fixed lower-band event.", "evidence_needed": "Untouched validation.",
        "study_specification": {
            "family_key": "band-return", "event": {"reference": "bollinger"}, "conditions": [],
            "outcome": {"horizon_bars": 16, "target_atr": 1, "stop_atr": 1},
            "control": {"same_session": True}, "costs": {"fee_bps": 3.5, "slippage_bps": 2},
            "discovery_fraction": .67, "minimum_events": 100, "minimum_market_days": 20,
            "maximum_family_tests": 8, "stopping_rules": {"evidence_to_advance": "Later net improvement"},
        },
    }
    proposal_id = study_registry.submit_thesis("Lower Bollinger excursions may revert after a completed close.",
                                                "BTC, ETH", "15m",
                                                reviewer=lambda payload: json.dumps(review))
    draft = study_registry.proposal_specification(proposal_id)
    assert draft.engine == "band_mean_reversion"
    assert draft.markets == ("BTC", "ETH")
    assert draft.minimum_events == 100
