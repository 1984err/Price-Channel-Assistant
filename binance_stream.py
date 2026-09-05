from __future__ import annotations

import asyncio
from collections import defaultdict, deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import threading
import time
from typing import Any, Callable

import requests
import websockets


SPOT_EXCHANGE_INFO = "https://api.binance.com/api/v3/exchangeInfo"
FUTURES_EXCHANGE_INFO = "https://fapi.binance.com/fapi/v1/exchangeInfo"
SPOT_WS = "wss://stream.binance.com:9443/stream?streams="
# Binance moved USD-M public market streams under /public in April 2026.
FUTURES_PUBLIC_WS = "wss://fstream.binance.com/public/stream?streams="
FUTURES_MARKET_WS = "wss://fstream.binance.com/market/stream?streams="
MAX_AGE_SECONDS = 20 * 60


@dataclass
class SymbolMapping:
    canonical_symbol: str
    source_symbol: str
    source: str
    instrument_kind: str


@dataclass
class _Flow:
    trades: deque[dict[str, float]] = field(default_factory=deque)
    book: dict[str, float] | None = None
    last_received: float = 0.0
    last_exchange: float = 0.0
    last_alignment: float = 0.0
    alignment_clock: str = "exchange_event"


def discover_symbol_mappings(
    canonical_symbols: list[str],
    getter: Callable[..., Any] = requests.get,
) -> dict[str, dict[str, SymbolMapping]]:
    """Find exact, unscaled USDT mappings. Ambiguous multiplier contracts are excluded."""
    wanted = {str(symbol).upper() for symbol in canonical_symbols if symbol}

    def payload(url: str) -> list[dict[str, Any]]:
        response = getter(url, timeout=15)
        response.raise_for_status()
        body = response.json()
        return list(body.get("symbols") or [])

    spot: dict[str, SymbolMapping] = {}
    futures: dict[str, SymbolMapping] = {}
    for item in payload(SPOT_EXCHANGE_INFO):
        base, quote = str(item.get("baseAsset") or "").upper(), str(item.get("quoteAsset") or "").upper()
        if base in wanted and quote == "USDT" and str(item.get("status") or "") == "TRADING":
            spot[base] = SymbolMapping(base, str(item["symbol"]).upper(), "binance_spot_ws", "spot")
    for item in payload(FUTURES_EXCHANGE_INFO):
        base, quote = str(item.get("baseAsset") or "").upper(), str(item.get("quoteAsset") or "").upper()
        if (base in wanted and quote == "USDT" and str(item.get("status") or "") == "TRADING"
                and str(item.get("contractType") or "") == "PERPETUAL"):
            futures[base] = SymbolMapping(
                base, str(item["symbol"]).upper(), "binance_futures_ws", "perpetual"
            )
    return {"spot": spot, "futures": futures}


