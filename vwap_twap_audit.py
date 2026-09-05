from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any, Callable

import pandas as pd

import journal
from analysis_engine import prepare
from market_data import fetch_hyperliquid_candles_range
from strategy_engine import ensure_core_strategy


LOOKBACK_BARS = 20
AUDIT_VERSION = "vwap-twap-location-v1"
OUTPUT_FILE = journal.DATA_DIR / "vwap-twap-location-audit.json"


def independent_boundary_events() -> pd.DataFrame:
    strategy_id = ensure_core_strategy()
    with journal._connect() as conn:
        return pd.read_sql_query(
            """SELECT t.id trial_id,t.ticker,t.asset_class,t.timeframe,t.boundary,t.signal_time,
                      e.zone_center,e.reference_atr,e.outcome,e.source
               FROM strategy_trials t JOIN passive_events e ON e.id=t.passive_event_id
               WHERE t.strategy_id=? AND t.independent=1 AND t.timeframe IN ('15m','4h')
                 AND e.outcome IN ('strong rejection','break then rejected','strong breakthrough')
               ORDER BY t.ticker,t.timeframe,t.signal_time""",
            conn, params=(strategy_id,),
        )


def _market_history(events: pd.DataFrame,
                    fetcher: Callable[[str, str, pd.Timestamp, pd.Timestamp], pd.DataFrame]) -> tuple[dict[tuple[str, str], pd.DataFrame], list[str]]:
    history: dict[tuple[str, str], pd.DataFrame] = {}
    errors: list[str] = []
    widths = {"15m": pd.Timedelta(minutes=15), "4h": pd.Timedelta(hours=4)}
    for (ticker, timeframe), group in events.groupby(["ticker", "timeframe"]):
        parsed = pd.to_datetime(group.signal_time, utc=True, format="mixed")
        first = parsed.min() - widths[timeframe] * (LOOKBACK_BARS + 5)
        last = parsed.max() + widths[timeframe]
        try:
            candles = fetcher(str(ticker), str(timeframe), first, last)
            if not candles.empty:
                history[(str(ticker), str(timeframe))] = prepare(candles)
        except Exception as exc:
            errors.append(f"{ticker} {timeframe}: {exc}")
    return history, errors


def calculate_locations(events: pd.DataFrame, history: dict[tuple[str, str], pd.DataFrame]) -> pd.DataFrame:
    rows: list[dict[str, Any]] = []
    for event in events.itertuples():
        candles = history.get((str(event.ticker), str(event.timeframe)))
        if candles is None or candles.empty:
            continue
        signal = pd.to_datetime(event.signal_time, utc=True, format="mixed")
        signal_ms = int(signal.timestamp() * 1000)
        prior = candles[pd.to_numeric(candles.close_time, errors="coerce") <= signal_ms].tail(LOOKBACK_BARS)
        if len(prior) < LOOKBACK_BARS:
            continue
        typical = (prior.high.astype(float) + prior.low.astype(float) + prior.close.astype(float)) / 3
        volume = prior.volume.astype(float)
        if float(volume.sum()) <= 0:
            continue
        vwap = float((typical * volume).sum() / volume.sum())
        twap = float(typical.mean())
        atr = max(float(event.reference_atr or prior.atr.iloc[-1]), 1e-12)
        boundary = float(event.zone_center)
        sign = 1.0 if str(event.boundary).lower() == "lower" else -1.0
        vwap_inward_atr = sign * (vwap - boundary) / atr
        twap_inward_atr = sign * (twap - boundary) / atr
        rows.append({
            "trial_id": int(event.trial_id), "ticker": event.ticker,
            "asset_class": event.asset_class, "timeframe": event.timeframe,
            "boundary": event.boundary, "signal_time": signal.isoformat(),
            "outcome": event.outcome,
            "reaction": "Bounce" if event.outcome in {"strong rejection", "break then rejected"} else "Break",
            "vwap": vwap, "twap": twap,
            "vwap_inward_atr": vwap_inward_atr, "twap_inward_atr": twap_inward_atr,
            "vwap_inside_channel": vwap_inward_atr > 0,
            "twap_inside_channel": twap_inward_atr > 0,
            "both_inside_channel": vwap_inward_atr > 0 and twap_inward_atr > 0,
            "vwap_twap_agree": (vwap_inward_atr > 0) == (twap_inward_atr > 0),
        })
    return pd.DataFrame(rows)


def _rate(frame: pd.DataFrame, selector: pd.Series) -> dict[str, Any]:
    selected = frame[selector]
    return {"n": len(selected), "bounce_rate": float(selected.reaction.eq("Bounce").mean()) if len(selected) else None}


def summarize(locations: pd.DataFrame) -> list[dict[str, Any]]:
    summaries: list[dict[str, Any]] = []
    if locations.empty:
        return summaries
    for (timeframe, boundary), frame in locations.groupby(["timeframe", "boundary"]):
        outcome = frame.reaction.eq("Bounce").astype(float)
        summaries.append({
            "timeframe": timeframe, "boundary": boundary, "events": len(frame),
            "markets": int(frame.ticker.nunique()),
            "days": int(pd.to_datetime(frame.signal_time, utc=True, format="mixed").dt.date.nunique()),
            "overall_bounce_rate": float(outcome.mean()),
            "vwap_inside": _rate(frame, frame.vwap_inside_channel),
            "vwap_outside": _rate(frame, ~frame.vwap_inside_channel),
            "twap_inside": _rate(frame, frame.twap_inside_channel),
            "twap_outside": _rate(frame, ~frame.twap_inside_channel),
            "both_inside": _rate(frame, frame.both_inside_channel),
            "not_both_inside": _rate(frame, ~frame.both_inside_channel),
            "vwap_distance_correlation": float(frame.vwap_inward_atr.corr(outcome)) if len(frame) >= 3 else None,
            "twap_distance_correlation": float(frame.twap_inward_atr.corr(outcome)) if len(frame) >= 3 else None,
            "bounce_median_vwap_inward_atr": float(frame.loc[outcome.eq(1), "vwap_inward_atr"].median()),
            "break_median_vwap_inward_atr": float(frame.loc[outcome.eq(0), "vwap_inward_atr"].median()),
            "bounce_median_twap_inward_atr": float(frame.loc[outcome.eq(1), "twap_inward_atr"].median()),
            "break_median_twap_inward_atr": float(frame.loc[outcome.eq(0), "twap_inward_atr"].median()),
        })
    return summaries


def run_audit(fetcher: Callable[[str, str, pd.Timestamp, pd.Timestamp], pd.DataFrame] = fetch_hyperliquid_candles_range) -> dict[str, Any]:
    events = independent_boundary_events()
    history, errors = _market_history(events, fetcher)
    locations = calculate_locations(events, history)
    report = {
        "version": AUDIT_VERSION,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "definition": f"{LOOKBACK_BARS}-bar typical-price VWAP and TWAP using only candles completed before contact",
        "eligible_events": len(events), "analyzed_events": len(locations),
        "missing_events": len(events) - len(locations), "market_fetch_errors": errors,
        "summaries": summarize(locations),
        "warning": "Exploratory correlation audit. It does not establish causality or authorize an alert rule.",
    }
    journal.DATA_DIR.mkdir(exist_ok=True)
    OUTPUT_FILE.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


def latest_report() -> dict[str, Any] | None:
    try:
        return json.loads(OUTPUT_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


if __name__ == "__main__":
    print(json.dumps(run_audit(), indent=2))
