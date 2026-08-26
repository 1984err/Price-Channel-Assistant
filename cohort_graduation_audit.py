from __future__ import annotations

import json
import math

import numpy as np
import pandas as pd

from strategy_engine import ensure_core_strategy, trials_frame
from validation_engine import cases_frame


def _asset_class(value: object) -> str | None:
    try:
        return json.loads(value or "{}").get("asset_class")
    except (json.JSONDecodeError, TypeError):
        return None


def interaction_report() -> pd.DataFrame:
    frame = cases_frame()
    frame = frame[
        frame.result.isin(["Win", "Loss"]) & frame.overlap_excluded.eq(0) & frame.entry_variant.eq("immediate")
    ].copy()
    frame["asset_class"] = frame.regime_json.map(_asset_class)
    rows = []
    for keys, cohort in frame.groupby(["asset_class", "timeframe", "boundary"]):
        real, control = cohort[cohort.case_type.eq("real_channel")], cohort[cohort.case_type.eq("away_control")]
        if real.empty or control.empty:
            continue
        real_rate, control_rate = real.result.eq("Win").mean(), control.result.eq("Win").mean()
        se = math.sqrt(real_rate * (1 - real_rate) / len(real) + control_rate * (1 - control_rate) / len(control))
        rows.append({
            "asset_class": keys[0], "timeframe": keys[1], "boundary": keys[2],
            "real_n": len(real), "real_reaction": real_rate,
            "control_n": len(control), "control_reaction": control_rate,
            "reaction_lift": real_rate - control_rate,
            "approx_low": real_rate - control_rate - 1.96 * se,
            "approx_high": real_rate - control_rate + 1.96 * se,
            "days": pd.to_datetime(real.started_at, utc=True, format="mixed").dt.date.nunique(),
            "markets": real.ticker.nunique(),
        })
    return pd.DataFrame(rows)


def quality_report() -> pd.DataFrame:
    frame = trials_frame(ensure_core_strategy(), independent_only=True)
    frame = frame[frame.result.isin(["Win", "Loss"])].copy()
    frame["timestamp"] = pd.to_datetime(frame.signal_time, utc=True, format="mixed")
    rows = []
    for keys, cohort in frame.groupby(["asset_class", "timeframe", "boundary"]):
        cohort = cohort.sort_values("timestamp")
        values = pd.to_numeric(cohort.channel_fit, errors="coerce")
        cohort = cohort[values.notna()].copy()
        if len(cohort) < 12:
            continue
        split = max(1, int(len(cohort) * .67))
        earlier, later = cohort.iloc[:split], cohort.iloc[split:]
        threshold = float(pd.to_numeric(earlier.channel_fit, errors="coerce").median())

        def rates(sample: pd.DataFrame) -> tuple[int, float, int, float]:
            high = sample[pd.to_numeric(sample.channel_fit, errors="coerce") >= threshold]
            low = sample[pd.to_numeric(sample.channel_fit, errors="coerce") < threshold]
            return len(high), high.result.eq("Win").mean(), len(low), low.result.eq("Win").mean()

        early_high_n, early_high, early_low_n, early_low = rates(earlier)
        later_high_n, later_high, later_low_n, later_low = rates(later)
        rows.append({
            "asset_class": keys[0], "timeframe": keys[1], "boundary": keys[2], "n": len(cohort),
            "threshold": threshold, "early_high_n": early_high_n, "early_high": early_high,
            "early_low_n": early_low_n, "early_low": early_low, "early_lift": early_high - early_low,
            "later_high_n": later_high_n, "later_high": later_high,
            "later_low_n": later_low_n, "later_low": later_low, "later_lift": later_high - later_low,
            "markets": cohort.ticker.nunique(), "days": cohort.timestamp.dt.date.nunique(),
        })
    return pd.DataFrame(rows)


def graduation_report() -> pd.DataFrame:
    interaction, quality = interaction_report(), quality_report()
    merged = quality.merge(interaction, on=["asset_class", "timeframe", "boundary"], how="outer",
                           suffixes=("_quality", "_interaction"))
    rows = []
    for row in merged.itertuples():
        adequate_interaction = row.real_n >= 30 and row.control_n >= 30
        line_effect = adequate_interaction and row.reaction_lift >= .05 and row.approx_low > 0
        adequate_quality = row.n >= 40 and min(row.later_high_n, row.later_low_n) >= 8
        quality_repeats = adequate_quality and row.early_lift > 0 and row.later_lift > 0
        if line_effect and quality_repeats:
            tier, reason = "Main thesis candidate", "Line interaction and quality separation both repeated"
        elif line_effect:
            tier, reason = "Main interaction study", "Line reaction exceeded matched controls; quality filter remains unproven"
        else:
            tier, reason = "Secondary research", "Insufficient evidence that the boundary itself adds a repeatable reaction"
        rows.append({
            "asset_class": row.asset_class, "timeframe": row.timeframe, "boundary": row.boundary,
            "tier": tier, "reason": reason,
            "real_n": row.real_n, "control_n": row.control_n, "reaction_lift": row.reaction_lift,
            "quality_n": row.n, "early_quality_lift": row.early_lift, "later_quality_lift": row.later_lift,
        })
    return pd.DataFrame(rows)


if __name__ == "__main__":
    pd.set_option("display.max_columns", 30)
    print("INTERACTION VS ORDINARY CONTROL")
    print(interaction_report().sort_values("reaction_lift", ascending=False).to_string(index=False))
    print("\nQUALITY: EARLIER -> LATER")
    print(quality_report().sort_values("later_lift", ascending=False).to_string(index=False))
    print("\nGRADUATION")
    print(graduation_report().sort_values(["tier", "reaction_lift"], ascending=[True, False]).to_string(index=False))
