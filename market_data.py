from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from datetime import datetime, timezone
import time
from zoneinfo import ZoneInfo

import pandas as pd
import requests
from taxonomy import enrich_catalog


UA = {"User-Agent": "ChannelEdge/0.1 research-tool"}
HYPERLIQUID_INFO = "https://api.hyperliquid.xyz/info"


@dataclass
class MarketSnapshot:
    candles: pd.DataFrame
    source: str
    extras: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)


def _get(url: str, params: dict | None = None) -> Any:
    response = requests.get(url, params=params, headers=UA, timeout=12)
    response.raise_for_status()
    return response.json()


def _post(url: str, payload: dict) -> Any:
    response = requests.post(url, json=payload, headers=UA, timeout=15)
    response.raise_for_status()
    return response.json()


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
    dex = symbol.split(":", 1)[0] if ":" in symbol else ""
    meta, contexts = _post(HYPERLIQUID_INFO, {"type": "metaAndAssetCtxs", "dex": dex})
    for asset, context in zip(meta["universe"], contexts):
        if asset["name"] == symbol:
            return asset, context
    raise ValueError(f"Hyperliquid market {symbol} was not found in DEX '{dex or 'main'}'.")


INTERVAL_MS = {"15m": 900_000, "1h": 3_600_000, "4h": 14_400_000, "8h": 28_800_000, "1d": 86_400_000, "1wk": 604_800_000}
HL_INTERVAL = {"15m": "15m", "1h": "1h", "4h": "4h", "8h": "8h", "1d": "1d", "1wk": "1w"}


def fetch_hyperliquid_candles(symbol: str, interval: str, limit: int = 1200) -> pd.DataFrame:
    symbol = symbol.strip()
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


def fetch_hyperliquid(symbol: str, interval: str, limit: int = 1200) -> MarketSnapshot:
    symbol = symbol.strip()
    candles = fetch_hyperliquid_candles(symbol, interval, limit)

    asset, context = _hyperliquid_context(symbol)
    extras: dict[str, Any] = {
        "venue": "Hyperliquid", "dex": symbol.split(":", 1)[0] if ":" in symbol else "main",
        "mark_price": float(context["markPx"]), "oracle_price": float(context["oraclePx"]),
        "oracle_basis_bps": (float(context["markPx"]) / float(context["oraclePx"]) - 1) * 10_000,
        "funding_rate": float(context["funding"]), "open_interest": float(context["openInterest"]),
        "day_notional_volume": float(context["dayNtlVlm"]), "max_leverage": asset.get("maxLeverage"),
    }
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
    warnings: list[str] = []
    try:
        book = _post(HYPERLIQUID_INFO, {"type": "l2Book", "coin": symbol})
        bids, asks = book["levels"][0], book["levels"][1]
        best_bid, best_ask = float(bids[0]["px"]), float(asks[0]["px"])
        bid_notional = sum(float(level["px"]) * float(level["sz"]) for level in bids[:10])
        ask_notional = sum(float(level["px"]) * float(level["sz"]) for level in asks[:10])
        extras["spread_bps"] = (best_ask - best_bid) / ((best_ask + best_bid) / 2) * 10_000
        extras["book_imbalance"] = (bid_notional - ask_notional) / max(bid_notional + ask_notional, 1e-12)
    except (requests.RequestException, KeyError, IndexError, TypeError, ValueError):
        warnings.append("Hyperliquid order-book context was unavailable.")
    try:
        trades = _post(HYPERLIQUID_INFO, {"type": "recentTrades", "coin": symbol})
        buys = sum(float(item["sz"]) * float(item["px"]) for item in trades if item.get("side") == "B")
        sells = sum(float(item["sz"]) * float(item["px"]) for item in trades if item.get("side") == "A")
        extras["recent_taker_buy_sell_ratio"] = buys / max(sells, 1e-12)
        extras["recent_trade_notional"] = buys + sells
    except (requests.RequestException, KeyError, TypeError, ValueError):
        warnings.append("Hyperliquid recent-trade context was unavailable.")
    return MarketSnapshot(candles, "Hyperliquid public API", extras, warnings)


def binance_symbol(ticker: str) -> str:
    value = ticker.upper().replace("/", "").replace("-", "")
    if value.endswith("USD") and not value.endswith("USDT"):
        value += "T"
    return value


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
