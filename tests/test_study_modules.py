import pytest

from quant_workflow import StudySpecification, validate_specification
from study_modules import (engine_keys, get_study_module, historical_engine_keys,
                           proposal_engine_catalog, proposal_modules,
                           prospective_engine_keys)


def base_spec(engine: str = "band_mean_reversion") -> StudySpecification:
    event = ({"metric": "of_30s_taker_imbalance", "operator": ">", "threshold": .5,
              "minimum_history_seconds": 60, "trade_direction": "long", "cooldown_seconds": 60}
             if engine == "orderflow_transition" else {"reference": "bollinger"})
    outcome = {"horizon_seconds": 300} if engine == "orderflow_transition" else {
        "horizon_bars": 8, "target_atr": 1, "stop_atr": 1,
    }
    return StudySpecification(
        study_key="module-test", name="Module test", family_key="module-test",
        thesis="A fixed event may outperform matched ordinary market behavior after modeled costs.",
        engine=engine, markets=("BTC",), timeframe="15m", event=event, conditions=(),
        outcome=outcome, control={"same_session": True},
        costs={"fee_bps": 2, "slippage_bps": 1}, minimum_events=30, minimum_market_days=5,
    )


def test_every_advertised_engine_has_exactly_one_executable_module():
    advertised = proposal_engine_catalog()
    assert set(advertised) == {module.engine for module in proposal_modules()}
    assert set(advertised) == historical_engine_keys() | prospective_engine_keys()
    assert historical_engine_keys().isdisjoint(prospective_engine_keys())
    assert set(advertised).issubset(engine_keys())


def test_specialized_studies_are_preserved_but_not_advertised_as_reusable():
    for engine, page in {
        "frozen_vwap_zone": "pages/VWAP_Return_Zone.py",
        "channel_reaction": "pages/Secondary_Research.py",
    }.items():
        module = get_study_module(engine)
        assert module is not None
        assert module.execution_mode == "specialized"
        assert module.accepts_new_studies is False
        assert module.page_path == page
        assert engine not in proposal_engine_catalog()


def test_module_validation_is_the_engine_specific_gate():
    invalid = base_spec("band_mean_reversion")
    invalid = StudySpecification(**{**invalid.__dict__, "event": {"reference": "imaginary"}})
    assert any("Bollinger" in error for error in validate_specification(invalid))


def test_wrong_execution_path_is_refused():
    prospective = get_study_module("orderflow_transition")
    historical = get_study_module("band_mean_reversion")
    with pytest.raises(ValueError, match="historical runner"):
        prospective.run_historical(base_spec("orderflow_transition"), {})
    ok, message = historical.start_prospective(1)
    assert ok is False
    assert "prospective" in message
