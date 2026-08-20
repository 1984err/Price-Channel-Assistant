from __future__ import annotations

import os
import time
import json
import threading
from datetime import datetime, timezone

from dotenv import load_dotenv

from analysis_engine import prepare
from journal import (active_event_timeframes, compact_market_snapshots, compact_passive_observations, observe_active_events,
                     record_market_snapshot, record_passive_event, update_passive_outcomes)
from market_data import fetch_hyperliquid, fetch_hyperliquid_candles, list_hyperliquid_markets
from research_engine import independent_timeframe_zones
from telegram_alerts import process_all_current_alerts
from validation_engine import (ensure_real_cases, pending_timeframes, record_away_control,
                               update_cases)
from saved_studies import refresh_studies


load_dotenv()
SCAN_TIMEFRAMES = ("15m", "4h", "1d")
HEARTBEAT_FILE = os.path.join(os.path.dirname(__file__), ".collector-heartbeat.json")
SCAN_REQUEST_FILE = os.path.join(os.path.dirname(__file__), ".collector-scan-now")


def alert_dispatch_loop() -> None:
    """Deliver and retry alerts without waiting for a full market scan."""
    while True:
        try:
            process_all_current_alerts()
        except Exception as exc:
            print(f"[Telegram] delivery will retry: {exc}", flush=True)
        time.sleep(20)


def write_heartbeat(markets: int, last_error: str | None = None) -> None:
    temporary = HEARTBEAT_FILE + ".tmp"
    with open(temporary, "w", encoding="utf-8") as handle:
        json.dump({"last_scan": datetime.now(timezone.utc).isoformat(), "markets": markets,
                   "last_error": last_error}, handle)
    os.replace(temporary, HEARTBEAT_FILE)


def select_research_universe(catalog: list[dict], max_assets: int = 20,
                             min_daily_volume: float = 1_000_000) -> list[str]:
    eligible = [item for item in catalog if float(item.get("day_notional_volume") or 0) >= min_daily_volume]
    eligible.sort(key=lambda item: float(item.get("day_notional_volume") or 0), reverse=True)
    return [item["symbol"] for item in eligible[:max_assets]]


def configured_markets(catalog: list[dict] | None = None) -> list[str]:
    override = os.getenv("RESEARCH_MARKETS", "").strip()
    if override:
        return [item.strip() for item in override.split(",") if item.strip()]
    maximum = max(1, int(os.getenv("RESEARCH_MAX_ASSETS", "20")))
    minimum = max(0.0, float(os.getenv("RESEARCH_MIN_DAILY_VOLUME", "1000000")))
    return select_research_universe(catalog if catalog is not None else list_hyperliquid_markets(),
                                    maximum, minimum)


def scan_asset(symbol: str, metadata: dict | None = None) -> tuple[int, int]:
    live = fetch_hyperliquid(symbol, "15m", limit=500)
    frames = {
        "15m": live.candles,
        "4h": fetch_hyperliquid_candles(symbol, "4h", limit=500),
        "1d": fetch_hyperliquid_candles(symbol, "1d", limit=500),
    }
    if any(len(frame) < 120 for frame in frames.values()):
        raise ValueError("insufficient 15m, 4h, or daily history")
    extras = record_market_snapshot(symbol, live.extras)
    if metadata:
        extras.update({key: metadata.get(key) for key in (
            "asset_class", "liquidity_group", "volume_percentile", "day_notional_volume",
        )})
    matured = update_passive_outcomes(symbol, frames["15m"], {"15m"})
    update_cases(symbol, frames["15m"], {"15m"})
    slow_timeframes = (active_event_timeframes(symbol) | pending_timeframes(symbol)) & {"4h", "1d"}
    if slow_timeframes:
        outcome_candles = fetch_hyperliquid_candles(symbol, "1h", limit=1000)
        matured += update_passive_outcomes(symbol, outcome_candles, slow_timeframes)
        update_cases(symbol, outcome_candles, slow_timeframes)
    zones = independent_timeframe_zones(frames)
    latest = prepare(frames["15m"]).iloc[-1]
    price, atr = float(latest.close), max(float(latest.atr), 1e-12)
    observe_active_events(symbol, price, extras)
    activated = 0
    near_by_timeframe = {timeframe: False for timeframe in SCAN_TIMEFRAMES}
    for zone in zones:
        low, high = float(zone["Zone low"]), float(zone["Zone high"])
        distance = 0.0 if low <= price <= high else min(abs(price - low), abs(price - high)) / atr
        if distance <= .75:
            for timeframe in str(zone.get("Timeframes", "")).split(","):
                if timeframe.strip() in near_by_timeframe:
                    near_by_timeframe[timeframe.strip()] = True
            event_id, created = record_passive_event(symbol, zone, price, atr, extras)
            ensure_real_cases(event_id)
            activated += int(created)
    # Placebo observations test whether channel-selected moments beat ordinary moments.
    for timeframe, frame in frames.items():
        if not near_by_timeframe[timeframe]:
            prepared = prepare(frame).iloc[-1]
            record_away_control(symbol, timeframe, float(prepared.close), max(float(prepared.atr), 1e-12), extras)
    return activated, matured


