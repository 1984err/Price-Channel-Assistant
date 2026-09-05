from __future__ import annotations

from datetime import datetime, timezone
import json
from typing import Any, Callable

import pandas as pd

import journal
from analysis_engine import prepare
from market_data import fetch_hyperliquid_candles_range
from strategy_engine import ensure_core_strategy
from validation_engine import _boundary_at


AUDIT_VERSION = "barrier-reclaim-v1"
LOOKBACK_BARS = 20
OUTWARD_FAILURE_ATR = .55
HORIZON_BARS = {"15m": 48, "4h": 42}
COOLDOWN_BARS = {"15m": 16, "4h": 6}
OUTPUT_FILE = journal.DATA_DIR / "barrier-reclaim-audit.json"


def channel_events() -> pd.DataFrame:
    strategy_id = ensure_core_strategy()
    with journal._connect() as conn:
        return pd.read_sql_query(
            """SELECT t.id trial_id,t.ticker,t.asset_class,t.timeframe,t.boundary,t.signal_time,
                      e.zone_center,e.reference_atr,e.channel_json
               FROM strategy_trials t JOIN passive_events e ON e.id=t.passive_event_id
               WHERE t.strategy_id=? AND t.independent=1 AND t.timeframe IN ('15m','4h')
                 AND e.outcome IN ('strong rejection','break then rejected','strong breakthrough')
               ORDER BY t.ticker,t.timeframe,t.signal_time""",
            conn, params=(strategy_id,),
        )


def fetch_histories(events: pd.DataFrame,
                    fetcher: Callable[[str, str, pd.Timestamp, pd.Timestamp], pd.DataFrame]
                    = fetch_hyperliquid_candles_range) -> tuple[dict[tuple[str, str], pd.DataFrame], list[str]]:
    widths = {"15m": pd.Timedelta(minutes=15), "4h": pd.Timedelta(hours=4)}
    histories: dict[tuple[str, str], pd.DataFrame] = {}
    errors: list[str] = []
    for (ticker, timeframe), group in events.groupby(["ticker", "timeframe"]):
        signals = pd.to_datetime(group.signal_time, utc=True, format="mixed")
        start = signals.min() - widths[timeframe] * (LOOKBACK_BARS + 3)
        end = signals.max() + widths[timeframe] * (HORIZON_BARS[timeframe] + 3)
        try:
            candles = fetcher(str(ticker), str(timeframe), start, end)
            if candles.empty:
                continue
            frame = prepare(candles).sort_values("time").reset_index(drop=True)
            typical = (frame.high.astype(float) + frame.low.astype(float) + frame.close.astype(float)) / 3
            volume = frame.volume.astype(float)
            frame["vwap"] = ((typical * volume).rolling(LOOKBACK_BARS).sum()
                             / volume.rolling(LOOKBACK_BARS).sum().replace(0, float("nan")))
            frame["twap"] = typical.rolling(LOOKBACK_BARS).mean()
            histories[(str(ticker), str(timeframe))] = frame
        except Exception as exc:
            errors.append(f"{ticker} {timeframe}: {exc}")
    return histories, errors


def _outside(price: float, barrier: float, side: str) -> bool:
    return price < barrier if side == "Lower" else price > barrier


def _reclaimed(price: float, barrier: float, side: str) -> bool:
    return price >= barrier if side == "Lower" else price <= barrier


def _failed(price: float, crossing_price: float, atr: float, side: str) -> bool:
    return (price <= crossing_price - OUTWARD_FAILURE_ATR * atr if side == "Lower"
            else price >= crossing_price + OUTWARD_FAILURE_ATR * atr)


def _evaluate(frame: pd.DataFrame, crossing_index: int, side: str,
              barrier_at: Callable[[int], float | None]) -> tuple[str, int | None]:
    crossing_price = float(frame.iloc[crossing_index].close)
    atr = max(float(frame.iloc[crossing_index].atr), 1e-12)
    horizon = HORIZON_BARS[str(frame.attrs["timeframe"])]
    for offset, index in enumerate(range(crossing_index + 1, min(len(frame), crossing_index + horizon + 1)), 1):
        price = float(frame.iloc[index].close)
        barrier = barrier_at(index)
        if barrier is not None and _reclaimed(price, float(barrier), side):
            return "Reclaimed", offset
        if _failed(price, crossing_price, atr, side):
            return "Continued outward", offset
    return "Unresolved", None


