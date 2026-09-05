from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from datetime import datetime, timezone
import time
import threading
from zoneinfo import ZoneInfo

import pandas as pd
import requests
from taxonomy import enrich_catalog


UA = {"User-Agent": "ChannelEdge/0.1 research-tool"}
HYPERLIQUID_INFO = "https://api.hyperliquid.xyz/info"
_SESSION = requests.Session()
_RATE_LOCK = threading.Lock()
_NEXT_HL_REQUEST_AT = 0.0
_HL_WEIGHT_PER_SECOND = 10.0  # ~600 weight/minute, leaving half the IP allowance for trading.
_CONTEXT_CACHE: dict[str, tuple[float, dict[str, Any], list[dict[str, Any]]]] = {}
_CONTEXT_CACHE_SECONDS = 240.0
_BINANCE_BOUNDARY_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_BINANCE_BOUNDARY_CACHE_SECONDS = 15 * 60.0


def normalize_hyperliquid_symbol(symbol: str) -> str:
    symbol = symbol.strip()
    if ":" not in symbol:
        return symbol
    dex, asset = symbol.split(":", 1)
    return f"{dex.lower()}:{asset}"


@dataclass
class MarketSnapshot:
    candles: pd.DataFrame
    source: str
    extras: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)


def _retry_delay(response: requests.Response | None, attempt: int) -> float:
    if response is not None:
        retry_after = response.headers.get("Retry-After")
        if retry_after:
            try:
                return max(float(retry_after), 1.0)
            except ValueError:
                pass
    return 1.0 * (2 ** attempt)


