from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
import pandas as pd


@dataclass(frozen=True)
class WalkForwardFold:
    number: int
    discovery_end: pd.Timestamp
    validation_start: pd.Timestamp
    validation_end: pd.Timestamp


def timeframe_delta(timeframe: str, bars: int = 1) -> pd.Timedelta:
    values = {"15m": "15min", "1h": "1h", "4h": "4h", "8h": "8h", "1d": "1d"}
    return pd.Timedelta(values.get(timeframe, "15min")) * max(1, int(bars))


def round_trip_cost_bps(costs: dict[str, Any]) -> float:
    """Fees and slippage are per side; funding/borrow is charged once if specified."""
    fee = max(0.0, float(costs.get("fee_bps") or 0))
    slippage = max(0.0, float(costs.get("slippage_bps") or 0))
    carry = max(0.0, float(costs.get("funding_bps") or costs.get("carry_bps") or 0))
    return 2 * fee + 2 * slippage + carry


def causal_regimes(frame: pd.DataFrame) -> pd.DataFrame:
    """Create matching labels using only values available by each completed bar."""
    result = frame.copy()
    times = pd.to_datetime(result["time"], utc=True, errors="coerce")
    result["session"] = times.dt.hour.floordiv(4)
    volatility = pd.to_numeric(result.get("realized_volatility"), errors="coerce")
    reference = volatility.shift(1).rolling(500, min_periods=40).median()
    ratio = volatility / reference.replace(0, np.nan)
    result["volatility_group"] = np.select(
        [ratio.lt(.75), ratio.gt(1.5)], ["low", "high"], default="normal"
    )
    result.loc[ratio.isna(), "volatility_group"] = "unknown"
    trend = pd.to_numeric(result.get("ema_slope_atr"), errors="coerce").fillna(0)
    result["trend_group"] = np.sign(trend).astype(int)
    return result


def assert_temporal_integrity(events: pd.DataFrame) -> None:
    """Reject explicit feature/outcome timestamps that violate causal ordering."""
    if events.empty:
        return
    event_at = pd.to_datetime(events["event_at"], utc=True, errors="coerce")
    if event_at.isna().any():
        raise ValueError("One or more events have an invalid decision timestamp.")
    if "feature_available_at" in events:
        available = pd.to_datetime(events["feature_available_at"], utc=True, errors="coerce")
        if available.isna().any() or available.gt(event_at).any():
            raise ValueError("Future information was present at an event decision timestamp.")
    if "outcome_at" in events:
        outcome = pd.to_datetime(events["outcome_at"], utc=True, errors="coerce")
        if outcome.notna().any() and outcome.dropna().le(event_at.loc[outcome.notna()]).any():
            raise ValueError("An outcome timestamp is not later than its event timestamp.")


def purged_stage(times: pd.Series, cutoff: pd.Timestamp, embargo: pd.Timedelta) -> pd.Series:
    stamps = pd.to_datetime(times, utc=True, errors="coerce")
    return pd.Series(np.where(stamps.lt(cutoff - embargo), "discovery",
                              np.where(stamps.ge(cutoff), "validation", "embargo")), index=times.index)


def anchored_walk_forward_folds(events: pd.DataFrame, discovery_fraction: float,
                                folds: int = 3) -> list[WalkForwardFold]:
    if events.empty:
        return []
    times = pd.to_datetime(events["event_at"], utc=True, errors="coerce").dropna().sort_values()
    days = pd.DatetimeIndex(times.dt.floor("D").unique()).sort_values()
    if len(days) < 2:
        return []
    first = min(max(int(len(days) * discovery_fraction), 1), len(days) - 1)
    later = list(days[first:])
    groups = [list(group) for group in np.array_split(later, min(max(1, int(folds)), len(later))) if len(group)]
    output: list[WalkForwardFold] = []
    for number, group in enumerate(groups, 1):
        start = pd.Timestamp(group[0])
        end = pd.Timestamp(group[-1]) + pd.Timedelta(days=1)
        output.append(WalkForwardFold(number, start, start, end))
    return output


def add_independence_clusters(frame: pd.DataFrame, window: str = "4h",
                              comparison_time: str | None = None) -> pd.DataFrame:
    if frame.empty:
        return frame.copy()
    result = frame.copy()
    column = comparison_time if comparison_time and comparison_time in result else "event_at"
    times = pd.to_datetime(result[column], utc=True, errors="coerce")
    result = result.loc[times.notna()].copy()
    times = times.loc[times.notna()]
    result["cluster_at"] = times.dt.floor(window)
    if "asset_class" not in result:
        result["asset_class"] = "unknown"
    result["independence_cluster"] = result.asset_class.astype(str) + "|" + result.cluster_at.astype(str)
    return result


def cluster_summary(frame: pd.DataFrame, window: str = "4h",
                    comparison_time: str | None = None) -> dict[str, Any]:
    if frame.empty:
        return {"events": 0, "market_days": 0, "independent_clusters": 0,
                "average_net_return": None, "cluster_average_net_return": None,
                "cluster_confidence_low": None, "cluster_confidence_high": None,
                "win_rate": None}
    clustered = add_independence_clusters(frame, window, comparison_time)
    means = clustered.groupby("independence_cluster").net_return.mean().to_numpy(dtype=float)
    time_column = comparison_time if comparison_time and comparison_time in frame else "event_at"
    low = high = None
    if len(means) >= 2:
        rng = np.random.default_rng(41)
        samples = rng.choice(means, size=(2000, len(means)), replace=True).mean(axis=1)
        low, high = (float(value) for value in np.quantile(samples, [.025, .975]))
    return {
        "events": int(len(frame)),
        "market_days": int(pd.to_datetime(frame[time_column], utc=True).dt.date.nunique()),
        "independent_clusters": int(len(means)),
        "average_net_return": float(frame.net_return.mean()),
        "median_net_return": float(frame.net_return.median()),
        "cluster_average_net_return": float(means.mean()) if len(means) else None,
        "cluster_confidence_low": low, "cluster_confidence_high": high,
        "win_rate": float(frame.net_return.gt(0).mean()),
        "cluster_positive_rate": float((means > 0).mean()) if len(means) else None,
        "ambiguous_events": int(frame.ambiguous.sum()) if "ambiguous" in frame else 0,
    }


def paired_cluster_randomization(events: pd.DataFrame, controls: pd.DataFrame,
                                 window: str = "4h", iterations: int = 2000) -> float | None:
    if events.empty or controls.empty:
        return None
    left = add_independence_clusters(events, window).groupby("independence_cluster").net_return.mean()
    right = add_independence_clusters(
        controls, window, "matched_event_at" if "matched_event_at" in controls else None
    ).groupby("independence_cluster").net_return.mean()
    paired = pd.concat([left.rename("event"), right.rename("control")], axis=1).dropna()
    if len(paired) < 3:
        return None
    differences = (paired.event - paired.control).to_numpy(dtype=float)
    observed = abs(float(differences.mean()))
    rng = np.random.default_rng(42)
    exceed = 0
    for _ in range(iterations):
        signs = rng.choice(np.array([-1.0, 1.0]), size=len(differences))
        exceed += abs(float((differences * signs).mean())) >= observed
    return (exceed + 1) / (iterations + 1)
