from pathlib import Path

import journal
from research_hypotheses import hypothesis_progress


def test_hypothesis_catalog_exists_without_outcomes(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(journal, "DATA_DIR", tmp_path)
    monkeypatch.setattr(journal, "DB_PATH", tmp_path / "hypotheses.db")
    from focused_channels import init_focused_db

    init_focused_db()
    report = hypothesis_progress()
    assert report["status"] == "Collecting"
    assert report["definition"]["lead"] == "spread_bps <= 1.0"
    assert report["groups"] == []
