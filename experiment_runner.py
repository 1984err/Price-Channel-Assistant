from __future__ import annotations

from typing import Callable

import numpy as np
import pandas as pd

from quant_workflow import StudySpecification
from research_standard import (anchored_walk_forward_folds, assert_temporal_integrity,
                               causal_regimes, cluster_summary, paired_cluster_randomization,
                               purged_stage, round_trip_cost_bps, timeframe_delta)
from research_templates import (CAUSAL_DISCOVERY_FEATURES, add_research_features, band_excursion_events,
                                compression_breakout_events, condition_mask,
                                condition_sequence_events, momentum_events,
                                reference_reaction_events, volume_participation_events)
from taxonomy import asset_class


def _apply_conditions(events: pd.DataFrame, conditions: tuple[dict, ...]) -> pd.DataFrame:
    selected = events.copy()
    for condition in conditions:
        field = str(condition.get("field") or "")
        operator = str(condition.get("operator") or "").lower()
        value = condition.get("value")
        if field not in selected:
            raise ValueError(f"Condition field {field} is not available in this engine.")
        series = pd.to_numeric(selected[field], errors="coerce")
        if operator == ">":
            mask = series > float(value)
        elif operator == ">=":
            mask = series >= float(value)
        elif operator == "<":
            mask = series < float(value)
        elif operator == "<=":
            mask = series <= float(value)
        elif operator in {"=", "==", "eq"}:
            mask = selected[field].astype(str) == str(value)
        elif operator == "between" and isinstance(value, (list, tuple)) and len(value) == 2:
            mask = series.between(float(value[0]), float(value[1]), inclusive="both")
        else:
            raise ValueError(f"Condition operator {operator or '(blank)'} is not supported.")
        selected = selected[mask.fillna(False)]
    return selected


def _event_rows(frame: pd.DataFrame, spec: StudySpecification) -> pd.DataFrame:
    if spec.engine == "band_mean_reversion":
        reference = str(spec.event.get("reference") or "bollinger").lower()
        events = band_excursion_events(frame, reference)
        events["trade_direction"] = np.where(events.side.eq("lower"), 1, -1)
    elif spec.engine == "compression_breakout":
        threshold = float(spec.event.get("compression_percentile") or .20)
        events = compression_breakout_events(frame, threshold)
        events["trade_direction"] = np.where(events.direction.eq("up"), 1, -1)
    elif spec.engine == "reference_reaction":
        events = reference_reaction_events(
            frame, str(spec.event.get("reference") or "ema"),
            str(spec.event.get("behavior") or "cross"), str(spec.event.get("side") or "both"),
        )
        events["trade_direction"] = np.where(events.cross_side.eq("above"), 1, -1)
        if str(spec.event.get("intent") or "continuation") == "reversion":
            events["trade_direction"] *= -1
    elif spec.engine == "momentum_continuation":
        events = momentum_events(frame, int(spec.event.get("lookback_bars") or 5),
                                 float(spec.event.get("return_threshold") or .02),
                                 str(spec.event.get("side") or "both"))
        events["trade_direction"] = np.where(events.momentum_side.eq("up"), 1, -1)
        if str(spec.event.get("intent") or "continuation") == "reversal":
            events["trade_direction"] *= -1
    elif spec.engine == "volume_participation":
        events = volume_participation_events(
            frame, float(spec.event.get("volume_zscore") or 2),
            float(spec.event.get("minimum_displacement_atr") or .5),
        )
        events["trade_direction"] = np.where(events.participation_side.eq("up"), 1, -1)
        if str(spec.event.get("intent") or "continuation") == "reversal":
            events["trade_direction"] *= -1
    elif spec.engine == "relative_strength":
        required = {"relative_return", "asset_return", "benchmark_return"}
        if not required.issubset(frame.columns):
            raise ValueError("Aligned benchmark returns are required for relative-strength research.")
        threshold = float(spec.event.get("relative_return_threshold") or .01)
        prior = frame.relative_return.shift(1)
        strong = frame.relative_return.ge(threshold) & prior.lt(threshold)
        weak = frame.relative_return.le(-threshold) & prior.gt(-threshold)
        side = str(spec.event.get("side") or "both")
        mask = strong if side == "strong" else weak if side == "weak" else strong | weak
        events = frame.loc[mask].copy()
        events["relative_side"] = np.where(strong.loc[events.index], "strong", "weak")
        events["trade_direction"] = np.where(events.relative_side.eq("strong"), 1, -1)
        if str(spec.event.get("intent") or "continuation") == "convergence":
            events["trade_direction"] *= -1
    elif spec.engine == "condition_sequence":
        events = condition_sequence_events(
            frame, dict(spec.event.get("first") or {}), dict(spec.event.get("second") or {}),
            int(spec.event.get("within_bars") or 8),
        )
        direction = str(spec.event.get("trade_direction") or "long")
        if direction in {"long", "short"}:
            events["trade_direction"] = 1 if direction == "long" else -1
        else:
            field = str(spec.event.get("direction_field") or "displacement_5_atr")
            if field not in events:
                raise ValueError("The sequence direction field is unavailable.")
            events["trade_direction"] = np.sign(pd.to_numeric(events[field], errors="coerce")).replace(0, 1).astype(int)
    else:
        raise ValueError(f"The shared runner does not execute the {spec.engine} engine.")
    events = _apply_conditions(events, spec.conditions)
    events["entry_index"] = events.index.astype(int)
    events["event_at"] = pd.to_datetime(events["time"], utc=True)
    events["feature_available_at"] = events["event_at"]
    assert_temporal_integrity(events)
    return events


