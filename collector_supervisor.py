from __future__ import annotations

import subprocess
import sys
import time
import os
import msvcrt
from pathlib import Path


ROOT = Path(__file__).resolve().parent
PID_FILE = ROOT / ".collector-service.pid"
LOCK_FILE = ROOT / ".collector-service.lock"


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
    try:
        existing_pid = int(PID_FILE.read_text(encoding="utf-8").strip())
        if existing_pid != os.getpid():
            os.kill(existing_pid, 0)
            return
    except (OSError, ValueError):
        pass
    PID_FILE.write_text(str(os.getpid()), encoding="utf-8")
    try:
        while True:
            with (ROOT / "collector.log").open("a", encoding="utf-8") as output, \
                    (ROOT / "collector-error.log").open("a", encoding="utf-8") as error:
                child = subprocess.Popen(
                    [sys.executable, str(ROOT / "collector.py")], cwd=ROOT,
                    stdout=output, stderr=error,
                )
                child.wait()
            time.sleep(30)
    finally:
        PID_FILE.unlink(missing_ok=True)
        lock.seek(0)
        msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
        lock.close()


if __name__ == "__main__":
    run()
