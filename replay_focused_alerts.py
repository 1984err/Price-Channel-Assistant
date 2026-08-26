from __future__ import annotations

import sqlite3

import pandas as pd

from focused_channels import assess_lower_channel
from journal import DB_PATH
from market_data import fetch_hyperliquid_candles


ASSETS = ("CRV", "PUMP", "BTC", "XMR", "KPEPE")


def latest_old_alerts() -> pd.DataFrame:
    placeholders = ",".join("?" for _ in ASSETS)
    with sqlite3.connect(DB_PATH) as conn:
        frame = pd.read_sql_query(
            f"""SELECT d.sent_at,e.ticker,e.id AS event_id
                FROM telegram_alert_deliveries d
                JOIN passive_events e ON e.id=d.event_id
                WHERE UPPER(e.ticker) IN ({placeholders}) AND e.zone_side='Lower' AND e.timeframes='15m'
                ORDER BY d.sent_at DESC""",
            conn, params=ASSETS,
        )
    return frame.drop_duplicates("ticker", keep="first")


def _project(channel, time: pd.Timestamp) -> float:
    first_time, second_time = pd.Timestamp(channel.anchor1_time), pd.Timestamp(channel.anchor2_time)
    elapsed = (second_time - first_time).total_seconds()
    slope = (channel.anchor2_price - channel.anchor1_price) / elapsed
    return channel.anchor1_price + slope * (time - first_time).total_seconds()


def replay() -> pd.DataFrame:
    rows = []
    for alert in latest_old_alerts().itertuples():
        symbol = "kPEPE" if str(alert.ticker).upper() == "KPEPE" else str(alert.ticker)
        candles = fetch_hyperliquid_candles(symbol, "15m", limit=500)
        sent = pd.to_datetime(alert.sent_at, utc=True)
        historical = candles[pd.to_datetime(candles.close_time, unit="ms", utc=True) <= sent].copy()
        channel = assess_lower_channel(str(alert.ticker), historical)
        if channel is None:
            rows.append({"asset": alert.ticker, "sent_at": sent, "line_detected": False,
                         "result": "No lower channel was mechanically detected"})
            continue
        if channel.phase == "Broken":
            rows.append({"asset": alert.ticker, "sent_at": sent, "quality": channel.quality,
                         "touches": channel.touches, "fake_percentile": channel.fake_line_percentile,
                         "line_detected": True, "result": "Line was already broken at the observation time"})
            continue
        future = candles[pd.to_datetime(candles.close_time, unit="ms", utc=True) > sent].copy()
        touched = channel.phase == "At boundary"
        outcome = "No confirmed return inside was observed"
        for candle in future.itertuples():
            boundary = _project(channel, pd.Timestamp(candle.time))
            if not touched and float(candle.low) <= boundary + .20 * channel.atr:
                touched = True
            if touched and float(candle.close) >= boundary + .20 * channel.atr:
                outcome = "Would have alerted after the return inside"
                break
            if touched and float(candle.close) < boundary - .55 * channel.atr:
                outcome = "Touched, then accepted below; no alert"
                break
        rows.append({"asset": alert.ticker, "sent_at": sent, "quality": channel.quality,
                     "touches": channel.touches, "fake_percentile": channel.fake_line_percentile,
                     "line_detected": True, "result": outcome})
    return pd.DataFrame(rows).sort_values("sent_at", ascending=False)


if __name__ == "__main__":
    print(replay().to_string(index=False))
