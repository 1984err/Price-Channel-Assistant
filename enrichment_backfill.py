from __future__ import annotations

import json
from datetime import datetime, timezone, timedelta
from pathlib import Path

import pandas as pd

import journal
from coinalyze_data import boundary_context, configured
from focused_channels import init_focused_db, save_external_evidence
from evidence_retest import run_evidence_test


ROOT = Path(__file__).resolve().parent
STATUS = ROOT / ".enrichment-backfill-status.json"


def _status(state: str, completed: int = 0, total: int = 0, message: str = "") -> None:
    STATUS.write_text(json.dumps({"state": state, "completed": completed, "total": total,
                                  "message": message, "updated_at": datetime.now(timezone.utc).isoformat()}),
                      encoding="utf-8")


def run() -> None:
    init_focused_db()
    if not configured():
        raise RuntimeError("Save a Coinalyze API key before starting the evidence backfill.")
    with journal._connect() as conn:
        # Coinalyze retains roughly 1,500-2,000 intraday points. At 15 minutes,
        # a 20-day cutoff avoids spending the free allowance on expired windows.
        cutoff = (datetime.now(timezone.utc) - timedelta(days=20)).isoformat()
        rows = conn.execute(
            """SELECT c.id,c.ticker,c.contact_at FROM lower_channel_candidates c
               LEFT JOIN lower_channel_evidence e ON e.candidate_id=c.id AND e.source='Coinalyze historical'
               WHERE c.contact_at IS NOT NULL AND c.contact_at>=? AND e.candidate_id IS NULL
               ORDER BY c.contact_at DESC""", (cutoff,)
        ).fetchall()
    total, completed = len(rows), 0
    _status("running", 0, total, "Adding derivatives evidence to historical contacts.")
    for row in rows:
        contact = pd.to_datetime(row["contact_at"], utc=True).to_pydatetime()
        try:
            evidence = boundary_context(str(row["ticker"]), at=contact, use_cache=False)
            if evidence:
                save_external_evidence(int(row["id"]), "Coinalyze historical", row["contact_at"], evidence)
        except Exception:
            # Unsupported/delisted symbols and observations beyond intraday
            # retention are expected; continue so usable records are retained.
            pass
        completed += 1
        _status("running", completed, total, f"Processed {completed} of {total} contacts.")
    report = run_evidence_test()
    _status("complete", completed, total,
            f"Enrichment finished. Evidence test includes {report['completed_cases']} completed cases.")


if __name__ == "__main__":
    try:
        run()
    except Exception as exc:
        _status("failed", message=str(exc))
        raise
