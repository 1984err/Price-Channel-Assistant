from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from strategy_engine import ensure_core_strategy, trials_frame


FEATURES = {
    "asset_return_1h_pct": "Asset return over 1h",
    "asset_return_4h_pct": "Asset return over 4h",
    "asset_return_24h_pct": "Asset return over 24h",
    "momentum_acceleration_pct": "Momentum acceleration",
    "atr_percentile": "Volatility percentile",
    "volume_z": "Volume surprise",
    "extension_ema20_atr": "Price extension from EMA20",
    "channel_fit": "Channel fit",
    "channel_touches": "Channel touches",
    "taker_buy_sell_ratio": "Taker buy/sell ratio",
    "book_imbalance": "Order-book imbalance",
    "funding_rate": "Funding rate",
    "open_interest_change_pct": "Open-interest change",
    "benchmark_return_4h_pct": "Broad-market return over 4h",
    "relative_strength_4h_pct": "Relative strength over 4h",
    "binance_spot_taker_buy_share": "Binance spot taker-buy share",
    "binance_perp_basis_bps": "Binance perpetual basis",
}


def crypto_15m_trials() -> pd.DataFrame:
    frame = trials_frame(ensure_core_strategy(), independent_only=True)
    frame = frame[
        frame.result.isin(["Win", "Loss"]) & frame.timeframe.eq("15m") & frame.asset_class.eq("crypto")
    ].copy()
    frame["timestamp"] = pd.to_datetime(frame.signal_time, utc=True, format="mixed")
    frame["day"] = frame.timestamp.dt.tz_convert("Asia/Bangkok").dt.date.astype(str)
    return frame.sort_values("timestamp")


def _stats(frame: pd.DataFrame) -> dict[str, Any]:
    return {"trades": len(frame), "wins": int(frame.result.eq("Win").sum()),
            "win_rate": float(frame.result.eq("Win").mean()) if len(frame) else None,
            "average_r": float(frame.gross_r.mean()) if len(frame) else None}


def audit_shift(recent_start: str = "2026-08-22") -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    frame = crypto_15m_trials()
    summaries, shifts, rules = [], [], []
    for boundary, cohort in frame.groupby("boundary"):
        earlier, recent = cohort[cohort.day < recent_start], cohort[cohort.day >= recent_start]
        for period, sample in (("Earlier", earlier), ("Recent", recent)):
            summaries.append({"Boundary": boundary, "Period": period, **_stats(sample)})
        for feature, label in FEATURES.items():
            if feature not in cohort:
                continue
            early_values = pd.to_numeric(earlier[feature], errors="coerce").dropna()
            recent_values = pd.to_numeric(recent[feature], errors="coerce").dropna()
            combined = pd.concat([early_values, recent_values])
            scale = float(combined.quantile(.75) - combined.quantile(.25)) if len(combined) else np.nan
            if len(early_values) >= 10 and len(recent_values) >= 10 and np.isfinite(scale) and scale > 1e-12:
                shifts.append({"Boundary": boundary, "Feature": label,
                               "Earlier median": float(early_values.median()),
                               "Recent median": float(recent_values.median()),
                               "Shift in IQR": float((recent_values.median() - early_values.median()) / scale),
                               "Earlier n": len(early_values), "Recent n": len(recent_values)})
            # Freeze a simple threshold from earlier data, then test it unchanged on recent data.
            if len(early_values) < 30 or len(recent_values) < 15:
                continue
            threshold = float(early_values.median())
            training = earlier[pd.to_numeric(earlier[feature], errors="coerce").notna()].copy()
            testing = recent[pd.to_numeric(recent[feature], errors="coerce").notna()].copy()
            training_value = pd.to_numeric(training[feature], errors="coerce")
            testing_value = pd.to_numeric(testing[feature], errors="coerce")
            train_high, train_low = training[training_value >= threshold], training[training_value < threshold]
            test_high, test_low = testing[testing_value >= threshold], testing[testing_value < threshold]
            if min(len(train_high), len(train_low)) < 10 or min(len(test_high), len(test_low)) < 5:
                continue
            high_lift = _stats(train_high)["average_r"] - _stats(train_low)["average_r"]
            selected_side = "At or above" if high_lift >= 0 else "Below"
            train_selected, train_other = (train_high, train_low) if high_lift >= 0 else (train_low, train_high)
            test_selected, test_other = (test_high, test_low) if high_lift >= 0 else (test_low, test_high)
            rules.append({"Boundary": boundary, "Feature": label, "Condition": selected_side,
                          "Threshold": threshold, "Earlier selected n": len(train_selected),
                          "Earlier selected average R": _stats(train_selected)["average_r"],
                          "Earlier other average R": _stats(train_other)["average_r"],
                          "Recent selected n": len(test_selected),
                          "Recent selected average R": _stats(test_selected)["average_r"],
                          "Recent other average R": _stats(test_other)["average_r"],
                          "Repeated": _stats(test_selected)["average_r"] > _stats(test_other)["average_r"]})
    return pd.DataFrame(summaries), pd.DataFrame(shifts), pd.DataFrame(rules)


def paired_forward_rules(recent_start: str = "2026-08-22") -> pd.DataFrame:
    """Choose threshold directions on earlier trades, then evaluate pairs on untouched recent trades."""
    frame = crypto_15m_trials()
    rows = []
    for boundary, cohort in frame.groupby("boundary"):
        earlier, recent = cohort[cohort.day < recent_start], cohort[cohort.day >= recent_start]
        conditions = []
        for feature, label in FEATURES.items():
            if feature not in cohort:
                continue
            train_values = pd.to_numeric(earlier[feature], errors="coerce")
            test_values = pd.to_numeric(recent[feature], errors="coerce")
            if train_values.notna().sum() < 30 or test_values.notna().sum() < 15:
                continue
            threshold = float(train_values.median())
            high, low = earlier[train_values >= threshold], earlier[train_values < threshold]
            if min(len(high), len(low)) < 10:
                continue
            use_high = _stats(high)["average_r"] >= _stats(low)["average_r"]
            conditions.append((feature, label, threshold, use_high))
        for left_index, left in enumerate(conditions):
            for right in conditions[left_index + 1:]:
                def mask(sample: pd.DataFrame, condition: tuple) -> pd.Series:
                    values = pd.to_numeric(sample[condition[0]], errors="coerce")
                    return values.ge(condition[2]) if condition[3] else values.lt(condition[2])
                training = earlier[mask(earlier, left) & mask(earlier, right)]
                testing = recent[mask(recent, left) & mask(recent, right)]
                if len(training) < 10 or len(testing) < 5:
                    continue
                train_stats, test_stats = _stats(training), _stats(testing)
                rows.append({"Boundary": boundary,
                             "Condition 1": f"{left[1]} {'>=' if left[3] else '<'} {left[2]:.4g}",
                             "Condition 2": f"{right[1]} {'>=' if right[3] else '<'} {right[2]:.4g}",
                             "Earlier n": len(training), "Earlier average R": train_stats["average_r"],
                             "Earlier win rate": train_stats["win_rate"], "Recent n": len(testing),
                             "Recent average R": test_stats["average_r"],
                             "Recent win rate": test_stats["win_rate"]})
    return pd.DataFrame(rows)