def moving_average_crossings(histories: dict[tuple[str, str], pd.DataFrame],
                             events: pd.DataFrame) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    spans = events.groupby(["ticker", "timeframe"]).signal_time.agg(["min", "max"])
    for (ticker, timeframe), frame in histories.items():
        frame = frame.copy()
        frame.attrs["timeframe"] = timeframe
        span = spans.loc[(ticker, timeframe)]
        first = pd.to_datetime(span["min"], utc=True, format="mixed")
        last = pd.to_datetime(span["max"], utc=True, format="mixed")
        last_used: dict[tuple[str, str], int] = {}
        for index in range(LOOKBACK_BARS, len(frame) - 1):
            when = pd.to_datetime(frame.iloc[index].time, utc=True)
            if when < first or when > last:
                continue
            for barrier_name in ("vwap", "twap"):
                current_barrier = frame.iloc[index][barrier_name]
                previous_barrier = frame.iloc[index - 1][barrier_name]
                if pd.isna(current_barrier) or pd.isna(previous_barrier):
                    continue
                for side in ("Lower", "Upper"):
                    crossed = (not _outside(float(frame.iloc[index - 1].close), float(previous_barrier), side)
                               and _outside(float(frame.iloc[index].close), float(current_barrier), side))
                    key = (barrier_name, side)
                    if not crossed or index - last_used.get(key, -10_000) < COOLDOWN_BARS[timeframe]:
                        continue
                    last_used[key] = index
                    result, bars = _evaluate(
                        frame, index, side,
                        lambda future_index, name=barrier_name: float(frame.iloc[future_index][name])
                        if pd.notna(frame.iloc[future_index][name]) else None,
                    )
                    rows.append({"ticker": ticker, "timeframe": timeframe, "side": side,
                                 "barrier": barrier_name.upper(), "crossed_at": when.isoformat(),
                                 "result": result, "bars_to_result": bars})
    return rows


def channel_departures(events: pd.DataFrame,
                       histories: dict[tuple[str, str], pd.DataFrame]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for event in events.itertuples():
        frame = histories.get((str(event.ticker), str(event.timeframe)))
        if frame is None or frame.empty:
            continue
        frame = frame.copy()
        frame.attrs["timeframe"] = str(event.timeframe)
        signal = pd.to_datetime(event.signal_time, utc=True, format="mixed")
        indices = frame.index[pd.to_datetime(frame.time, utc=True) >= signal].tolist()
        if not indices:
            continue
        try:
            channel = json.loads(event.channel_json or "{}")
        except (json.JSONDecodeError, TypeError):
            channel = {}

        def barrier_at(index: int) -> float | None:
            if channel:
                projected = _boundary_at(channel, pd.to_datetime(frame.iloc[index].time, utc=True), str(event.boundary))
                if projected is not None:
                    return float(projected)
            return float(event.zone_center)

        crossing_index = None
        start = indices[0]
        previous_inside = True
        for index in range(start, min(len(frame), start + 5)):
            barrier = barrier_at(index)
            if barrier is None:
                continue
            outside = _outside(float(frame.iloc[index].close), barrier, str(event.boundary))
            if outside and previous_inside:
                crossing_index = index
                break
            previous_inside = not outside
        if crossing_index is None:
            continue
        result, bars = _evaluate(frame, crossing_index, str(event.boundary), barrier_at)
        rows.append({"ticker": event.ticker, "timeframe": event.timeframe, "side": event.boundary,
                     "barrier": "Channel", "crossed_at": pd.to_datetime(frame.iloc[crossing_index].time, utc=True).isoformat(),
                     "result": result, "bars_to_result": bars})
    return rows


def summarize(events: pd.DataFrame) -> list[dict[str, Any]]:
    summaries: list[dict[str, Any]] = []
    if events.empty:
        return summaries
    for (timeframe, side, barrier), frame in events.groupby(["timeframe", "side", "barrier"]):
        decisive = frame[frame.result.ne("Unresolved")]
        reclaimed = frame.result.eq("Reclaimed")
        summaries.append({
            "timeframe": timeframe, "side": side, "barrier": barrier,
            "crossings": len(frame), "markets": int(frame.ticker.nunique()),
            "days": int(pd.to_datetime(frame.crossed_at, utc=True, format="mixed").dt.date.nunique()),
            "reclaimed": int(reclaimed.sum()),
            "continued_outward": int(frame.result.eq("Continued outward").sum()),
            "unresolved": int(frame.result.eq("Unresolved").sum()),
            "reclaim_rate_all": float(reclaimed.mean()),
            "reclaim_rate_decisive": float(decisive.result.eq("Reclaimed").mean()) if len(decisive) else None,
            "median_bars_to_result": float(pd.to_numeric(frame.bars_to_result, errors="coerce").median()),
        })
    return summaries


def run_audit(fetcher: Callable[[str, str, pd.Timestamp, pd.Timestamp], pd.DataFrame]
              = fetch_hyperliquid_candles_range) -> dict[str, Any]:
    channels = channel_events()
    histories, errors = fetch_histories(channels, fetcher)
    observations = pd.DataFrame(moving_average_crossings(histories, channels)
                                + channel_departures(channels, histories))
    report = {
        "version": AUDIT_VERSION, "created_at": datetime.now(timezone.utc).isoformat(),
        "definition": "Close crosses outside a moving barrier; reclaim must occur before another 0.55 ATR outward move.",
        "channel_events": len(channels), "observed_crossings": len(observations),
        "market_fetch_errors": errors, "summaries": summarize(observations),
        "warning": "Exploratory historical comparison. Different event frequencies and correlated market days prevent causal claims.",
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
