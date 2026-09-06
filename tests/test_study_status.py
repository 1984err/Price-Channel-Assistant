import pandas as pd

import journal
import study_status
from quant_workflow import (StudySpecification, append_live_outcome, append_state,
                            record_experiment, record_live_signal, save_frozen_specification)


def specification() -> StudySpecification:
    return StudySpecification(
        study_key="board-test", name="Board test", family_key="board-test",
        thesis="A fixed completed event may outperform matched ordinary behavior after costs.",
        engine="band_mean_reversion", markets=("BTC",), timeframe="15m",
        event={"reference": "bollinger"}, conditions=(),
        outcome={"horizon_bars": 8, "target_atr": 1, "stop_atr": 1},
        control={"same_session": True}, costs={"fee_bps": 2, "slippage_bps": 1},
        minimum_events=30, minimum_market_days=5,
    )


def test_board_translates_historical_and_paper_results(monkeypatch, tmp_path):
    monkeypatch.setattr(journal, "DATA_DIR", tmp_path)
    monkeypatch.setattr(journal, "DB_PATH", tmp_path / "board.db")
    monkeypatch.setattr(study_status, "studies_frame", lambda: pd.DataFrame())
    spec_id = save_frozen_specification(specification())
    report = {
        "How dependable is it?": "Promising but unconfirmed",
        "What happened": "40 later events across 8 market days.",
        "Performance after costs": "+0.40% average after modeled costs",
        "Difference from ordinary behavior": "+0.20% versus ordinary periods",
        "Stability over time": "Beat ordinary behavior in 2 of 3 later periods.",
        "Decision": "Begin live validation", "Why": "The frozen relationship survived later history.",
    }
    record_experiment(spec_id, "Historical validation", {"plain_language_report": report},
                      "Promising but unconfirmed")
    append_state(spec_id, "Live validation", "Historical validation passed.")
    payload = {"market": "BTC", "timeframe": "15m", "direction": "long",
               "signal_at": "2026-01-01T00:00:00Z", "entry": 100, "stop": 99,
               "target": 102, "expires_at": "2026-01-01T02:00:00Z"}
    record_live_signal(spec_id, "automatic-one", "automatic", payload)
    append_live_outcome(spec_id, "automatic-one", "automatic", {"result": "Target", "net_return": .02, "exit_at":"2026-01-01T01:00:00Z"})
    record = study_status.research_board_records()[0]
    assert record["answer"] == "Promising but unconfirmed"
    assert record["performance"].startswith("+0.40%")
    assert "1 measured paper outcomes" in record["paper"]
    assert "100% positive" in record["paper"]
    assert record["alert"] == "Available but off"