def _hyperliquid_weight(payload: dict) -> float:
    request_type = payload.get("type")
    if request_type == "l2Book":
        return 2.0
    if request_type == "candleSnapshot":
        req = payload.get("req", {})
        width = max(int(req.get("endTime", 0)) - int(req.get("startTime", 0)), 0)
        interval = str(req.get("interval", "15m"))
        interval_ms = {"15m": 900_000, "1h": 3_600_000, "4h": 14_400_000,
                       "8h": 28_800_000, "1d": 86_400_000, "1w": 604_800_000}.get(interval, 900_000)
        expected_items = min(max(width // interval_ms, 1), 5000)
        return 20.0 + expected_items // 60
    if request_type == "recentTrades":
        return 30.0
    return 20.0


def _pace_hyperliquid(weight: float) -> None:
    global _NEXT_HL_REQUEST_AT
    with _RATE_LOCK:
        now = time.monotonic()
        if _NEXT_HL_REQUEST_AT > now:
            time.sleep(_NEXT_HL_REQUEST_AT - now)
            now = time.monotonic()
        _NEXT_HL_REQUEST_AT = now + weight / _HL_WEIGHT_PER_SECOND


def _get(url: str, params: dict | None = None) -> Any:
    for attempt in range(3):
        try:
            response = _SESSION.get(url, params=params, headers=UA, timeout=12)
        except requests.RequestException:
            if attempt == 2:
                raise
            time.sleep(_retry_delay(None, attempt))
            continue
        if response.status_code not in {429, 500, 502, 503, 504} or attempt == 2:
            response.raise_for_status()
            return response.json()
        time.sleep(_retry_delay(response, attempt))
    raise RuntimeError("Market data request failed after retries.")


def _post(url: str, payload: dict) -> Any:
    for attempt in range(3):
        if url == HYPERLIQUID_INFO:
            _pace_hyperliquid(_hyperliquid_weight(payload))
        try:
            response = _SESSION.post(url, json=payload, headers=UA, timeout=15)
        except requests.RequestException:
            if attempt == 2:
                raise
            time.sleep(_retry_delay(None, attempt))
            continue
        if response.status_code not in {429, 500, 502, 503, 504} or attempt == 2:
            response.raise_for_status()
            return response.json()
        time.sleep(_retry_delay(response, attempt))
    raise RuntimeError("Market data request failed after retries.")


def list_hyperliquid_markets() -> list[dict[str, Any]]:
    dexes = _post(HYPERLIQUID_INFO, {"type": "perpDexs"})
    metas = _post(HYPERLIQUID_INFO, {"type": "allPerpMetas"})
    markets: list[dict[str, Any]] = []
    for dex_index, meta in enumerate(metas):
        dex_name = "" if dex_index == 0 else (dexes[dex_index] or {}).get("name", "")
        try:
            _, contexts = _post(HYPERLIQUID_INFO, {"type": "metaAndAssetCtxs", "dex": dex_name})
        except (requests.RequestException, KeyError, TypeError, ValueError):
            contexts = []
        for asset_index, asset in enumerate(meta.get("universe", [])):
            if asset.get("isDelisted"):
                continue
            context = contexts[asset_index] if asset_index < len(contexts) else {}
            markets.append({
                "symbol": asset["name"], "dex": dex_name,
                "max_leverage": asset.get("maxLeverage"), "size_decimals": asset.get("szDecimals"),
                "day_notional_volume": float(context.get("dayNtlVlm") or 0),
            })
    return enrich_catalog(markets)


def _hyperliquid_context(symbol: str) -> tuple[dict[str, Any], dict[str, Any]]:
    symbol = normalize_hyperliquid_symbol(symbol)
    dex = symbol.split(":", 1)[0] if ":" in symbol else ""
    cached = _CONTEXT_CACHE.get(dex)
    if cached and time.monotonic() - cached[0] < _CONTEXT_CACHE_SECONDS:
        _, meta, contexts = cached
    else:
        meta, contexts = _post(HYPERLIQUID_INFO, {"type": "metaAndAssetCtxs", "dex": dex})
        _CONTEXT_CACHE[dex] = (time.monotonic(), meta, contexts)
    for asset, context in zip(meta["universe"], contexts):
        if asset["name"] == symbol:
            return asset, context
    raise ValueError(f"Hyperliquid market {symbol} was not found in DEX '{dex or 'main'}'.")


INTERVAL_MS = {"15m": 900_000, "1h": 3_600_000, "4h": 14_400_000, "8h": 28_800_000, "1d": 86_400_000, "1wk": 604_800_000}
HL_INTERVAL = {"15m": "15m", "1h": "1h", "4h": "4h", "8h": "8h", "1d": "1d", "1wk": "1w"}


def fetch_hyperliquid_candles(symbol: str, interval: str, limit: int = 1200) -> pd.DataFrame:
    symbol = normalize_hyperliquid_symbol(symbol)
    now_ms = int(time.time() * 1000)
    width = INTERVAL_MS[interval]
    raw = _post(HYPERLIQUID_INFO, {"type": "candleSnapshot", "req": {
        "coin": symbol, "interval": HL_INTERVAL[interval],
        "startTime": now_ms - width * min(limit + 5, 5000), "endTime": now_ms,
    }})
    rows = [{
        "time": pd.to_datetime(item["t"], unit="ms", utc=True), "close_time": int(item["T"]),
        "open": float(item["o"]), "high": float(item["h"]), "low": float(item["l"]),
        "close": float(item["c"]), "volume": float(item["v"]), "trades": int(item.get("n", 0)),
    } for item in raw if int(item["T"]) < now_ms]
    if not rows:
        raise ValueError(f"No completed Hyperliquid candles returned for {symbol}.")
    return pd.DataFrame(rows).tail(limit)


def fetch_hyperliquid_candles_range(symbol: str, interval: str, start: pd.Timestamp,
                                    end: pd.Timestamp) -> pd.DataFrame:
    """Fetch completed candles inside an explicit historical interval."""
    symbol = normalize_hyperliquid_symbol(symbol)
    start_ms = int(pd.to_datetime(start, utc=True).timestamp() * 1000)
    end_ms = int(pd.to_datetime(end, utc=True).timestamp() * 1000)
    raw = _post(HYPERLIQUID_INFO, {"type": "candleSnapshot", "req": {
        "coin": symbol, "interval": HL_INTERVAL[interval],
        "startTime": start_ms, "endTime": end_ms,
    }})
    rows = [{
        "time": pd.to_datetime(item["t"], unit="ms", utc=True), "close_time": int(item["T"]),
        "open": float(item["o"]), "high": float(item["h"]), "low": float(item["l"]),
        "close": float(item["c"]), "volume": float(item["v"]), "trades": int(item.get("n", 0)),
    } for item in raw if int(item["T"]) <= end_ms]
    return pd.DataFrame(rows)


def fetch_hyperliquid(symbol: str, interval: str, limit: int = 1200) -> MarketSnapshot:
    symbol = normalize_hyperliquid_symbol(symbol)
    candles = fetch_hyperliquid_candles(symbol, interval, limit)

    warnings: list[str] = []
    extras: dict[str, Any] = {
        "venue": "Hyperliquid", "dex": symbol.split(":", 1)[0] if ":" in symbol else "main",
    }
    try:
        asset, context = _hyperliquid_context(symbol)
        extras.update({
            "mark_price": float(context["markPx"]), "oracle_price": float(context["oraclePx"]),
            "oracle_basis_bps": (float(context["markPx"]) / float(context["oraclePx"]) - 1) * 10_000,
            "funding_rate": float(context["funding"]), "open_interest": float(context["openInterest"]),
            "day_notional_volume": float(context["dayNtlVlm"]), "max_leverage": asset.get("maxLeverage"),
        })
    except (requests.RequestException, KeyError, TypeError, ValueError):
        warnings.append("Hyperliquid market context was temporarily unavailable; price-only analysis was used.")
    latest_ny = pd.Timestamp(candles.iloc[-1]["time"]).tz_convert(ZoneInfo("America/New_York"))
    if ":" in symbol and symbol != "hyna:BTC":
        if latest_ny.weekday() >= 5:
            extras["underlying_session"] = "weekend / underlying closed"
        elif (latest_ny.hour, latest_ny.minute) >= (9, 30) and (latest_ny.hour, latest_ny.minute) < (16, 0):
            extras["underlying_session"] = "US cash session"
        else:
            extras["underlying_session"] = "overnight / underlying closed"
    else:
        extras["underlying_session"] = "24/7 crypto"
    try:
        book = _post(HYPERLIQUID_INFO, {"type": "l2Book", "coin": symbol})
        bids, asks = book["levels"][0], book["levels"][1]
        best_bid, best_ask = float(bids[0]["px"]), float(asks[0]["px"])
        mid = (best_bid + best_ask) / 2
        bid_notional = sum(float(level["px"]) * float(level["sz"]) for level in bids[:10])
        ask_notional = sum(float(level["px"]) * float(level["sz"]) for level in asks[:10])
        extras["best_bid"] = best_bid
        extras["best_ask"] = best_ask
        extras["spread_bps"] = (best_ask - best_bid) / mid * 10_000
        extras["book_imbalance"] = (bid_notional - ask_notional) / max(bid_notional + ask_notional, 1e-12)
        extras["best_bid_notional"] = best_bid * float(bids[0]["sz"])
        extras["best_ask_notional"] = best_ask * float(asks[0]["sz"])
        for band in (5, 10, 25):
            bid_depth = sum(float(level["px"]) * float(level["sz"]) for level in bids
                            if (mid - float(level["px"])) / mid * 10_000 <= band)
            ask_depth = sum(float(level["px"]) * float(level["sz"]) for level in asks
                            if (float(level["px"]) - mid) / mid * 10_000 <= band)
            extras[f"bid_depth_{band}bps"] = bid_depth
            extras[f"ask_depth_{band}bps"] = ask_depth
            extras[f"depth_imbalance_{band}bps"] = (
                (bid_depth - ask_depth) / max(bid_depth + ask_depth, 1e-12)
            )
    except (requests.RequestException, KeyError, IndexError, TypeError, ValueError):
        warnings.append("Hyperliquid order-book context was unavailable.")
    try:
        trades = _post(HYPERLIQUID_INFO, {"type": "recentTrades", "coin": symbol})
        buys = sum(float(item["sz"]) * float(item["px"]) for item in trades if item.get("side") == "B")
        sells = sum(float(item["sz"]) * float(item["px"]) for item in trades if item.get("side") == "A")
        extras["recent_taker_buy_sell_ratio"] = buys / max(sells, 1e-12)
        extras["recent_taker_imbalance"] = (buys - sells) / max(buys + sells, 1e-12)
        extras["recent_trade_notional"] = buys + sells
    except (requests.RequestException, KeyError, TypeError, ValueError):
        warnings.append("Hyperliquid recent-trade context was unavailable.")
    return MarketSnapshot(candles, "Hyperliquid public API", extras, warnings)


def binance_symbol(ticker: str) -> str:
    value = ticker.upper().replace("/", "").replace("-", "")
    if value.endswith("USD") and not value.endswith("USDT"):
        value += "T"
    return value


def fetch_binance_boundary_context(ticker: str) -> dict[str, Any]:
    """Low-frequency public cross-venue context, fetched only at a boundary event."""
    if ":" in ticker:
        return {}
    symbol = binance_symbol(ticker)
    if not symbol.endswith("USDT"):
        symbol = f"{symbol}USDT"
    cached = _BINANCE_BOUNDARY_CACHE.get(symbol)
    if cached and time.monotonic() - cached[0] < _BINANCE_BOUNDARY_CACHE_SECONDS:
        return dict(cached[1])
    result: dict[str, Any] = {"binance_symbol": symbol}
    try:
        spot = _get("https://api.binance.com/api/v3/ticker/bookTicker", {"symbol": symbol})
        bid, ask = float(spot["bidPrice"]), float(spot["askPrice"])
        result.update({"binance_spot_mid": (bid + ask) / 2,
                       "binance_spot_spread_bps": (ask - bid) / max((ask + bid) / 2, 1e-12) * 10_000})
        klines = _get("https://api.binance.com/api/v3/klines", {"symbol": symbol, "interval": "15m", "limit": 5})
        quote_volume = sum(float(row[7]) for row in klines[:-1])
        taker_buy = sum(float(row[10]) for row in klines[:-1])
        result["binance_spot_taker_buy_share"] = taker_buy / max(quote_volume, 1e-12)
    except (requests.RequestException, KeyError, IndexError, TypeError, ValueError):
        return {}
    try:
        premium = _get("https://fapi.binance.com/fapi/v1/premiumIndex", {"symbol": symbol})
        open_interest = _get("https://fapi.binance.com/fapi/v1/openInterest", {"symbol": symbol})
        mark = float(premium["markPrice"])
        spot_mid = float(result["binance_spot_mid"])
        result.update({
            "binance_perp_mark": mark,
            "binance_perp_basis_bps": (mark / max(spot_mid, 1e-12) - 1) * 10_000,
            "binance_funding_rate": float(premium["lastFundingRate"]),
            "binance_open_interest": float(open_interest["openInterest"]),
        })
    except (requests.RequestException, KeyError, TypeError, ValueError):
        pass
    _BINANCE_BOUNDARY_CACHE[symbol] = (time.monotonic(), dict(result))
    return result


def fetch_binance(ticker: str, interval: str, limit: int = 500) -> MarketSnapshot:
    symbol = binance_symbol(ticker)
    raw = _get(
        "https://api.binance.com/api/v3/klines",
        {"symbol": symbol, "interval": interval, "limit": limit},
    )
    rows = []
    now_ms = datetime.now(timezone.utc).timestamp() * 1000
    for item in raw:
        if float(item[6]) > now_ms:
            continue
        rows.append(
            {
                "time": pd.to_datetime(item[0], unit="ms", utc=True),
                "open": float(item[1]),
                "high": float(item[2]),
                "low": float(item[3]),
                "close": float(item[4]),
                "volume": float(item[5]),
            }
        )
    extras: dict[str, Any] = {}
    warnings: list[str] = []
    try:
        premium = _get("https://fapi.binance.com/fapi/v1/premiumIndex", {"symbol": symbol})
        extras["funding_rate"] = float(premium["lastFundingRate"])
        extras["mark_price"] = float(premium["markPrice"])
        oi = _get("https://fapi.binance.com/fapi/v1/openInterest", {"symbol": symbol})
        extras["open_interest"] = float(oi["openInterest"])
        history_period = interval if interval in {"15m", "1h", "4h", "1d"} else "1d"
        oi_history = _get("https://fapi.binance.com/futures/data/openInterestHist", {
            "symbol": symbol, "period": history_period, "limit": 2,
        })
        if len(oi_history) == 2 and float(oi_history[0]["sumOpenInterest"]) != 0:
            extras["open_interest_change_pct"] = (
                float(oi_history[1]["sumOpenInterest"]) / float(oi_history[0]["sumOpenInterest"]) - 1
            ) * 100
        taker = _get("https://fapi.binance.com/futures/data/takerlongshortRatio", {
            "symbol": symbol, "period": history_period, "limit": 1,
        })
        if taker:
            extras["taker_buy_sell_ratio"] = float(taker[-1]["buySellRatio"])
    except (requests.RequestException, KeyError, TypeError, ValueError):
        warnings.append("Binance derivatives context was unavailable for this symbol.")
    try:
        sentiment = _get("https://api.alternative.me/fng/", {"limit": 2, "format": "json"})
        extras["fear_greed"] = int(sentiment["data"][0]["value"])
        extras["fear_greed_label"] = sentiment["data"][0]["value_classification"]
        if len(sentiment["data"]) > 1:
            extras["fear_greed_change"] = extras["fear_greed"] - int(sentiment["data"][1]["value"])
    except (requests.RequestException, KeyError, TypeError, ValueError):
        warnings.append("Crypto Fear & Greed was unavailable.")
    return MarketSnapshot(pd.DataFrame(rows), "Binance public market data", extras, warnings)


YAHOO_INTERVALS = {"15m": ("15m", "60d"), "1h": ("60m", "730d"), "4h": ("1h", "730d"), "1d": ("1d", "2y"), "1wk": ("1wk", "5y")}


def fetch_yahoo(ticker: str, interval: str) -> MarketSnapshot:
    api_interval, period = YAHOO_INTERVALS[interval]
    payload = _get(
        f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker.upper()}",
        {"interval": api_interval, "range": period, "includePrePost": "false"},
    )
    result = payload["chart"]["result"][0]
    q = result["indicators"]["quote"][0]
    frame = pd.DataFrame(
        {
            "time": pd.to_datetime(result["timestamp"], unit="s", utc=True),
            "open": q["open"], "high": q["high"], "low": q["low"],
            "close": q["close"], "volume": q["volume"],
        }
    ).dropna(subset=["open", "high", "low", "close"])
    seconds = {"15m": 900, "1h": 3600, "4h": 14400, "1d": 86400, "1wk": 604800}[interval]
    if len(frame) and (pd.Timestamp.now(tz="UTC") - frame.iloc[-1].time).total_seconds() < seconds * .9:
        frame = frame.iloc[:-1]
    if interval == "4h":
        frame = (frame.set_index("time").resample("4h").agg(
            {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}
        ).dropna().reset_index())
    return MarketSnapshot(frame.tail(600), "Yahoo Finance chart endpoint")


def load_market(ticker: str, market: str, interval: str) -> MarketSnapshot:
    if market == "Hyperliquid":
        return fetch_hyperliquid(ticker, interval)
    if market == "Crypto (Binance)":
        return fetch_binance(ticker, interval)
    return fetch_yahoo(ticker, interval)
