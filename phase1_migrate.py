from __future__ import annotations

import argparse
import json
from typing import Any

import journal
from canonical_store import init_store, make_migration_row, storage_status, write_snapshots


def _context(value: str | None) -> dict[str, Any]:
    try:
        parsed = json.loads(value or "{}")
        return parsed if isinstance(parsed, dict) else {}
    except (json.JSONDecodeError, TypeError):
        return {}


def _migrate_query(query: str, update: str, key_columns: tuple[str, ...], *,
                   clear_column: str | None, batch_size: int = 1000) -> dict[str, int]:
    migrated = deduplicated = 0
    last_key: tuple[Any, ...] | None = None
    while True:
        with journal._connect() as conn:
            rows = conn.execute(query, (batch_size,)).fetchall()
        if not rows:
            break
        prepared: dict[str, dict[str, Any]] = {}
        assignments: list[tuple[Any, ...]] = []
        for row in rows:
            features = _context(row["features_json"])
            snapshot = make_migration_row("hyperliquid", str(row["ticker"]), str(row["captured_at"]), features)
            identifier = str(snapshot["snapshot_id"])
            if identifier in prepared:
                existing = _context(prepared[identifier]["features_json"])
                existing.update(features)
                prepared[identifier] = make_migration_row(
                    "hyperliquid", str(row["ticker"]), str(row["captured_at"]), existing
                )
                deduplicated += 1
            else:
                prepared[identifier] = snapshot
            assignments.append((identifier, *(row[column] for column in key_columns)))
            last_key = tuple(row[column] for column in key_columns)
        write_snapshots(prepared.values())
        with journal._connect() as conn:
            conn.executemany(update, assignments)
        migrated += len(assignments)
        if len(rows) < batch_size:
            break
    return {"observations_migrated": migrated, "snapshots_deduplicated_in_batch": deduplicated}


def migrate_existing_observations(batch_size: int = 1000) -> dict[str, Any]:
    init_store()
    lower = _migrate_query(
        """SELECT o.candidate_id,o.captured_minute,o.captured_at,c.ticker,o.context_json features_json
           FROM lower_channel_observations o
           JOIN lower_channel_candidates c ON c.id=o.candidate_id
           WHERE o.snapshot_id IS NULL ORDER BY o.candidate_id,o.captured_minute LIMIT ?""",
        """UPDATE lower_channel_observations SET snapshot_id=?,context_json='{}'
           WHERE candidate_id=? AND captured_minute=?""",
        ("candidate_id", "captured_minute"), clear_column="context_json", batch_size=batch_size,
    )
    vwap = _migrate_query(
        """SELECT o.event_id,o.captured_minute,o.captured_at,e.ticker,o.context_json features_json
           FROM vwap_zone_observations o JOIN vwap_zone_events e ON e.id=o.event_id
           WHERE o.snapshot_id IS NULL ORDER BY o.event_id,o.captured_minute LIMIT ?""",
        """UPDATE vwap_zone_observations SET snapshot_id=?,context_json='{}'
           WHERE event_id=? AND captured_minute=?""",
        ("event_id", "captured_minute"), clear_column="context_json", batch_size=batch_size,
    )
    snapshots = _migrate_query(
        """SELECT ticker,captured_minute,captured_at,extras_json features_json
           FROM market_snapshots WHERE snapshot_id IS NULL ORDER BY ticker,captured_minute LIMIT ?""",
        "UPDATE market_snapshots SET snapshot_id=? WHERE ticker=? AND captured_minute=?",
        ("ticker", "captured_minute"), clear_column=None, batch_size=batch_size,
    )
    with journal._connect() as conn:
        remaining = {
            "lower": int(conn.execute("SELECT COUNT(*) FROM lower_channel_observations WHERE snapshot_id IS NULL").fetchone()[0]),
            "vwap": int(conn.execute("SELECT COUNT(*) FROM vwap_zone_observations WHERE snapshot_id IS NULL").fetchone()[0]),
            "legacy_snapshots": int(conn.execute("SELECT COUNT(*) FROM market_snapshots WHERE snapshot_id IS NULL").fetchone()[0]),
        }
    if any(remaining.values()):
        raise RuntimeError(f"Phase 1 migration did not cover every selected observation: {remaining}")
    return {"lower_channels": lower, "vwap_zones": vwap, "legacy_market_snapshots": snapshots,
            "remaining": remaining, "storage": storage_status()}


def main() -> None:
    parser = argparse.ArgumentParser(description="Migrate useful observations into the canonical Parquet store.")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--batch-size", type=int, default=1000)
    args = parser.parse_args()
    init_store()
    if not args.apply:
        with journal._connect() as conn:
            preview = {
                "lower": conn.execute("SELECT COUNT(*) FROM lower_channel_observations WHERE snapshot_id IS NULL").fetchone()[0],
                "vwap": conn.execute("SELECT COUNT(*) FROM vwap_zone_observations WHERE snapshot_id IS NULL").fetchone()[0],
                "legacy_snapshots": conn.execute("SELECT COUNT(*) FROM market_snapshots WHERE snapshot_id IS NULL").fetchone()[0],
            }
        print(json.dumps({"dry_run": preview, "storage": storage_status()}, indent=2, default=str))
        return
    print(json.dumps(migrate_existing_observations(args.batch_size), indent=2, default=str))


if __name__ == "__main__":
    main()