def _simulate_one(frame: pd.DataFrame, index: int, direction: int, atr: float,
                  horizon: int, target_r: float, stop_r: float, cost_bps: float,
                  ambiguity: str) -> dict | None:
    if index >= len(frame) - 1 or not np.isfinite(atr) or atr <= 0:
        return None
    entry = float(frame.iloc[index].close)
    target = entry + direction * target_r * atr
    stop = entry - direction * stop_r * atr
    end_index = min(len(frame) - 1, index + horizon)
    exit_price, result, ambiguous = float(frame.iloc[end_index].close), "Expired", False
    for location in range(index + 1, end_index + 1):
        candle = frame.iloc[location]
        target_hit = float(candle.high) >= target if direction > 0 else float(candle.low) <= target
        stop_hit = float(candle.low) <= stop if direction > 0 else float(candle.high) >= stop
        if target_hit and stop_hit:
            ambiguous = True
            if ambiguity == "favorable":
                exit_price, result = target, "Target"
            elif ambiguity == "standard" and abs(float(candle.open) - target) < abs(float(candle.open) - stop):
                exit_price, result = target, "Target"
            else:
                exit_price, result = stop, "Stop"
            break
        if stop_hit:
            exit_price, result = stop, "Stop"
            break
        if target_hit:
            exit_price, result = target, "Target"
            break
    gross = direction * (exit_price / entry - 1)
    return {"entry": entry, "exit": exit_price, "result": result, "ambiguous": ambiguous,
            "gross_return": gross, "net_return": gross - cost_bps / 10_000}


