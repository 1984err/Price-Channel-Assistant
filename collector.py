from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from datetime import datetime, timezone

from dotenv import load_dotenv
import pandas as pd
from study_registry import builtin_collection_enabled

from focused_alerts import send_confirmed_lower_channels
from focused_channels import (STUDY_VERSION, assess_lower_channel, init_focused_db, monitored_tickers,
                              record_channel, update_focused_outcomes)
from market_data import (fetch_binance_boundary_context, fetch_hyperliquid,
                         fetch_hyperliquid_candles, list_hyperliquid_markets)
from matched_control_study import (match_unpaired_contacts, observe_ordinary_events,
                                   pre_event_features, record_ordinary_event)
from coinalyze_data import boundary_context as coinalyze_boundary_context
from secondary_collector import secondary_collection_loop
from orderflow_stream import orderflow_features, start_orderflow
from vwap_zone_study import active_tickers as active_vwap_tickers, init_db as init_vwap_db, record_scan as record_vwap_scan
from quant_workflow import record_universe_snapshot
from live_validator import (active_live_targets, record_automatic_study_signals,
                            resolve_automatic_study_signals)
from prospective_orderflow import collection_loop as prospective_orderflow_loop
from study_notifications import deliver_pending_study_alerts
from canonical_store import (init_store as init_canonical_store, record_cross_exchange_buckets,
                             record_snapshot, record_snapshot_batch, record_source_heartbeat,
                             register_symbol_mappings, storage_budget_available)
from binance_stream import (BinanceCrossExchangeFlow, binance_cross_exchange_status,
                            start_binance_cross_exchange)
from collection_health import set_expectations, sample_storage
from context_data import collection_loop as context_collection_loop
from forward_tests import collection_loop as forward_test_loop


load_dotenv()
HEARTBEAT_FILE = os.path.join(os.path.dirname(__file__), ".collector-heartbeat.json")
SCAN_REQUEST_FILE = os.path.join(os.path.dirname(__file__), ".collector-scan-now")
PAUSED_FILE = os.path.join(os.path.dirname(__file__), ".collector-paused")
_LIVE_VALIDATION_BUCKETS: dict[tuple[str, str], str] = {}


def write_heartbeat(markets: int, last_error: str | None = None,
                    orderflow: dict | None = None, cross_exchange: dict | None = None) -> None:
    temporary = f"{HEARTBEAT_FILE}.{os.getpid()}.{threading.get_ident()}.tmp"
    with open(temporary, "w", encoding="utf-8") as handle:
        orderflow = orderflow or {}
        cross_exchange = cross_exchange or binance_cross_exchange_status()
        json.dump({"last_scan": datetime.now(timezone.utc).isoformat(), "markets": int(markets),
                   "nearby_markets": len(monitored_tickers()), "last_error": last_error,
                   "study_version": STUDY_VERSION,
                   "orderflow_connected": bool(orderflow.get("orderflow_stream_connected")),
                   "orderflow_error": orderflow.get("orderflow_stream_error"),
                   **cross_exchange}, handle)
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


def snapshot_universe(catalog: list[dict], selected: list[str]) -> None:
    eligible = set(selected)
    day = pd.Timestamp.now(tz="UTC").floor("D").isoformat()
    record_universe_snapshot(
        [{**item, "eligible": item.get("symbol") in eligible} for item in catalog], captured_at=day
    )