def run() -> None:
    seconds = max(60, int(os.getenv("COLLECTOR_INTERVAL_SECONDS", "300")))
    threading.Thread(target=alert_dispatch_loop, name="telegram-alert-dispatch", daemon=True).start()
    catalog = list_hyperliquid_markets()
    catalog_by_symbol = {item["symbol"]: item for item in catalog}
    markets = configured_markets(catalog)
    if not markets:
        raise RuntimeError("No markets met the configured volume threshold.")
    print(f"Researching {len(markets)} Hyperliquid markets every {seconds} seconds.")
    print(", ".join(markets))
    print("Events activate within 0.75 ATR of each timeframe zone; agreement is recorded as a research feature.")
    print("Keep this window open. Press Ctrl+C to stop.")
    cycles = 0
    disqualified: set[str] = set()
    compact_market_snapshots()
    while True:
        if os.path.exists(SCAN_REQUEST_FILE):
            try:
                os.remove(SCAN_REQUEST_FILE)
            except OSError:
                pass
        started = time.monotonic()
        for symbol in markets:
            try:
                activated, matured = scan_asset(symbol, catalog_by_symbol.get(symbol))
                stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
                suffix = f" | {activated} new event(s), {matured} matured" if activated or matured else ""
                print(f"[{stamp}] scanned {symbol}{suffix}")
            except Exception as exc:
                print(f"[{symbol}] scan skipped: {exc}")
                write_heartbeat(len(markets), f"{symbol}: {exc}")
                if "insufficient 15m, 4h, or daily history" in str(exc):
                    disqualified.add(symbol)
        cycles += 1
        write_heartbeat(len(markets))
        if disqualified:
            markets = [symbol for symbol in markets if symbol not in disqualified]
            print(f"History-qualified universe: {len(markets)} markets")
            if not markets:
                raise RuntimeError("No selected markets have sufficient 15m, 4h, and daily history.")
        if cycles % 12 == 0:
            try:
                catalog = list_hyperliquid_markets()
                catalog_by_symbol = {item["symbol"]: item for item in catalog}
                markets = [symbol for symbol in configured_markets(catalog) if symbol not in disqualified]
                print(f"Research universe refreshed: {len(markets)} markets")
            except Exception as exc:
                print(f"Universe refresh failed; keeping current list: {exc}")
            try:
                refreshed = refresh_studies()
                if refreshed:
                    print(f"Updated {refreshed} saved strategy study/studies.")
            except Exception as exc:
                print(f"Saved strategy update skipped: {exc}")
        if cycles % 288 == 0:
            removed = compact_market_snapshots()
            compacted = compact_passive_observations()
            print(f"Storage maintenance removed {removed} superseded snapshots and compacted "
                  f"{compacted['events_summarized']} completed events.")
        remaining = seconds - (time.monotonic() - started)
        while remaining > 0 and not os.path.exists(SCAN_REQUEST_FILE):
            wait = min(2, remaining)
            time.sleep(wait)
            remaining -= wait


if __name__ == "__main__":
    try:
        run()
    except KeyboardInterrupt:
        print("\nCollector stopped.")
