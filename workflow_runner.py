from __future__ import annotations

from datetime import datetime, timezone
import json
import sys

import pandas as pd

from market_data import fetch_hyperliquid_candles_range
from quant_workflow import (append_state, assess_data_readiness, load_specification,
                            finish_workflow_job, plain_language_report, record_experiment, record_universe_snapshot,
                            study_verdict)
from study_registry import available_market_catalog
from research_templates import add_research_features
from taxonomy import asset_class
from study_modules import get_study_module
import research_exposure
from discovery_search import save_discovery_artifact


HISTORY_DAYS = {"15m": 45, "1h": 180, "4h": 540, "8h": 900, "1d": 1825}
MAX_ALL_MARKETS = 12
def _markets(spec) -> list[str]:
    catalog = available_market_catalog()
    record_universe_snapshot(catalog)
    if spec.markets != ("ALL_ELIGIBLE",):
        selected = list(spec.markets)
        if spec.engine == "relative_strength":
            benchmark = str(spec.event.get("benchmark") or "BTC")
            if benchmark not in selected:
                selected.append(benchmark)
        return selected
    ranked = sorted(catalog, key=lambda item: float(item.get("day_notional_volume") or 0), reverse=True)
    selected = [str(item["symbol"]) for item in ranked[:MAX_ALL_MARKETS]]
    if spec.engine == "relative_strength":
        benchmark = str(spec.event.get("benchmark") or "BTC")
        if benchmark not in selected:
            selected.append(benchmark)
    return selected


def _coverage(frames: dict[str, pd.DataFrame], spec) -> dict:
    featured = [add_research_features(frame) for frame in frames.values()]
    fields = set.intersection(*(set(frame.columns) for frame in featured)) if featured else set()
    if spec.engine == "relative_strength" and str(spec.event.get("benchmark") or "BTC") in frames:
        fields.update({"asset_return", "benchmark_return", "relative_return"})
    bars = sum(len(frame) for frame in frames.values())
    all_times = pd.concat([pd.to_datetime(frame.time, utc=True) for frame in frames.values()]) if frames else pd.Series(dtype="datetime64[ns, UTC]")
    interval = pd.Timedelta({"15m": "15min", "1h": "1h", "4h": "4h", "8h": "8h", "1d": "1d"}.get(spec.timeframe, "15min"))
    aligned = all(
        frame.time.is_monotonic_increasing and not frame.time.duplicated().any()
        and pd.to_datetime(frame.time, utc=True).astype("int64").mod(interval.value).nunique() <= 1
        and not frame[["open", "high", "low", "close", "volume"]].isna().any().any()
        for frame in frames.values()
    )
    expected = 0
    observed_for_missingness = 0
    for market, frame in frames.items():
        times = pd.to_datetime(frame.time, utc=True).sort_values()
        if len(times) and asset_class(market) == "crypto":
            expected += int((times.iloc[-1] - times.iloc[0]) / interval) + 1
            observed_for_missingness += len(times)
    missing_percent = max(0.0, (expected - observed_for_missingness) / expected * 100) if expected else 0.0
    return {"fields": sorted(fields), "bars": bars, "missing_percent": missing_percent,
            "timestamps_aligned": aligned, "estimated_events": 0, "historical_orderflow": False,
            "start": None if all_times.empty else all_times.min().isoformat(),
            "end": None if all_times.empty else all_times.max().isoformat()}


def run(specification_id: int) -> dict:
    spec = load_specification(specification_id)
    module = get_study_module(spec.engine)
    if module is None or module.execution_mode != "historical":
        reason = "This frozen definition uses a study module that is not connected to the shared historical runner."
        append_state(specification_id, "Data blocked", reason)
        return {"error": reason}
    append_state(specification_id, "Historical research", "The background historical simulation started.")
    end = pd.Timestamp.now(tz="UTC").floor("15min")
    start = end - pd.Timedelta(days=HISTORY_DAYS.get(spec.timeframe, 45))
    frames, errors = {}, []
    for market in _markets(spec):
        try:
            frame = fetch_hyperliquid_candles_range(market, spec.timeframe, start, end)
            if not frame.empty:
                frames[market] = frame.sort_values("time").reset_index(drop=True)
        except Exception as exc:
            errors.append(f"{market}: {exc}")
    readiness = assess_data_readiness(spec, _coverage(frames, spec))
    if not readiness["ready"]:
        result = {"data_blockers": readiness["blockers"], "fetch_errors": errors,
                  "data_readiness": readiness}
        record_experiment(specification_id, "Data readiness", result, "No evidence")
        append_state(specification_id, "Data blocked", " ".join(readiness["blockers"]))
        return result
    result = module.run_historical(spec, frames)
    # Inspect prior exposure before recording this run's viewed interval. Checking
    # all fetched data is conservative: a renamed study cannot recycle a holdout.
    period = readiness['period']
    result['exposure_blockers'] = research_exposure.overlaps(list(frames), period['start'], period['end'])
    research_exposure.record(list(frames),period['start'],period['end'],'Historical research',specification_id)
    discovery_records = result.pop("_discovery_records", [])
    cutoff = (result.get("temporal_integrity") or {}).get("cutoff")
    artifact = save_discovery_artifact(specification_id, spec, discovery_records, cutoff)
    if artifact:
        result["discovery_artifact"] = artifact
    result["study_module"] = {"engine": module.engine, "name": module.name,
                              "execution_mode": module.execution_mode}
    result["data_readiness"], result["fetch_errors"] = readiness, errors
    verdict, decision, reason = study_verdict(result, spec)
    result["plain_language_report"] = plain_language_report(result, spec)
    result["decision"], result["decision_reason"] = decision, reason
    record_experiment(specification_id, "Historical validation", result, verdict)
    next_state = "Live validation" if verdict == "Promising but unconfirmed" else "Stopped"
    append_state(specification_id, next_state, reason)
    return result


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit("Usage: workflow_runner.py SPECIFICATION_ID JOB_ID")
    specification_id, job_id = int(sys.argv[1]), int(sys.argv[2])
    try:
        output = run(specification_id)
        blocked = bool(output.get("error") or output.get("data_blockers"))
        finish_workflow_job(job_id, "Blocked" if blocked else "Complete",
                            str(output.get("error") or output.get("decision_reason") or "Research completed."))
        print(json.dumps(output, indent=2, default=str))
    except Exception as exc:
        finish_workflow_job(job_id, "Failed", str(exc))
        raise
