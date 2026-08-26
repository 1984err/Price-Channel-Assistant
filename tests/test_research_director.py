from pathlib import Path

import journal
import research_director


def test_manual_review_is_persisted_without_mutating_research(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(journal, "DATA_DIR", tmp_path)
    monkeypatch.setattr(journal, "DB_PATH", tmp_path / "director.db")
    monkeypatch.setattr(research_director, "service_status", lambda: {
        "running": True, "last_error": None, "last_scan": None, "markets": 0,
    })
    readiness = research_director.review_readiness()
    assert readiness["recommended"] is True
    review_id = research_director.run_manual_review(
        reviewer=lambda evidence: "## Finding\nBaseline memo based on recorded evidence."
    )
    reviews = research_director.reviews_frame()
    assert int(reviews.iloc[0].id) == review_id
    assert reviews.iloc[0].status == "Discuss"
    assert research_director.reviews_frame().iloc[0].status == "Discuss"
    evidence, _, _, _ = research_director.build_evidence()
    assert evidence["mission"]["statement"] == research_director.RESEARCH_MISSION
    assert evidence["mission"]["version"] == 3
    assert "independent quantitative research committee" in research_director.RESEARCH_MISSION
    assert "active_hypothesis_catalog" not in evidence
    assert "data_quality_and_missingness" in evidence
    assert evidence["prior_research_memos_oldest_to_newest"][0]["memo_id"] == review_id
    assert evidence["prior_research_memos_oldest_to_newest"][0]["status"] == "Discuss"
