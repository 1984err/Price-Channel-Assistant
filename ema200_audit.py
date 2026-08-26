from __future__ import annotations

import pandas as pd

from market_data import fetch_hyperliquid_candles
from regime_audit import crypto_15m_trials


def _ema_state(candles: pd.DataFrame, signal_time: pd.Timestamp) -> tuple[bool | None, float | None]:
    frame = candles.copy().sort_values("time")
    frame["ema200"] = frame["close"].ewm(span=200, adjust=False, min_periods=200).mean()
    eligible = frame[pd.to_datetime(frame["time"], utc=True) <= signal_time]
    if eligible.empty or pd.isna(eligible.iloc[-1]["ema200"]):
        return None, None
    row = eligible.iloc[-1]
    return bool(float(row["close"]) > float(row["ema200"])), (float(row["close"]) / float(row["ema200"]) - 1) * 100


def lower_boundary_ema200_audit() -> tuple[pd.DataFrame, pd.DataFrame]:
    """Reconstruct 4h and daily EMA200 regime at each independent lower-boundary trial."""
    trials = crypto_15m_trials()
    trials = trials[trials.boundary.eq("Lower")].copy()
    cache: dict[tuple[str, str], pd.DataFrame] = {}
    rows: list[dict] = []
    errors: list[dict] = []

    for ticker, sample in trials.groupby("ticker"):
        try:
            for timeframe in ("4h", "1d"):
                cache[(ticker, timeframe)] = fetch_hyperliquid_candles(ticker, timeframe, limit=1000)
        except Exception as exc:
            errors.append({"ticker": ticker, "error": str(exc)})
            continue

        for trial in sample.itertuples():
            signal_time = pd.to_datetime(trial.signal_time, utc=True)
            above_4h, distance_4h = _ema_state(cache[(ticker, "4h")], signal_time)
            above_1d, distance_1d = _ema_state(cache[(ticker, "1d")], signal_time)
            rows.append({
                "ticker": ticker,
                "signal_time": signal_time,
                "result": trial.result,
                "gross_r": trial.gross_r,
                "above_4h_ema200": above_4h,
                "above_1d_ema200": above_1d,
                "distance_4h_ema200_pct": distance_4h,
                "distance_1d_ema200_pct": distance_1d,
                "channel_fit": trial.channel_fit,
                "channel_touches": trial.channel_touches,
                "asset_return_1h_pct": trial.asset_return_1h_pct,
                "extension_ema20_atr": trial.extension_ema20_atr,
                "book_imbalance": trial.book_imbalance,
                "open_interest_change_pct": trial.open_interest_change_pct,
            })

    return pd.DataFrame(rows), pd.DataFrame(errors)


def summarize(frame: pd.DataFrame) -> pd.DataFrame:
    if frame.empty:
        return pd.DataFrame(columns=["regime", "n", "wins", "win_rate", "average_r"])
    rows = []
    regimes = {
        "Above both": frame.above_4h_ema200.eq(True) & frame.above_1d_ema200.eq(True),
        "Above daily only": frame.above_4h_ema200.eq(False) & frame.above_1d_ema200.eq(True),
        "Above 4h only": frame.above_4h_ema200.eq(True) & frame.above_1d_ema200.eq(False),
        "Below both": frame.above_4h_ema200.eq(False) & frame.above_1d_ema200.eq(False),
    }
    for name, mask in regimes.items():
        sample = frame[mask]
        rows.append({
            "regime": name,
            "n": len(sample),
            "wins": int(sample.result.eq("Win").sum()),
            "win_rate": float(sample.result.eq("Win").mean()) if len(sample) else None,
            "average_r": float(sample.gross_r.mean()) if len(sample) else None,
        })
    return pd.DataFrame(rows)


if __name__ == "__main__":
    observations, failures = lower_boundary_ema200_audit()
    print(summarize(observations).to_string(index=False))
    print(f"\ncovered={len(observations)} failures={len(failures)}")
    if not failures.empty:
        print(failures.to_string(index=False))
    if not observations.empty:
        print("\nCHANNEL QUALITY + EMA REGIME")
        fit = pd.to_numeric(observations.channel_fit, errors="coerce")
        quality = fit.ge(83.93)
        regimes = {
            "Good fit; above either EMA200": quality & (
                observations.above_4h_ema200.eq(True) | observations.above_1d_ema200.eq(True)
            ),
            "Good fit; below both EMA200": quality & observations.above_4h_ema200.eq(False) & observations.above_1d_ema200.eq(False),
            "Poor fit": ~quality,
        }
        for name, mask in regimes.items():
            sample = observations[mask]
            print(name, {"n": len(sample), "win_rate": sample.result.eq("Win").mean(), "average_r": sample.gross_r.mean()})
