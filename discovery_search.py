from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from typing import Any, Iterable

import numpy as np
import pandas as pd

import journal
from quant_workflow import (experiments_frame, finish_feature_search, load_specification,
                            register_feature_search)
from research_templates import CAUSAL_DISCOVERY_FEATURES


SEARCH_VERSION = 1
MINIMUM_CLUSTERS_PER_GROUP = 5
MINIMUM_ECONOMIC_DIFFERENCE = .001


def save_discovery_artifact(specification_id: int, spec: Any, records: list[dict[str, Any]],
                            cutoff: str | None) -> dict[str, Any] | None:
    if not records or not cutoff:
        return None
    frame = pd.DataFrame(records)
    frame["event_at"] = pd.to_datetime(frame.event_at, utc=True, errors="coerce")
    frame["outcome_at"] = pd.to_datetime(frame.outcome_at, utc=True, errors="coerce")
    frame = frame.dropna(subset=["event_at", "outcome_at", "net_return"])
    cutoff_at = pd.Timestamp(cutoff)
    if frame.empty or not frame.event_at.lt(cutoff_at).all() or not frame.research_stage.eq("discovery").all():
        raise ValueError("The discovery artifact attempted to include non-discovery evidence.")
    features = [feature for feature in CAUSAL_DISCOVERY_FEATURES
                if feature in frame and pd.to_numeric(frame[feature], errors="coerce").notna().any()]
    keep = ["event_at", "outcome_at", "market", "asset_class", "net_return", "research_stage", *features]
    frame = frame[keep].copy()
    identity = pd.util.hash_pandas_object(frame, index=False).values.tobytes()
    fingerprint = hashlib.sha256(spec.fingerprint.encode("utf-8") + identity).hexdigest()
    root = journal.DATA_DIR / "discovery_artifacts" / f"spec_{int(specification_id)}"
    root.mkdir(parents=True, exist_ok=True)
    path = root / f"{fingerprint}.parquet"
    temporary = path.with_suffix(".tmp.parquet")
    frame.to_parquet(temporary, index=False, compression="zstd")
    temporary.replace(path)
    return {
        "version": SEARCH_VERSION, "path": str(path), "fingerprint": fingerprint,
        "rows": int(len(frame)), "cutoff": cutoff_at.isoformat(), "features": features,
        "stage": "discovery_only",
    }


def _artifact_metadata(specification_id: int) -> dict[str, Any]:
    runs = experiments_frame(specification_id)
    for row in runs.itertuples():
        result = json.loads(row.result_json or "{}")
        artifact = result.get("discovery_artifact")
        if artifact:
            return artifact
    raise ValueError("Run the historical study before starting controlled discovery.")


def _load_artifact(artifact: dict[str, Any]) -> pd.DataFrame:
    path = Path(str(artifact.get("path") or "")).resolve()
    allowed = (journal.DATA_DIR / "discovery_artifacts").resolve()
    if allowed not in path.parents or not path.exists():
        raise ValueError("The saved discovery evidence is unavailable or outside the local research store.")
    frame = pd.read_parquet(path)
    frame["event_at"] = pd.to_datetime(frame.event_at, utc=True, errors="coerce")
    cutoff = pd.Timestamp(artifact["cutoff"])
    if frame.empty or not frame.research_stage.eq("discovery").all() or not frame.event_at.lt(cutoff).all():
        raise ValueError("The discovery artifact failed holdout-isolation checks.")
    return frame


def available_search_features(specification_id: int) -> dict[str, str]:
    artifact = _artifact_metadata(specification_id)
    return {feature: CAUSAL_DISCOVERY_FEATURES[feature] for feature in artifact.get("features", [])
            if feature in CAUSAL_DISCOVERY_FEATURES}


def _permutation(left: np.ndarray, right: np.ndarray, iterations: int = 2000) -> float | None:
    if len(left) < MINIMUM_CLUSTERS_PER_GROUP or len(right) < MINIMUM_CLUSTERS_PER_GROUP:
        return None
    observed = abs(float(left.mean() - right.mean()))
    combined = np.concatenate([left, right])
    rng = np.random.default_rng(84)
    exceed = 0
    for _ in range(iterations):
        shuffled = rng.permutation(combined)
        difference = abs(float(shuffled[:len(left)].mean() - shuffled[len(left):].mean()))
        exceed += difference >= observed
    return (exceed + 1) / (iterations + 1)


def _cluster_frame(frame: pd.DataFrame, spec: Any, features: tuple[str, ...]) -> pd.DataFrame:
    result = frame.copy()
    result["cluster"] = (result.asset_class.fillna("unknown").astype(str) + "|" +
                         result.event_at.dt.floor(spec.cluster_window).astype(str))
    aggregations = {"net_return": "mean", **{feature: "median" for feature in features}}
    return result.groupby("cluster", as_index=False).agg(aggregations)


