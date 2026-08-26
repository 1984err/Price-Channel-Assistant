from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

import journal


REPORT = Path(__file__).resolve().parent / "data" / "derivatives-evidence-test.json"


def run_evidence_test() -> dict:
    with journal._connect() as conn:
        rows = conn.execute(
            """SELECT e.evidence_json,r.result FROM lower_channel_evidence e
               JOIN lower_channel_results r ON r.candidate_id=e.candidate_id
               WHERE e.source='Coinalyze historical' AND r.status='Complete'"""
        ).fetchall()
    records = []
    for row in rows:
        evidence = json.loads(row["evidence_json"] or "{}")
        evidence["won"] = str(row["result"]).startswith("Moved at least")
        records.append(evidence)
    features = sorted({key for record in records for key, value in record.items()
                       if key.startswith("coinalyze_") and isinstance(value, (int, float))
                       and value is not None})
    findings = []
    for feature in features:
        usable = [(float(record[feature]), bool(record["won"])) for record in records if feature in record]
        if len(usable) < 10:
            continue
        threshold = float(np.median([value for value, _ in usable]))
        low = [won for value, won in usable if value <= threshold]
        high = [won for value, won in usable if value > threshold]
        if not low or not high:
            continue
        findings.append({"feature": feature, "cases": len(usable), "split_value": threshold,
                         "lower_success_pct": round(sum(low) / len(low) * 100, 1),
                         "upper_success_pct": round(sum(high) / len(high) * 100, 1),
                         "difference_points": round(abs(sum(low) / len(low) - sum(high) / len(high)) * 100, 1)})
    findings.sort(key=lambda item: item["difference_points"], reverse=True)
    report = {"created_at": datetime.now(timezone.utc).isoformat(), "completed_cases": len(records),
              "method": "Median split exploration; descriptive only until forward validated.",
              "findings": findings}
    REPORT.parent.mkdir(exist_ok=True)
    REPORT.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report
