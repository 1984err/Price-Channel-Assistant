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
