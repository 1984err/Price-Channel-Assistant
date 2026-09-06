"""Compact contextual series with append-only, first-seen revisions.

Historical dates describe the measurement, not when it was available to trade.
All current adapters use first capture as a conservative availability boundary.
"""
from __future__ import annotations

import csv
from datetime import date, datetime, timedelta, timezone
import hashlib
import io
import json
import math
import os
from pathlib import Path
import sqlite3
import time
from defusedxml import ElementTree as ET

import pandas as pd
import requests

import journal

SOURCES = {
    "stablecoins": ("DefiLlama — USD stablecoin supply", "https://api-docs.defillama.com/", 24),
    "treasury": ("U.S. Treasury — 2-year and 10-year yields", "https://home.treasury.gov/treasury-daily-interest-rate-xml-feed", 6),
    "effr": ("New York Fed — effective federal funds rate", "https://markets.newyorkfed.org/static/docs/markets-api.html", 6),
    "etf_holdings": ("Xoomar — partial ETF holdings and estimated flows", "https://xoomar.com/markets/api/etf-flows", 24),
    "etf_reported": ("Imported BTC/ETH ETF reported net flows", "https://farside.co.uk/btc/", 0),
    "cryptodata_etf": ("CryptoDataAPI — latest BTC/ETH ETF report snapshots", "https://cryptodataapi.com/api/docs", 6),
    "cryptodata_volatility": ("CryptoDataAPI — market and BTC volatility", "https://cryptodataapi.com/api/docs", 24),
}


def db_path() -> Path:
    return journal.DATA_DIR / "context.db"


def connect():
    journal.DATA_DIR.mkdir(exist_ok=True, parents=True)
    conn = sqlite3.connect(db_path(), timeout=30)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    with connect() as conn:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS context_observations (
                id INTEGER PRIMARY KEY, source TEXT NOT NULL, series TEXT NOT NULL,
                observation_date TEXT NOT NULL, value REAL, unit TEXT NOT NULL,
                quality TEXT NOT NULL, published_at TEXT, first_seen_at TEXT NOT NULL,
                available_at TEXT NOT NULL, revision INTEGER NOT NULL,
                source_url TEXT NOT NULL, payload_hash TEXT NOT NULL,
                UNIQUE(source,series,observation_date,revision));
            CREATE INDEX IF NOT EXISTS idx_context_asof
                ON context_observations(source,series,observation_date,available_at);
            CREATE TABLE IF NOT EXISTS context_source_state (
                source TEXT PRIMARY KEY, attempted_at TEXT, succeeded_at TEXT,
                state TEXT NOT NULL, error TEXT, inserted INTEGER NOT NULL DEFAULT 0);
        """)
        conn.execute('BEGIN IMMEDIATE')
        columns = {r[1] for r in conn.execute('PRAGMA table_info(context_observations)')}
        for name, definition in (("date_basis", "TEXT NOT NULL DEFAULT 'measurement'"), ("provider_at", "TEXT")):
            if name not in columns:
                conn.execute(f'ALTER TABLE context_observations ADD COLUMN {name} {definition}')


def utc(value=None) -> datetime:
    parsed = pd.Timestamp(value if value is not None else datetime.now(timezone.utc))
    if parsed.tzinfo is None:
        raise ValueError("Availability timestamps require an explicit timezone.")
    return parsed.tz_convert("UTC").to_pydatetime()


def number(value):
    if value is None or str(value).strip() in ("", ".", "-", "N/A", "null"):
        return None
    result = float(value)
    if not math.isfinite(result):
        raise ValueError("Non-finite source value")
    return result


def store_rows(source: str, rows: list[dict], observed_at=None) -> int:
    if source not in SOURCES:
        raise ValueError("Unknown contextual source")
    init_db()
    stamp = utc(observed_at).isoformat()
    limit = max(8, int(os.getenv("CONTEXT_STORAGE_CAP_MB", "256"))) * 1024 ** 2
    count = 0
    with connect() as conn:
        # SQLite enforces this budget transactionally, including indexes.
        page_size = conn.execute("PRAGMA page_size").fetchone()[0]
        conn.execute(f"PRAGMA max_page_count={max(1, limit // page_size)}")
        for item in rows:
            day = date.fromisoformat(str(item["date"])[:10]).isoformat()
            if day > utc(stamp).date().isoformat():
                raise ValueError("Source supplied a future observation date")
            value = number(item.get("value"))
            quality = item.get("quality", "reported") if value is not None else "missing"
            published = utc(item["published_at"]).isoformat() if item.get("published_at") else None
            basis = item.get('date_basis', 'measurement')
            if basis not in {'measurement', 'capture'}:
                raise ValueError('Unknown observation date meaning')
            provider_at = utc(item['provider_at']).isoformat() if item.get('provider_at') else None
            available = max(stamp, published) if published else stamp
            contents = json.dumps([value, item["unit"], quality, published, basis, provider_at], separators=(",", ":"))
            digest = hashlib.sha256(contents.encode()).hexdigest()
            previous = conn.execute("""SELECT revision,payload_hash,first_seen_at
                FROM context_observations WHERE source=? AND series=? AND observation_date=?
                ORDER BY revision DESC LIMIT 1""", (source, item["series"], day)).fetchone()
            if previous and previous["payload_hash"] == digest:
                continue
            if previous and stamp < previous["first_seen_at"]:
                raise ValueError("Cannot insert a revision before its previous capture")
            conn.execute("""INSERT INTO context_observations
                (source,series,observation_date,value,unit,quality,published_at,first_seen_at,
                 available_at,revision,source_url,payload_hash,date_basis,provider_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (source, item["series"], day, value, item["unit"], quality, published, stamp,
                 available, previous["revision"] + 1 if previous else 1, item["url"], digest, basis, provider_at))
            count += 1
    return count


