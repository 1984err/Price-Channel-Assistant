from pathlib import Path

import pytest

import journal
import research_director
from quant_workflow import (StudySpecification, append_state, finish_feature_search, register_feature_search,
                            save_frozen_specification)


def test_manual_review_is_persisted_without_mutating_research(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(journal, "DATA_DIR", tmp_path)
    monkeypatch.setattr(journal, "DB_PATH", tmp_path / "director.db")
    monkeypatch.setattr(research_director, "service_status", lambda: {
        "running": True, "last_error": None, "last_scan": None, "markets": 0,
    })
    readiness = research_director.review_readiness()
    assert readiness["recommended"] is False
    review_id = research_director.run_manual_review(
        reviewer=lambda evidence: "## Finding\nBaseline memo based on recorded evidence."
    )
    reviews = research_director.reviews_frame()
    assert int(reviews.iloc[0].id) == review_id
    assert reviews.iloc[0].status == "Discuss"
    assert research_director.reviews_frame().iloc[0].status == "Discuss"
    evidence, _, _, _ = research_director.build_evidence()
    assert evidence["mission"]["statement"] == research_director.RESEARCH_MISSION
    assert evidence["mission"]["version"] == 6
    assert "independent quantitative research committee" in research_director.RESEARCH_MISSION
    assert "active_hypothesis_catalog" not in evidence
    assert "data_quality_and_missingness" in evidence
    assert evidence["prior_research_memos_oldest_to_newest"][0]["memo_id"] == review_id
    assert evidence["prior_research_memos_oldest_to_newest"][0]["status"] == "Discuss"


def test_study_reviews_keep_separate_memory(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(journal, "DATA_DIR", tmp_path)
    monkeypatch.setattr(journal, "DB_PATH", tmp_path / "scoped-director.db")
    # This memory-isolation fixture represents active studies before retirement.
    from study_registry import init_db
    init_db()
    with journal._connect() as conn:
        conn.execute("UPDATE research_study_registry SET status='Validating'")
    monkeypatch.setattr(research_director, "service_status", lambda: {
        "running": True, "last_error": None, "last_scan": None, "markets": 0,
    })
    vwap_id = research_director.run_manual_review(
        reviewer=lambda evidence: f"review for {evidence['study_scope']}",
        study_key="vwap-return-zone",
    )
    channel_id = research_director.run_manual_review(
        reviewer=lambda evidence: f"review for {evidence['study_scope']}",
        study_key="channel-incremental-value",
    )
    vwap_reviews = research_director.reviews_frame(study_key="vwap-return-zone")
    channel_reviews = research_director.reviews_frame(study_key="channel-incremental-value")
    assert vwap_reviews.id.tolist() == [vwap_id]
    assert channel_reviews.id.tolist() == [channel_id]
    evidence, _, _, _ = research_director.build_evidence("vwap-return-zone")
    assert evidence["study_scope"] == "vwap-return-zone"
    assert "matched_control_experiment" not in evidence
    assert evidence["prior_research_memos_oldest_to_newest"][0]["memo_id"] == vwap_id


def test_study_review_receives_only_its_own_controlled_searches(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(journal, "DATA_DIR", tmp_path)
    monkeypatch.setattr(journal, "DB_PATH", tmp_path / "scoped-searches.db")
    monkeypatch.setattr(research_director, "service_status", lambda: {
        "running": True, "last_error": None, "last_scan": None, "markets": 0,
    })
    ids = []
    for key, feature in (("study-one", "volume_zscore"), ("study-two", "ema_slope_atr")):
        spec = StudySpecification(
            study_key=key, name=key, family_key=key,
            thesis="A fixed event may outperform matched ordinary behavior after modeled costs.",
            engine="band_mean_reversion", markets=("BTC",), timeframe="15m",
            event={"reference": "bollinger"}, conditions=(),
            outcome={"horizon_bars": 8, "target_atr": 1, "stop_atr": 1},
            control={"same_session": True}, costs={"fee_bps": 2, "slippage_bps": 1},
            minimum_events=30, minimum_market_days=5, maximum_family_tests=4,
        )
        spec_id = save_frozen_specification(spec)
        search_id = register_feature_search(spec_id, "Scoped search", [feature], 1)
        finish_feature_search(search_id, "Rejected", {"features": [feature]})
        ids.append(spec_id)
    evidence, _, _, _ = research_director.build_evidence("study-one")
    versions = evidence["frozen_user_study_evidence"]["versions_newest_first"]
    assert len(versions) == 1
    searches = versions[0]["controlled_discovery_searches"]
    assert searches[0]["features"] == ["volume_zscore"]


def test_stopped_study_is_visible_but_not_reviewable(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(journal, "DATA_DIR", tmp_path)
    monkeypatch.setattr(journal, "DB_PATH", tmp_path / "stopped-director.db")
    monkeypatch.setattr(research_director, "service_status", lambda: {
        "running": True, "last_error": None, "last_scan": None, "markets": 0,
    })
    spec = StudySpecification(
        study_key="stopped-study", name="Stopped study", family_key="stopped-study",
        thesis="A fixed event may outperform ordinary behavior.",
        engine="band_mean_reversion", markets=("BTC",), timeframe="15m",
        event={"reference": "bollinger"}, conditions=(),
        outcome={"horizon_bars": 8, "target_atr": 1, "stop_atr": 1},
        control={"same_session": True}, costs={"fee_bps": 2, "slippage_bps": 1},
        minimum_events=30, minimum_market_days=5, maximum_family_tests=4,
    )
    spec_id = save_frozen_specification(spec)
    append_state(spec_id, "Stopped", "The frozen test failed its stopping rule.")

    readiness = research_director.review_readiness("stopped-study")
    assert not readiness["recommended"]
    assert not readiness["review_available"]
    assert readiness["study_state"] == "Stopped"
    with pytest.raises(ValueError, match="stopped"):
        research_director.run_manual_review(lambda evidence: "unused", "stopped-study")
