from pathlib import Path

import research_service


def test_status_handles_missing_files(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(research_service, "PID_FILE", tmp_path / "missing.pid")
    monkeypatch.setattr(research_service, "HEARTBEAT_FILE", tmp_path / "missing.json")
    monkeypatch.setattr(research_service, "PAUSED_FILE", tmp_path / "missing.paused")
    status = research_service.service_status()
    assert status["running"] is False
    assert status["last_scan"] is None


def test_ensure_respects_manual_pause(monkeypatch, tmp_path: Path):
    paused = tmp_path / "paused"
    paused.write_text("paused")
    monkeypatch.setattr(research_service, "PID_FILE", tmp_path / "missing.pid")
    monkeypatch.setattr(research_service, "HEARTBEAT_FILE", tmp_path / "missing.json")
    monkeypatch.setattr(research_service, "PAUSED_FILE", paused)
    called = []
    monkeypatch.setattr(research_service, "start_service", lambda: called.append(True))
    research_service.ensure_running()
    assert called == []


def test_scan_request_creates_trigger(monkeypatch, tmp_path: Path):
    trigger = tmp_path / "scan"
    monkeypatch.setattr(research_service, "SCAN_REQUEST_FILE", trigger)
    monkeypatch.setattr(research_service, "service_status", lambda: {"running": True})
    ok, _ = research_service.request_scan()
    assert ok and trigger.exists()