def observations(source: str, as_of=None) -> pd.DataFrame:
    """Latest revision known by the specified capture time; never backdate history."""
    init_db()
    with connect() as conn:
        return pd.read_sql_query("""SELECT * FROM (
            SELECT *,ROW_NUMBER() OVER(PARTITION BY series,observation_date
            ORDER BY revision DESC) rank FROM context_observations
            WHERE source=? AND available_at<=?) WHERE rank=1 ORDER BY observation_date,series""",
            conn, params=(source, utc(as_of).isoformat())).drop(columns="rank")


def _get(url: str, session=requests):
    response = session.get(url, timeout=(10, 35), headers={"User-Agent": "MarketResearchWorkspace/1.0 (personal research)"})
    response.raise_for_status()
    return response


def parse_treasury(xml: str, url: str) -> list[dict]:
    rows = []
    for entry in ET.fromstring(xml).findall("{*}entry"):
        properties = entry.find("{*}content/{*}properties")
        if properties is None:
            continue
        fields = {n.tag.split("}")[-1]: n.text for n in properties}
        if not fields.get("NEW_DATE"):
            continue
        for field, series in (("BC_2YEAR", "US_2Y"), ("BC_10YEAR", "US_10Y")):
            rows.append({"series": series, "date": fields["NEW_DATE"][:10], "value": fields.get(field),
                         "unit": "percent per year", "url": url})
    return rows


def fetch_source(source: str, now=None, session=requests) -> list[dict]:
    moment = utc(now)
    if source.startswith('cryptodata_'):
        return fetch_cryptodata(source, moment, session)
    if source == "treasury":
        rows = []
        for year in (moment.year - 1, moment.year):
            url = ("https://home.treasury.gov/resource-center/data-chart-center/interest-rates/pages/xml"
                   f"?data=daily_treasury_yield_curve&field_tdr_date_value={year}")
            rows.extend(parse_treasury(_get(url, session).text, url))
        return rows
    if source == "effr":
        url = "https://markets.newyorkfed.org/api/rates/unsecured/effr/last/365.json"
        payload = _get(url, session).json()
        return [{"series": "EFFR", "date": r["effectiveDate"], "value": r["percentRate"],
                 "unit": "percent per year", "url": url} for r in payload["refRates"] if r["type"] == "EFFR"]
    if source == "stablecoins":
        url = "https://stablecoins.llama.fi/stablecoincharts/all"
        cutoff = moment.date() - timedelta(days=730)
        rows = []
        for item in _get(url, session).json():
            day = datetime.fromtimestamp(int(item["date"]), timezone.utc).date()
            if cutoff <= day <= moment.date():
                rows.append({"series": "USD_STABLECOINS", "date": day.isoformat(),
                             "value": item.get("totalCirculating", {}).get("peggedUSD"),
                             "unit": "USD nominal circulating supply", "url": url})
        url = "https://stablecoins.llama.fi/stablecoins?includePrices=false"
        for item in _get(url, session).json()["peggedAssets"]:
            if item["symbol"] in {"USDT", "USDC"}:
                rows.append({"series": item["symbol"], "date": moment.date().isoformat(),
                             "value": item["circulating"].get("peggedUSD"), "unit": "tokens",
                             "quality": "current snapshot", "url": url})
        return rows
    if source == "etf_holdings":
        rows = []
        for asset in ("btc", "eth"):
            url = f"https://xoomar.com/api/markets/etf-flows?asset={asset}&days=90"
            for item in _get(url, session).json()["data"]:
                if item["asset"].lower() != asset:
                    raise ValueError("ETF asset mismatch")
                for field, unit in (("holdings", asset.upper()), ("flowUsd", "USD estimated flow")):
                    rows.append({"series": f"{asset.upper()}.{item['ticker']}.{field}", "date": item["date"],
                                 "value": item.get(field), "unit": unit,
                                 "quality": "partial issuer coverage; holdings-based estimate" if field == "flowUsd" else "partial issuer coverage",
                                 "url": url})
        return rows
    raise ValueError("This source requires CSV import")


