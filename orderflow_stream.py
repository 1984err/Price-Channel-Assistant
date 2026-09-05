from __future__ import annotations

import asyncio
from collections import defaultdict, deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import threading
import time
from typing import Any

import websockets


WS_URL = "wss://api.hyperliquid.xyz/ws"
WINDOWS = (5, 30, 120, 300, 900)
MAX_AGE_SECONDS = 20 * 60


@dataclass
class _SymbolFlow:
    trades: deque[dict[str, float]] = field(default_factory=deque)
    books: deque[dict[str, float]] = field(default_factory=deque)
    last_update: float = 0.0


class HyperliquidOrderFlow:
    """Compact rolling order flow from Hyperliquid's public WebSocket.

    Raw messages remain in memory only. One-second aggregates are retained for
    twenty minutes and converted into research features when the channel
    collector records an observation.
    """

    def __init__(self, symbols: list[str]):
        self.symbols = list(dict.fromkeys(symbols))
        self._flows: dict[str, _SymbolFlow] = defaultdict(_SymbolFlow)
        self._lock = threading.RLock()
        self._thread: threading.Thread | None = None
        self.connected = False
        self.last_error: str | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._socket: Any = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._thread_main, name="hyperliquid-orderflow", daemon=True)
        self._thread.start()

    def _thread_main(self) -> None:
        asyncio.run(self._run_forever())

    async def _run_forever(self) -> None:
        self._loop = asyncio.get_running_loop()
        delay = 2
        while True:
            try:
                async with websockets.connect(WS_URL, ping_interval=20, ping_timeout=20,
                                              open_timeout=15, max_size=4_000_000) as socket:
                    self._socket = socket
                    await self._subscribe(socket, list(self.symbols))
                    self.connected, self.last_error, delay = True, None, 2
                    async for raw in socket:
                        self._handle(json.loads(raw))
            except Exception as exc:
                self.connected = False
                self.last_error = str(exc)
                self._socket = None
                await asyncio.sleep(delay)
                delay = min(delay * 2, 30)

    @staticmethod
    async def _subscribe(socket: Any, symbols: list[str]) -> None:
        for symbol in symbols:
            for channel in ("trades", "l2Book", "activeAssetCtx"):
                await socket.send(json.dumps({
                    "method": "subscribe", "subscription": {"type": channel, "coin": symbol},
                }))

    def ensure_symbols(self, symbols: list[str]) -> list[str]:
        """Subscribe new study markets without restarting or adding REST requests."""
        with self._lock:
            new = [symbol for symbol in dict.fromkeys(symbols) if symbol and symbol not in self.symbols]
            self.symbols.extend(new)
            loop, socket = self._loop, self._socket
        if new and loop and socket and self.connected:
            future = asyncio.run_coroutine_threadsafe(self._subscribe(socket, new), loop)
            future.result(timeout=10)
        return new

    def _handle(self, message: dict[str, Any]) -> None:
        channel, data = message.get("channel"), message.get("data")
        if channel == "trades" and isinstance(data, list):
            for trade in data:
                self._trade(trade)
        elif channel == "l2Book" and isinstance(data, dict):
            self._book(data)
        elif channel == "activeAssetCtx" and isinstance(data, dict):
            symbol = str(data.get("coin") or "")
            if symbol:
                self._flows[symbol].last_update = time.time()

    def _trade(self, trade: dict[str, Any]) -> None:
        symbol = str(trade.get("coin") or "")
        if not symbol:
            return
        timestamp = float(trade.get("time") or time.time() * 1000) / 1000
        second = int(timestamp)
        price, size = float(trade["px"]), float(trade["sz"])
        notional = price * size
        with self._lock:
            flow = self._flows[symbol]
            if flow.trades and int(flow.trades[-1]["time"]) == second:
                bucket = flow.trades[-1]
            else:
                bucket = {"time": float(second), "buy": 0.0, "sell": 0.0, "buy_n": 0.0,
                          "sell_n": 0.0, "first": price, "last": price, "largest": 0.0}
                flow.trades.append(bucket)
            side = "buy" if trade.get("side") == "B" else "sell"
            bucket[side] += notional
            bucket[f"{side}_n"] += 1
            bucket["last"] = price
            bucket["largest"] = max(bucket["largest"], notional)
            flow.last_update = time.time()
            self._prune(flow, timestamp)

    def _book(self, data: dict[str, Any]) -> None:
        symbol = str(data.get("coin") or "")
        levels = data.get("levels") or []
        if not symbol or len(levels) < 2 or not levels[0] or not levels[1]:
            return
        bids, asks = levels[0], levels[1]
        best_bid, best_ask = float(bids[0]["px"]), float(asks[0]["px"])
        mid = (best_bid + best_ask) / 2
        timestamp = float(data.get("time") or time.time() * 1000) / 1000
        snapshot: dict[str, float] = {
            "time": float(int(timestamp)), "mid": mid,
            "spread": (best_ask - best_bid) / max(mid, 1e-12) * 10_000,
        }
        for band in (5, 10, 25):
            snapshot[f"bid{band}"] = sum(float(x["px"]) * float(x["sz"]) for x in bids
                                          if (mid - float(x["px"])) / mid * 10_000 <= band)
            snapshot[f"ask{band}"] = sum(float(x["px"]) * float(x["sz"]) for x in asks
                                          if (float(x["px"]) - mid) / mid * 10_000 <= band)
        with self._lock:
            flow = self._flows[symbol]
            if flow.books and int(flow.books[-1]["time"]) == int(timestamp):
                flow.books[-1] = snapshot
            else:
                flow.books.append(snapshot)
            flow.last_update = time.time()
            self._prune(flow, timestamp)

    @staticmethod
    def _prune(flow: _SymbolFlow, now: float) -> None:
        cutoff = now - MAX_AGE_SECONDS
        while flow.trades and flow.trades[0]["time"] < cutoff:
            flow.trades.popleft()
        while flow.books and flow.books[0]["time"] < cutoff:
            flow.books.popleft()

    def features(self, symbol: str) -> dict[str, Any]:
        now = time.time()
        with self._lock:
            flow = self._flows.get(symbol)
            if not flow:
                return {"orderflow_stream_connected": self.connected,
                        "orderflow_stream_error": self.last_error}
            trades, books = list(flow.trades), list(flow.books)
            last_update = flow.last_update
        result: dict[str, Any] = {
            "orderflow_stream_connected": self.connected,
            "orderflow_stream_age_seconds": max(0.0, now - last_update) if last_update else None,
            "orderflow_exchange_at": datetime.fromtimestamp(
                max([row["time"] for row in trades + books], default=last_update or now), timezone.utc
            ).isoformat(),
            "orderflow_stream_history_seconds": max(
                0.0, now - min([row["time"] for row in trades + books], default=now)
            ),
        }
        if books:
            result["orderflow_mid_price"] = books[-1]["mid"]
        elif trades:
            result["orderflow_mid_price"] = trades[-1]["last"]
        if self.last_error:
            result["orderflow_stream_error"] = self.last_error
        for window in WINDOWS:
            recent_trades = [row for row in trades if row["time"] >= now - window]
            recent_books = [row for row in books if row["time"] >= now - window]
            prefix = f"of_{window}s_"
            buy = sum(row["buy"] for row in recent_trades)
            sell = sum(row["sell"] for row in recent_trades)
            total = buy + sell
            result[prefix + "trade_notional"] = total
            result[prefix + "taker_imbalance"] = (buy - sell) / total if total else None
            result[prefix + "sell_share"] = sell / total if total else None
            result[prefix + "trade_count"] = int(sum(row["buy_n"] + row["sell_n"] for row in recent_trades))
            result[prefix + "largest_trade"] = max((row["largest"] for row in recent_trades), default=0.0)
            if recent_trades:
                first, last = recent_trades[0]["first"], recent_trades[-1]["last"]
                change = (last / first - 1) * 10_000 if first else 0.0
                result[prefix + "trade_price_change_bps"] = change
                result[prefix + "sell_notional_per_down_bps"] = sell / max(-change, .10)
            if recent_books:
                result[prefix + "spread_avg_bps"] = sum(row["spread"] for row in recent_books) / len(recent_books)
                result[prefix + "spread_last_bps"] = recent_books[-1]["spread"]
                for band in (5, 10, 25):
                    bid_values = [row[f"bid{band}"] for row in recent_books]
                    ask_values = [row[f"ask{band}"] for row in recent_books]
                    result[prefix + f"bid_depth_{band}bps_change_pct"] = _pct_change(bid_values)
                    result[prefix + f"ask_depth_{band}bps_change_pct"] = _pct_change(ask_values)
                    added, removed = _liquidity_changes(bid_values)
                    result[prefix + f"bid_added_{band}bps"] = added
                    result[prefix + f"bid_removed_{band}bps"] = removed
        return result


def _pct_change(values: list[float]) -> float | None:
    return (values[-1] / values[0] - 1) * 100 if len(values) >= 2 and values[0] else None


def _liquidity_changes(values: list[float]) -> tuple[float, float]:
    added = removed = 0.0
    for prior, current in zip(values, values[1:]):
        delta = current - prior
        if delta >= 0:
            added += delta
        else:
            removed += -delta
    return added, removed


_INSTANCE: HyperliquidOrderFlow | None = None


def start_orderflow(symbols: list[str]) -> HyperliquidOrderFlow:
    global _INSTANCE
    if _INSTANCE is None:
        _INSTANCE = HyperliquidOrderFlow(symbols)
        _INSTANCE.start()
    return _INSTANCE


def orderflow_features(symbol: str) -> dict[str, Any]:
    return _INSTANCE.features(symbol) if _INSTANCE else {"orderflow_stream_connected": False}


def ensure_orderflow_symbols(symbols: list[str]) -> list[str]:
    return _INSTANCE.ensure_symbols(symbols) if _INSTANCE else []
