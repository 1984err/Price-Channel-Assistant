from __future__ import annotations

from datetime import datetime, timezone
import json
from typing import Any, Callable

import numpy as np
import pandas as pd

import journal
from barrier_reclaim_audit import (
    COOLDOWN_BARS, HORIZON_BARS, LOOKBACK_BARS, OUTWARD_FAILURE_ATR,
    channel_events, fetch_histories,
)
from market_data import fetch_hyperliquid_candles_range
from validation_engine import _boundary_at


AUDIT_VERSION = "vwap-channel-deep-v1"
OUTPUT_FILE = journal.DATA_DIR / "vwap-channel-deep-audit.json"
PRIOR_REJECTION_BARS = {"15m": 12, "4h": 6}
FLOW_TOLERANCE_SECONDS = 120


def _outside(price: float, barrier: float, side: str) -> bool:
    return price < barrier if side == "Lower" else price > barrier


def _reclaimed(price: float, barrier: float, side: str) -> bool:
    return price >= barrier if side == "Lower" else price <= barrier


def _continued(price: float, crossing: float, atr: float, side: str) -> bool:
    return (price <= crossing - OUTWARD_FAILURE_ATR * atr if side == "Lower"
            else price >= crossing + OUTWARD_FAILURE_ATR * atr)


def _outcome(frame: pd.DataFrame, index: int, side: str,
             barrier_at: Callable[[int], float | None]) -> tuple[str, int | None]:
    crossing, atr = float(frame.iloc[index].close), max(float(frame.iloc[index].atr), 1e-12)
    for offset, future in enumerate(
        range(index + 1, min(len(frame), index + HORIZON_BARS[str(frame.attrs["timeframe"])] + 1)), 1
    ):
        barrier = barrier_at(future)
        close = float(frame.iloc[future].close)
        if barrier is not None and _reclaimed(close, float(barrier), side):
            return "Reclaimed", offset
        if _continued(close, crossing, atr, side):
            return "Continued outward", offset
    return "Unresolved", None


