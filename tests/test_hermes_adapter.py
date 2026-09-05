from types import SimpleNamespace

import pytest

import hermes_adapter


def test_local_review_handles_missing_process_output(monkeypatch):
    monkeypatch.setattr(
        hermes_adapter.subprocess,
        "run",
        lambda *args, **kwargs: SimpleNamespace(returncode=0, stdout=None, stderr=None),
    )
    with pytest.raises(RuntimeError, match="returned no research memo"):
        hermes_adapter._review_local("test prompt")


def test_local_review_handles_missing_error_stream(monkeypatch):
    monkeypatch.setattr(
        hermes_adapter.subprocess,
        "run",
        lambda *args, **kwargs: SimpleNamespace(returncode=1, stdout=None, stderr=None),
    )
    with pytest.raises(RuntimeError, match="unknown local error"):
        hermes_adapter._review_local("test prompt")


def test_local_review_uses_quiet_stdin_integration(monkeypatch):
    captured = {}

    def fake_run(command, **kwargs):
        captured["command"] = command
        captured["input"] = kwargs.get("input")
        return SimpleNamespace(returncode=0, stdout="Research memo", stderr="session_id: test")

    monkeypatch.setattr(hermes_adapter.subprocess, "run", fake_run)
    assert hermes_adapter._review_local("large structured prompt") == "Research memo"
    assert captured["command"][2:6] == ["chat", "-Q", "--query-file", "-"]
    assert captured["input"] == "large structured prompt"


def test_local_review_recovers_saved_memo_from_reported_session(monkeypatch):
    monkeypatch.setattr(
        hermes_adapter.subprocess,
        "run",
        lambda *args, **kwargs: SimpleNamespace(
            returncode=0, stdout="", stderr="session_id: 20260826_125907_6a900a"
        ),
    )
    monkeypatch.setattr(hermes_adapter, "_saved_session_memo", lambda session_id: f"memo from {session_id}")
    assert hermes_adapter._review_local("prompt") == "memo from 20260826_125907_6a900a"


def test_thesis_critique_prefers_no_measurement_to_weak_context(monkeypatch):
    captured = {}
    monkeypatch.setattr(hermes_adapter, "local_available", lambda: True)
    monkeypatch.setattr(hermes_adapter, "_review_local", lambda prompt: captured.setdefault("prompt", prompt) or "{}")
    hermes_adapter.critique_strategy_thesis({"available_data": {"Candles": "available"}})
    assert "Generic context" in captured["prompt"]
    assert "empty recommended_measurements array" in captured["prompt"]
    assert "falsification threshold" in captured["prompt"]


def test_research_review_treats_search_ledger_as_study_specific_memory(monkeypatch):
    captured = {}
    monkeypatch.setattr(hermes_adapter, "local_available", lambda: True)
    monkeypatch.setattr(hermes_adapter, "_review_local", lambda prompt: captured.setdefault("prompt", prompt) or "memo")
    hermes_adapter.review_research_director({"study_scope": "one-study", "controlled_discovery_searches": []})
    assert "controlled-discovery ledger is permanent" in captured["prompt"]
    assert "Never use one study's memo" in captured["prompt"]
