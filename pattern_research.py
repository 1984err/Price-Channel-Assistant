from __future__ import annotations

from itertools import combinations

import numpy as np
import pandas as pd


OUTCOME_LABELS = {
    "strong rejection": "Moved back into channel",
    "strong breakthrough": "Broke through boundary",
    "break then rejected": "Broke through, then returned",
    "chop/control": "No clear move",
}


def evidence_label(sample: int, dominant_share: float) -> str:
    if sample < 10:
        return "Too little data"
    if dominant_share < 0.45:
        return "Unreliable"
    if sample < 30:
        return "Early"
    if sample < 100:
        return "Developing"
    return "Established"


def summarize_events(events: pd.DataFrame) -> dict:
    complete = events[events.get("status", pd.Series(index=events.index, dtype=str)).eq("complete")].copy()
    complete = complete[complete.outcome.notna()] if "outcome" in complete else complete.iloc[0:0]
    counts = complete.outcome.value_counts()
    sample = int(len(complete))
    dominant = str(counts.index[0]) if sample else None
    share = float(counts.iloc[0] / sample) if sample else 0.0
    rejection = complete[complete.outcome.eq("strong rejection")]
    move = pd.to_numeric(rejection.get("max_inward_move_atr"), errors="coerce").dropna()
    duration = pd.to_numeric(rejection.get("resolution_hours"), errors="coerce").dropna()
    return {
        "sample": sample,
        "counts": {OUTCOME_LABELS.get(str(key), str(key)): int(value) for key, value in counts.items()},
        "dominant": OUTCOME_LABELS.get(dominant, dominant),
        "dominant_share": share,
        "typical_inward_atr": None if move.empty else float(move.median()),
        "typical_resolution_hours": None if duration.empty else float(duration.median()),
        "evidence": evidence_label(sample, share),
    }


def _timeframe(value: object) -> str:
    text = str(value or "Unknown")
    return text.split(",")[0].strip()


def developing_patterns(events: pd.DataFrame, minimum_sample: int = 10, limit: int = 12) -> list[dict]:
    """Rank transparent condition groups; no model or optimized trade rules are used."""
    if events.empty:
        return []
    frame = events.copy()
    frame = frame[frame.status.eq("complete") & frame.outcome.notna()]
    if frame.empty:
        return []
    frame["timeframe"] = frame.timeframes.map(_timeframe)
    dimensions = [column for column in ("timeframe", "zone_side", "asset_class", "liquidity_group") if column in frame]
    overall = frame.outcome.value_counts(normalize=True).to_dict()
    patterns: list[dict] = []
    for size in (2, 3):
        for keys in combinations(dimensions, size):
            for values, group in frame.groupby(list(keys), dropna=False):
                if len(group) < minimum_sample:
                    continue
                values = values if isinstance(values, tuple) else (values,)
                summary = summarize_events(group)
                raw_dominant = group.outcome.value_counts().index[0]
                lift = summary["dominant_share"] - float(overall.get(raw_dominant, 0))
                conditions = {key: str(value) for key, value in zip(keys, values) if pd.notna(value)}
                patterns.append({**summary, "conditions": conditions, "lift": lift})
    patterns.sort(key=lambda item: (item["sample"] ** 0.5) * abs(item["lift"]), reverse=True)
    return patterns[:limit]


def outcome_table(events: pd.DataFrame) -> pd.DataFrame:
    summary = summarize_events(events)
    if not summary["sample"]:
        return pd.DataFrame(columns=["Result", "Count", "Rate"])
    return pd.DataFrame([
        {"Result": label, "Count": count, "Rate": count / summary["sample"]}
        for label, count in summary["counts"].items()
    ])