def _channel_crossings(events: pd.DataFrame,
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

        def barrier_at(i: int) -> float | None:
            projected = _boundary_at(channel, pd.to_datetime(frame.iloc[i].time, utc=True), str(event.boundary)) if channel else None
            return float(projected if projected is not None else event.zone_center)

        crossing = None
        previous_outside = False
        for i in range(indices[0], min(len(frame), indices[0] + 5)):
            barrier = barrier_at(i)
            outside = barrier is not None and _outside(float(frame.iloc[i].close), float(barrier), str(event.boundary))
            if outside and not previous_outside:
                crossing = i
                break
            previous_outside = bool(outside)
        if crossing is None:
            continue
        result, bars = _outcome(frame, crossing, str(event.boundary), barrier_at)
        rows.append({"ticker": str(event.ticker), "timeframe": str(event.timeframe),
                     "side": str(event.boundary), "barrier": "Channel", "index": crossing,
                     "crossed_at": pd.to_datetime(frame.iloc[crossing].time, utc=True).isoformat(),
                     "result": result, "bars_to_result": bars})
    return rows


def _ma_crossings(events: pd.DataFrame,
                  histories: dict[tuple[str, str], pd.DataFrame]) -> list[dict[str, Any]]:
    spans = events.groupby(["ticker", "timeframe"]).signal_time.agg(["min", "max"])
    rows: list[dict[str, Any]] = []
    for (ticker, timeframe), source in histories.items():
        frame = source.copy(); frame.attrs["timeframe"] = timeframe
        span = spans.loc[(ticker, timeframe)]
        first, last = (pd.to_datetime(span[k], utc=True, format="mixed") for k in ("min", "max"))
        used: dict[tuple[str, str], int] = {}
        for i in range(LOOKBACK_BARS, len(frame) - 1):
            when = pd.to_datetime(frame.iloc[i].time, utc=True)
            if not first <= when <= last:
                continue
            for name in ("vwap", "twap"):
                if pd.isna(frame.iloc[i][name]) or pd.isna(frame.iloc[i - 1][name]):
                    continue
                for side in ("Lower", "Upper"):
                    crossed = (not _outside(float(frame.iloc[i - 1].close), float(frame.iloc[i - 1][name]), side)
                               and _outside(float(frame.iloc[i].close), float(frame.iloc[i][name]), side))
                    key = (name, side)
                    if not crossed or i - used.get(key, -10000) < COOLDOWN_BARS[timeframe]:
                        continue
                    used[key] = i
                    result, bars = _outcome(
                        frame, i, side,
                        lambda j, n=name: None if pd.isna(frame.iloc[j][n]) else float(frame.iloc[j][n]),
                    )
                    rows.append({"ticker": ticker, "timeframe": timeframe, "side": side,
                                 "barrier": name.upper(), "index": i, "crossed_at": when.isoformat(),
                                 "result": result, "bars_to_result": bars})
    return rows


def _prior_rejection(frame: pd.DataFrame, crossing: int, side: str, name: str) -> bool:
    """Touch the average from the channel-facing side, close away, and never reclaim before failure."""
    start = max(LOOKBACK_BARS, crossing - PRIOR_REJECTION_BARS[str(frame.attrs["timeframe"])])
    for i in range(start, crossing):
        average = float(frame.iloc[i][name])
        atr = max(float(frame.iloc[i].atr), 1e-12)
        if side == "Lower":
            touched = float(frame.iloc[i].high) >= average - .05 * atr
            rejected = float(frame.iloc[i].close) < average
            stayed_away = all(float(frame.iloc[j].close) < float(frame.iloc[j][name]) for j in range(i + 1, crossing + 1))
        else:
            touched = float(frame.iloc[i].low) <= average + .05 * atr
            rejected = float(frame.iloc[i].close) > average
            stayed_away = all(float(frame.iloc[j].close) > float(frame.iloc[j][name]) for j in range(i + 1, crossing + 1))
        if touched and rejected and stayed_away:
            return True
    return False


def failed_channel_prior_rejections(channel_rows: list[dict[str, Any]],
                                    histories: dict[tuple[str, str], pd.DataFrame]) -> list[dict[str, Any]]:
    output = []
    for row in channel_rows:
        if row["result"] != "Continued outward":
            continue
        frame = histories[(row["ticker"], row["timeframe"])].copy()
        frame.attrs["timeframe"] = row["timeframe"]
        vwap = _prior_rejection(frame, row["index"], row["side"], "vwap")
        twap = _prior_rejection(frame, row["index"], row["side"], "twap")
        output.append({**{k: row[k] for k in ("ticker", "timeframe", "side", "crossed_at")},
                       "prior_vwap_rejection": vwap, "prior_twap_rejection": twap})
    return output


def summarize_prior(rows: pd.DataFrame) -> list[dict[str, Any]]:
    output = []
    if rows.empty:
        return output
    for (timeframe, side), group in rows.groupby(["timeframe", "side"]):
        v, t = group.prior_vwap_rejection, group.prior_twap_rejection
        output.append({"timeframe": timeframe, "side": side, "substantial_channel_failures": len(group),
                       "prior_vwap_rejections": int(v.sum()), "prior_vwap_rate": float(v.mean()),
                       "prior_twap_rejections": int(t.sum()), "prior_twap_rate": float(t.mean()),
                       "prior_either": int((v | t).sum()), "prior_either_rate": float((v | t).mean()),
                       "prior_both": int((v & t).sum()), "prior_both_rate": float((v & t).mean())})
    return output


def vwap_band_excursions(events: pd.DataFrame,
                         histories: dict[tuple[str, str], pd.DataFrame]) -> list[dict[str, Any]]:
    spans = events.groupby(["ticker", "timeframe"]).signal_time.agg(["min", "max"])
    rows = []
    for (ticker, timeframe), source in histories.items():
        frame = source.copy(); frame.attrs["timeframe"] = timeframe
        typical = (frame.high.astype(float) + frame.low.astype(float) + frame.close.astype(float)) / 3
        volume = frame.volume.astype(float)
        vwap = (typical.mul(volume).rolling(LOOKBACK_BARS).sum()
                / volume.rolling(LOOKBACK_BARS).sum().replace(0, np.nan))
        variance = ((typical.sub(vwap).pow(2).mul(volume)).rolling(LOOKBACK_BARS).sum()
                    / volume.rolling(LOOKBACK_BARS).sum().replace(0, np.nan))
        frame["vwap_line"], frame["lower_band"] = vwap, vwap - variance.pow(.5)
        first = pd.to_datetime(spans.loc[(ticker, timeframe), "min"], utc=True, format="mixed")
        last = pd.to_datetime(spans.loc[(ticker, timeframe), "max"], utc=True, format="mixed")
        last_used = -10000
        for i in range(LOOKBACK_BARS, len(frame) - 1):
            when = pd.to_datetime(frame.iloc[i].time, utc=True)
            if not first <= when <= last or pd.isna(frame.iloc[i].lower_band):
                continue
            crossed = (float(frame.iloc[i - 1].close) >= float(frame.iloc[i - 1].lower_band)
                       and float(frame.iloc[i].close) < float(frame.iloc[i].lower_band))
            if not crossed or i - last_used < COOLDOWN_BARS[timeframe]:
                continue
            last_used = i
            atr = max(float(frame.iloc[i].atr), 1e-12)
            band = float(frame.iloc[i].lower_band)
            deepest = band
            rebound_bar = None
            for offset, j in enumerate(range(i + 1, min(len(frame), i + HORIZON_BARS[timeframe] + 1)), 1):
                deepest = min(deepest, float(frame.iloc[j].low))
                if float(frame.iloc[j].close) >= float(frame.iloc[j].vwap_line):
                    rebound_bar = offset
                    break
            rows.append({"ticker": ticker, "timeframe": timeframe, "crossed_at": when.isoformat(),
                         "rebounded_to_vwap": rebound_bar is not None, "bars_to_vwap": rebound_bar,
                         "max_below_band_atr": (band - deepest) / atr,
                         "max_below_band_pct": (band - deepest) / band * 100})
    return rows


def summarize_excursions(rows: pd.DataFrame) -> list[dict[str, Any]]:
    output = []
    if rows.empty:
        return output
    for timeframe, group in rows.groupby("timeframe"):
        recovered = group[group.rebounded_to_vwap]
        output.append({"timeframe": timeframe, "lower_band_breaks": len(group),
                       "returned_to_vwap": len(recovered), "return_rate": float(group.rebounded_to_vwap.mean()),
                       "never_returned_within_horizon": int((~group.rebounded_to_vwap).sum()),
                       "horizon_bars": HORIZON_BARS[timeframe],
                       "rebound_excursion_atr_median": float(recovered.max_below_band_atr.median()) if len(recovered) else None,
                       "rebound_excursion_atr_p75": float(recovered.max_below_band_atr.quantile(.75)) if len(recovered) else None,
                       "rebound_excursion_atr_p90": float(recovered.max_below_band_atr.quantile(.90)) if len(recovered) else None,
                       "rebound_excursion_pct_median": float(recovered.max_below_band_pct.median()) if len(recovered) else None,
                       "rebound_excursion_pct_p75": float(recovered.max_below_band_pct.quantile(.75)) if len(recovered) else None,
                       "rebound_excursion_pct_p90": float(recovered.max_below_band_pct.quantile(.90)) if len(recovered) else None})
    return output


def _flow_snapshots() -> pd.DataFrame:
    with journal._connect() as conn:
        frame = pd.read_sql_query("SELECT ticker,captured_at,extras_json FROM market_snapshots ORDER BY ticker,captured_at", conn)
    if frame.empty:
        return frame
    records = []
    for row in frame.itertuples():
        try:
            context = json.loads(row.extras_json or "{}")
        except (json.JSONDecodeError, TypeError):
            context = {}
        records.append({"ticker": row.ticker, "flow_at": row.captured_at, **context})
    return pd.DataFrame(records)


def _auc(values: pd.Series, labels: pd.Series) -> float | None:
    valid = values.notna() & labels.notna()
    x, y = values[valid].astype(float), labels[valid].astype(bool)
    n1, n0 = int(y.sum()), int((~y).sum())
    if n1 < 3 or n0 < 3:
        return None
    ranks = x.rank(method="average")
    auc = (float(ranks[y].sum()) - n1 * (n1 + 1) / 2) / (n1 * n0)
    return max(auc, 1 - auc)


def orderflow_comparison(crossings: pd.DataFrame) -> list[dict[str, Any]]:
    snapshots = _flow_snapshots()
    if crossings.empty or snapshots.empty:
        return []
    crossings = crossings.copy(); crossings["crossed_at"] = pd.to_datetime(crossings.crossed_at, utc=True)
    snapshots["flow_at"] = pd.to_datetime(snapshots.flow_at, utc=True)
    joined = []
    for ticker, group in crossings.groupby("ticker"):
        available = snapshots[snapshots.ticker.eq(ticker)].sort_values("flow_at")
        if available.empty:
            continue
        merged = pd.merge_asof(group.sort_values("crossed_at"), available, left_on="crossed_at", right_on="flow_at",
                               direction="nearest", tolerance=pd.Timedelta(seconds=FLOW_TOLERANCE_SECONDS))
        joined.append(merged)
    if not joined:
        return []
    data = pd.concat(joined, ignore_index=True)
    data["reclaimed"] = data.result.eq("Reclaimed")
    feature_prefixes = ("of_30s_", "of_120s_")
    # JSON expansion can leave otherwise numeric order-flow columns as object
    # dtype when early snapshots contain nulls. Coerce them during scoring.
    features = [c for c in data if c.startswith(feature_prefixes)]
    for fallback in ("book_imbalance", "spread_bps", "recent_taker_imbalance"):
        if fallback in data:
            features.append(fallback)
    output = []
    for (timeframe, barrier), group in data.groupby(["timeframe", "barrier"]):
        scored = []
        for feature in sorted(set(features)):
            values = pd.to_numeric(group[feature], errors="coerce")
            auc = _auc(values, group.reclaimed)
            if auc is not None:
                scored.append({"feature": feature, "usable": int(values.notna().sum()), "exploratory_auc": auc})
        scored.sort(key=lambda item: item["exploratory_auc"], reverse=True)
        timely = group.flow_at.notna()
        output.append({"timeframe": timeframe, "barrier": barrier, "crossings": len(group),
                       "timely_orderflow_cases": int(timely.sum()),
                       "reclaims_with_flow": int((group.reclaimed & timely).sum()),
                       "continuations_with_flow": int((~group.reclaimed & group.result.eq("Continued outward") & timely).sum()),
                       "top_univariate_separations": scored[:5],
                       "warning": "AUC is in-sample and selected from many fields; it measures association, not a validated trading edge."})
    return output


def run_audit(fetcher=fetch_hyperliquid_candles_range) -> dict[str, Any]:
    events = channel_events()
    histories, errors = fetch_histories(events, fetcher)
    channel = _channel_crossings(events, histories)
    moving = _ma_crossings(events, histories)
    failed = pd.DataFrame(failed_channel_prior_rejections(channel, histories))
    excursions = pd.DataFrame(vwap_band_excursions(events, histories))
    crossings = pd.DataFrame(channel + moving)
    report = {
        "version": AUDIT_VERSION, "created_at": datetime.now(timezone.utc).isoformat(),
        "definitions": {
            "substantial_channel_failure": f"Close outside channel then another {OUTWARD_FAILURE_ATR:.2f} ATR outward before channel reclaim.",
            "prior_average_rejection": "Within 12 bars (15m) or 6 bars (4h), price touched the average, closed away from it, and did not close back through it before channel failure.",
            "three_vwap_lines": "Rolling 20-bar typical-price VWAP and volume-weighted plus/minus one standard-deviation bands.",
            "vwap_rebound": "After a close below the lower band, a later candle closes at or above rolling VWAP within the existing 12-hour/7-day horizon.",
            "orderflow": "Nearest stored Hyperliquid snapshot within 120 seconds of the barrier crossing. Broad snapshots contain book imbalance and spread; rich streamed flow was only saved around channel contacts, so a like-for-like rich-flow comparison is not yet available.",
        },
        "market_fetch_errors": errors,
        "test_1_failed_channels": summarize_prior(failed),
        "test_2_vwap_lower_band": summarize_excursions(excursions),
        "test_3_orderflow": orderflow_comparison(crossings),
        "warnings": ["Exploratory historical audit; events overlap across assets and days.",
                     "Moving averages naturally recross and do not by themselves define a profitable entry.",
                     "Order-flow comparison is limited to the period with stored timely snapshots and is not out-of-sample."],
    }
    journal.DATA_DIR.mkdir(exist_ok=True)
    OUTPUT_FILE.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


if __name__ == "__main__":
    print(json.dumps(run_audit(), indent=2))