def cryptodata_key() -> str:
    from dotenv import dotenv_values
    from app_settings import ENV_FILE
    return str(dotenv_values(ENV_FILE).get('CRYPTODATA_API_KEY') or os.getenv('CRYPTODATA_API_KEY') or '').strip()


def fetch_cryptodata(source, moment, session=requests):
    key = cryptodata_key()
    if not key:
        raise ValueError('CryptoDataAPI key not configured')
    def get(path):
        url = 'https://cryptodataapi.com/api/v1' + path
        response = session.get(url, headers={'X-API-Key': key, 'User-Agent': 'MarketResearchWorkspace/1.0'},
                               timeout=(10,35), allow_redirects=False)
        response.raise_for_status()
        if response.status_code != 200:
            raise ValueError('Unexpected provider response')
        return response.json(), url
    rows = []
    if source == 'cryptodata_etf':
        for asset in ('BTC', 'ETH'):
            payload, url = get(f'/market-intelligence/etf/{asset.lower()}/flows')
            if payload.get('asset') != asset or len(payload.get('flows', [])) != 1:
                raise ValueError('ETF snapshot schema changed')
            item = payload['flows'][0]
            # This is a capture-date series. Never turn a provider refresh into
            # a new trading-day flow or deduplicate distinct days by amount.
            provider_at = datetime.fromtimestamp(int(item['time']), timezone.utc)
            if provider_at > utc() + timedelta(minutes=5):
                raise ValueError('Provider clock is in the future')
            if number(item.get('flow_usd')) is None:
                raise ValueError('ETF value missing')
            rows.append({'series': f'{asset}.latest_report_usd', 'date': utc().date().isoformat(),
                         'value': item['flow_usd'], 'unit': 'USD latest reported net flow',
                         'quality': 'capture snapshot; trading date unverified; never sum snapshots',
                         'date_basis': 'capture', 'provider_at': provider_at.isoformat(), 'url': url})
    elif source == 'cryptodata_volatility':
        payload, url = get('/volatility/index')
        provider_at = utc(payload['as_of'])
        if not -300 <= (utc() - provider_at).total_seconds() <= 48 * 3600:
            raise ValueError('Volatility snapshot is stale or future dated')
        values = [('MARKET.realized_30d', payload.get('cvi_realized_30')),
                  ('MARKET.realized_7d', payload.get('cvi_realized_7'))]
        btc = next((r for r in payload.get('majors', []) if r.get('symbol') == 'BTC'), {})
        values.extend([('BTC.realized_30d', btc.get('realized_30')), ('BTC.implied_30d', btc.get('implied_dvol'))])
        for series, value in values:
            if number(value) is not None and number(value) < 0:
                raise ValueError('Volatility cannot be negative')
            rows.append({'series': series, 'date': utc().date().isoformat(), 'value': value,
                         'unit': 'annualized volatility percent', 'date_basis': 'capture',
                         'provider_at': provider_at.isoformat(), 'quality': 'provider-computed snapshot', 'url': url})
    return rows


