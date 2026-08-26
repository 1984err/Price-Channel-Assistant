from __future__ import annotations

import json

import pandas as pd

import journal
from canonical_research import build_regime, update_trades


def candles(start="2026-08-20T00:00:00Z", count=130, price=100.0):
    times = pd.date_range(start, periods=count, freq="15min", tz="UTC")
    return pd.DataFrame({"time": times, "open": price, "high": price + .2,
                         "low": price - .2, "close": price, "volume": 1000.0})


def test_regime_is_frozen_from_past_frames_only():
    fast = candles()
    four = fast.assign(time=pd.date_range("2026-06-01", periods=len(fast), freq="4h", tz="UTC"))
    daily = fast.assign(time=pd.date_range("2026-01-01", periods=len(fast), freq="1D", tz="UTC"))
    regime = build_regime({"15m": fast, "4h": four, "1d": daily},
                          {"recent_taker_buy_sell_ratio": 1.2}, {"Channel": {"fit_score": 91}})
    assert regime["channel_fit"] == 91
    assert regime["taker_buy_sell_ratio"] == 1.2
    assert "asset_return_24h_pct" in regime


def test_fixed_trade_uses_first_completed_candle_and_marks_ambiguous(tmp_path, monkeypatch):
    monkeypatch.setattr(journal, "DATA_DIR", tmp_path)
    monkeypatch.setattr(journal, "DB_PATH", tmp_path / "test.db")
    journal.init_db()
    with journal._connect() as conn:
        conn.execute("""INSERT INTO passive_events
          (fingerprint,ticker,started_at,last_seen,zone_side,zone_low,zone_high,zone_center,
           reference_atr,agreement,timeframes,directions,status,source,asset_class)
          VALUES ('e','BTC','2026-08-20T00:01:00+00:00','2026-08-20T00:01:00+00:00',
          'Lower',99,101,100,1,1,'15m','Bullish','active','live','crypto')""")
        conn.execute("""INSERT INTO canonical_boundary_trades
          (passive_event_id,ticker,asset_class,timeframe,boundary,direction,signal_time,
           evaluation_start,entry_price,target_price,stop_price,regime_json)
          VALUES (1,'BTC','crypto','15m','Lower','LONG','2026-08-20T00:01:00+00:00',
          '2026-08-20T00:15:00+00:00',100,102,99,?)""", (json.dumps({}),))
    frame = pd.DataFrame([
        {"time": pd.Timestamp("2026-08-20T00:00:00Z"), "high": 103, "low": 98, "close": 100},
        {"time": pd.Timestamp("2026-08-20T00:15:00Z"), "high": 102.5, "low": 98.5, "close": 100},
    ])
    assert update_trades("BTC", frame) == 1
    with journal._connect() as conn:
        row = conn.execute("SELECT result,ambiguous FROM canonical_boundary_trades").fetchone()
    assert row["result"] == "Ambiguous"
    assert row["ambiguous"] == 1