def scan_higher_timeframe_live_validation(default_markets: list[str]) -> None:
    now = pd.Timestamp.now(tz="UTC")
    for symbol, timeframe in sorted(active_live_targets(default_markets)):
        if timeframe == "Multiple timeframes" or (timeframe == "15m" and symbol in default_markets):
            continue
        bucket = now.floor({"15m": "15min", "1h": "1h", "4h": "4h", "8h": "8h", "1d": "1d"}[timeframe]).isoformat()
        key = (symbol, timeframe)
        if _LIVE_VALIDATION_BUCKETS.get(key) == bucket:
            continue
        try:
            candles = fetch_hyperliquid_candles(symbol, timeframe, limit=500)
            resolved = resolve_automatic_study_signals(symbol, timeframe, candles)
            created = record_automatic_study_signals(symbol, timeframe, candles)
            _LIVE_VALIDATION_BUCKETS[key] = bucket
            if created or resolved:
                print(f"[{symbol} {timeframe}] live paper validation: {created} new, {resolved} resolved", flush=True)
        except Exception as exc:
            print(f"[{symbol} {timeframe}] live paper validation skipped: {exc}", flush=True)


def scan_asset(symbol: str, metadata: dict | None = None) -> tuple[int, int]:
    """Assess one market using only completed 15-minute candles."""
    live = fetch_hyperliquid(symbol, "15m", limit=500)
    context = dict(live.extras)
    context.update(orderflow_features(symbol))
    if metadata:
        context.update({key: metadata.get(key) for key in (
            "asset_class", "liquidity_group", "volume_percentile", "day_notional_volume",
        )})
    price = float(live.extras.get("mark_price") or live.candles.iloc[-1].close)
    snapshot = record_snapshot(
        "hyperliquid", symbol, context, exchange_at=context.get("orderflow_exchange_at"),
        expected_interval_seconds=max(60, int(os.getenv("COLLECTOR_INTERVAL_SECONDS", "300"))),
    )
    record_source_heartbeat("hyperliquid", expected_interval_seconds=max(
        60, int(os.getenv("COLLECTOR_INTERVAL_SECONDS", "300"))))
    resolved_live = resolve_automatic_study_signals(symbol, "15m", live.candles)
    created_live = record_automatic_study_signals(symbol, "15m", live.candles)
    if created_live or resolved_live:
        print(f"[{symbol}] live paper validation: {created_live} new, {resolved_live} resolved", flush=True)
    if builtin_collection_enabled("vwap-return-zone"):
        vwap_created, _ = record_vwap_scan(symbol, live.candles, price, context, snapshot_id=snapshot)
        if vwap_created:
            print(f"[{symbol}] new frozen-VWAP zone event", flush=True)
    if not builtin_collection_enabled("channel-incremental-value"):
        return 0, 0
    channel = assess_lower_channel(symbol, live.candles)
    if channel is None:
        return 0, 0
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
    _, created, phase = record_channel(channel, price, context, snapshot_id=snapshot)
    record_ordinary_event(symbol, price, channel.atr, channel.distance_atr,
                          context["matched_control_features"])
    match_unpaired_contacts()
    return int(created), int(phase == "Confirmed")


def focused_watch_loop() -> None:
    """Recheck nearby prospective candidates in both research groups once per minute."""
    if not any(builtin_collection_enabled(key) for key in
               ("vwap-return-zone", "channel-incremental-value")):
        return
    while True:
        if not storage_budget_available():
            time.sleep(60)
            continue
        watched = sorted(set(monitored_tickers()) | set(active_vwap_tickers()))
        for ticker in watched:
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


