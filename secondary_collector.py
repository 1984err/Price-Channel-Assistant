from __future__ import annotations

import json
import os
from pathlib import Path
import time

from journal import save_backfill_event
from market_data import fetch_hyperliquid_candles
from research_engine import historical_price_events
from canonical_store import storage_budget_available
from study_registry import builtin_collection_enabled


STATUS_FILE = Path(__file__).resolve().parent / ".secondary-research-status.json"


def select_secondary_universe(catalog: list[dict]) -> list[str]:
    limits = {"crypto": 6, "equity": 4, "commodity": 3, "index": 2}
    selected: list[str] = []
    for asset_class, limit in limits.items():
        cohort = [item for item in catalog if item.get("asset_class") == asset_class]
        cohort.sort(key=lambda item: float(item.get("day_notional_volume") or 0), reverse=True)
        selected.extend(item["symbol"] for item in cohort[:limit])
    return list(dict.fromkeys(selected))


def collect_secondary_once(catalog: list[dict]) -> dict:
    if not builtin_collection_enabled("channel-incremental-value"):
        return {"markets": 0, "new_events": 0, "errors": [], "state": "Retired"}
    markets = select_secondary_universe(catalog)
    written, errors = 0, []
    for symbol in markets:
        for timeframe in ("15m", "4h", "1d"):
            try:
                candles = fetch_hyperliquid_candles(symbol, timeframe, limit=1200)
                events = historical_price_events(candles, timeframe, max_scans=16)
                written += sum(save_backfill_event(symbol, event) for event in events)
            except Exception as exc:
                errors.append(f"{symbol} {timeframe}: {exc}")
    payload = {
        "updated_at": __import__("datetime").datetime.now(__import__("datetime").timezone.utc).isoformat(),
        "markets": len(markets), "new_events": written, "errors": errors[-5:],
    }
    temporary = STATUS_FILE.with_suffix(".tmp")
    temporary.write_text(json.dumps(payload), encoding="utf-8")
    temporary.replace(STATUS_FILE)
    return payload


def secondary_collection_loop(catalog: list[dict]) -> None:
    if not builtin_collection_enabled("channel-incremental-value"):
        return
    # Let the primary scan complete before starting lower-priority API work.
    time.sleep(180)
    interval = max(1800, int(os.getenv("SECONDARY_RESEARCH_SECONDS", "3600")))
    while True:
        if not storage_budget_available():
            time.sleep(60)
            continue
        try:
            result = collect_secondary_once(catalog)
            print(f"Secondary research added {result['new_events']} event(s) across {result['markets']} markets.", flush=True)
        except Exception as exc:
            print(f"Secondary research update skipped: {exc}", flush=True)
        time.sleep(interval)