class BinanceVenueFlow:
    """In-memory trade and top-of-book stream for one Binance venue."""

    def __init__(self, venue: str, mappings: dict[str, SymbolMapping]):
        if venue not in {"spot", "futures"}:
            raise ValueError("venue must be spot or futures")
        self.venue = venue
        self.mappings = dict(mappings)
        self._by_source = {item.source_symbol: item.canonical_symbol for item in mappings.values()}
        self._flows: dict[str, _Flow] = defaultdict(_Flow)
        self._lock = threading.RLock()
        self._threads: list[threading.Thread] = []
        self._connected_urls: set[str] = set()
        self.connected = False
        self.last_error: str | None = None

    @property
    def source(self) -> str:
        return "binance_spot_ws" if self.venue == "spot" else "binance_futures_ws"

    def start(self) -> None:
        if not self.mappings or any(thread.is_alive() for thread in self._threads):
            return
        for index, url in enumerate(self._urls()):
            thread = threading.Thread(
                target=lambda stream_url=url: asyncio.run(self._run_forever(stream_url)),
                name=f"binance-{self.venue}-flow-{index + 1}", daemon=True,
            )
            self._threads.append(thread)
            thread.start()

    def _urls(self) -> list[str]:
        trades = [f"{mapping.source_symbol.lower()}@aggTrade" for mapping in self.mappings.values()]
        books = [f"{mapping.source_symbol.lower()}@bookTicker" for mapping in self.mappings.values()]
        if self.venue == "spot":
            return [SPOT_WS + "/".join(trades + books)]
        # Binance's 2026 futures API separates trade and public book streams by path.
        return [FUTURES_MARKET_WS + "/".join(trades), FUTURES_PUBLIC_WS + "/".join(books)]

    async def _run_forever(self, url: str) -> None:
        delay = 2
        while True:
            try:
                async with websockets.connect(
                    url, ping_interval=20, ping_timeout=20, open_timeout=15, max_size=4_000_000
                ) as socket:
                    with self._lock:
                        self._connected_urls.add(url)
                        self.connected = len(self._connected_urls) == len(self._urls())
                        self.last_error, delay = None, 2
                    async for raw in socket:
                        message = json.loads(raw)
                        self.handle_message(message.get("data", message))
            except Exception as exc:
                with self._lock:
                    self._connected_urls.discard(url)
                    self.connected = False
                    self.last_error = str(exc)
                await asyncio.sleep(delay)
                delay = min(delay * 2, 30)

    def handle_message(self, data: dict[str, Any], received_at: float | None = None) -> None:
        """Accept a decoded Binance event. Public for deterministic parser tests."""
        if not isinstance(data, dict):
            return
        # After the 2026 futures stream merge, st=1 identifies USD-M events.
        if self.venue == "futures" and data.get("st") not in (None, 1):
            return
        source_symbol = str(data.get("s") or data.get("ps") or "").upper()
        canonical = self._by_source.get(source_symbol)
        if not canonical:
            return
        now = float(received_at or time.time())
        event = str(data.get("e") or "")
        if event == "aggTrade":
            self._trade(canonical, data, now)
        elif event == "bookTicker" or ("b" in data and "a" in data and "B" in data and "A" in data):
            self._book(canonical, data, now)

    def _trade(self, canonical: str, data: dict[str, Any], received_at: float) -> None:
        exchange = float(data.get("E") or data.get("T") or received_at * 1000) / 1000
        second = int(exchange)
        price, size = float(data["p"]), float(data["q"])
        notional = price * size
        with self._lock:
            flow = self._flows[canonical]
            if flow.trades and int(flow.trades[-1]["time"]) == second:
                bucket = flow.trades[-1]
            else:
                bucket = {"time": float(second), "buy": 0.0, "sell": 0.0, "count": 0.0,
                          "first": price, "last": price, "largest": 0.0}
                flow.trades.append(bucket)
            side = "sell" if bool(data.get("m")) else "buy"
            bucket[side] += notional
            bucket["count"] += 1
            bucket["last"] = price
            bucket["largest"] = max(bucket["largest"], notional)
            flow.last_received = received_at
            flow.last_exchange = max(flow.last_exchange, exchange)
            if exchange >= flow.last_alignment:
                flow.last_alignment = exchange
                flow.alignment_clock = "exchange_event"
            self._prune(flow, exchange)

    def _book(self, canonical: str, data: dict[str, Any], received_at: float) -> None:
        bid, ask = float(data["b"]), float(data["a"])
        bid_qty, ask_qty = float(data["B"]), float(data["A"])
        mid = (bid + ask) / 2
        exchange_raw = data.get("E") or data.get("T")
        exchange = float(exchange_raw) / 1000 if exchange_raw else 0.0
        with self._lock:
            flow = self._flows[canonical]
            flow.book = {
                "mid": mid,
                "spread_bps": (ask - bid) / max(mid, 1e-12) * 10_000,
                "bid_notional": bid * bid_qty,
                "ask_notional": ask * ask_qty,
            }
            flow.last_received = received_at
            if exchange:
                flow.last_exchange = max(flow.last_exchange, exchange)
                if exchange >= flow.last_alignment:
                    flow.last_alignment = exchange
                    flow.alignment_clock = "exchange_event"
            else:
                # Spot bookTicker has no exchange timestamp. Its local arrival is retained
                # explicitly as a receipt-clock alignment proxy, never as exchange latency.
                if received_at >= flow.last_alignment:
                    flow.last_alignment = received_at
                    flow.alignment_clock = "local_receipt"

    @staticmethod
    def _prune(flow: _Flow, now: float) -> None:
        cutoff = now - MAX_AGE_SECONDS
        while flow.trades and flow.trades[0]["time"] < cutoff:
            flow.trades.popleft()

    def features(self, canonical: str, window_seconds: int = 30) -> dict[str, Any]:
        now = time.time()
        mapping = self.mappings.get(canonical)
        with self._lock:
            flow = self._flows.get(canonical)
            if not flow:
                return {"orderflow_stream_connected": self.connected,
                        "orderflow_stream_error": self.last_error}
            trades = list(flow.trades)
            book = dict(flow.book) if flow.book else None
            last_received, last_exchange = flow.last_received, flow.last_exchange
            last_alignment, alignment_clock = flow.last_alignment, flow.alignment_clock
        recent = [row for row in trades if row["time"] >= now - window_seconds]
        buy, sell = sum(row["buy"] for row in recent), sum(row["sell"] for row in recent)
        total = buy + sell
        result: dict[str, Any] = {
            "source_symbol": mapping.source_symbol if mapping else canonical,
            "instrument_kind": mapping.instrument_kind if mapping else self.venue,
            "orderflow_stream_connected": self.connected,
            "orderflow_stream_age_seconds": max(0.0, now - last_received) if last_received else None,
            "orderflow_exchange_at": datetime.fromtimestamp(last_exchange, timezone.utc).isoformat()
            if last_exchange else None,
            "orderflow_alignment_at": datetime.fromtimestamp(last_alignment, timezone.utc).isoformat()
            if last_alignment else None,
            "orderflow_alignment_clock": alignment_clock,
            "of_30s_trade_notional": total,
            "of_30s_taker_imbalance": (buy - sell) / total if total else None,
            "of_30s_trade_count": int(sum(row["count"] for row in recent)),
            "of_30s_largest_trade": max((row["largest"] for row in recent), default=0.0),
            "recent_taker_buy_sell_ratio": buy / sell if sell else None,
        }
        if recent:
            result["of_30s_trade_price_change_bps"] = (
                recent[-1]["last"] / max(recent[0]["first"], 1e-12) - 1
            ) * 10_000
        if book:
            result.update({
                "orderflow_mid_price": book["mid"],
                "of_30s_spread_last_bps": book["spread_bps"],
                "spread_bps": book["spread_bps"],
                "top_bid_notional": book["bid_notional"],
                "top_ask_notional": book["ask_notional"],
                "book_imbalance": (book["bid_notional"] - book["ask_notional"])
                / max(book["bid_notional"] + book["ask_notional"], 1e-12),
            })
        if self.last_error:
            result["orderflow_stream_error"] = self.last_error
        return result


