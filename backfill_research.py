from __future__ import annotations

import os

from dotenv import load_dotenv

from collector import configured_markets
from journal import save_backfill_event
from market_data import fetch_hyperliquid_candles
from research_engine import historical_price_events


load_dotenv()


def run() -> None:
    markets = configured_markets()
    scans = max(10, int(os.getenv("BACKFILL_SCANS_PER_TIMEFRAME", "80")))
    written = 0
    print(f"Backfilling price-only channel events for {len(markets)} markets.")
    print("This can take several minutes. Existing events are skipped safely.")
    for symbol in markets:
        for interval in ("15m", "4h", "1d"):
            try:
                candles = fetch_hyperliquid_candles(symbol, interval, limit=5000)
                events = historical_price_events(candles, interval, max_scans=scans)
                added = sum(save_backfill_event(symbol, event) for event in events)
                written += added
                print(f"{symbol} {interval}: {added} new events ({len(events)} found)")
            except Exception as exc:
                print(f"{symbol} {interval}: skipped ({exc})")
    print(f"Backfill complete: {written} new price-only events saved.")


if __name__ == "__main__":
    run()
