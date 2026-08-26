from __future__ import annotations

from datetime import datetime, timezone
import json

import pandas as pd

import journal
from focused_channels import STUDY_VERSION


TIGHT_SPREAD_KEY = "crypto-15m-lower-tight-spread-v1"
TIGHT_SPREAD_CUTOFF_BPS = 1.0


def init_hypothesis_db() -> None:
    journal.init_db()
    now = datetime.now(timezone.utc).isoformat()
    with journal._connect() as conn:
        conn.execute(
            """INSERT OR IGNORE INTO research_hypotheses
               (fingerprint,name,created_at,definition_json,discovery_end,discovery_json,forward_json,status,last_updated)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (
                TIGHT_SPREAD_KEY, "Tight-spread lower-boundary reaction", now,
                json.dumps({
                    "asset_class": "crypto", "timeframe": "15m", "boundary": "Lower",
                    "lead": f"spread_bps <= {TIGHT_SPREAD_CUTOFF_BPS}",
                    "comparison": f"spread_bps > {TIGHT_SPREAD_CUTOFF_BPS}",
                    "interpretation": "Research tag only; it does not suppress alerts.",
                }),
                now,
                json.dumps({"rationale":
                    "Recent focused outcomes and one historical live window showed stronger inward reactions in tight-spread markets. "
                    "The full historical live backlog did not confirm a general effect, so regime and market-type dependence must be tested."}),
                "{}", "collecting", now,
            ),
        )


def hypothesis_progress() -> dict:
    init_hypothesis_db()
    with journal._connect() as conn:
        hypothesis = dict(conn.execute(
            "SELECT * FROM research_hypotheses WHERE fingerprint=?", (TIGHT_SPREAD_KEY,)
        ).fetchone())
        frame = pd.read_sql_query(
            """SELECT c.id,c.ticker,c.contact_at,r.status,r.result,o.context_json
               FROM lower_channel_candidates c
               JOIN lower_channel_results r ON r.candidate_id=c.id
               JOIN lower_channel_observations o ON o.candidate_id=c.id
                    AND o.captured_at=(SELECT MIN(x.captured_at) FROM lower_channel_observations x
                        WHERE x.candidate_id=c.id AND x.captured_at>=c.contact_at)
               WHERE c.study_version=? AND r.status='Complete'""",
            conn, params=(STUDY_VERSION,),
        )
    if frame.empty:
        frame = pd.DataFrame(columns=["ticker", "contact_at", "result", "spread_bps"])
    else:
        contexts = frame.context_json.map(lambda value: json.loads(value or "{}"))
        frame["spread_bps"] = contexts.map(lambda value: value.get("spread_bps"))
        frame = frame[pd.to_numeric(frame.spread_bps, errors="coerce").notna()].copy()
        frame["spread_bps"] = pd.to_numeric(frame.spread_bps, errors="coerce")
    frame["win"] = frame.result.eq("Moved at least 1 ATR inside")
    frame["group"] = frame.spread_bps.le(TIGHT_SPREAD_CUTOFF_BPS).map(
        {True: "Tight spread lead", False: "Wide spread comparison"}
    )
    groups = []
    for label, sample in frame.groupby("group"):
        groups.append({
            "group": label, "completed": len(sample), "wins": int(sample.win.sum()),
            "losses": int((~sample.win).sum()), "win_rate": float(sample.win.mean()),
            "unique_markets": int(sample.ticker.nunique()),
            "contact_days": int(pd.to_datetime(sample.contact_at, utc=True).dt.date.nunique()),
        })
    return {
        "hypothesis_key": hypothesis["fingerprint"], "name": hypothesis["name"],
        "status": str(hypothesis["status"]).title(), "definition": json.loads(hypothesis["definition_json"]),
        "rationale": json.loads(hypothesis["discovery_json"] or "{}").get("rationale"), "groups": groups,
        "warning": "Discovery evidence only until the relationship repeats across later market days and regimes.",
    }
