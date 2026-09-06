from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
from typing import Any

import journal
from quant_workflow import init_workflow_db


HORIZONS = {5: "return_5m_bps", 15: "return_15m_bps", 30: "return_30m_bps", 60: "return_60m_bps"}


def _iso(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _summarize_event(event: sqlite3.Row, rows: list[sqlite3.Row]) -> tuple[Any, ...]:
    opened = _iso(str(event["opened_at"]))
    observed = [(_iso(str(row["observed_at"])), float(row["price"]),
                 float(row["directional_return_bps"]), int(row["is_final"])) for row in rows]
    horizon_values: dict[int, float | None] = {minute: None for minute in HORIZONS}
    path: list[dict[str, Any]] = []
    for minute in HORIZONS:
        target = opened + timedelta(minutes=minute)
        match = next((item for item in observed if item[0] >= target), None)
        if match is not None:
            horizon_values[minute] = match[2]
            path.append({"minutes": minute, "observed_at": match[0].isoformat(),
                         "price": match[1], "directional_return_bps": match[2]})
    final = next((item[2] for item in reversed(observed) if item[3]), None)
    return (
        int(event["id"]), datetime.now(timezone.utc).isoformat(), len(observed),
        observed[0][0].isoformat(), observed[-1][0].isoformat(), observed[0][1], observed[-1][1],
        max(item[2] for item in observed), min(item[2] for item in observed), final,
        int(final is not None), horizon_values[5], horizon_values[15], horizon_values[30],
        horizon_values[60], json.dumps(path, separators=(",", ":")),
    )


def compact_prospective_flow(*, apply: bool = False) -> dict[str, int]:
    init_workflow_db()
    with journal._connect() as conn:
        events = conn.execute(
            """SELECT e.id,e.opened_at,COUNT(o.id) observation_count
               FROM prospective_flow_events e
               JOIN prospective_flow_observations o ON o.event_id=e.id
               GROUP BY e.id ORDER BY e.id"""
        ).fetchall()
        report = {
            "events_with_observations": len(events),
            "raw_observations": int(sum(int(row["observation_count"]) for row in events)),
            "summaries_written": 0,
            "observations_deleted": 0,
        }
        if not apply:
            return report
        conn.execute("BEGIN IMMEDIATE")
        try:
            for event in events:
                observations = conn.execute(
                    """SELECT observed_at,price,directional_return_bps,is_final
                       FROM prospective_flow_observations WHERE event_id=? ORDER BY observed_at""",
                    (int(event["id"]),),
                ).fetchall()
                summary = _summarize_event(event, observations)
                conn.execute(
                    """INSERT OR REPLACE INTO prospective_flow_event_summaries
                       (event_id,summarized_at,observation_count,first_observed_at,last_observed_at,
                        first_price,last_price,best_move_bps,worst_move_bps,final_return_bps,completed,
                        return_5m_bps,return_15m_bps,return_30m_bps,return_60m_bps,path_json)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    summary,
                )
            summary_count = int(conn.execute(
                "SELECT COUNT(*) FROM prospective_flow_event_summaries"
            ).fetchone()[0])
            missing = int(conn.execute(
                """SELECT COUNT(*) FROM prospective_flow_events e
                   WHERE EXISTS (SELECT 1 FROM prospective_flow_observations o WHERE o.event_id=e.id)
                     AND NOT EXISTS (SELECT 1 FROM prospective_flow_event_summaries s WHERE s.event_id=e.id)"""
            ).fetchone()[0])
            if missing or summary_count < len(events):
                raise RuntimeError(f"Summary verification failed: {missing} events are missing.")
            report["summaries_written"] = len(events)
            report["observations_deleted"] = int(conn.execute(
                "DELETE FROM prospective_flow_observations"
            ).rowcount)
            conn.commit()
        except Exception:
            conn.rollback()
            raise
    return report


def summarize_completed_event(event_id: int) -> bool:
    """Replace one completed event's temporary path rows with its permanent compact record."""
    init_workflow_db()
    with journal._connect() as conn:
        event = conn.execute(
            "SELECT id,opened_at FROM prospective_flow_events WHERE id=?", (int(event_id),)
        ).fetchone()
        observations = conn.execute(
            """SELECT observed_at,price,directional_return_bps,is_final
               FROM prospective_flow_observations WHERE event_id=? ORDER BY observed_at""",
            (int(event_id),),
        ).fetchall()
        if event is None or not observations or not any(int(row["is_final"]) for row in observations):
            return False
        summary = _summarize_event(event, observations)
        conn.execute(
            """INSERT OR REPLACE INTO prospective_flow_event_summaries
               (event_id,summarized_at,observation_count,first_observed_at,last_observed_at,
                first_price,last_price,best_move_bps,worst_move_bps,final_return_bps,completed,
                return_5m_bps,return_15m_bps,return_30m_bps,return_60m_bps,path_json)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            summary,
        )
        conn.execute("DELETE FROM prospective_flow_observations WHERE event_id=?", (int(event_id),))
    return True


def database_report() -> dict[str, Any]:
    init_workflow_db()
    db_path = Path(journal.DB_PATH)
    with journal._connect() as conn:
        quick_check = str(conn.execute("PRAGMA quick_check").fetchone()[0])
        counts = {name: int(conn.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0]) for name in (
            "prospective_flow_events", "prospective_flow_observations",
            "prospective_flow_event_summaries", "lower_channel_observations",
            "vwap_zone_observations", "passive_event_observations", "market_snapshots",
        )}
    return {"database_bytes": db_path.stat().st_size, "quick_check": quick_check, "rows": counts}


def main() -> None:
    parser = argparse.ArgumentParser(description="Compact redundant Market Research Hub research storage.")
    parser.add_argument("--apply", action="store_true", help="Write summaries and delete verified raw duplicates.")
    parser.add_argument("--vacuum", action="store_true", help="Reclaim unused SQLite pages after compaction.")
    args = parser.parse_args()
    print(json.dumps({"before": database_report(), "plan": compact_prospective_flow(apply=False)}, indent=2))
    if args.apply:
        result = compact_prospective_flow(apply=True)
        if args.vacuum:
            with journal._connect() as conn:
                conn.execute("VACUUM")
                conn.execute("ANALYZE")
        print(json.dumps({"compaction": result, "after": database_report()}, indent=2))


if __name__ == "__main__":
    main()
