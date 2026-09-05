from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Literal

import numpy as np

from research_templates import ENGINE_CATALOG


ExecutionMode = Literal["historical", "prospective", "specialized"]
Validator = Callable[[Any], list[str]]
SummaryProvider = Callable[[], dict[str, Any]]


def _number(value: Any, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _validate_candle_engine(spec: Any) -> list[str]:
    event, errors = spec.event, []
    if spec.engine == "band_mean_reversion" and event.get("reference", "bollinger") not in {"bollinger", "keltner"}:
        errors.append("Band studies require a Bollinger or Keltner reference.")
    elif spec.engine == "compression_breakout" and not 0 < _number(event.get("compression_percentile", .20), -1) < 1:
        errors.append("Compression percentile must be between zero and one.")
    elif spec.engine == "reference_reaction":
        if event.get("reference", "ema") not in {"ema", "sma", "vwap"}:
            errors.append("Reference studies require EMA, SMA or rolling VWAP.")
        if event.get("behavior", "cross") not in {"cross", "reclaim"}:
            errors.append("Reference behavior must be cross or reclaim.")
        if event.get("intent", "continuation") not in {"continuation", "reversion"}:
            errors.append("Reference intent must be continuation or reversion.")
    elif spec.engine == "momentum_continuation":
        if _number(event.get("lookback_bars", 0), 0) < 1 or _number(event.get("return_threshold", 0), 0) <= 0:
            errors.append("Momentum studies require a positive lookback and return threshold.")
        if event.get("intent", "continuation") not in {"continuation", "reversal"}:
            errors.append("Momentum intent must be continuation or reversal.")
    elif spec.engine == "relative_strength":
        if not str(event.get("benchmark") or "").strip() or _number(event.get("relative_return_threshold", 0), 0) <= 0:
            errors.append("Relative-strength studies require a benchmark and positive threshold.")
        if event.get("intent", "continuation") not in {"continuation", "convergence"}:
            errors.append("Relative-strength intent must be continuation or convergence.")
    elif spec.engine == "volume_participation":
        if _number(event.get("volume_zscore", 0), 0) <= 0 or _number(event.get("minimum_displacement_atr", -1), -1) < 0:
            errors.append("Participation studies require a positive volume threshold and non-negative displacement.")
        if event.get("intent", "continuation") not in {"continuation", "reversal"}:
            errors.append("Participation intent must be continuation or reversal.")
    elif spec.engine == "condition_sequence":
        supported = {">", ">=", "<", "<=", "=", "==", "eq", "between"}
        first, second = event.get("first"), event.get("second")
        if not isinstance(first, dict) or not isinstance(second, dict):
            errors.append("Sequence studies require two fixed condition objects.")
        else:
            for step in (first, second):
                if not step.get("field") or str(step.get("operator") or "").lower() not in supported:
                    errors.append("Each sequence step requires an available field and supported operator.")
                if "value" not in step:
                    errors.append("Each sequence step requires a fixed comparison value.")
        if not 1 <= _number(event.get("within_bars", 0), 0) <= 100:
            errors.append("Sequence window must be between 1 and 100 completed bars.")
        if event.get("trade_direction") not in {"long", "short", "field_sign"}:
            errors.append("Sequence trade direction must be long, short or field_sign.")
    return errors


ORDERFLOW_FIELDS = {
    "of_30s_taker_imbalance", "of_120s_taker_imbalance", "of_300s_taker_imbalance",
    "of_30s_trade_notional", "of_120s_trade_notional", "of_300s_trade_notional",
    "of_30s_trade_price_change_bps", "of_120s_trade_price_change_bps",
    "of_30s_spread_last_bps", "of_120s_spread_last_bps",
    "of_30s_bid_depth_10bps_change_pct", "of_120s_bid_depth_10bps_change_pct",
    "of_30s_ask_depth_10bps_change_pct", "of_120s_ask_depth_10bps_change_pct",
    "of_30s_bid_removed_10bps", "of_120s_bid_removed_10bps",
    "of_30s_sell_share", "of_120s_sell_share", "of_300s_sell_share",
    "of_300s_trade_price_change_bps", "of_300s_spread_last_bps",
    "of_300s_bid_depth_10bps_change_pct", "of_300s_ask_depth_10bps_change_pct",
}


def _validate_orderflow(spec: Any) -> list[str]:
    event, errors = spec.event, []
    if event.get("metric") not in ORDERFLOW_FIELDS:
        errors.append("The prospective order-flow metric is unsupported.")
    if str(event.get("operator") or "") not in {">", ">=", "<", "<="}:
        errors.append("Order-flow trigger requires a numeric comparison operator.")
    if not np.isfinite(_number(event.get("threshold"), float("nan"))):
        errors.append("Order-flow trigger requires a fixed numeric threshold.")
    if not 30 <= _number(event.get("minimum_history_seconds", 0), 0) <= 900:
        errors.append("Order-flow history requirement must be between 30 and 900 seconds.")
    if event.get("trade_direction") not in {"long", "short", "metric_sign", "opposite_metric_sign"}:
        errors.append("Order-flow direction must be fixed or derived from the metric sign.")
    mode = str(event.get("mode") or "threshold")
    if mode not in {"threshold", "arm_then_confirm"}:
        errors.append("Order-flow mode must be threshold or arm_then_confirm.")
    if mode == "arm_then_confirm":
        confirmation = event.get("confirmation")
        if not isinstance(confirmation, dict) or confirmation.get("metric") not in ORDERFLOW_FIELDS:
            errors.append("Sequential order flow requires a supported confirmation metric.")
        elif (str(confirmation.get("operator") or "") not in {">", ">=", "<", "<="} or
              not np.isfinite(_number(confirmation.get("threshold"), float("nan")))):
            errors.append("Sequential order-flow confirmation requires a fixed numeric comparison.")
        if not 30 <= _number(event.get("within_seconds", 0), 0) <= 1800:
            errors.append("Sequential order-flow confirmation window must be 30 to 1,800 seconds.")
        for condition in list(event.get("arming_conditions") or []) + list(event.get("confirmation_conditions") or []):
            if (not isinstance(condition, dict) or condition.get("field") not in ORDERFLOW_FIELDS or
                    str(condition.get("operator") or "") not in {">", ">=", "<", "<="} or
                    not np.isfinite(_number(condition.get("value"), float("nan")))):
                errors.append("Every sequential order-flow condition requires a supported field and fixed numeric comparison.")
    if not 60 <= _number(spec.outcome.get("horizon_seconds", 0), 0) <= 86400:
        errors.append("Prospective order-flow horizon must be between one minute and one day.")
    return errors


def _empty_summary() -> dict[str, Any]:
    return {"evidence": "No completed module report", "result": "Awaiting a frozen test",
            "forward_events": 0, "forward_completed": 0}


def _vwap_summary() -> dict[str, Any]:
    from vwap_zone_audit import latest_report
    from vwap_zone_study import study_summary
    report, forward = latest_report() or {}, study_summary()
    candidate = report.get("best_exploratory_candidate") or {}
    validation = candidate.get("validation") or {}
    return {
        "evidence": f"{validation.get('trades', 0):,} untouched historical fills · {forward.get('events', 0)} forward events",
        "result": ("Waiting for forward outcomes" if not forward.get("completed") else
                   f"{forward.get('returns', 0)} returns · {forward.get('failures', 0)} failures"),
        "historical_win_rate": validation.get("win_rate"),
        "historical_average_return": validation.get("average_return_pct"),
        "forward_events": forward.get("events", 0), "forward_completed": forward.get("completed", 0),
    }


def _channel_summary() -> dict[str, Any]:
    from matched_control_study import experiment_summary
    comparison = experiment_summary()
    return {
        "evidence": f"{comparison.get('completed_pairs', 0)} / {comparison.get('target_pairs', 100)} matched comparisons",
        "result": comparison.get("verdict", "Collecting"), "difference": comparison.get("difference"),
        "forward_events": comparison.get("completed_pairs", 0),
        "forward_completed": comparison.get("completed_pairs", 0),
    }


@dataclass(frozen=True)
class StudyModule:
    engine: str
    name: str
    purpose: str
    execution_mode: ExecutionMode
    accepts_new_studies: bool
    historical_support: bool
    validator: Validator = field(repr=False)
    summary_provider: SummaryProvider = field(default=_empty_summary, repr=False)
    page_path: str | None = None
    controls: str = ""
    measurements: tuple[str, ...] = ()

    def validate(self, spec: Any) -> list[str]:
        if spec.engine != self.engine:
            return [f"The {self.name} module cannot validate the {spec.engine} engine."]
        if not self.accepts_new_studies:
            return ["This is a preserved specialized study, not a reusable engine for new proposals."]
        return self.validator(spec)

    def run_historical(self, spec: Any, market_frames: dict[str, Any]) -> dict[str, Any]:
        if self.execution_mode != "historical":
            raise ValueError(f"{self.name} does not support the shared historical runner.")
        from experiment_runner import run_price_research
        return run_price_research(spec, market_frames)

    def start_prospective(self, specification_id: int) -> tuple[bool, str]:
        if self.execution_mode != "prospective":
            return False, f"{self.name} does not use prospective collection."
        from prospective_orderflow import begin_collection
        return begin_collection(specification_id)

    def public_catalog(self) -> dict[str, Any]:
        return {
            "name": self.name, "purpose": self.purpose, "execution_mode": self.execution_mode,
            "historical_support": self.historical_support, "controls": self.controls,
            "measurements": list(self.measurements),
        }

    def current_summary(self) -> dict[str, Any]:
        return self.summary_provider()


def _build_registry() -> dict[str, StudyModule]:
    modules: dict[str, StudyModule] = {}
    for key, details in ENGINE_CATALOG.items():
        prospective = key == "orderflow_transition"
        modules[key] = StudyModule(
            engine=key, name=str(details["name"]), purpose=str(details["purpose"]),
            execution_mode="prospective" if prospective else "historical",
            accepts_new_studies=True, historical_support=not prospective,
            validator=_validate_orderflow if prospective else _validate_candle_engine,
            controls=str(details.get("controls") or ""),
            measurements=tuple(details.get("measurements") or ()),
        )
    modules["frozen_vwap_zone"] = StudyModule(
        engine="frozen_vwap_zone", name="VWAP Return Zone",
        purpose="Preserved specialized VWAP excursion study with its own frozen evaluator.",
        execution_mode="specialized", accepts_new_studies=False, historical_support=True,
        validator=lambda spec: [], page_path="pages/VWAP_Return_Zone.py",
        summary_provider=_vwap_summary,
    )
    modules["channel_reaction"] = StudyModule(
        engine="channel_reaction", name="Channel Incremental Value",
        purpose="Preserved specialized channel-versus-control study with its own evaluator.",
        execution_mode="specialized", accepts_new_studies=False, historical_support=True,
        validator=lambda spec: [], page_path="pages/Secondary_Research.py",
        summary_provider=_channel_summary,
    )
    return modules


STUDY_MODULES = _build_registry()


def get_study_module(engine: str) -> StudyModule | None:
    return STUDY_MODULES.get(str(engine))


def proposal_modules() -> tuple[StudyModule, ...]:
    return tuple(module for module in STUDY_MODULES.values() if module.accepts_new_studies)


def proposal_engine_catalog() -> dict[str, dict[str, Any]]:
    return {module.engine: module.public_catalog() for module in proposal_modules()}


def engine_keys() -> set[str]:
    return set(STUDY_MODULES)


def historical_engine_keys() -> set[str]:
    return {module.engine for module in STUDY_MODULES.values() if module.execution_mode == "historical"}


def prospective_engine_keys() -> set[str]:
    return {module.engine for module in STUDY_MODULES.values() if module.execution_mode == "prospective"}
