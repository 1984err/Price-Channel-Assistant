from pathlib import Path
import json
from datetime import datetime,timedelta,timezone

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


def test_stale_flags_and_fresh_heartbeat_cannot_invent_a_running_process(monkeypatch,tmp_path):
    pid=tmp_path/'pid';pid.write_text('123')
    heartbeat=tmp_path/'heartbeat'
    monkeypatch.setattr(research_service,'PID_FILE',pid)
    monkeypatch.setattr(research_service,'HEARTBEAT_FILE',heartbeat)
    monkeypatch.setattr(research_service,'PAUSED_FILE',tmp_path/'paused')
    monkeypatch.setattr(research_service,'DATABASE_FILE',tmp_path/'missing.db')
    monkeypatch.setattr(research_service,'_pid_alive',lambda p:False)
    heartbeat.write_text(json.dumps({'last_scan':datetime.now(timezone.utc).isoformat(),'orderflow_connected':True}))
    state=research_service.service_status()
    assert not state['running'] and not state['orderflow_connected']
    monkeypatch.setattr(research_service,'_pid_alive',lambda p:True)
    heartbeat.write_text(json.dumps({'last_scan':(datetime.now(timezone.utc)-timedelta(days=1)).isoformat(),'orderflow_connected':True}))
    state=research_service.service_status()
    assert state['running'] and not state['healthy'] and not state['orderflow_connected']


def test_supervisor_watchdog_allows_startup_and_detects_stalls():
    from collector_supervisor import _stalled
    assert not _stalled(1000,1100,0)
    assert _stalled(1000,2300,0)
    assert not _stalled(1000,2300,2250)
