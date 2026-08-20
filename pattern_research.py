from __future__ import annotations

from itertools import combinations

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
    if dominant_share < .45:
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
    return str(value or "Unknown").split(",")[0].strip()


def developing_patterns(events: pd.DataFrame, minimum_sample: int = 30, minimum_markets: int = 5,
                         minimum_lift: float = .10, minimum_validation: int = 10,
                         confirmed_only: bool = True, limit: int = 12) -> list[dict]:
    """Find broad research leads and test them on the later 30% of each data source."""
    if events.empty:
        return []
    frame = events.copy()
    frame = frame[frame.status.eq("complete") & frame.outcome.notna()]
    if frame.empty:
        return []
    frame["timeframe"] = frame.timeframes.map(_timeframe)
    dimensions = [column for column in ("timeframe", "zone_side", "asset_class", "liquidity_group") if column in frame]
    patterns: list[dict] = []
    sources = frame.source.dropna().unique() if "source" in frame else ["all"]

    for source in sources:
        source_frame = frame[frame.source.eq(source)].copy() if "source" in frame else frame.copy()
        time_column = next((column for column in ("outcome_at", "started_at") if column in source_frame), None)
        if time_column:
            source_frame["_research_time"] = pd.to_datetime(source_frame[time_column], utc=True, errors="coerce")
            source_frame = source_frame.sort_values("_research_time", na_position="first")
        source_frame["_validation"] = False
        validation_start = int(len(source_frame) * .70)
        source_frame.iloc[validation_start:, source_frame.columns.get_loc("_validation")] = True
        training_all = source_frame[~source_frame._validation]
        validation_all = source_frame[source_frame._validation]

        for size in (1, 2, 3):
            for keys in combinations(dimensions, size):
                for values, group in source_frame.groupby(list(keys), dropna=True):
                    values = values if isinstance(values, tuple) else (values,)
                    markets = int(group.ticker.nunique()) if "ticker" in group else 0
                    if len(group) < minimum_sample or markets < minimum_markets:
                        continue
                    training = group[~group._validation]
                    validation = group[group._validation]
                    if len(training) < max(15, minimum_sample // 2):
                        continue
                    raw_dominant = str(training.outcome.value_counts().index[0])
                    training_share = float(training.outcome.eq(raw_dominant).mean())
                    training_baseline = float(training_all.outcome.eq(raw_dominant).mean())
                    validation_share = float(validation.outcome.eq(raw_dominant).mean()) if len(validation) else 0.0
                    validation_baseline = float(validation_all.outcome.eq(raw_dominant).mean()) if len(validation_all) else 0.0
                    training_lift = training_share - training_baseline
                    validation_lift = validation_share - validation_baseline
                    validation_dominant = str(validation.outcome.value_counts().index[0]) if len(validation) else None
                    confirmed = bool(
                        len(validation) >= minimum_validation
                        and validation_dominant == raw_dominant
                        and training_lift >= minimum_lift
                        and validation_lift >= .05
                    )
                    if confirmed_only and not confirmed:
                        continue
                    summary = summarize_events(group)
                    conditions = {key: str(value) for key, value in zip(keys, values)}
                    conditions["data_source"] = "Live metrics" if source == "live" else "Price backfill"
                    patterns.append({
                        **summary, "conditions": conditions, "lift": training_lift,
                        "validation_lift": validation_lift, "validation_share": validation_share,
                        "validation_sample": int(len(validation)), "markets": markets,
                        "confirmed": confirmed,
                        "evidence": "Repeated in later sample" if confirmed else "Not confirmed",
                        "_event_ids": set(group.index),
                    })
    patterns.sort(key=lambda item: (
        item["confirmed"], item["validation_sample"] ** .5 * max(item["validation_lift"], 0)
    ), reverse=True)
    # Nested conditions often describe nearly the same observations. Keep the
    # simplest version so one finding is not presented as several discoveries.
    collapsed: list[dict] = []
    for candidate in sorted(patterns, key=lambda item: (len(item["conditions"]), -item["validation_sample"])):
        duplicate = False
        for kept in collapsed:
            intersection = len(candidate["_event_ids"] & kept["_event_ids"])
            union = len(candidate["_event_ids"] | kept["_event_ids"])
            if (
                candidate["dominant"] == kept["dominant"]
                and candidate["conditions"].get("data_source") == kept["conditions"].get("data_source")
                and union and intersection / union >= .85
                and abs(candidate["validation_share"] - kept["validation_share"]) <= .03
            ):
                duplicate = True
                break
        if not duplicate:
            collapsed.append(candidate)
    collapsed.sort(key=lambda item: (
        item["confirmed"], item["validation_sample"] ** .5 * max(item["validation_lift"], 0)
    ), reverse=True)
    output = collapsed[:limit]
    for item in output:
        item.pop("_event_ids", None)
    return output


def outcome_table(events: pd.DataFrame) -> pd.DataFrame:
    summary = summarize_events(events)
    if not summary["sample"]:
        return pd.DataFrame(columns=["Result", "Count", "Rate"])
    return pd.DataFrame([
        {"Result": label, "Count": count, "Rate": count / summary["sample"]}
        for label, count in summary["counts"].items()
    ])
