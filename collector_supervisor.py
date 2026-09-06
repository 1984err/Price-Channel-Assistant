from __future__ import annotations

import subprocess
import sys
import time
import os
import msvcrt
import json
from datetime import datetime, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parent
PID_FILE = ROOT / ".collector-service.pid"
LOCK_FILE = ROOT / ".collector-service.lock"
MAX_LOG_BYTES = 5 * 1024 * 1024
KEPT_LOG_BYTES = 2 * 1024 * 1024
STATE_FILE = ROOT / ".collector-supervisor.json"


def _state(state: str, child_pid: int | None = None, reason: str | None = None) -> None:
    temporary = STATE_FILE.with_suffix(".tmp")
    temporary.write_text(json.dumps({"updated_at": datetime.now(timezone.utc).isoformat(),
                                    "state": state, "child_pid": child_pid, "reason": reason}), encoding="utf-8")
    temporary.replace(STATE_FILE)


def _stalled(started: float, now: float, last_progress: float, timeout: float = 1200) -> bool:
    return now - max(started, last_progress) > timeout


def _rotate_log(path: Path) -> None:
    """Keep recent diagnostics without allowing unattended logs to grow forever."""
    try:
        if path.stat().st_size <= MAX_LOG_BYTES:
            return
        with path.open("rb") as source:
            source.seek(-KEPT_LOG_BYTES, os.SEEK_END)
            recent = source.read()
        newline = recent.find(b"\n")
        path.write_bytes(recent[newline + 1:] if newline >= 0 else recent)
    except OSError:
        pass


def run() -> None:
    lock = LOCK_FILE.open("a+b")
    lock.seek(0)
    if lock.tell() == 0 and lock.read(1) == b"":
        lock.write(b"0")
        lock.flush()
    lock.seek(0)
    try:
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        lock.close()
        return
    # The acquired OS lock owns the service; an old PID file is not evidence of
    # another supervisor and must never be probed with os.kill on Windows.
    PID_FILE.write_text(str(os.getpid()), encoding="utf-8")
    try:
        while True:
            _rotate_log(ROOT / "collector.log")
            _rotate_log(ROOT / "collector-error.log")
            with (ROOT / "collector.log").open("a", encoding="utf-8") as output, \
                    (ROOT / "collector-error.log").open("a", encoding="utf-8") as error:
                child = subprocess.Popen(
                    [sys.executable, str(ROOT / "collector.py")], cwd=ROOT,
                    stdout=output, stderr=error,
                )
                started = time.time()
                _state("Running", child.pid)
                while child.poll() is None:
                    heartbeat = ROOT / ".collector-heartbeat.json"
                    progress = heartbeat.stat().st_mtime if heartbeat.exists() else started
                    if _stalled(started, time.time(), progress):
                        _state("Restarting", child.pid, "No completed market scan for 20 minutes")
                        # Windows venv launchers may own another Python process.
                        # Stop the entire owned child tree, not only its launcher.
                        subprocess.run(["taskkill.exe", "/PID", str(child.pid), "/T", "/F"],
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                       creationflags=subprocess.CREATE_NO_WINDOW)
                        child.wait(timeout=30)
                        break
                    time.sleep(5)
                _state("Retrying", reason=f"Collector exited with code {child.returncode}")
            time.sleep(30)
    finally:
        _state("Stopped")
        PID_FILE.unlink(missing_ok=True)
        lock.seek(0)
        msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
        lock.close()


if __name__ == "__main__":
    run()