def _candidate_controls(feature_frame: pd.DataFrame, event_indices: set[int], horizon: int,
                        spec: StudySpecification) -> pd.DataFrame:
    candidates = feature_frame.copy()
    candidates["entry_index"] = candidates.index.astype(int)
    excluded = set()
    for index in event_indices:
        excluded.update(range(max(0, index - horizon), min(len(candidates), index + horizon + 1)))
    candidates = candidates[~candidates.entry_index.isin(excluded)]
    if spec.engine == "compression_breakout":
        threshold = float(spec.event.get("compression_percentile") or .20)
        compressed = feature_frame.bandwidth_percentile.shift(1).rolling(5, min_periods=1).min().le(threshold)
        upward = feature_frame.close.gt(feature_frame.donchian_upper)
        downward = feature_frame.close.lt(feature_frame.donchian_lower)
        no_compression_break = (upward | downward) & ~compressed
        candidates = candidates[no_compression_break.reindex(candidates.index).fillna(False)].copy()
        candidates["trade_direction"] = np.where(upward.reindex(candidates.index), 1, -1)
    elif spec.engine == "reference_reaction":
        reference = {"ema": "ema", "sma": "sma", "vwap": "rolling_vwap"}[str(spec.event.get("reference") or "ema")]
        distance = (feature_frame.close - feature_frame[reference]) / feature_frame.atr.replace(0, np.nan)
        approach = distance.abs().le(float(spec.control.get("maximum_approach_atr") or .25))
        candidates = candidates[approach.reindex(candidates.index).fillna(False)].copy()
        candidates["trade_direction"] = np.where(distance.reindex(candidates.index) >= 0, 1, -1)
    elif spec.engine == "momentum_continuation":
        lookback = int(spec.event.get("lookback_bars") or 5)
        threshold = float(spec.event.get("return_threshold") or .02)
        returns = feature_frame.close.pct_change(lookback)
        comparison = returns.abs().between(threshold * .5, threshold, inclusive="left")
        candidates = candidates[comparison.reindex(candidates.index).fillna(False)].copy()
        candidates["trade_direction"] = np.sign(returns.reindex(candidates.index)).replace(0, 1).astype(int)
    elif spec.engine == "volume_participation":
        threshold = float(spec.event.get("volume_zscore") or 2)
        minimum = float(spec.event.get("minimum_displacement_atr") or .5)
        displacement = (feature_frame.close - feature_frame.open) / feature_frame.atr.replace(0, np.nan)
        comparison = displacement.abs().ge(minimum) & feature_frame.volume_zscore.between(0, threshold, inclusive="left")
        candidates = candidates[comparison.reindex(candidates.index).fillna(False)].copy()
        candidates["trade_direction"] = np.sign(displacement.reindex(candidates.index)).replace(0, 1).astype(int)
    elif spec.engine == "relative_strength":
        threshold = float(spec.event.get("relative_return_threshold") or .01)
        neutral = feature_frame.relative_return.abs().lt(threshold * .5)
        minimum_move = feature_frame.asset_return.abs().ge(float(spec.control.get("minimum_asset_return") or 0))
        candidates = candidates[(neutral & minimum_move).reindex(candidates.index).fillna(False)].copy()
        candidates["trade_direction"] = np.sign(feature_frame.asset_return.reindex(candidates.index)).replace(0, 1).astype(int)
    elif spec.engine == "condition_sequence":
        first = condition_mask(feature_frame, dict(spec.event.get("first") or {}))
        second = condition_mask(feature_frame, dict(spec.event.get("second") or {}))
        window = int(spec.event.get("within_bars") or 8)
        prior_first = first.shift(1).rolling(window, min_periods=1).max().fillna(0).astype(bool)
        comparison = second & ~prior_first
        candidates = candidates[comparison.reindex(candidates.index).fillna(False)].copy()
        direction = str(spec.event.get("trade_direction") or "long")
        if direction in {"long", "short"}:
            candidates["trade_direction"] = 1 if direction == "long" else -1
        else:
            field = str(spec.event.get("direction_field") or "displacement_5_atr")
            candidates["trade_direction"] = np.sign(pd.to_numeric(candidates[field], errors="coerce")).replace(0, 1).astype(int)
    intent = str(spec.event.get("intent") or "continuation")
    if "trade_direction" in candidates and intent in {"reversion", "reversal", "convergence"}:
        candidates["trade_direction"] *= -1
    candidates = candidates[candidates.atr.notna()].copy()
    candidates["event_at"] = pd.to_datetime(candidates.time, utc=True)
    return causal_regimes(candidates)


