from __future__ import annotations

import json
import os
import subprocess
import sqlite3
from datetime import datetime, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parent
PID_FILE = ROOT / ".collector-service.pid"
HEARTBEAT_FILE = ROOT / ".collector-heartbeat.json"
STUDY_VERSION_FILE = ROOT / ".collector-study-version"
PAUSED_FILE = ROOT / ".collector-paused"
SCAN_REQUEST_FILE = ROOT / ".collector-scan-now"
BACKFILL_PID_FILE = ROOT / ".backfill.pid"
BACKFILL_STATUS_FILE = ROOT / ".backfill-status.json"
ENRICHMENT_STATUS_FILE = ROOT / ".enrichment-backfill-status.json"
ENRICHMENT_RUNNER = ROOT / "enrichment_backfill.py"
SUPERVISOR = ROOT / "collector_supervisor.py"
DATABASE_FILE = ROOT / "data" / "channel_edge.db"
TASK_NAME = "Strategy Designer Collector"
LEGACY_TASK_NAME = "Price Channel Assistant Collector"
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def _startup_file() -> Path:
    appdata = Path(os.environ.get("APPDATA", ROOT))
    return appdata / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / "Strategy Designer Research.cmd"


def _legacy_startup_file() -> Path:
    appdata = Path(os.environ.get("APPDATA", ROOT))
    return appdata / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / "Price Channel Assistant Research.cmd"


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        # os.kill(pid, 0) is not a harmless POSIX probe on Windows.
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel.OpenProcess(0x1000, False, pid)
        if not handle:
            return False
        try:
            code = wintypes.DWORD()
            return bool(kernel.GetExitCodeProcess(handle, ctypes.byref(code)) and code.value == 259)
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        # Windows can deny process inspection even though the process is alive.
        return True
    except (OSError, ProcessLookupError, ValueError):
        return False