class BinanceCrossExchangeFlow:
    def __init__(self, mappings: dict[str, dict[str, SymbolMapping]]):
        self.mappings = mappings
        self.spot = BinanceVenueFlow("spot", mappings.get("spot", {}))
        self.futures = BinanceVenueFlow("futures", mappings.get("futures", {}))

    @property
    def eligible_symbols(self) -> list[str]:
        return sorted(set(self.spot.mappings) & set(self.futures.mappings))

    def start(self) -> None:
        self.spot.start()
        self.futures.start()

    def features(self, venue: str, symbol: str) -> dict[str, Any]:
        return (self.spot if venue == "spot" else self.futures).features(symbol)

    def status(self) -> dict[str, Any]:
        return {
            "binance_spot_connected": self.spot.connected,
            "binance_futures_connected": self.futures.connected,
            "binance_spot_error": self.spot.last_error,
            "binance_futures_error": self.futures.last_error,
            "binance_aligned_markets": len(self.eligible_symbols),
        }


_INSTANCE: BinanceCrossExchangeFlow | None = None


def start_binance_cross_exchange(symbols: list[str]) -> BinanceCrossExchangeFlow:
    global _INSTANCE
    if _INSTANCE is not None:
        return _INSTANCE
    try:
        mappings = discover_symbol_mappings(symbols)
    except Exception as exc:
        mappings = {"spot": {}, "futures": {}}
        instance = BinanceCrossExchangeFlow(mappings)
        instance.spot.last_error = instance.futures.last_error = f"Symbol discovery failed: {exc}"
        _INSTANCE = instance
        return instance
    _INSTANCE = BinanceCrossExchangeFlow(mappings)
    _INSTANCE.start()
    return _INSTANCE


def binance_cross_exchange_status() -> dict[str, Any]:
    return _INSTANCE.status() if _INSTANCE else {
        "binance_spot_connected": False, "binance_futures_connected": False,
        "binance_aligned_markets": 0,
    }