def _matched_controls(feature_frame: pd.DataFrame, events: pd.DataFrame, horizon: int,
                      spec: StudySpecification, cutoff: pd.Timestamp,
                      embargo: pd.Timedelta) -> pd.DataFrame:
    if events.empty:
        return events.copy()
    pool = _candidate_controls(feature_frame, set(events.entry_index.astype(int)), horizon, spec)
    if pool.empty:
        return pd.DataFrame()
    pool["research_stage"] = purged_stage(pool.event_at, cutoff, embargo)
    regimes = causal_regimes(feature_frame)
    event_frame = events.copy()
    event_frame["session"] = event_frame.event_at.dt.hour.floordiv(4)
    event_frame["volatility_group"] = event_frame.entry_index.map(regimes.volatility_group)
    event_frame["trend_group"] = event_frame.entry_index.map(regimes.trend_group)
    event_frame["research_stage"] = purged_stage(event_frame.event_at, cutoff, embargo)
    event_frame = event_frame[event_frame.research_stage.ne("embargo")]
    rows = []
    used: set[int] = set()
    for event in event_frame.sort_values("event_at").itertuples():
        eligible = pool[(pool.session == event.session) & (pool.volatility_group == event.volatility_group)
                        & (pool.trend_group == event.trend_group)
                        & (pool.research_stage == event.research_stage)
                        & ~pool.entry_index.isin(used)].copy()
        if "trade_direction" in pool:
            eligible = eligible[eligible.trade_direction.eq(int(event.trade_direction))]
        if eligible.empty:
            continue
        eligible["distance"] = (eligible.event_at - event.event_at).abs()
        chosen = eligible.sort_values(["distance", "entry_index"]).iloc[0]
        used.add(int(chosen.entry_index))
        rows.append({**chosen.to_dict(), "trade_direction": int(chosen.get("trade_direction", event.trade_direction)),
                     "matched_event_at": event.event_at, "matched_market": getattr(event, "market", None)})
    results = pd.DataFrame(rows)
    if not results.empty:
        assert_temporal_integrity(results)
    return results


def _simulate_set(frame: pd.DataFrame, events: pd.DataFrame, spec: StudySpecification,
                  ambiguity: str) -> pd.DataFrame:
    horizon = int(spec.outcome["horizon_bars"])
    target_r = float(spec.outcome.get("target_atr") or 1.0)
    stop_r = float(spec.outcome.get("stop_atr") or 1.0)
    cost_bps = round_trip_cost_bps(spec.costs)
    rows = []
    for event in events.itertuples():
        result = _simulate_one(frame, int(event.entry_index), int(event.trade_direction), float(event.atr),
                               horizon, target_r, stop_r, cost_bps, ambiguity)
        if result:
            discovery = {feature: getattr(event, feature, None) for feature in CAUSAL_DISCOVERY_FEATURES}
            rows.append({**result, **discovery, "event_at": event.event_at,
                         "matched_event_at": getattr(event, "matched_event_at", None),
                         "outcome_at": event.event_at + timeframe_delta(spec.timeframe, horizon),
                         "asset_class": getattr(event, "asset_class", "unknown"),
                         "round_trip_cost_bps": cost_bps})
    results = pd.DataFrame(rows)
    if not results.empty:
        assert_temporal_integrity(results)
    return results


def _cluster_permutation_p(events: pd.DataFrame, controls: pd.DataFrame,
                           spec: StudySpecification) -> float | None:
    return paired_cluster_randomization(events, controls, spec.cluster_window)


def _summary(frame: pd.DataFrame, spec: StudySpecification,
             comparison_time: str | None = None) -> dict:
    return cluster_summary(frame, spec.cluster_window, comparison_time)


