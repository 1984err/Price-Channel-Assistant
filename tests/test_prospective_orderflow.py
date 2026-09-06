from datetime import datetime, timedelta, timezone

import journal
import prospective_orderflow as flow
from quant_workflow import StudySpecification, save_frozen_specification


def orderflow_spec() -> StudySpecification:
    return StudySpecification(
        study_key="flow-test", name="Flow transition", family_key="flow-transition",
        thesis="A fixed aggressive-flow transition may precede a directional move versus ordinary live windows.",
        engine="orderflow_transition", markets=("BTC",), timeframe="15m",
        event={"metric": "of_30s_taker_imbalance", "operator": ">", "threshold": .5,
               "minimum_history_seconds": 30, "trade_direction": "long", "cooldown_seconds": 60,
               "required_fields": ["of_30s_taker_imbalance"]},
        conditions=(), outcome={"horizon_seconds": 60},
        control={"same_market": True, "same_session": True, "same_activity": True},
        costs={"fee_bps": 3.5, "slippage_bps": 2}, minimum_events=30,
        minimum_market_days=5, maximum_family_tests=2,
        stopping_rules={"evidence_to_advance": "Trigger windows beat matched ordinary windows."},
    )


def test_prospective_flow_records_trigger_control_and_fixed_outcomes(monkeypatch, tmp_path):
    monkeypatch.setattr(journal, "DATA_DIR", tmp_path)
    monkeypatch.setattr(journal, "DB_PATH", tmp_path / "workflow.db")
    spec_id = save_frozen_specification(orderflow_spec())
    ok, _ = flow.begin_collection(spec_id)
    assert ok

    state = {"imbalance": 0.0, "price": 100.0}
    monkeypatch.setattr(flow, "orderflow_features", lambda market: {
        "orderflow_stream_connected": True, "orderflow_stream_history_seconds": 120,
        "orderflow_stream_age_seconds": 0, "orderflow_mid_price": state["price"],
        "of_30s_taker_imbalance": state["imbalance"],
    })
    opened = datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc)
    assert flow.observe_market(spec_id, "BTC", opened) == 1  # ordinary control
    state["imbalance"] = .8
    assert flow.observe_market(spec_id, "BTC", opened + timedelta(seconds=30)) == 1
    state["price"] = 101
    assert flow.resolve_open_events(opened + timedelta(seconds=91)) == 2
    frame = flow.collection_frame(spec_id)
    assert set(frame.event_kind) == {"Trigger", "Control"}
    assert frame.completed.eq(1).all()
    assert flow.collection_summary(spec_id)["completed_events"] == 2
    with journal._connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM prospective_flow_observations").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM prospective_flow_event_summaries").fetchone()[0] == 2


def test_prospective_engine_cannot_enter_historical_runner(monkeypatch, tmp_path):
    monkeypatch.setattr(journal, "DATA_DIR", tmp_path)
    monkeypatch.setattr(journal, "DB_PATH", tmp_path / "workflow.db")
    spec_id = save_frozen_specification(orderflow_spec())
    from quant_workflow import start_historical_job
    ok, message = start_historical_job(spec_id)
    assert not ok
    assert "historical runner" in message


def test_compacted_flow_summaries_remain_readable(monkeypatch, tmp_path):
    monkeypatch.setattr(journal, "DATA_DIR", tmp_path)
    monkeypatch.setattr(journal, "DB_PATH", tmp_path / "workflow.db")
    spec_id = save_frozen_specification(orderflow_spec())
    flow.begin_collection(spec_id)
    state = {"price": 100.0, "imbalance": 0.0}
    monkeypatch.setattr(flow, "orderflow_features", lambda market: {
        "orderflow_stream_connected": True, "orderflow_stream_history_seconds": 120,
        "orderflow_stream_age_seconds": 0, "orderflow_mid_price": state["price"],
        "of_30s_taker_imbalance": state["imbalance"],
    })
    opened = datetime(2026, 1, 1, tzinfo=timezone.utc)
    flow.observe_market(spec_id, "BTC", opened)
    state["imbalance"] = 0.8
    flow.observe_market(spec_id, "BTC", opened + timedelta(seconds=1))
    state["price"] = 101.0
    flow.resolve_open_events(opened + timedelta(seconds=61))

    from phase0_maintenance import compact_prospective_flow
    result = compact_prospective_flow(apply=True)
    assert result["observations_deleted"] == 0
    frame = flow.collection_frame(spec_id)
    assert len(frame) == 2
    assert frame.completed.sum() == 2
    assert abs(frame.final_return_bps.dropna().iloc[0] - 100.0) < 1e-9