def collect_once(force=False, now=None, session=requests) -> dict:
    init_db()
    moment = utc(now)
    results = {}
    for source, (_, _, hours) in SOURCES.items():
        if not hours:
            continue
        if source.startswith('cryptodata_') and not cryptodata_key():
            results[source] = {'state': 'Not configured', 'inserted': 0, 'error': None}
            continue
        with connect() as conn:
            previous = conn.execute("SELECT * FROM context_source_state WHERE source=?", (source,)).fetchone()
        if previous and not force:
            wait_hours = hours if previous["state"] == "Collected" else 1
            if moment - utc(previous["attempted_at"]) < timedelta(hours=wait_hours):
                continue
        try:
            rows = fetch_source(source, moment, session)
            if not rows or not any(number(row.get("value")) is not None for row in rows):
                raise ValueError("Source returned no usable observations")
            count = store_rows(source, rows)  # Stamp after download, not before it.
            state, error = "Collected", None
        except Exception as exc:
            count, state = 0, "Needs attention"
            error = f"{type(exc).__name__}: source unavailable or unexpected response; previous data retained."
        with connect() as conn:
            conn.execute("""INSERT INTO context_source_state
                (source,attempted_at,succeeded_at,state,error,inserted) VALUES (?,?,?,?,?,?)
                ON CONFLICT(source) DO UPDATE SET attempted_at=excluded.attempted_at,
                succeeded_at=COALESCE(excluded.succeeded_at,context_source_state.succeeded_at),
                state=excluded.state,error=excluded.error,inserted=excluded.inserted""",
                (source, moment.isoformat(), utc().isoformat() if state == "Collected" else None, state, error, count))
        results[source] = {"state": state, "inserted": count, "error": error}
    return results


def import_etf_csv(text: str, source_url: str, observed_at=None) -> int:
    """Explicit USD values; publication dates are optional provenance, not backdating."""
    if not source_url.startswith("https://"):
        raise ValueError("Provide an HTTPS source page for provenance")
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    if not {"date", "asset", "fund", "net_flow_usd"}.issubset(reader.fieldnames or []):
        raise ValueError("CSV needs date,asset,fund,net_flow_usd columns (values in USD)")
    rows = []
    for item in reader:
        asset, fund = item["asset"].strip().upper(), item["fund"].strip().upper()
        if asset not in {"BTC", "ETH"} or not fund or not fund.replace("_", "").isalnum():
            raise ValueError("Each row requires BTC or ETH and a fund ticker (or TOTAL)")
        rows.append({"date": item["date"], "series": f"{asset}.{fund}.net_flow_usd",
                     "value": item["net_flow_usd"], "unit": "USD reported net flow", "url": source_url,
                     "published_at": item.get("published_at") or None, "quality": "user-imported reported flow"})
    if not rows:
        raise ValueError("CSV contains no observations")
    return store_rows("etf_reported", rows, observed_at)


def status_frame() -> pd.DataFrame:
    init_db()
    result = []
    with connect() as conn:
        for source, (name, url, hours) in SOURCES.items():
            state = conn.execute("SELECT * FROM context_source_state WHERE source=?", (source,)).fetchone()
            metrics = conn.execute("""SELECT COUNT(*) versions,COUNT(DISTINCT series) series,
                MIN(observation_date) start,MAX(observation_date) end,MAX(first_seen_at) captured
                FROM context_observations WHERE source=?""", (source,)).fetchone()
            health = state["state"] if state else "Not collected" if hours else "CSV import available"
            if source.startswith('cryptodata_') and not cryptodata_key():
                health = 'Not configured'
            if source == "etf_holdings" and metrics["versions"] and health == "Collected":
                health = "Partial coverage; estimates"
            if state and state["succeeded_at"] and utc() - utc(state["succeeded_at"]) > timedelta(hours=max(48, hours*2)):
                health = "Stale"
            result.append({"Source": name, "Status": health, "Series": metrics["series"],
                           "From": metrics["start"], "Through": metrics["end"],
                           "Last checked": state["attempted_at"] if state else metrics["captured"],
                           "Versions": metrics["versions"], "Last error": state["error"] if state else None,
                           "Source documentation": url})
    return pd.DataFrame(result)


def series_status_frame(source: str) -> pd.DataFrame:
    current = observations(source)
    if current.empty:
        return pd.DataFrame()
    latest = current.sort_values("observation_date").groupby("series", as_index=False).tail(1).copy()
    latest["Age in calendar days"] = (pd.Timestamp.now(tz="UTC").normalize() -
        pd.to_datetime(latest.observation_date, utc=True)).dt.days
    return latest[["series", "observation_date", "value", "unit", "quality", "Age in calendar days"]].rename(
        columns={"series": "Series", "observation_date": "Latest data date", "value": "Latest value",
                 "unit": "Unit", "quality": "Limitations"}).sort_values("Series")


def collection_loop() -> None:
    while True:
        try:
            collect_once()
        except Exception as exc:
            print(f"[Context] Collection deferred: {type(exc).__name__}", flush=True)
        time.sleep(300)


if __name__ == "__main__":
    print(json.dumps(collect_once(force=True), indent=2))