def _comparison(name: str, selected: pd.Series, clusters: pd.DataFrame,
                total_budget: int) -> dict[str, Any]:
    left = clusters.loc[selected, "net_return"].to_numpy(dtype=float)
    right = clusters.loc[~selected, "net_return"].to_numpy(dtype=float)
    p_value = _permutation(left, right)
    selected_mean = float(left.mean()) if len(left) else None
    other_mean = float(right.mean()) if len(right) else None
    difference = None if selected_mean is None or other_mean is None else selected_mean - other_mean
    adjusted = None if p_value is None else min(1.0, p_value * total_budget)
    qualifies = bool(
        adjusted is not None and adjusted <= .10 and selected_mean is not None and selected_mean > 0
        and difference is not None and difference >= MINIMUM_ECONOMIC_DIFFERENCE
    )
    return {
        "group": name, "selected_clusters": int(len(left)), "comparison_clusters": int(len(right)),
        "selected_average_after_costs": selected_mean, "comparison_average_after_costs": other_mean,
        "difference": difference, "raw_p_value": p_value, "adjusted_p_value": adjusted,
        "candidate": qualifies,
    }


def run_controlled_search(specification_id: int, purpose: str,
                          features: Iterable[str]) -> tuple[int, dict[str, Any]]:
    selected = tuple(sorted(set(features)))
    if not 1 <= len(selected) <= 2:
        raise ValueError("Choose one or two measurements per controlled search.")
    unknown = sorted(set(selected).difference(CAUSAL_DISCOVERY_FEATURES))
    if unknown:
        raise ValueError("Unsupported discovery measurements: " + ", ".join(unknown))
    artifact = _artifact_metadata(specification_id)
    absent = sorted(set(selected).difference(artifact.get("features") or []))
    if absent:
        raise ValueError("The study did not record these measurements: " + ", ".join(absent))
    spec = load_specification(specification_id)
    comparisons = len(selected) + (4 if len(selected) == 2 else 0)
    # Freeze the exact search and charge its full budget before outcome rows are opened.
    search_id = register_feature_search(specification_id, purpose, selected, comparisons)
    try:
        frame = _load_artifact(artifact)
        frame = frame.dropna(subset=[*selected, "net_return", "event_at"])
    except Exception as exc:
        finish_feature_search(search_id, "Inconclusive", {
            "plain_language_result": f"The frozen search could not run because its discovery evidence failed: {exc}",
            "holdout_inspected": False,
        })
        raise
    clusters = _cluster_frame(frame, spec, selected)
    attempts: list[dict[str, Any]] = []
    medians = {feature: float(clusters[feature].median()) for feature in selected}
    for feature in selected:
        high = clusters[feature].ge(medians[feature])
        attempts.append(_comparison(f"{feature} at or above discovery median", high, clusters,
                                    spec.maximum_family_tests))
        attempts[-1]["features"] = [feature]
        attempts[-1]["thresholds"] = {feature: medians[feature]}
    if len(selected) == 2:
        first, second = selected
        for first_high, second_high in ((False, False), (False, True), (True, False), (True, True)):
            mask = (clusters[first].ge(medians[first]) == first_high) & (clusters[second].ge(medians[second]) == second_high)
            label = f"{first} {'high' if first_high else 'low'} and {second} {'high' if second_high else 'low'}"
            attempt = _comparison(label, mask, clusters, spec.maximum_family_tests)
            attempt["features"] = list(selected)
            attempt["thresholds"] = medians
            attempts.append(attempt)
    candidates = [attempt for attempt in attempts if attempt["candidate"]]
    status = "Candidate hypothesis" if candidates else (
        "Inconclusive" if any(item["raw_p_value"] is None for item in attempts) else "Rejected"
    )
    result = {
        "search_version": SEARCH_VERSION, "purpose": purpose.strip(), "features": list(selected),
        "discovery_artifact": artifact["fingerprint"], "discovery_rows": int(len(frame)),
        "independent_clusters": int(len(clusters)), "comparisons_charged": comparisons,
        "family_wide_statistical_penalty": int(spec.maximum_family_tests),
        "attempts": attempts, "candidate_count": len(candidates),
        "plain_language_result": (
            f"{len(candidates)} discovery-only relationship(s) cleared the preliminary gate and require a new frozen test."
            if candidates else "No relationship cleared the discovery gate; validation evidence was not inspected."
        ),
        "holdout_inspected": False,
    }
    finish_feature_search(search_id, status, result, touched_holdout=False)
    return search_id, result