def service_status() -> dict:
    pid = None
    try:
        pid = int(PID_FILE.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        pass
    heartbeat = {}
    try:
        heartbeat = json.loads(HEARTBEAT_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        pass
    heartbeat_fresh = False
    try:
        scanned = datetime.fromisoformat(str(heartbeat.get("last_scan")))
        if scanned.tzinfo is None:
            scanned = scanned.replace(tzinfo=timezone.utc)
        heartbeat_fresh = 0 <= (datetime.now(timezone.utc) - scanned).total_seconds() < 15 * 60
    except (TypeError, ValueError):
        pass
    running = bool(pid and _pid_alive(pid))
    paused = PAUSED_FILE.exists()
    connections = {}
    if DATABASE_FILE.exists():
        try:
            with sqlite3.connect(DATABASE_FILE.as_uri() + "?mode=ro", uri=True) as conn:
                for source, last, interval in conn.execute("SELECT source,last_heartbeat_at,expected_interval_seconds FROM source_collection_state"):
                    age = (datetime.now(timezone.utc) - datetime.fromisoformat(last)).total_seconds()
                    connections[source] = 0 <= age <= float(interval) * 2.5
        except (sqlite3.Error, ValueError, TypeError):
            pass
    study_version = heartbeat.get("study_version")
    if not study_version:
        try:
            study_version = STUDY_VERSION_FILE.read_text(encoding="utf-8").strip()
        except OSError:
            pass
    return {
        "running": running,
        "healthy": bool(running and heartbeat_fresh and not paused and not heartbeat.get("last_error")),
        "heartbeat_fresh": heartbeat_fresh,
        "pid": pid if running else None,
        "paused": paused,
        "last_scan": heartbeat.get("last_scan"),
        "markets": heartbeat.get("markets"),
        "last_error": heartbeat.get("last_error"),
        "study_version": study_version,
        "orderflow_connected": bool(running and heartbeat_fresh and not paused and heartbeat.get("orderflow_connected") and connections.get("hyperliquid_ws")),
        "orderflow_error": heartbeat.get("orderflow_error"),
        "binance_spot_connected": bool(running and heartbeat_fresh and not paused and heartbeat.get("binance_spot_connected") and connections.get("binance_spot_ws")),
        "binance_futures_connected": bool(running and heartbeat_fresh and not paused and heartbeat.get("binance_futures_connected") and connections.get("binance_futures_ws")),
        "binance_spot_error": heartbeat.get("binance_spot_error"),
        "binance_futures_error": heartbeat.get("binance_futures_error"),
        "binance_aligned_markets": heartbeat.get("binance_aligned_markets"),
        "database_bytes": DATABASE_FILE.stat().st_size if DATABASE_FILE.exists() else 0,
    }


def start_service() -> tuple[bool, str]:
    current = service_status()
    if current["running"]:
        PAUSED_FILE.unlink(missing_ok=True)
        return True, "Research is already running."
    PID_FILE.unlink(missing_ok=True)
    PAUSED_FILE.unlink(missing_ok=True)
    python = ROOT / ".venv" / "Scripts" / "python.exe"
    if not python.exists():
        return False, "Project environment is missing. Run setup.cmd first."
    try:
        subprocess.Popen(
            [str(python), str(SUPERVISOR)],
            cwd=ROOT, creationflags=CREATE_NO_WINDOW,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        return True, "Research collection started."
    except OSError as exc:
        return False, f"Could not start research: {exc}"


def stop_service() -> tuple[bool, str]:
    PAUSED_FILE.write_text(datetime.now(timezone.utc).isoformat(), encoding="utf-8")
    status = service_status()
    if not status["running"]:
        PID_FILE.unlink(missing_ok=True)
        return True, "Research is stopped."
    result = subprocess.run(
        ["taskkill.exe", "/PID", str(status["pid"]), "/T", "/F"],
        capture_output=True, text=True, creationflags=CREATE_NO_WINDOW,
    )
    PID_FILE.unlink(missing_ok=True)
    return result.returncode == 0, "Research collection stopped." if result.returncode == 0 else result.stderr.strip()


def autostart_enabled() -> bool:
    if _startup_file().exists() or _legacy_startup_file().exists():
        return True
    result = subprocess.run(
        ["schtasks.exe", "/Query", "/TN", TASK_NAME], capture_output=True, text=True,
        creationflags=CREATE_NO_WINDOW,
    )
    if result.returncode == 0:
        return True
    legacy = subprocess.run(
        ["schtasks.exe", "/Query", "/TN", LEGACY_TASK_NAME], capture_output=True, text=True,
        creationflags=CREATE_NO_WINDOW,
    )
    return legacy.returncode == 0


def set_autostart(enabled: bool) -> tuple[bool, str]:
    if enabled:
        startup = _startup_file()
        try:
            startup.parent.mkdir(parents=True, exist_ok=True)
            _legacy_startup_file().unlink(missing_ok=True)
            subprocess.run(["schtasks.exe", "/Delete", "/F", "/TN", LEGACY_TASK_NAME],
                           capture_output=True, creationflags=CREATE_NO_WINDOW)
            startup.write_text(
                '@echo off\r\n'
                f'start "" /min powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden '
                f'-File "{ROOT / "collector_service.ps1"}"\r\n',
                encoding="utf-8",
            )
            return True, "Research will start automatically when you sign in."
        except OSError as exc:
            return False, f"Could not enable automatic startup: {exc}"
    else:
        try:
            _startup_file().unlink(missing_ok=True)
            _legacy_startup_file().unlink(missing_ok=True)
            subprocess.run(["schtasks.exe", "/Delete", "/F", "/TN", TASK_NAME],
                           capture_output=True, creationflags=CREATE_NO_WINDOW)
            subprocess.run(["schtasks.exe", "/Delete", "/F", "/TN", LEGACY_TASK_NAME],
                           capture_output=True, creationflags=CREATE_NO_WINDOW)
            return True, "Automatic startup disabled."
        except OSError as exc:
            return False, f"Could not disable automatic startup: {exc}"


def ensure_running() -> dict:
    status = service_status()
    if not status["running"] and not status["paused"]:
        start_service()
        status = service_status()
    return status


def request_scan() -> tuple[bool, str]:
    status = service_status()
    if not status["running"]:
        ok, message = start_service()
        if not ok:
            return False, message
    SCAN_REQUEST_FILE.write_text(datetime.now(timezone.utc).isoformat(), encoding="utf-8")
    return True, "Immediate scan requested. Status updates after the full market scan finishes."


def backfill_status() -> dict:
    payload = {}
    try:
        payload = json.loads(BACKFILL_STATUS_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        pass
    pid = None
    try:
        pid = int(BACKFILL_PID_FILE.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        pass
    payload["running"] = bool(pid and _pid_alive(pid))
    return payload


def start_backfill() -> tuple[bool, str]:
    if backfill_status().get("running"):
        return True, "Historical backfill is already running."
    python = ROOT / ".venv" / "Scripts" / "python.exe"
    runner = ROOT / "backfill_runner.py"
    try:
        subprocess.Popen([str(python), str(runner)], cwd=ROOT, creationflags=CREATE_NO_WINDOW,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True, "Historical backfill started. It continues in the background."
    except OSError as exc:
        return False, f"Could not start backfill: {exc}"


def enrichment_status() -> dict:
    try:
        return json.loads(ENRICHMENT_STATUS_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"state": "not started", "completed": 0, "total": 0}


def start_enrichment_backfill() -> tuple[bool, str]:
    status = enrichment_status()
    if status.get("state") == "running":
        return True, "Derivatives backfill is already running."
    python = ROOT / ".venv" / "Scripts" / "python.exe"
    if not python.exists():
        return False, "Project environment is missing. Run setup.cmd first."
    try:
        subprocess.Popen([str(python), str(ENRICHMENT_RUNNER)], cwd=ROOT,
                         creationflags=CREATE_NO_WINDOW, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)
        return True, "Derivatives backfill and evidence test started."
    except OSError as exc:
        return False, f"Could not start derivatives backfill: {exc}"