def test_stopped_flow_study_does_not_keep_resolving(monkeypatch, tmp_path):
    monkeypatch.setattr(journal, "DATA_DIR", tmp_path)
    monkeypatch.setattr(journal, "DB_PATH", tmp_path / "workflow.db")
    spec_id = save_frozen_specification(orderflow_spec())
    flow.begin_collection(spec_id)
    from quant_workflow import append_state
    append_state(spec_id, "Stopped", "Test stop.")
    monkeypatch.setattr(flow, "orderflow_features", lambda market: (_ for _ in ()).throw(AssertionError()))
    assert flow.resolve_open_events(datetime(2026, 1, 1, tzinfo=timezone.utc)) == 0


def test_late_orderflow_quote_cannot_resolve_missing_horizon(monkeypatch,tmp_path):
    monkeypatch.setattr(journal,'DATA_DIR',tmp_path)
    monkeypatch.setattr(journal,'DB_PATH',tmp_path/'late.db')
    spec_id=save_frozen_specification(orderflow_spec()); flow.begin_collection(spec_id)
    monkeypatch.setattr(flow,'orderflow_features',lambda market:{
        'orderflow_stream_connected':True,'orderflow_stream_history_seconds':120,
        'orderflow_stream_age_seconds':0,'orderflow_mid_price':100.,'of_30s_taker_imbalance':0.})
    opened=datetime(2026,1,1,tzinfo=timezone.utc)
    flow.observe_market(spec_id,'BTC',opened)
    # No in-window observations; even a fresh latest quote cannot establish the outcome.
    assert flow.resolve_open_events(opened+timedelta(minutes=10))==1
    summary=flow.collection_summary(spec_id)
    assert summary['unresolved_events']==1
    assert summary['control']['events']==0


def test_arm_then_confirm_keeps_baseline_and_confirmation_separate(monkeypatch, tmp_path):
    monkeypatch.setattr(journal, "DATA_DIR", tmp_path)
    monkeypatch.setattr(journal, "DB_PATH", tmp_path / "workflow.db")
    spec = orderflow_spec()
    spec = StudySpecification(**{
        **spec.canonical(),
        "markets": ("BTC",), "conditions": (),
        "event": {**spec.event, "metric": "of_120s_taker_imbalance", "operator": "<=", "threshold": -.6,
                  "mode": "arm_then_confirm", "within_seconds": 300,
                  "arming_conditions": [{"field": "of_300s_trade_price_change_bps", "operator": "<=", "value": -20}],
                  "confirmation": {"metric": "of_30s_taker_imbalance", "operator": ">=", "threshold": -.1},
                  "confirmation_conditions": [{"field": "of_30s_trade_price_change_bps", "operator": ">=", "value": 0}]},
    })
    spec_id = save_frozen_specification(spec)
    flow.begin_collection(spec_id)
    state = {"imbalance": 0.0, "short": -.5, "move": -25.0, "short_move": -2.0}
    monkeypatch.setattr(flow, "orderflow_features", lambda market: {
        "orderflow_stream_connected": True, "orderflow_stream_history_seconds": 400,
        "orderflow_stream_age_seconds": 0, "orderflow_mid_price": 100,
        "of_120s_taker_imbalance": state["imbalance"],
        "of_30s_taker_imbalance": state["short"],
        "of_300s_trade_price_change_bps": state["move"],
        "of_30s_trade_price_change_bps": state["short_move"],
    })
    opened = datetime(2026, 1, 1, tzinfo=timezone.utc)
    flow.observe_market(spec_id, "BTC", opened)  # establish false state
    state["imbalance"] = -.8
    assert flow.observe_market(spec_id, "BTC", opened + timedelta(seconds=30)) == 1
    assert set(flow.collection_frame(spec_id).event_kind) == {"Control", "Baseline"}
    state["imbalance"], state["short"], state["short_move"] = -.2, 0.0, 1.0
    assert flow.observe_market(spec_id, "BTC", opened + timedelta(seconds=60)) == 1
    assert set(flow.collection_frame(spec_id).event_kind) == {"Control", "Baseline", "Trigger"}
