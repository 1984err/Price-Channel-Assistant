from __future__ import annotations

import os
import threading
import time
from datetime import datetime, timezone
from typing import Any

import requests
from dotenv import load_dotenv


BASE_URL = "https://api.coinalyze.net/v1"
_SESSION = requests.Session()
_LOCK = threading.Lock()
_NEXT_REQUEST_AT = 0.0
_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_CACHE_SECONDS = 15 * 60


def api_key() -> str:
    load_dotenv(override=False)
    return os.getenv("COINALYZE_API_KEY", "").strip()


def configured() -> bool:
    return bool(api_key())


def _get(path: str, params: dict[str, Any] | None = None) -> Any:
    global _NEXT_REQUEST_AT
    key = api_key()
    if not key:
        raise RuntimeError("Coinalyze is not connected.")
    with _LOCK:
        now = time.monotonic()
        if now < _NEXT_REQUEST_AT:
            time.sleep(_NEXT_REQUEST_AT - now)
        # Official allowance is 40 calls/minute. Stay below it.
        _NEXT_REQUEST_AT = time.monotonic() + 1.6
    response = _SESSION.get(
        f"{BASE_URL}/{path}", params=params, headers={"api_key": key}, timeout=20, allow_redirects=False,
    )
    if response.status_code == 429:
        retry = max(float(response.headers.get("Retry-After", "2")), 1.0)
        time.sleep(retry)
        response = _SESSION.get(
            f"{BASE_URL}/{path}", params=params, headers={"api_key": key}, timeout=20, allow_redirects=False,
        )
    response.raise_for_status()
    if response.status_code != 200:
        raise requests.RequestException("Unexpected Coinalyze response")
    return response.json()


def test_connection(candidate_key: str | None = None) -> tuple[bool, str]:
    old = os.environ.get("COINALYZE_API_KEY")
    if candidate_key is not None:
        os.environ["COINALYZE_API_KEY"] = candidate_key.strip()
    try:
        exchanges = _get("exchanges")
        return bool(exchanges), "Coinalyze connected successfully."
    except Exception as exc:
        return False, f"Coinalyze could not be connected: {exc}"
    finally:
        if candidate_key is not None:
            if old is None:
                os.environ.pop("COINALYZE_API_KEY", None)
            else:
                os.environ["COINALYZE_API_KEY"] = old


def coinalyze_symbol(ticker: str) -> str | None:
    """Return Coinalyze's Binance USDT perpetual identifier for crypto assets."""
    if ":" in ticker:
        return None
    base = ticker.upper().replace("/USDT", "").replace("USDT", "")
    aliases = {"KPEPE": "1000PEPE", "KBONK": "1000BONK", "KFLOKI": "1000FLOKI"}
    base = aliases.get(base, base)
    return f"{base}USDT_PERP.A"


def _history(path: str, symbol: str, start: int, end: int) -> list[dict[str, Any]]:
    params = {"symbols": symbol, "interval": "15min", "from": int(start), "to": int(end)}
    if path in {"open-interest-history", "liquidation-history"}:
        params["convert_to_usd"] = "true"
    payload = _get(path, params)
    return payload[0].get("history", []) if payload else []


def boundary_context(ticker: str, at: datetime | None = None, lookback_hours: int = 6,
                     use_cache: bool = True) -> dict[str, Any]:
    """Cross-exchange derivatives context near a boundary interaction.

    The selected market is Binance's USDT perpetual, used as a liquid external
    reference rather than treated as Hyperliquid execution flow.
    """
    symbol = coinalyze_symbol(ticker)
    if not symbol or not configured():
        return {}
    end = int((at or datetime.now(timezone.utc)).timestamp())
    cache_key = f"{symbol}:{end // 900}"
    cached = _CACHE.get(cache_key)
    if use_cache and cached and time.monotonic() - cached[0] < _CACHE_SECONDS:
        return dict(cached[1])
    start = end - max(int(lookback_hours), 1) * 3600
    result: dict[str, Any] = {"coinalyze_symbol": symbol, "coinalyze_source": "Binance USDT perpetual"}
    try:
        oi = _history("open-interest-history", symbol, start, end)
        if oi:
            first, last = float(oi[0]["c"]), float(oi[-1]["c"])
            result["coinalyze_open_interest_usd"] = last
            result["coinalyze_oi_change_pct"] = (last / first - 1) * 100 if first else None
    except requests.RequestException:
        pass
    try:
        liquidations = _history("liquidation-history", symbol, start, end)
        result["coinalyze_long_liquidations_usd"] = sum(float(row.get("l") or 0) for row in liquidations)
        result["coinalyze_short_liquidations_usd"] = sum(float(row.get("s") or 0) for row in liquidations)
    except requests.RequestException:
        pass
    try:
        ratios = _history("long-short-ratio-history", symbol, start, end)
        if ratios:
            result["coinalyze_long_short_ratio"] = float(ratios[-1].get("r") or 0)
            result["coinalyze_long_share"] = float(ratios[-1].get("l") or 0)
    except requests.RequestException:
        pass
    try:
        flow = _history("ohlcv-history", symbol, start, end)
        volume = sum(float(row.get("v") or 0) for row in flow)
        buys = sum(float(row.get("bv") or 0) for row in flow)
        result["coinalyze_volume"] = volume
        result["coinalyze_taker_buy_share"] = buys / volume if volume else None
        result["coinalyze_trade_count"] = sum(int(row.get("tx") or 0) for row in flow)
    except requests.RequestException:
        pass
    useful = len(result) > 2
    if useful:
        _CACHE[cache_key] = (time.monotonic(), dict(result))
        return result
    return {}
