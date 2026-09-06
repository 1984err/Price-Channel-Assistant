import numpy as np
import pandas as pd
import json
import pytest

import journal
import live_validator
from live_validator import record_automatic_study_signals, resolve_automatic_study_signals
from quant_workflow import (StudySpecification, append_state, live_validation_frame,
                            save_frozen_specification)


@pytest.mark.parametrize('times,prices',[(['00:45'],[110.]),(['00:00','00:15','00:30'],[100.,100.,110.]),
                                       (['00:00','00:30'],[100.,110.])])
def test_expired_signal_never_uses_later_candle_or_bridges_missing_path(monkeypatch,tmp_path,times,prices):
    monkeypatch.setattr(journal,'DATA_DIR',tmp_path)
    monkeypatch.setattr(journal,'DB_PATH',tmp_path/'expiry.db')
    from quant_workflow import record_live_signal
    spec_id=save_frozen_specification(spec())
    append_state(spec_id,'Live validation','Fixture')
    record_live_signal(spec_id,'expiry-test','automatic',{
        'market':'BTC','timeframe':'15m','direction':'long','signal_at':'2026-01-01T00:00:00Z',
        'expires_at':'2026-01-01T00:30:00Z','entry':100.,'stop':90.,'target':105.,'timing_version':2})
    candles=pd.DataFrame({'time':pd.to_datetime(['2026-01-01T'+t+':00Z' for t in times]),
                          'open':prices,'high':prices,'low':prices,'close':prices})
    assert resolve_automatic_study_signals('BTC','15m',candles)==1
    outcome=json.loads(live_validation_frame(spec_id).query("event_type=='Outcome recorded'").iloc[0].payload_json)
    assert outcome['result']!='Target'
    assert outcome['result']=='Expired' if len(times)==3 else outcome['result']=='Unresolved'
    if outcome['exit_at']:
        assert pd.Timestamp(outcome['exit_at'])<=pd.Timestamp('2026-01-01T00:30:00Z')


def spec():
    return StudySpecification(
        study_key="live-band", name="Live band", family_key="live-band",
        thesis="A completed lower Bollinger excursion may revert toward its prior range.",
        engine="band_mean_reversion", markets=("BTC",), timeframe="15m",
        event={"reference": "bollinger"}, conditions=(),
        outcome={"horizon_bars": 8, "target_atr": .5, "stop_atr": .5},
        control={"same_session": True}, costs={"fee_bps": 2, "slippage_bps": 1},
        minimum_events=30, minimum_market_days=5,
    )


def event_history(include_resolution=False):
    close = np.full(80 if include_resolution else 70, 100.0)
    close[69] = 95.0
    if include_resolution:
        close[70:] = 100.0
    return pd.DataFrame({"time": pd.date_range("2026-01-01", periods=len(close), freq="15min", tz="UTC"),
                         "open": close, "high": close + .2, "low": close - .2,
                         "close": close, "volume": 100.0})


def test_collector_records_and_resolves_only_frozen_live_signals(monkeypatch, tmp_path):
    monkeypatch.setattr(journal, "DATA_DIR", tmp_path)
    monkeypatch.setattr(journal, "DB_PATH", tmp_path / "live.db")
    spec_id = save_frozen_specification(spec())
    assert record_automatic_study_signals("BTC", "15m", event_history()) == 0
    append_state(spec_id, "Live validation", "Historical validation passed.")
    assert record_automatic_study_signals("BTC", "15m", event_history()) == 1
    assert record_automatic_study_signals("BTC", "15m", event_history()) == 0
    assert resolve_automatic_study_signals("BTC", "15m", event_history(True)) == 1
    records = live_validation_frame(spec_id)
    assert list(records.event_type).count("Signal recorded") == 1
    assert list(records.event_type).count("Outcome recorded") == 1


def test_relative_live_signal_waits_for_synchronized_benchmark(monkeypatch, tmp_path):
    live_validator._CANDLE_CACHE.clear()
    monkeypatch.setattr(journal, "DATA_DIR", tmp_path)
    monkeypatch.setattr(journal, "DB_PATH", tmp_path / "relative-live.db")
    relative = StudySpecification(
        study_key="relative-live", name="Relative live", family_key="relative-live",
        thesis="An asset outperforming BTC may continue after a completed relative-return threshold crossing.",
        engine="relative_strength", markets=("ALT",), timeframe="15m",
        event={"benchmark": "BTC", "lookback_bars": 5, "relative_return_threshold": .01,
               "side": "strong", "intent": "continuation"}, conditions=(),
        outcome={"horizon_bars": 8, "target_atr": .5, "stop_atr": .5},
        control={"minimum_asset_return": 0}, costs={"fee_bps": 2, "slippage_bps": 1},
        minimum_events=30, minimum_market_days=5,
    )
    spec_id = save_frozen_specification(relative)
    append_state(spec_id, "Live validation", "Historical validation passed.")
    benchmark = event_history()
    asset = benchmark.copy()
    asset.loc[69, "close"] = 103.0
    assert record_automatic_study_signals("ALT", "15m", asset) == 0
    record_automatic_study_signals("BTC", "15m", benchmark)
    assert record_automatic_study_signals("ALT", "15m", asset) == 1
