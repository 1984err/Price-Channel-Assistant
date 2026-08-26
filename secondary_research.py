from __future__ import annotations

import pandas as pd

from cohort_graduation_audit import interaction_report, quality_report
from journal import passive_event_dataset
from strategy_engine import ensure_core_strategy, trials_frame


PRIMARY_KEY = ("crypto", "15m", "Lower")


def cohort_report() -> pd.DataFrame:
    events = passive_event_dataset()
    events = events[events.status.eq("complete") & events.outcome.notna() & ~events.outcome.eq("chop/control")].copy()
    events["inward"] = events.outcome.isin(["strong rejection", "break then rejected"])
    passive = events.groupby(["asset_class", "timeframes", "zone_side"]).agg(
        observed_events=("outcome", "size"),
        inward_reaction_rate=("inward", "mean"),
        markets=("ticker", "nunique"),
        first_observation=("started_at", "min"),
        latest_observation=("started_at", "max"),
    ).reset_index().rename(columns={"timeframes": "timeframe", "zone_side": "boundary"})

    trials = trials_frame(ensure_core_strategy(), independent_only=True)
    trials = trials[trials.result.isin(["Win", "Loss"])].copy()
    trial_summary = trials.groupby(["asset_class", "timeframe", "boundary"]).agg(
        independent_cases=("result", "size"),
        fixed_outcome_rate=("result", lambda value: value.eq("Win").mean()),
    ).reset_index()
    report = passive.merge(trial_summary, on=["asset_class", "timeframe", "boundary"], how="outer")
    if report.empty:
        return pd.DataFrame(columns=[
            "asset_class", "timeframe", "boundary", "observed_events", "inward_reaction_rate",
            "markets", "independent_cases", "fixed_outcome_rate", "early_lift", "later_lift",
            "reaction_lift", "study", "status", "assessment",
        ])
    quality_columns = ["asset_class", "timeframe", "boundary", "early_lift", "later_lift", "n"]
    quality = quality_report().reindex(columns=quality_columns).rename(columns={"n": "quality_cases"})
    report = report.merge(quality, on=["asset_class", "timeframe", "boundary"], how="left")
    control_columns = [
        "asset_class", "timeframe", "boundary", "real_n", "control_n", "reaction_lift", "approx_low", "approx_high"
    ]
    controls = interaction_report().reindex(columns=control_columns)
    report = report.merge(controls, on=["asset_class", "timeframe", "boundary"], how="left")
    report["study"] = report.apply(
        lambda row: f"{str(row.asset_class).title()} · {row.timeframe} · {str(row.boundary).lower()} boundary", axis=1
    )
    report["status"] = report.apply(_status, axis=1)
    report["assessment"] = report.apply(_assessment, axis=1)
    return report.sort_values(["status", "observed_events"], ascending=[True, False], na_position="last")


def _status(row: pd.Series) -> str:
    key = (row.asset_class, row.timeframe, row.boundary)
    if key == PRIMARY_KEY:
        return "Primary study"
    # Priority means worth collecting deliberately, not validated.
    if key in {
        ("index", "15m", "Upper"),
        ("equity", "1d", "Upper"),
        ("crypto", "4h", "Lower"),
        ("equity", "15m", "Lower"),
    }:
        return "Priority secondary"
    return "Early secondary"


def _assessment(row: pd.Series) -> str:
    key = (row.asset_class, row.timeframe, row.boundary)
    if key == PRIMARY_KEY:
        return "Open-contact study testing which conditions separate respect from failure and whether the line adds information."
    if key == ("index", "15m", "Upper"):
        return "Strong upper/lower outcome asymmetry, but only two index markets and a short regime window."
    if key == ("equity", "1d", "Upper"):
        return "High inward reaction rate, but too few independent completed cases."
    if key == ("crypto", "4h", "Lower"):
        return "Positive reaction tendency with broad passive history, but too few independent cases."
    if key == ("equity", "15m", "Lower"):
        return "Channel quality separated earlier outcomes, but the later difference is currently minimal."
    early, later = row.get("early_lift"), row.get("later_lift")
    if pd.notna(early) and pd.notna(later) and early * later < 0:
        return "The measured relationship reversed between earlier and later samples."
    return "Current evidence is too small, narrow, or inconsistent for a dedicated thesis."


def graduation_requirements() -> list[str]:
    return [
        "At least 40 independent completed cases across five or more markets.",
        "A clearly defined reaction condition frozen before the graduation test.",
        "Positive separation in both the discovery period and later untouched data.",
        "No contradiction from matched ordinary-market control observations.",
        "Results remain visible across multiple market days rather than one directional regime.",
    ]
