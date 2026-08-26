from __future__ import annotations

from itertools import combinations

import numpy as np
import pandas as pd

from regime_audit import FEATURES, crypto_15m_trials


def _result_stats(sample: pd.DataFrame) -> tuple[int, float, float]:
    if sample.empty:
        return 0, np.nan, np.nan
    return len(sample), float(sample.result.eq("Win").mean()), float(sample.gross_r.mean())


def _feature_comparison(frame: pd.DataFrame) -> pd.DataFrame:
    rows = []
    winners, losers = frame[frame.result.eq("Win")], frame[frame.result.eq("Loss")]
    for feature, label in FEATURES.items():
        if feature not in frame:
            continue
        win = pd.to_numeric(winners[feature], errors="coerce").dropna()
        loss = pd.to_numeric(losers[feature], errors="coerce").dropna()
        all_values = pd.concat([win, loss])
        if min(len(win), len(loss)) < 10:
            continue
        iqr = float(all_values.quantile(.75) - all_values.quantile(.25))
        median_difference = float(win.median() - loss.median())
        rows.append({
            "feature": label,
            "key": feature,
            "winner_n": len(win),
            "loser_n": len(loss),
            "winner_median": float(win.median()),
            "loser_median": float(loss.median()),
            "difference_iqr": median_difference / iqr if iqr > 1e-12 else np.nan,
        })
    result = pd.DataFrame(rows)
    if not result.empty:
        result["strength"] = result.difference_iqr.abs()
        result = result.sort_values("strength", ascending=False)
    return result


def _freeze_conditions(discovery: pd.DataFrame, comparisons: pd.DataFrame, limit: int = 8) -> list[dict]:
    conditions = []
    for row in comparisons.head(limit).itertuples():
        values = pd.to_numeric(discovery[row.key], errors="coerce")
        usable = discovery[values.notna()].copy()
        values = values[values.notna()]
        if len(usable) < 30:
            continue
        threshold = float(values.median())
        high, low = usable[values >= threshold], usable[values < threshold]
        if min(len(high), len(low)) < 10:
            continue
        use_high = high.gross_r.mean() >= low.gross_r.mean()
        conditions.append({"key": row.key, "feature": row.feature, "threshold": threshold, "high": use_high})
    return conditions


def _mask(frame: pd.DataFrame, condition: dict) -> pd.Series:
    values = pd.to_numeric(frame[condition["key"]], errors="coerce")
    return values.ge(condition["threshold"]) if condition["high"] else values.lt(condition["threshold"])


def _walk_forward(frame: pd.DataFrame, comparisons: pd.DataFrame) -> pd.DataFrame:
    split = max(1, int(len(frame) * .67))
    discovery, later = frame.iloc[:split], frame.iloc[split:]
    conditions = _freeze_conditions(discovery, comparisons)
    rows = []
    candidates = [(item,) for item in conditions]
    candidates += list(combinations(conditions, 2))
    for combo in candidates:
        discovery_mask = pd.Series(True, index=discovery.index)
        later_mask = pd.Series(True, index=later.index)
        for condition in combo:
            discovery_mask &= _mask(discovery, condition)
            later_mask &= _mask(later, condition)
        selected_discovery, other_discovery = discovery[discovery_mask], discovery[~discovery_mask]
        selected_later, other_later = later[later_mask], later[~later_mask]
        if len(selected_discovery) < 12 or len(selected_later) < 7:
            continue
        dn, dwr, dr = _result_stats(selected_discovery)
        don, dowr, dor = _result_stats(other_discovery)
        ln, lwr, lr = _result_stats(selected_later)
        lon, lowr, lor = _result_stats(other_later)
        rows.append({
            "conditions": " AND ".join(
                f"{c['feature']} {'>=' if c['high'] else '<'} {c['threshold']:.4g}" for c in combo
            ),
            "discovery_n": dn,
            "discovery_win_rate": dwr,
            "discovery_other_win_rate": dowr,
            "discovery_average_r": dr,
            "later_n": ln,
            "later_win_rate": lwr,
            "later_other_win_rate": lowr,
            "later_average_r": lr,
            "repeated_lift": (lwr - lowr) if np.isfinite(lwr) and np.isfinite(lowr) else np.nan,
        })
    result = pd.DataFrame(rows)
    if not result.empty:
        result = result.sort_values(["repeated_lift", "later_n"], ascending=[False, False])
    return result


def run_audit() -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    frame = crypto_15m_trials()
    frame = frame[frame.boundary.eq("Lower")].sort_values("timestamp").reset_index(drop=True)
    comparisons = _feature_comparison(frame)
    walk_forward = _walk_forward(frame, comparisons)
    tickers = frame.groupby("ticker").agg(
        cases=("result", "size"),
        win_rate=("result", lambda value: value.eq("Win").mean()),
        average_r=("gross_r", "mean"),
    ).reset_index().query("cases >= 8").sort_values("average_r", ascending=False)
    return comparisons, walk_forward, tickers


if __name__ == "__main__":
    comparison, forward, tickers = run_audit()
    frame = crypto_15m_trials()
    frame = frame[frame.boundary.eq("Lower")]
    print(f"cases={len(frame)} winners={frame.result.eq('Win').sum()} losers={frame.result.eq('Loss').sum()}")
    print("\nSTRONGEST RAW DIFFERENCES")
    print(comparison.head(12).to_string(index=False))
    print("\nFROZEN EARLY -> LATER CONDITIONS")
    print(forward.head(15).to_string(index=False))
    print("\nTICKERS WITH AT LEAST 8 CASES")
    print(tickers.to_string(index=False))