def canonical_flow_snapshot_loop(markets: list[str], binance: BinanceCrossExchangeFlow) -> None:
    """Persist three venues on one UTC bucket, then validate their alignment."""
    interval = max(5, min(30, int(os.getenv("CANONICAL_FLOW_SECONDS", "30"))))
    eligible = sorted(set(markets) & set(binance.eligible_symbols))
    while True:
        started = time.monotonic()
        if storage_budget_available():
            moment = datetime.now(timezone.utc)
            feature_sets: dict[str, dict[str, dict]] = {
                "hyperliquid_ws": {market: orderflow_features(market) for market in eligible},
                "binance_spot_ws": {market: binance.features("spot", market) for market in eligible},
                "binance_futures_ws": {market: binance.features("futures", market) for market in eligible},
            }
            identifiers: dict[str, dict[str, str]] = {}
            try:
                for source, candidates in feature_sets.items():
                    fresh = {
                        market: features for market, features in candidates.items()
                        if features.get("orderflow_stream_connected")
                        and features.get("orderflow_stream_age_seconds") is not None
                        and float(features["orderflow_stream_age_seconds"]) <= interval * 2
                        and features.get("orderflow_mid_price") is not None
                    }
                    ids = record_snapshot_batch(
                        source, fresh, received_at=moment, expected_interval_seconds=interval
                    ) if fresh else []
                    identifiers[source] = dict(zip(fresh, ids))
                    if fresh:
                        record_source_heartbeat(source, observed_at=moment,
                                                expected_interval_seconds=interval)
                if eligible:
                    record_cross_exchange_buckets(moment, eligible, feature_sets, identifiers,
                                                  max_age_seconds=interval * 2,
                                                  max_exchange_skew_ms=max(
                                                      1_000, float(os.getenv(
                                                          "CROSS_EXCHANGE_MAX_SKEW_SECONDS", "10"
                                                      )) * 1_000,
                                                  ))
            except Exception as exc:
                print(f"[Cross-exchange flow] snapshot batch skipped: {exc}", flush=True)
        time.sleep(max(1, interval - (time.monotonic() - started)))


def run() -> None:
    while os.path.exists(PAUSED_FILE):
        time.sleep(5)
    init_canonical_store()
    init_focused_db()
    init_vwap_db()
    seconds = max(120, int(os.getenv("COLLECTOR_INTERVAL_SECONDS", "300")))
    threading.Thread(target=context_collection_loop, name="context-data", daemon=True).start()
    threading.Thread(target=forward_test_loop, name="forward-tests", daemon=True).start()
    catalog = list_hyperliquid_markets()
    catalog_by_symbol = {item["symbol"]: item for item in catalog}
    markets = configured_markets(catalog)
    if not markets:
        raise RuntimeError("No liquid crypto markets met the research threshold.")
    snapshot_universe(catalog, markets)
    start_orderflow(markets)
    binance = start_binance_cross_exchange(markets)
    set_expectations("hyperliquid", markets, seconds)
    for source in ("hyperliquid_ws", "binance_spot_ws", "binance_futures_ws"):
        set_expectations(source, sorted(set(markets) & set(binance.eligible_symbols)),
                         max(5, min(30, int(os.getenv("CANONICAL_FLOW_SECONDS", "30")))))
    register_symbol_mappings(
        [mapping for venue in binance.mappings.values() for mapping in venue.values()]
    )
    threading.Thread(target=canonical_flow_snapshot_loop, args=(markets, binance),
                     name="canonical-flow-snapshots", daemon=True).start()
    threading.Thread(target=focused_watch_loop, name="lower-channel-watch", daemon=True).start()
    threading.Thread(target=secondary_collection_loop, args=(catalog,), name="secondary-research", daemon=True).start()
    threading.Thread(target=prospective_orderflow_loop, args=(markets,),
                     name="prospective-orderflow", daemon=True).start()
    print(f"Collecting shared market measurements in {len(markets)} markets.")
    cycles = 0
    while True:
        if not storage_budget_available():
            write_heartbeat(len(markets), "Research storage reached its configured cap; collection is paused.")
            time.sleep(60)
            continue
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
        cycles += 1
        scan_higher_timeframe_live_validation(markets)
        try:
            deliver_pending_study_alerts()
        except Exception as exc:
            print(f"[Telegram] paper-signal alert will retry: {exc}", flush=True)
        write_heartbeat(len(markets), last_error, orderflow_features(markets[0]))
        sample_storage()
        if cycles % 12 == 0:
            try:
                catalog = list_hyperliquid_markets()
                catalog_by_symbol = {item["symbol"]: item for item in catalog}
                # Keep stream subscriptions and expected coverage consistent for
                # this run. A restart selects the next eligible universe.
                snapshot_universe(catalog, markets)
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