def run_price_research(spec: StudySpecification, market_frames: dict[str, pd.DataFrame]) -> dict:
    """Run supported candle engines without fetching data or altering the experiment ledger."""
    errors = []
    prepared: dict[str, tuple[pd.DataFrame, pd.DataFrame]] = {}
    event_sets: list[pd.DataFrame] = []
    horizon = int(spec.outcome["horizon_bars"])
    validation_config = dict(spec.validation_scheme or {})
    fold_count = int(validation_config.get("folds") or 3)
    embargo_bars = horizon + int(validation_config.get("embargo_bars") or 1)
    embargo = timeframe_delta(spec.timeframe, embargo_bars)

    # First freeze every event timestamp. The shared cutoff must be known before
    # controls are selected, otherwise a control can silently cross the holdout boundary.
    for market, raw in market_frames.items():
        try:
            frame = add_research_features(raw).reset_index(drop=True)
            if spec.engine == "relative_strength":
                benchmark_symbol = str(spec.event.get("benchmark") or "BTC")
                benchmark_raw = market_frames.get(benchmark_symbol)
                if benchmark_raw is None:
                    raise ValueError(f"Benchmark {benchmark_symbol} was not included in the fetched market data.")
                lookback = int(spec.event.get("lookback_bars") or 5)
                benchmark = benchmark_raw[["time", "close"]].copy()
                benchmark["time"] = pd.to_datetime(benchmark.time, utc=True)
                benchmark["benchmark_return"] = pd.to_numeric(benchmark.close, errors="coerce").pct_change(lookback)
                frame["time"] = pd.to_datetime(frame.time, utc=True)
                frame = frame.merge(benchmark[["time", "benchmark_return"]], on="time", how="left")
                frame["asset_return"] = frame.close.pct_change(lookback)
                frame["relative_return"] = frame.asset_return - frame.benchmark_return
            events = _event_rows(frame, spec)
            if events.empty:
                continue
            events["market"], events["asset_class"] = market, asset_class(market)
            prepared[market] = (frame, events)
            event_sets.append(events)
        except Exception as exc:
            errors.append(f"{market}: {exc}")

    all_events = pd.concat(event_sets, ignore_index=True) if event_sets else pd.DataFrame()
    folds = anchored_walk_forward_folds(all_events, spec.discovery_fraction, fold_count)
    cutoff = folds[0].validation_start if folds else None
    result: dict = {
        "engine": spec.engine, "markets_requested": len(market_frames), "errors": errors,
        "events_detected": len(all_events), "execution_scenarios": {},
        "research_standard": {
            "specification_version": spec.specification_version,
            "validation": "anchored walk-forward",
            "independent_evidence_unit": spec.independent_evidence_unit,
            "cluster_window": spec.cluster_window,
            "embargo_bars": embargo_bars,
        },
    }
    if cutoff is None:
        result.update({"discovery": _summary(pd.DataFrame(), spec),
                       "validation": _summary(pd.DataFrame(), spec),
                       "control": _summary(pd.DataFrame(), spec), "walk_forward": []})
        return result

    scenarios: dict[str, list[pd.DataFrame]] = {"conservative": [], "standard": [], "favorable": []}
    scenario_controls: dict[str, list[pd.DataFrame]] = {"conservative": [], "standard": [], "favorable": []}
    matched_controls = 0
    for market, (frame, events) in prepared.items():
        try:
            controls = _matched_controls(frame, events, horizon, spec, cutoff, embargo)
            if not controls.empty:
                controls["market"], controls["asset_class"] = market, asset_class(market)
                matched_controls += len(controls)
            for scenario in scenarios:
                event_result = _simulate_set(frame, events, spec, scenario)
                control_result = _simulate_set(frame, controls, spec, scenario)
                if not event_result.empty:
                    event_result["market"] = market
                    scenarios[scenario].append(event_result)
                if not control_result.empty:
                    control_result["market"] = market
                    scenario_controls[scenario].append(control_result)
        except Exception as exc:
            errors.append(f"{market}: {exc}")
    result["controls_matched"] = matched_controls
    p_values = []
    for scenario in scenarios:
        event_results = pd.concat(scenarios[scenario], ignore_index=True) if scenarios[scenario] else pd.DataFrame()
        controls = pd.concat(scenario_controls[scenario], ignore_index=True) if scenario_controls[scenario] else pd.DataFrame()
        event_stage = purged_stage(event_results.event_at, cutoff, embargo) if not event_results.empty else pd.Series(dtype=str)
        discovery = event_results[event_stage.eq("discovery")].copy()
        validation = event_results[event_stage.eq("validation")].copy()
        if controls.empty:
            validation_controls = controls.copy()
        else:
            control_stage = purged_stage(controls.matched_event_at, cutoff, embargo)
            validation_controls = controls[control_stage.eq("validation")].copy()
        p_value = _cluster_permutation_p(validation, validation_controls, spec)
        p_values.append(1.0 if p_value is None else p_value)
        result["execution_scenarios"][scenario] = {
            "discovery": _summary(discovery, spec), "validation": _summary(validation, spec),
            "control": _summary(validation_controls, spec, "matched_event_at"), "raw_p_value": p_value,
        }
    for number, scenario in enumerate(scenarios):
        # Charge every version the full frozen family budget. This is conservative,
        # but prevents later parameter searches from turning validation into discovery.
        result["execution_scenarios"][scenario]["validation"]["adjusted_p_value"] = min(
            1.0, p_values[number] * spec.maximum_family_tests
        )
        result["execution_scenarios"][scenario]["validation"]["family_test_budget"] = spec.maximum_family_tests
    # The conservative scenario is the official decision input; favorable output exposes execution sensitivity.
    conservative = result["execution_scenarios"]["conservative"]
    result.update({"discovery": conservative["discovery"], "validation": conservative["validation"],
                   "control": conservative["control"]})
    conservative_events = (pd.concat(scenarios["conservative"], ignore_index=True)
                           if scenarios["conservative"] else pd.DataFrame())
    conservative_controls = (pd.concat(scenario_controls["conservative"], ignore_index=True)
                             if scenario_controls["conservative"] else pd.DataFrame())
    walk_forward = []
    for fold in folds:
        fold_events = conservative_events[
            pd.to_datetime(conservative_events.event_at, utc=True).between(
                fold.validation_start, fold.validation_end, inclusive="left")
        ] if not conservative_events.empty else pd.DataFrame()
        fold_controls = conservative_controls[
            pd.to_datetime(conservative_controls.matched_event_at, utc=True).between(
                fold.validation_start, fold.validation_end, inclusive="left")
        ] if not conservative_controls.empty else pd.DataFrame()
        walk_forward.append({
            "fold": fold.number,
            "validation_start": fold.validation_start.isoformat(),
            "validation_end": fold.validation_end.isoformat(),
            "validation": _summary(fold_events, spec),
            "control": _summary(fold_controls, spec, "matched_event_at"),
        })
    result["walk_forward"] = walk_forward
    official_stage = purged_stage(all_events.event_at, cutoff, embargo)
    result["temporal_integrity"] = {
        "cutoff": cutoff.isoformat(),
        "embargo_start": (cutoff - embargo).isoformat(),
        "events_excluded_by_embargo": int(official_stage.eq("embargo").sum()),
        "future_features_rejected": True,
        "controls_kept_inside_research_stage": True,
    }
    if not conservative_events.empty:
        stages = purged_stage(conservative_events.event_at, cutoff, embargo)
        discovery_records = conservative_events[stages.eq("discovery")].copy()
        discovery_records["research_stage"] = "discovery"
        keep = ["event_at", "outcome_at", "market", "asset_class", "net_return", "research_stage",
                *[feature for feature in CAUSAL_DISCOVERY_FEATURES if feature in discovery_records]]
        result["_discovery_records"] = discovery_records[keep].to_dict(orient="records")
    favorable = result["execution_scenarios"]["favorable"]["validation"]
    result["execution_sensitive"] = (
        conservative["validation"].get("average_net_return") is not None
        and favorable.get("average_net_return") is not None
        and np.sign(conservative["validation"]["average_net_return"])
        != np.sign(favorable["average_net_return"])
    )
    return result
