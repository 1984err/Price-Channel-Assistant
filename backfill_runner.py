from __future__ import annotations

import json
import os
import traceback
from datetime import datetime, timezone
from pathlib import Path

from backfill_research import run


ROOT = Path(__file__).resolve().parent
PID_FILE = ROOT / ".backfill.pid"
STATUS_FILE = ROOT / ".backfill-status.json"


def write_status(state: str, error: str | None = None) -> None:
    STATUS_FILE.write_text(json.dumps({"state": state, "updated_at": datetime.now(timezone.utc).isoformat(),
                                      "error": error}), encoding="utf-8")


if __name__ == "__main__":
    PID_FILE.write_text(str(os.getpid()), encoding="utf-8")
    write_status("running")
    try:
        run()
        write_status("complete")
    except Exception:
        write_status("failed", traceback.format_exc().splitlines()[-1])
    finally:
        PID_FILE.unlink(missing_ok=True)
