from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from datetime import datetime, timezone

from dotenv import load_dotenv

from focused_alerts import send_confirmed_lower_channels
from focused_channels import (STUDY_VERSION, assess_lower_channel, init_focused_db, monitored_tickers,
                              record_channel, update_focused_outcomes)
from market_data import fetch_binance_boundary_context, fetch_hyperliquid, list_hyperliquid_markets
from matched_control_study import (match_unpaired_contacts, observe_ordinary_events,
                                   pre_event_features, record_ordinary_event)
from coinalyze_data import boundary_context as coinalyze_boundary_context
from secondary_collector import secondary_collection_loop
from orderflow_stream import orderflow_features, start_orderflow


load_dotenv()
HEARTBEAT_FILE = os.path.join(os.path.dirname(__file__), ".collector-heartbeat.json")
SCAN_REQUEST_FILE = os.path.join(os.path.dirname(__file__), ".collector-scan-now")


def write_heartbeat(markets: int, last_error: str | None = None,
                    orderflow: dict | None = None) -> None:
    temporary = f"{HEARTBEAT_FILE}.{os.getpid()}.{threading.get_ident()}.tmp"
    with open(temporary, "w", encoding="utf-8") as handle:
        orderflow = orderflow or {}
        json.dump({"last_scan": datetime.now(timezone.utc).isoformat(), "markets": int(markets),
                   "nearby_markets": len(monitored_tickers()), "last_error": last_error,
                   "study_version": STUDY_VERSION,
                   "orderflow_connected": bool(orderflow.get("orderflow_stream_connected")),
                   "orderflow_error": orderflow.get("orderflow_stream_error")}, handle)
    os.replace(temporary, HEARTBEAT_FILE)
    Path(os.path.join(os.path.dirname(__file__), ".collector-study-version")).write_text(
        STUDY_VERSION, encoding="utf-8"
    )


def select_research_universe(catalog: list[dict], max_assets: int = 12,
                             min_daily_volume: float = 1_000_000) -> list[str]:
    eligible = [item for item in catalog if float(item.get("day_notional_volume") or 0) >= min_daily_volume]
    eligible.sort(key=lambda item: float(item.get("day_notional_volume") or 0), reverse=True)
    return [item["symbol"] for item in eligible[:max_assets]]


def configured_markets(catalog: list[dict] | None = None) -> list[str]:
    override = os.getenv("RESEARCH_MARKETS", "").strip()
    if override:
        return [item.strip() for item in override.split(",") if item.strip()]
    source = catalog if catalog is not None else list_hyperliquid_markets()
    crypto = [item for item in source if str(item.get("asset_class") or "crypto").lower() == "crypto"]
    maximum = max(1, int(os.getenv("RESEARCH_MAX_ASSETS", "12")))
    minimum = max(0.0, float(os.getenv("RESEARCH_MIN_DAILY_VOLUME", "1000000")))
    return select_research_universe(crypto, maximum, minimum)


def scan_asset(symbol: str, metadata: dict | None = None) -> tuple[int, int]:
    """Assess one market using only completed 15-minute candles."""
    live = fetch_hyperliquid(symbol, "15m", limit=500)
    channel = assess_lower_channel(symbol, live.candles)
    if channel is None:
        return 0, 0
    context = dict(live.extras)
    context.update(orderflow_features(symbol))
    if metadata:
        context.update({key: metadata.get(key) for key in (
            "asset_class", "liquidity_group", "volume_percentile", "day_notional_volume",
        )})
    price = float(live.extras.get("mark_price") or live.candles.iloc[-1].close)
    context["matched_control_features"] = pre_event_features(live.candles, context)
    observe_ordinary_events(symbol, price)
    # Coinalyze is deliberately queried only near a boundary. This preserves
    # the free allowance and keeps generic market context out of the study.
    if channel.distance_atr <= .75:
        try:
            context.update(fetch_binance_boundary_context(symbol))
        except Exception as exc:
            context["binance_warning"] = str(exc)
        try:
            context.update(coinalyze_boundary_context(symbol))
        except Exception as exc:
            context["coinalyze_warning"] = str(exc)
    _, created, phase = record_channel(channel, price, context)
    record_ordinary_event(symbol, price, channel.atr, channel.distance_atr,
                          context["matched_control_features"])
    match_unpaired_contacts()
    return int(created), int(phase == "Confirmed")


def focused_watch_loop() -> None:
    """Recheck nearby prospective candidates in both research groups once per minute."""
    while True:
        for ticker in monitored_tickers():
            try:
                scan_asset(ticker)
            except Exception as exc:
                print(f"[{ticker}] focused watch skipped: {exc}", flush=True)
        try:
            update_focused_outcomes()
            delivered = send_confirmed_lower_channels()
            if delivered:
                print(f"Sent {delivered} confirmed lower-boundary alert(s).", flush=True)
        except Exception as exc:
            print(f"[Telegram] focused alert will retry: {exc}", flush=True)
        time.sleep(max(30, int(os.getenv("FOCUSED_WATCH_SECONDS", "60"))))


def run() -> None:
    init_focused_db()
    seconds = max(120, int(os.getenv("COLLECTOR_INTERVAL_SECONDS", "300")))
    catalog = list_hyperliquid_markets()
    catalog_by_symbol = {item["symbol"]: item for item in catalog}
    markets = configured_markets(catalog)
    if not markets:
        raise RuntimeError("No liquid crypto markets met the research threshold.")
    start_orderflow(markets)
    write_heartbeat(len(markets), None, orderflow_features(markets[0]))
    threading.Thread(target=focused_watch_loop, name="lower-channel-watch", daemon=True).start()
    threading.Thread(target=secondary_collection_loop, args=(catalog,), name="secondary-research", daemon=True).start()
    print(f"Studying 15-minute crypto lower channels in {len(markets)} markets.")
    print("Every nearby detected boundary is rechecked approximately once per minute.")
    cycles = 0
    while True:
        if os.path.exists(SCAN_REQUEST_FILE):
            try:
                os.remove(SCAN_REQUEST_FILE)
            except OSError:
                pass
        started = time.monotonic()
        last_error = None
        for symbol in markets:
            try:
                created, confirmed = scan_asset(symbol, catalog_by_symbol.get(symbol))
                if created or confirmed:
                    print(f"[{symbol}] {created} prospective candidate(s), {confirmed} confirmation(s)", flush=True)
            except Exception as exc:
                last_error = f"{symbol}: {exc}"
                print(f"[{symbol}] scan skipped: {exc}", flush=True)
            write_heartbeat(len(markets), last_error, orderflow_features(markets[0]))
        cycles += 1
        write_heartbeat(len(markets), last_error, orderflow_features(markets[0]))
        if cycles % 12 == 0:
            try:
                catalog = list_hyperliquid_markets()
                catalog_by_symbol = {item["symbol"]: item for item in catalog}
                markets = configured_markets(catalog)
            except Exception as exc:
                print(f"Universe refresh failed; retaining current markets: {exc}", flush=True)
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
